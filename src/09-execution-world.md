# 第 9 章 执行世界与沙箱：fs / shell / subprocess / sandbox / approval

> 对应代码：[`packages/fs`](../packages/fs/) · [`packages/shell`](../packages/shell/) · [`packages/subprocess`](../packages/subprocess/) · [`packages/sandbox`](../packages/sandbox/) · [`packages/interaction`](../packages/interaction/) · [`packages/credentials`](../packages/credentials/)
> 官方参考：[`docs/subsystems/filesystem.zh.md`](../docs/subsystems/filesystem.zh.md)（745 行）· [`docs/subsystems/sandbox.zh.md`](../docs/subsystems/sandbox.zh.md) · 各包 README

## 本章目标

第 7 章讲了工具怎么被调用。本章讲**调用真的发生的那一刻**——进程怎么起、文件怎么写、权限怎么被限制。读完你能回答：

1. 「One execution world」到底意味着什么？为什么把 fs 和 subprocess 指向远程，Bash / PTY / LSP 就**一起**搬走了，不需要各自的 fork？
2. `FsTarget` 为什么只有两个字段？它怎么同时表达本地路径和远程 URI？
3. `resolve(request) → spec` 这个拆分为什么是 DSH 点名的**模板**？
4. 子进程的环境为什么要被清洗？清掉什么、留下什么、为什么？
5. `SandboxPolicy` 为什么**随调用走**而不固定在 provider 上？
6. `ConfinedArgv` 为什么除了 `argv` 还要返回 `denialSignatures` 和 `runnerFailureRules`？
7. 沙箱的"fail closed"具体拒绝做什么？`full` 和 `partial` 的差别对调用方意味着什么？
8. 升级阶梯（escalation）为什么"只能更宽"？没有审批服务时会怎样？

---

## 9.1 最重要的一条主张：one execution world

[`docs/architecture.zh.md:146`](../docs/architecture.zh.md#L146)：

> seam 正是替换一个提供方就能改变整个产品的原因。**文件系统与进程提供方共享同一个执行世界，因此把它们指向远程沙箱，也就把 Bash、PTY 和 LSP 一并搬了过去，无需提供方专用 fork。**

这是整个 DSH 可替换性主张里**收益最大的一条**。拆开看：

```
ctx.fs          ──┐
ctx.subprocess  ──┼── 同一个 "执行世界"
ctx.sandbox     ──┘
       │
       ├─→ Bash 工具（通过 ctx.shell）
       ├─→ PTY / 持久终端（通过 ctx.subprocess.spawnTerminal）
       ├─→ LSP（通过 ctx.subprocess 起语言服务器）
       └─→ 文件工具（通过 ctx.fs）
```

**只要换掉这三个 provider，上面四个消费者全部跟着搬家。** 不需要为"远程 Bash"写一个 Bash fork，也不需要为"远程 LSP"写一个 LSP fork——它们都只是调用 `ctx.fs` / `ctx.subprocess` 的普通消费者。

### 但"沙箱"不是"换世界"

这里有一条容易混的边界。[`sandbox/README.md:12`](../packages/sandbox/sandbox/README.md#L12)：

> This is **same-world confinement**: the process still **shares the host kernel and filesystem**; use a **container, microVM, or remote executor** when the whole environment must be isolated.

[`sandbox.ts:1-5`](../packages/sandbox/sandbox/src/index.ts#L1-L5) 的模块注释说得更直接：

> Service Definition for the **same-world** process-confinement capability seam... **Containers, microVMs, and remote execution replace the surrounding capability seam instead**; this service shares the host kernel and filesystem.

| | 机制 |
|---|---|
| **同一世界内约束**（本包的 `ctx.sandbox`） | bwrap / Landlock / Seatbelt / Windows ACL |
| **换一个世界** | **替换 `ctx.fs` + `ctx.subprocess` + `ctx.sandbox`** |

**所以 sandbox 不是"更强的隔离"，而是"同一台机器上的文件效果策略"。** 想要真正的隔离，换的是另外三个 seam。

---

## 9.2 四个 Service Definition 对照

| seam | `ctx` 键 | 必选方法 | 形态 |
|---|---|---|---|
| [`FileSystem`](../packages/fs/fs/src/index.ts) | `ctx.fs` | `readText` / `readBytes` / `readByteRange` / `listDir` / `writeText` / `editText` / `patchText` / `deleteFile` / `moveFile` / `stat` / `resolve` | 10+ 个具体操作 |
| [`ShellExecutor`](../packages/shell/shell/src/index.ts) | `ctx.shell` | `resolve(request)` + `execute(spec)` | **两段式** |
| [`SubprocessRuntime`](../packages/subprocess/subprocess/src/index.ts) | `ctx.subprocess` | `resolveExecutable` / `terminalEnvironment` / `spawn` / `spawnTerminal` | 完全显式 |
| [`SandboxProvider`](../packages/sandbox/sandbox/src/index.ts) | `ctx.sandbox` | `confine(argv, policy, signal)` | **单方法** |

四者的粒度差异是有意的：`ctx.fs` 暴露细粒度操作（因为文件操作本身就是细粒度的），而 `ctx.sandbox` 只暴露一个 `confine`（因为它的职责就是把 argv 包一层）。

---

## 9.3 `FsTarget` 的极简设计

[`fs/types.ts:60-68`](../packages/fs/fs/src/types.ts#L60-L68)：

```ts
export interface FsTarget {
  /** Opaque key for stale guards and target lookup. */
  targetKey: FsTargetKey
  /**
   * Path for model/UI-facing output. May be a local absolute path,
   * workspace-relative path, or remote URI depending on the backend.
   */
  displayPath: string
}
```

**只有两个字段。** 而且注意分工：

| 字段 | 用途 |
|---|---|
| `targetKey` | **不透明**——陈旧守卫和查找用；调用方不该解析它 |
| `displayPath` | **面向模型/UI**——可以是本地绝对路径、工作区相对路径，或**远程 URI** |

这个设计的价值在于：`FsTarget` **对"文件在哪"保持中立**。一个远程后端可以返回 `sftp://host/path` 作为 `displayPath`，而 `targetKey` 是它自己的句柄。消费方（文件工具、UI）不需要知道区别。

### 16 个可路由错误码

[`fs/types.ts:202-219`](../packages/fs/fs/src/types.ts#L202-L219)：

```ts
export const FS_ERROR_CODES = [
  'FS_NOT_FOUND', 'FS_NOT_DIRECTORY', 'FS_NOT_TEXT', 'FS_NOT_REGULAR_FILE',
  'FS_TOO_LARGE', 'FS_PERMISSION_DENIED', 'FS_SANDBOX_DENIED', 'FS_IO_ERROR',
  'FS_STALE_VERSION', 'FS_NOT_OBSERVED', 'FS_AMBIGUOUS_EDIT', 'FS_EDIT_NOT_FOUND',
  'FS_ABORTED', 'FS_PATCH_MISMATCH', 'FS_SAME_TARGET', 'FS_ALREADY_EXISTS',
] as const
```

两个值得注意的：

- **`FS_STALE_VERSION`** —— 乐观并发控制的失败。写操作可以带 `expected: { version }`，版本不匹配就拒绝。
- **`FS_SANDBOX_DENIED`** —— **沙箱拒绝和普通权限拒绝是两个不同的码**。这很重要：前者意味着"策略生效了"，后者意味着"文件系统不允许"。第 7 章讲过 sandbox 的 `denialSignatures` 就是为区分这个服务的。

### `fs/*` 事件：单槽决策

[`fs/fs/src/index.ts:61-85`](../packages/fs/fs/src/index.ts#L61-L85)：

```ts
'fs/write-intent'(target, actor, next): Promise<FsWriteIntent | undefined>   // @mode waterfall
'fs/edit-intent'(target, actor, next): Promise<{ version: FsVersion } | undefined>
'fs/delete-intent'(target, actor, next): ...
```

JSDoc 里有一句关键区别：

> **Single-slot decision** ... Calling `next()` yields the bare provider's unconditional write; **the first listener that returns an intent owns the decision rather than composing with peers.**

**这是"单槽"而不是"累加"**——第一个返回的监听器**独占**决策，不与后续组合。对比第 2 章的 waterfall 语义：这里用 waterfall 的**短路**特性表达"谁先决定谁负责"。

用途就是**先读后编辑**：一个策略插件在这里返回"你必须先读过这个文件、且版本是 X"的守卫。

---

## 9.4 `shell`：`resolve(request) → spec` 模板

[`shell/shell/src/index.ts:78-93`](../packages/shell/shell/src/index.ts#L78-L93)：

```ts
/**
 * Apply implementation-owned defaults and caps to a request before execution.
 */
abstract resolve(request: ShellExecRequest): ShellExecSpec

/**
 * Prepare and spawn the command under its resolved deadline.
 * @param spec - a resolved spec from {@link resolve}, never a raw request.
 */
abstract execute(spec: ShellExecSpec): Promise<ShellExecution>
```

[`AGENTS.md`](../AGENTS.md#conventions) 把这条点名为**模板**：

> **Explicit > implicit at package boundaries**: defaulting is an explicit `resolve(request): Spec` step in the owning implementation, **never a hidden `?? default` inside `run()`** (the `dsh-shell` request/spec split is the template).

### 为什么要拆成两半

| | request | spec |
|---|---|---|
| 谁产生 | **调用方**（工具） | **实现方**（executor） |
| 描述 | "我想要什么" | "实际要执行什么" |
| 默认值 | 未填 | 已补全、已封顶 |
| 可测试性 | —— | **可以单独断言** |

如果把默认值塞进 `execute()` 里，就有两个问题：

1. **无法单独验证补全逻辑**（要真的起进程才能看到最终参数）。
2. **补全规则散落在执行路径各处**（`??` 写在哪个分支里只有读代码才知道）。

拆开之后，`resolve()` 是**纯函数**，`execute()` 只接受完全确定的 spec。

### 另一条相关设计

[`shell/shell/src/index.ts:42-47`](../packages/shell/shell/src/index.ts#L42-L47)：

> "Foreground" is a property of **what the caller awaits**, not of the spawn — a caller that awaits `result` ran the command in the foreground; one that keeps the handle ran it in the background.

**前台/后台不是两种执行路径，而是同一个 handle 的两种等待方式。** 这消除了"前台模式"和"后台模式"两套代码。

---

## 9.5 `subprocess`：完全显式的 spec 与环境清洗

### 不应用任何默认

[`subprocess/src/index.ts:153-160`](../packages/subprocess/subprocess/src/index.ts#L153-L160)：

```ts
/**
 * Start one managed child process from a fully-specified spec; **this seam
 * applies no defaults**.
 */
abstract spawn(spec: SubprocessSpawnSpec): SubprocessHandle
```

这是 §9.4 那条原则在更底层的一致性体现：**`ctx.subprocess` 是最底层，它不猜任何东西**。命令默认值、shell 语义、超时、协议分帧、终端就绪——全归消费者。

### 环境清洗：两条例行规则

[`subprocess/src/index.ts:47-87`](../packages/subprocess/subprocess/src/index.ts#L47-L87)：

```ts
export const SENSITIVE_ENV_PATTERN = /KEY|PASSWORD|SECRET|TOKEN/i

export function scrubbedParentEnv(): Record<string, string> {
  const env: Record<string, string> = {}
  for (const [key, value] of Object.entries(process.env)) {
    if (value !== undefined && !SENSITIVE_ENV_PATTERN.test(key) && !key.toUpperCase().startsWith(DSH_ENV_PREFIX)) env[key] = value
  }
  for (const [name, value] of Object.entries(proxyEnvironmentForChild())) {
    if (value === undefined) Reflect.deleteProperty(env, name)
    else env[name] = value
  }
  return env
}
```

**清洗两条**：

| 规则 | 理由 |
|---|---|
| 名字匹配 `/KEY\|PASSWORD\|SECRET\|TOKEN/i` | **harness 自己的 `DEEPSEEK_API_KEY` 不能隐式泄漏给子进程** |
| 名字以 `DSH_*` 开头 | **harness 身份不隐式泄漏** |

注释里有一条很实用的说明：

> `PATH`, `HOME`, locale, and proxy variables **survive**, so child CLIs run normally; **harness identity never leaks implicitly** (a deliberately forwarded credential or current `DSH_*` fact goes through the spec's explicit `env`, **which merges after this scrub**).

**清洗是默认，显式转发是例外。** 想给子进程传凭据，必须写进 spec 的 `env`——**那个合并发生在清洗之后**，所以显式意图能覆盖默认策略。

而且两条匹配都是**大小写不敏感**的，理由写得很实在：

> Windows environment names are **case-insensitive**, so a parent `dsh_*` entry would otherwise survive and read back as `$env:DSH_*` in the child.

### 代理继承的一个坑

[`subprocess/src/index.ts:78-81`](../packages/subprocess/subprocess/src/index.ts#L78-L81)：

> A child Node **ignores the inherited proxy variables unless the flag this adds is set**, so an MCP stdio server or subagent CLI would **connect directly while its parent proxies**. The same overlay restores each proxy name to what the user exported, undoing this process's own normalization.

**这就是我在本次会话开头亲身踩到的那个问题**（直连 130KB/s vs 走代理 4.2MB/s）——Node 的 fetch 默认不读代理环境变量，必须显式开 `NODE_USE_ENV_PROXY`。DSH 在这里替子进程处理了。

### 输出读取是"偏移式、非消费"

[`subprocess/src/index.ts:107-110`](../packages/subprocess/subprocess/src/index.ts#L107-L110)：

> Collect-mode readers are **offset-based and non-consuming**, so **independent readers never consume one another's output**; lossy reads report truncation and the spill file holding the complete stream when one exists.

**多个读取者互不干扰**——这是把"读输出"当成游标而不是流式消费。对应第 4 章 `AssistantStreamAccumulator` 的"记录级读取器"思路：**同一份数据可以被多个消费者独立读取**。

---

## 9.6 `sandbox`：策略随调用走

### 三种模式

[`sandbox/src/index.ts:34-43`](../packages/sandbox/sandbox/src/index.ts#L34-L43)：

```ts
export type SandboxMode = 'read-only' | 'workspace-write' | 'danger-full-access'
export type ConfinedSandboxMode = Exclude<SandboxMode, 'danger-full-access'>
```

| 模式 | 效果 |
|---|---|
| `read-only` | 只允许必需的 sink（如 `/dev/null`） |
| `workspace-write` | 允许工作区根、额外根（后端支持时）、后端定义的临时区 |
| `danger-full-access` | **绕过约束**——消费者直接用原 argv |

注意类型上的一处用心：`ConfinedSandboxMode` 排除了 `danger-full-access`，而 `SandboxPolicy extends SandboxExecutionPolicy` 把 `mode` 收窄成 `ConfinedSandboxMode`。

**所以 `confine()` 在类型上就不可能被要求"约束成完全放行"**——放行不是约束，是消费者不调 `confine()`。

### 策略为什么随调用走

[`sandbox/src/index.ts:80-91`](../packages/sandbox/sandbox/src/index.ts#L80-L91) 的 JSDoc 给了一个具体场景：

> **carried PER CALL, not fixed on the provider**: two consumers may confine under different policies **at the same instant** (bash under `read-only` while a confined child agent needs its state directory writable), and **an approved escalated retry is a new call with a wider policy**. **Defaulting/resolution is an explicit step at the consumer boundary**; the provider treats the policy as fully specified.

三条理由：

1. **同一时刻不同消费者要不同策略**（父 agent 只读、子 agent 要写自己的状态目录）。
2. **升级重试就是"用更宽策略的新调用"**——不需要给 provider 加状态。
3. **默认值和解析是消费者边界上的显式步骤**——同一个 `resolve → spec` 模板。

### `ConfinedArgv`：不只要 argv

[`sandbox/src/index.ts:114-135`](../packages/sandbox/sandbox/src/index.ts#L114-L135)：

```ts
export interface ConfinedArgv {
  argv: string[]
  enforcement: SandboxEnforcement
  denialSignatures: readonly string[]
  runnerFailureRules: readonly RunnerFailureRule[]
}
```

| 字段 | 作用 |
|---|---|
| `argv` | 实际要 spawn 的 argv（runner + profile + 分隔符 + 调用方 argv） |
| `enforcement` | `'full' \| 'partial'` |
| `denialSignatures` | 本后端**拒绝文件效果时**在 stderr 里产生的大小写不敏感子串 |
| `runnerFailureRules` | 结构化"runner 起不来"的证据规则 |

**为什么需要后两个？** 因为 `confine()` 只是把 argv 包了一层，真正的执行在子进程里。调用方**只能从 stderr 反推发生了什么**——而这里有两种完全不同的失败：

| 现象 | 含义 |
|---|---|
| **runner 失败** | 沙箱根本没跑起来，**命令从未执行** |
| **denial** | 沙箱**正常工作**并挡住了写操作 |

注释（[`sandbox/src/index.ts:131-133`](../packages/sandbox/sandbox/src/index.ts#L131-L133)）：

> runner failure means the command **never ran**, while denial means **confinement worked** and blocked it.

**这两种情况的正确反应完全相反**：前者要报"沙箱不可用"，后者要报"操作被策略拒绝"（并可能触发升级）。

### 为什么 denial 是"方言"

[`sandbox/src/index.ts:119-127`](../packages/sandbox/sandbox/src/index.ts#L119-L127)：

> The selected backend's denial **DIALECT**: the case-insensitive stderr substrings a file effect denied by THIS backend produces (**EROFS** text under bwrap's read-only binds, **EACCES** under Landlock, **EPERM** under Seatbelt). A consumer that infers denials from a failed run's stderr matches against **exactly these rather than a cross-backend union** — **the union claims denials a given backend never produces**.

**返回本后端的方言，而不是所有后端的并集。** 因为并集会让一个后端误判出它根本不可能产生的错误。

`RunnerFailureRule`（[`sandbox/src/index.ts:100-107`](../packages/sandbox/sandbox/src/index.ts#L100-L107)）的匹配顺序也很讲究：

> A consumer first applies `allowedExitCodes` when present, **removes `informationalLines` by case-insensitive exact line equality**, then matches `fatalSignatures` case-insensitively within each remaining stderr line. **Exit status alone never proves runner failure.**

**退出码单独永远不能证明 runner 失败**——必须有匹配的致命 stderr 行。

---

## 9.7 fail-closed：绝不无约束直通

[`sandbox/src/index.ts:203-207`](../packages/sandbox/sandbox/src/index.ts#L203-L207)：

> Abstract process-sandbox service. `confine` must return enforcing argv or **fail closed at wrap or runner-execution time**; **silent unconfined passthrough is forbidden.**

对应 [`README.md:70`](../packages/sandbox/sandbox/README.md#L70)：

> When no backend can enforce the requested mode, the call **fails with `SANDBOX_UNAVAILABLE` rather than running unconfined**; the error text **names the missing platform runner**.

错误信息本身就是一份装不装什么的指引（[`sandbox/src/index.ts:152-160`](../packages/sandbox/sandbox/src/index.ts#L152-L160)）：

> Install bubblewrap or run a Landlock-enforcing kernel (Linux), ensure sandbox-exec is usable (macOS), or ensure the ACL restricted-token runner can start (Windows) — otherwise switch the consumer to `danger-full-access`.

### 两类失败要分开

| 错误 | 何时 | 含义 |
|---|---|---|
| `SandboxUnavailableError`（`SANDBOX_UNAVAILABLE`） | 没有任何后端能用 | **拒绝执行** |
| `SandboxPreparationError` | 后端可用但**准备宿主状态失败** | 回滚已准备的部分，命令不跑 |

`SandboxPreparationError` 有两个码（[`sandbox/src/index.ts:165-172`](../packages/sandbox/sandbox/src/index.ts#L165-L172)）：

- `SANDBOX_PREPARATION_FAILED` —— Windows ACL 授权或私有临时目录建不起来，`cause` 带平台错误。
- `SANDBOX_INVALID_TEMP_ROOT` —— **宿主临时根位于工作区内**，那样私有临时目录会继承工作区授权 → 直接拒绝，并提示"移动临时根或工作区"。

**第二条是个很细的安全漏洞**：如果临时目录在工作区里，那么"给沙箱进程一个可写的临时区"就等于**扩大了工作区本身的可写范围**。DSH 选择直接报错而不是默默接受。

### `full` vs `partial`

[`sandbox/src/index.ts:73-78`](../packages/sandbox/sandbox/src/index.ts#L73-L78)：

> `partial` means an active backend or **older kernel ABI** cannot govern every promised file effect; **callers requiring an absolute boundary must not treat it as `full`**.

当前的 `partial` 场景（[`README.md:62`](../packages/sandbox/sandbox/README.md#L62)）：**Windows ACL 那一档**和**较老的 Landlock ABI**。

**它把"策略是否真的被完整执行"变成一个显式返回值**，而不是让调用方假设。

---

## 9.8 升级阶梯与审批

### 阶梯是封闭表

[`README.md:100`](../packages/sandbox/sandbox/README.md#L100)：

> The ladder is a **closed table** — `read-only` may escalate to `workspace-write` or `danger-full-access`, `workspace-write` **only** to `danger-full-access` — **checked at execution, never baked into a tool schema**, whose enum stays the closed target vocabulary.

```
read-only ──→ workspace-write ──→ danger-full-access
    └──────────────────────────────→┘
```

三条规则（[`README.md:66`](../packages/sandbox/sandbox/README.md#L66)）：

1. **只能更宽**。请求当前模式或更弱的模式是 **no-op**——按当前模式跑，**不需要审批**。
2. **同一个调用只能重试一次**（"retry **this exact call once**"）。
3. **只对那一次调用生效**。

### 四类升级失败码

| 码 | 触发 |
|---|---|
| `SANDBOX_ESCALATION_INVALID_ARGUMENT` | 字段没配对、justification 空白、target/effective 不是合法模式 |
| `SANDBOX_ESCALATION_UNAVAILABLE` | 组合里没有审批服务、没有调用 Agent、或没有审批通道 |
| `SANDBOX_ESCALATION_REJECTED` | 用户拒绝 |
| `SANDBOX_ESCALATION_CANCELLED` | 审批请求无决策地结束 |

而且（[`README.md:66`](../packages/sandbox/sandbox/README.md#L66)）：

> **An escalation that yields no grant throws `SandboxEscalationError` before anything runs** ... If the call itself was cancelled, **the call's cancellation propagates instead**.

**没有授权就在任何东西跑起来之前抛**——不会出现"先跑了一半再发现没权限"。

### approval seam：ask / never

[`user-approval/README.md:36`](../packages/interaction/user-approval/README.md#L36)：

> `ask` (the default) delegates to the composed answerers; **`never` rejects every request deterministically before interactive dispatch** — the strict headless stance for CI and unattended runs.

`never` 的实现有一个值得学的细节（[`README.md:78`](../packages/interaction/user-approval/README.md#L78)）：

> The `never` policy is **enforced inside the service before waterfall dispatch**, so **a listener registered later with `prepend` cannot bypass** the deterministic rejection.

**`never` 不是"一个优先级更高的监听器"，而是在 waterfall 之前就短路。** 否则一个用 `prepend: true` 注册的监听器就能绕过它——第 2 章讲过 `prepend` 只是插入位置，不是权限。

另外两条契约：

- **没有 terminal answerer → 请求解析为 `unavailable` 并 fail closed**（[`README.md:32`](../packages/interaction/user-approval/README.md#L32)）："the service itself **never prompts a human**"——它只是个路由，不实现 UI。
- **请求必须在一个打开的轮次内**（[`README.md:78`](../packages/interaction/user-approval/README.md#L78)）：

  > The request must be **turn-enclosed** because **the turn is the durable log's commit/replay boundary** — a bare event between turns is **indistinguishable from a crash tail**.

  **这是第 5 章那条"仅追加 + 崩溃恢复"约束的直接后果**：轮次之间的事件无法与"崩溃残尾"区分，所以不能在那里写审计记录。

### 策略变更是"追加新快照"而不是"改头部"

[`README.md:86`](../packages/interaction/user-approval/README.md#L86)：

> The system-prompt contribution `approval:policy` states the complete current meaning of the effective policy ... **after retained history**, so switching policy **appends a new full snapshot instead of rewriting the stable request header**.

这正是第 8 章那条分类规则的应用：**会变的东西进运行时上下文（对话流中间），不动系统提示词前缀**，从而不废掉前缀缓存。

---

## 9.9 credentials：只传引用，不传值

第 1 章列过 `credentials` 组的职责（[`packages/README.md:74`](../packages/README.md#L74)）：

> Credential-**reference** and credential-**record** seam + env-over-`.env` provider + authorization flows that ask a human

[`docs/subsystems/credentials.zh.md`](../docs/subsystems/credentials.zh.md) 的定义：

> **CredentialRef** references (**never values**) in configuration, **per-operation resolution**, UI-safe `CredentialInfo`, provider source layers

三条设计：

| 原则 | 含义 |
|---|---|
| 配置里只放**引用** | `cordis.yml` 里写 `apiKeyEnv: DEEPSEEK_API_KEY`，不写值 |
| **按操作解析** | 每次需要时才解析，不是启动时全读进内存 |
| UI 安全 | `CredentialInfo` 是脱敏视图，UI 能展示"已配置哪个来源"但拿不到值 |

配合 §9.5 的环境清洗，形成一条完整的链路：**配置里是引用 → 按需解析 → 只在显式转发时才进子进程环境**。

---

## 9.10 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 换成远程执行 | **替换 `ctx.fs` + `ctx.subprocess` + `ctx.sandbox`** 三个 provider | 消费者（Bash/PTY/LSP）不用改 |
| 加一个沙箱后端 | 实现 `SandboxProvider.confine()` | 必须 fail closed；返回本后端的 denial 方言 |
| 约束某个命令 | 通过 `ctx.shell` 的 `resolve(request) → spec` | 默认值写在 `resolve` 里，不要藏在 `execute` |
| 调整默认沙箱模式 | [`dsh-sandbox-policy`](../packages/sandbox/sandbox-policy/) 的 `mode` + `workspaceRoot` | 按会话生效，可被调用覆盖 |
| 加"先读后编辑"守卫 | 监听 `fs/write-intent` / `fs/edit-intent` | **单槽**——第一个返回的独占决策 |
| 给子进程传凭据 | 写进 spec 的 `env` | 会**合并清洗之后**，所以显式意图有效 |
| 控制审批策略 | `user-approval` 的 `policy: ask \| never` | `never` 在 waterfall 之前强制，不可被 `prepend` 绕过 |
| 加审批通道 | 注册 `approval/request` waterfall 监听器 | 没有 terminal answerer 就 fail closed |

### 五条已知限制

[`sandbox/README.md:175-179`](../packages/sandbox/sandbox/README.md#L175-L179) 里几条值得记：

- **文件效果是策略的全部词汇** —— 不表达网络、进程、syscall、设备、凭据限制。
- **只能同世界约束** —— 容器/微 VM/远程要换实现。
- **拒绝报告是 stderr 方言** —— 没有类型化的运行时拒绝通道，要分类就得从子进程输出推断。
- **runner 诊断是带内的** —— 退出码加 stderr **无法证明是哪一行是谁写的**，所以一个故意模仿 runner 的子进程可以造成**误判**（但**无法绕过约束**，只是诊断归因错了）。带外的 runner 状态通道被推迟。
- **一个 context 一个 provider** —— 同时用多种沙箱机制需要 provider 级阶梯或独立的 Cordis context。

第 4 条值得特别注意：**它诚实地承认了诊断可能被误判，并明确说明这不影响安全性**。这是"限制"写法的好范例。

---

## 9.11 本章自检

1. 「One execution world」指哪三个 provider 共享什么？换掉它们能让哪些消费者一起搬家？
2. `ctx.sandbox` 和"容器/微 VM"分别解决什么问题？想要真隔离该换什么？
3. `FsTarget` 为什么只有两个字段？`targetKey` 和 `displayPath` 的分工？
4. `FS_SANDBOX_DENIED` 和 `FS_PERMISSION_DENIED` 为什么必须分开？
5. `fs/write-intent` 为什么是"单槽"而不是"累加"？
6. `resolve(request) → spec` 拆分的两个好处是什么？不拆会怎样？
7. 子进程环境清洗的两条规则？为什么显式转发能生效？
8. `DSH_*` 为什么也要清洗？
9. 子进程输出读取为什么设计成"偏移式、非消费"？
10. `SandboxPolicy` 为什么随调用走？举一个"同一时刻不同策略"的场景。
11. `denialSignatures` 为什么返回"本后端的方言"而不是所有后端的并集？
12. "runner 失败"和"denial"的正确反应分别是什么？为什么必须区分？
13. `SANDBOX_INVALID_TEMP_ROOT` 防的是什么安全问题？
14. 升级为什么"只能更宽"？请求更弱的模式会怎样？
15. `never` 审批策略为什么必须在 waterfall 之前强制？
16. 审批请求为什么必须在一个打开的轮次内？这和崩溃恢复有什么关系？

---

## 下一章

第 10 章讲**委派与并行**：`subagent` / `workflow` / `agent-team` / `jobs`。你会看到"同一个接口后面千差万别的 provider"——从新建一个子 agent，到把一个轮次委派给另一个产品（Claude Code、Codex）；以及 workflow 的脚本编排、agent-team 的共享任务 DAG、jobs 的后台任务运行时各自怎么设计。
