# 第 12 章 持久终端与远程环境：terminal / ssh / environment / ptc-runtime

> 对应代码：[`packages/terminal`](../packages/terminal/) · [`packages/ssh`](../packages/ssh/) · [`packages/experimental/environment`](../packages/experimental/environment/) · [`packages/ptc-runtime`](../packages/ptc-runtime/)
> 官方参考：各包 README · [`docs/subsystems/ssh.zh.md`](../docs/subsystems/ssh.zh.md) · [`terminal.zh.md`](../docs/subsystems/terminal.zh.md) · [`ptc-runtime.zh.md`](../docs/subsystems/ptc-runtime.zh.md) · [`environment.zh.md`](../docs/subsystems/environment.zh.md)

## 本章目标

第 9 章提了一条主张：**把执行世界的 provider 指向远端，Bash / PTY / LSP 就一起搬走了**。本章给出它的实证，并讲清另外两种"跨越边界"的形态。读完你能回答：

1. `terminal` 服务拥有什么、backend 拥有什么？为什么这个切分让一个注册表能配不同终端底座？
2. 会话所有权怎么实现的？为什么"知道 session id"也不够？
3. **SSH 是怎么把三个 provider 一起搬走的？** 包结构说明了什么？
4. SSH 传输层做了什么加固？为什么程序 stdout **不能伪造管理回复**？
5. 断连后远端结果未知时，DSH 为什么不自动重连或重放？
6. `environment` 和 `ssh` 的粒度差别在哪？为什么"定义函数时不接触任何环境"很重要？
7. `ptc-runtime` 的 `resolve → run` 两段式解决什么？`stateOwner` 和 `release(owner)` 是什么？
8. 为什么说 `language` 和 `isolation` 描述符"**不授予权限，也不证明约束**"？

---

## 12.1 四个概念的层次

| 概念 | 跨越什么 | 粒度 | 稳定性 |
|---|---|---|---|
| [`terminal`](../packages/terminal/) | —— （持久化的是**进程**） | 一个 PTY 会话 | 进程本地 |
| [`ssh`](../packages/ssh/) | 机器边界 | **三个 provider**（fs / subprocess / sandbox） | 产品 |
| [`environment`](../packages/experimental/environment/) | 机器边界 | **一个函数** | **实验性** |
| [`ptc-runtime`](../packages/ptc-runtime/) | "工具调用" → "写程序" | 一次程序执行 | 产品 |

一句话概括它们各自的着力点：

- **terminal** 让"状态留在终端的任务"变得可行（调试器、REPL、被中断的 shell）。
- **ssh** 把整个执行世界搬到另一台机器。
- **environment** 把**单次函数调用**送到另一台机器，而状态和结果格式化留在原地。
- **ptc-runtime** 改变的是模型**表达意图的方式**——从"调用工具"变成"写一段程序"。

---

## 12.2 `terminal`：所有权与隔离

### 服务与 backend 的分工

[`terminal/README.md:68-72`](../packages/terminal/terminal/README.md#L68-L72)：

> The service owns **everything except terminal mechanics**: session **identity, publication, authorization, and cleanup**. Backends own **how a session starts, detects readiness, retains output, and shuts down**; the service **publishes a session only after backend setup succeeds**. The split keeps **one registry usable with different terminal substrates**.

**切分线划在"机制"和"治理"之间**：

| 归属 | 内容 |
|---|---|
| **服务** | 身份、发布、授权、清理 |
| **backend** | 启动、就绪检测、输出保留、关闭 |

而且有一条硬规则：**backend setup 成功之后才发布会话**——所以一个失败的启动不会留下一个"半存在"的会话。

### 所有权：知道 id 也不够

[`terminal/README.md:50-52`](../packages/terminal/terminal/README.md#L50-L52)：

> Every session is **owned by the exact agent that opened it**. Operations that name a session are **rejected when the caller is not that agent**, so **the model cannot reach another agent's terminal even if it learns the id**. An optional session `name` is **owner-local display metadata** — labels such as `main` or `gdb` — and is **unique only within its owner**.

**授权绑在"谁打开的"，而不是"知道 id"。** 对应的错误码是 `FOREIGN_SESSION`：

| 码 | 触发 |
|---|---|
| `NO_BACKEND` | backend 类型没注册 |
| `NO_SESSION` | 会话不存在 |
| **`FOREIGN_SESSION`** | **是别的 agent 的会话** |
| `SEND_ACTIVE` | 同一会话已有活跃 send |
| `OWNER_NOT_LIVE` | 属主已不存活 |
| （backend 清理失败） | **close 报错，而不是谎报成功** |

最后一条值得注意（[`terminal/README.md:56`](../packages/terminal/terminal/README.md#L56)）：

> a failed cleanup **rejects the close rather than claiming success**.

而名字的语义是**owner-local 的显示标签**——"`main` 或 `gdb` 这种标签，只在自己属主内部唯一"。所以两个 agent 都可以有叫 `main` 的终端。

### 它与 bash 工具的边界

[`terminal/README.md:32`](../packages/terminal/terminal/README.md#L32) 给了一条很实用的选择指引：

> Choose persistent terminals for work **whose state lives in the terminal rather than a file**: stepping a debugger, exploring in a Python or Node REPL, or returning to a shell after interrupting its foreground command. **Choose the one-shot bash, read, write, and edit tools for bounded operations** — they keep **stronger validation, approval, output-bound, and replay contracts**.

**持久终端是"放弃一些契约换状态延续"**：一次性 bash 工具有更强的校验、审批、输出上限和回放契约。所以默认应该用一次性工具，只有确实需要终端状态时才开持久会话。

还有一条诚实声明（[`terminal/README.md:32`](../packages/terminal/terminal/README.md#L32)）：

> Sessions are **process-local**: they disappear when the harness process exits, so **durable work belongs in files or another persistent system**.

**终端会随进程消失**——需要持久的东西写文件。

### 一次只能有一个 send

[`terminal/types.ts:78-86`](../packages/terminal/terminal/src/types.ts#L78-L86)：

```ts
/** Live backend-owned send; exactly one may be active per PTY session. */
export interface TerminalSendOperation {
  /** Resolves after readiness, timeout, cancellation, or top-level process exit. */
  done: Promise<TerminalSendResult>
  /** Consume output produced since the prior call. */
  readOutput(): TerminalSendRead
  /** Request `SIGINT`; returns false after the operation settled. */
  cancel(): boolean
}
```

**恰好一个活跃 send**，第二次会以 `SEND_ACTIVE` 失败。理由很实际：终端的输入输出是**没有关联标识的字节流**——两个并发的 send 无法判断哪段输出对应哪次输入。

### `waitReason` 的四种取值

[`terminal/README.md:56`](../packages/terminal/terminal/README.md#L56)：

> Sends settle with a wait reason: **`stdin_read`** (the shell is waiting for input), **`inferred_idle`** (output silence), **`timeout`**, or **`session_exit`** (the top-level shell exited).

`inferred_idle` 这个名字很诚实——**"推断空闲"**，因为它只能靠输出静默来猜。这是一个"尽力而为的就绪检测"，而不是真的知道 shell 准备好了。

`TerminalSendResult` 的注释还提醒（[`types.ts:69-71`](../packages/terminal/terminal/src/types.ts#L69-L71)）：

> /** Why the wait returned; this **does not imply arbitrary child-process exit**. */

**等待返回不等于子进程退出**——比如交互式 shell 里跑了 `gdb`，前台进程结束了但 shell 还活着。

---

## 12.3 `ssh`：三个 provider 一起搬（第 9 章的实证）

### 包结构就是证据

[`ssh/README.md:25-29`](../packages/ssh/README.md#L25-L29)：

| 包 | 职责 | 注册的服务 |
|---|---|---|
| [`ssh`](../packages/ssh/ssh/) | 连接、helper 身份与传输生命周期 | `ctx.ssh` |
| [`ssh-helper-runtime`](../packages/ssh/ssh-helper-runtime/) | 无 Node 依赖的私有可执行文件分发 | —— |
| [`fs-ssh`](../packages/ssh/fs-ssh/) | 远端文件身份、读取、带守卫的原子变更 | **`ctx.fs`** |
| [`subprocess-ssh`](../packages/ssh/subprocess-ssh/) | 可执行查找、进程、控制流、终端 | **`ctx.subprocess`** |
| [`sandbox-ssh`](../packages/ssh/sandbox-ssh/) | 远端文件效果约束与执行事实 | **`ctx.sandbox`** |

**后三个包注册的正是第 9 章那三个 `ctx` 键。** 这就是"把文件系统与进程提供方指向远程沙箱，也就把 Bash、PTY 和 LSP 一并搬了过去，无需提供方专用 fork"的**字面实现**——没有 `bash-ssh`，也没有 `lsp-ssh`，因为不需要。

[`ssh/ssh/README.md:28`](../packages/ssh/ssh/README.md#L28)：

> **The host runs the Harness, model transport and Session storage; the remote machine supplies the files and processes.** Headless profiles support this arrangement.

**职责划分很干净**：模型传输和会话存储留在本地，文件和进程在远端。所以远端机器**不需要跑模型**，也不需要存会话。

### 部署前提（都是收紧的）

[`ssh/ssh/README.md:34`](../packages/ssh/ssh/README.md#L34)：

> Both endpoints require Linux or macOS. The local `ssh` command must support **connection multiplexing and Unix-socket forwarding**; the server must permit that forwarding. Configure the alias, credentials and known-host entry before startup: the service **enables `BatchMode`, requires strict host-key checking, disables agent forwarding, and adds no interactive authentication flow**.

| 措施 | 效果 |
|---|---|
| `BatchMode` | **不可能弹交互式提示**——凭据问题会明确失败，而不是挂住 |
| 严格 host-key 校验 | 不静默接受陌生主机 |
| **禁用 agent forwarding** | 远端拿不到你本地的 SSH agent 凭据 |
| 无交互认证流程 | 认证必须在启动前配好 |

**"no interactive authentication flow"** 和沙箱的 fail-closed 是同一个取向：**宁可明确失败，不引入一个可能挂起或降级的隐式路径。**

关键的配置字段（[`README.md:38-48`](../packages/ssh/ssh/README.md#L38-L48)）：

| 字段 | 默认 | 含义 |
|---|---|---|
| `host` / `launch` / `helper` / `workspace` | — | 必需 |
| **`helperHash`** | — | **已安装 helper 入口的小写 SHA-256** |
| `requestTimeoutMs` | `30000` | 连接与管理请求期限 |
| `maxFrameBytes` | `67108864` | 单消息 JSON 载荷上限（64 MiB） |
| `maxPending` | `128` | 普通在途请求数（心跳和清理有预留容量） |
| `leaseMs` | `30000` | helper 心跳租约 |

### helper 分发与摘要校验

[`README.md:36`](../packages/ssh/ssh/README.md#L36) 把这条限制说得很准确：

> **Digest verification detects an unexpected installed artifact after helper startup; it does not make writable deployment files safe to execute or authenticate a malicious SSH host.**

**摘要校验只能发现"跑起来之后发现文件不对"，它不能让"可写的部署文件"变得可安全执行，也不能认证恶意的 SSH 主机。**

这是"限制"写法的一个好范例：**明确说出这个机制不保证什么**，而不是让人误以为它就是完整性保障。

同一段还给了一条位置约束：

> Keep the runtime **outside the workspace and writable temporary roots**. They must also remain outside a backend's replaced temporary tree, such as bwrap's private `/tmp`.

**helper 运行时不能被放进任何可写区域**——否则一个能写工作区的进程就能替换 helper 然后等下次连接执行它。这和沙箱那个 `SANDBOX_INVALID_TEMP_ROOT`（第 9 章 §9.7）是同一类思考。

### 传输层加固

[`ssh/ssh/README.md:62-64`](../packages/ssh/ssh/README.md#L62-L64)：

> The OpenSSH master carries **private administrative RPC**. **Each program stream uses a separate forwarded Unix socket and an independent SSH channel.** **Program stdout cannot forge administrative replies or occupy the control stream's channel window.**
>
> Each stream reservation has a **random 256-bit TLS pre-shared key carried only by administrative RPC**. **TLS authenticates both endpoints and protects every stream byte; the key is never sent as a stream preface.** Socket directories are **private (`0700`)** and sockets use **`0600`**. Replacing a writable socket path **cannot impersonate an endpoint or reveal the stream key**; an attacker can still interrupt service or relay opaque TLS records.

三个设计点：

**① 管理通道和程序流分开。** 每个程序流用自己的转发 Unix socket 和独立 SSH channel。所以**程序自己的 stdout 不可能伪造管理回复**——它根本没有那个通道。

**② 每条流一个随机的 256 位 TLS 预共享密钥**，而且**密钥只经管理 RPC 传递，绝不作为流的前言（preface）发送**。如果密钥走流前言，任何能看到那个 socket 的进程都能读到它。

**③ socket 目录 `0700`、socket 文件 `0600`。** 所以"替换一个可写的 socket 路径"既不能冒充端点也不能拿到密钥。

而诚实的边界（同一段末尾）：

> **an attacker can still interrupt service or relay opaque TLS records.**

**能做的是"中断服务"和"转发不透明的 TLS 记录"**——即拒绝服务，但拿不到明文。**明确说出剩下的攻击面**，这比声称"安全"有用得多。

### 断连之后：不自动重连、不重放

[`ssh/ssh/README.md:66`](../packages/ssh/ssh/README.md#L66)：

> Transport loss rejects pending operations and invalidates the connection. The helper starts managed cleanup on SSH EOF, termination signals or heartbeat expiry. **A disconnected client cannot confirm the remote outcome; operations are never reconnected or replayed automatically.**

**"断连的客户端无法确认远端结果"——而且绝不自动重连或重放。**

和第 10 章 `TEAM_TASK_PERSISTENCE_UNCONFIRMED`、第 11 章 skill 的"不完整观察"是同一个原则：**不确定就不猜。** 一个已经发出的远端命令可能已经执行了（甚至可能改动了文件），自动重放可能造成重复副作用。

### 一条 Dev Note

[`ssh/README.md:45`](../packages/ssh/README.md#L45) 的 Dev Note 里有一句非常值得记住的：

> **Local path access must never be inferred from a remote path string.**

**远端路径字符串绝不能用来推断本地访问权限。** 比如远端 `/etc/passwd` 和本地 `/etc/passwd` 同名但完全是两个东西——如果某个策略用路径做本地授权判断，就会张冠李戴。

这也解释了第 9 章 `FsTarget` 为什么要分成 `targetKey`（不透明）和 `displayPath`（仅显示）：

```ts
/** Opaque key for stale guards and target lookup. */
targetKey: FsTargetKey
/** Path for model/UI-facing output. May be a local absolute path, workspace-relative path, or remote URI. */
displayPath: string
```

**做判断用 `targetKey`，给人看用 `displayPath`。**

---

## 12.4 `environment`：一个函数跨越机器边界（实验性）

[`environment/README.md:12`](../packages/experimental/environment/README.md#L12)：

> Run a tool's **file and process operations** in a selected execution environment **while its state and result formatting stay in the originating dsh**. Providers contribute **stable handles, display names and transports**; **one registry runs the same function protocol over every transport**.
>
> Functions receive **filesystem and process APIs plus typed callbacks to the origin**. A run may carry the caller's sandbox policy, **which the target machine enforces or refuses to run**.
>
> This capability is **experimental** and requires explicit composition; **existing tools keep their current execution providers**.

**和 ssh 的差别就在粒度**：

| | ssh | environment |
|---|---|---|
| 搬走什么 | **整个 `ctx.fs` / `ctx.subprocess` / `ctx.sandbox`** | **一个具体函数** |
| 影响范围 | 所有用这些 provider 的工具 | 只有显式用 `ctx.environments.define()` 的函数 |
| 状态 | 远端 | **留在原地** |

第三条特别关键：**"its state and result formatting stay in the originating dsh"**——远端只做文件和进程操作，状态和结果格式化留在本地。这就避免了"远端也要跑一份完整 Harness"。

而最后一句说明了它的安全定位：**实验性能力不改变既有工具的 provider**。它是一个**可选的旁路**，不是替换。

### 定义与运行分离

[`README.md:60`](../packages/experimental/environment/README.md#L60)：

> `ctx.environments.define(fn, options)` binds a function, its result validation and its origin handlers and returns an `EnvironmentRunner`. The origin method names are the own property names of `options.handlers` **when defining**; names added to that object later are **neither exposed nor served**... **Defining contacts no environment and requires no registration, so a definition made when a plugin loads serves every later call in every environment.**

三条：

1. **handler 名字在"定义时"固定**——之后往对象上加的名字既不会暴露也不会被服务。这样可以防"运行时偷偷加一个回调面"。
2. **定义时不接触任何环境**——所以插件加载时定义的函数，之后可以在**任何**环境里跑。
3. 同一 handle 的后续调用会解析到**新的注册**；但**已经在进行中的运行不会切换到替代注册**。

### 取消的宽限期很讲究

[`README.md:48`](../packages/experimental/environment/README.md#L48)：

| 字段 | 默认 | 含义 |
|---|---|---|
| `cancelGraceMs` | `10000` | 取消的运行在被关连接前的应答时间；**守护进程会在其中一半时间后终止仍未结束的运行** |
| `killGraceMs` | `2000` | 剩余执行进程组 SIGTERM → SIGKILL 的间隔 |
| `connectTimeoutMs` | `30000` | 连接与握手期限（不含人类信任确认） |

而有一条配置陷阱写得很直白：

> **a value not above `killGraceMs` closes the connection first and reports the run's outcome as unknown**

**如果 `cancelGraceMs` 不大于 `killGraceMs`，连接会先被关掉，运行结果被报为未知。** 因为它没有足够时间等"终止 + 收割"完成。所以这不是一个可以随便调的参数——**调错不会报错，只会让结果变得不可知**。

### 字节限制的关系式

[`README.md:52`](../packages/experimental/environment/README.md#L52)：

> Both byte limits are at least 1024, and **`maxFrameBytes` is at most `maxMessageBytes`**.

`maxFrameBytes` 默认 1 MiB，`maxMessageBytes` 默认 64 MiB。**更大的消息会被拆成多帧**（"a larger message travels as several frames, which interleave with other messages' frames"）——所以帧是**交错**的，需要重组。

---

## 12.5 `ptc-runtime`：把"工具调用"变成"写程序"

PTC = Programmatic Tool Calling。它让模型**写一段程序**来调用工具，而不是一次一次地调。

### `resolve → run` 两段式

[`ptc-runtime/README.md:32`](../packages/ptc-runtime/ptc-runtime/README.md#L32)：

> Call **`resolve(request)` followed by `run(spec)`** with a program and binding namespaces. **Resolution validates cwd, timeout and sandbox choices and applies provider defaults.**

**这又是第 9 章那个 `resolve(request) → spec` 模板**（`ShellExecutor` 是它的命名来源）。三个好处同样适用：校验与默认值集中在 `resolve`、`run` 只接受完全确定的 spec、补全逻辑可单独测试。

### 两种程序形态

[`README.md:32`](../packages/ptc-runtime/ptc-runtime/README.md#L32)：

> `programFormat` selects **an async function body with top-level `await` and `return`**, or **REPL/Script statements with top-level declarations, `await`, and a final expression**.

| 形态 | 结束方式 |
|---|---|
| `async function body` | `return` |
| `REPL/Script` | **最后一个表达式** |

而 Node 的 Script provider 会**降级处理顶层 await**并 await 完成值。

### 返回值的三分法

[`README.md:32`](../packages/ptc-runtime/ptc-runtime/README.md#L32)：

> **Lossless-JSON completion becomes `result.value`**, **captured text and images become ordered `result.output` entries**, and **failures become `result.error`**.

这和第 7 章的 `value` / `content` / `meta` 三分法是同一个思路，只是对象变成了"程序运行"：

| 字段 | 内容 |
|---|---|
| `result.value` | 无损 JSON 完成值（**需要 JSON 校验和序列化**） |
| `result.output` | 按发射顺序的文本和图片条目 |
| `result.error` | 结构化的失败 |

而 `discardCompletion: true` 可以**跳过 JSON 校验与序列化**只拿输出（[`README.md:34`](../packages/ptc-runtime/ptc-runtime/README.md#L34)）：

> PTC tool registries select this option for **explicit program output**, while workflow consumers **retain completion values**.

**两个消费者要的东西不同**：工具模式要"程序打印了什么"，workflow 要"程序返回了什么"。

### 保留状态：`stateOwner` 与 `release`

[`README.md:54`](../packages/ptc-runtime/ptc-runtime/README.md#L54)：

> For the optional Node in-memory mode, pass the **same `stateOwner` object across runs** and await **`release(owner)`** at the owner's end. **Different object identities never share an environment**; omitted owners use a temporary environment. ... **Calls for one retained owner must not overlap.**
>
> When an owner's previously usable environment becomes **permanently unavailable**, the provider calls **`this.reportStateLoss(owner)` once**. Consumers receive **`ptc-runtime/state-lost`** with the provider instance and the exact owner.

三条：

1. **共享靠对象同一性**——同一个 `stateOwner` 对象 → 同一个环境；不同对象永不共享。
2. **同一 owner 的调用不能重叠**（否则并发修改同一份内存）。
3. **状态丢失是显式事件**——环境不可用时上报一次，而不是让调用方拿到一个诡异的错误。

### 错误分类

[`README.md:64`](../packages/ptc-runtime/ptc-runtime/README.md#L64)：

> Failures arrive as `result.error` with an **orthogonal `kind`**: `exception`, `timeout`, `abort`, `worker-exit`, `invalid-output`, **`output-limit`**, `protocol` or **`sandbox-unavailable`**.

八种 kind，都是**正交的**（一个失败只属于一类）。其中两个值得注意：

- **`output-limit`** —— 输出超限是**执行失败**，不是"成功但被截断"。
- **`sandbox-unavailable`** —— 直接复用第 9 章的沙箱失败语义。

而截断另有标记（[`README.md:64`](../packages/ptc-runtime/ptc-runtime/README.md#L64)）：

> Providers mark **truncated captured output or diagnostics** with `result.outputTruncated`; **this flag does not imply execution failure. Required completion values are never truncated into successful results.**

**"输出被截断"和"执行失败"是两件正交的事**；而且**必需的完成值绝不会被截断成成功结果**——要么完整，要么失败。这和 §12.5 的三分法一致。

`PtcRuntimeError` 只有三个码（[`README.md:64`](../packages/ptc-runtime/ptc-runtime/README.md#L64)）：

| 码 | 触发 |
|---|---|
| `PTC_RUNTIME_INVALID_ARGUMENT` | 无效的 request/spec |
| `PTC_RUNTIME_UNAVAILABLE` | 已销毁，或保留环境的清理尚未完成 |
| `PTC_RUNTIME_CONFLICT` | 同一 owner 的并发运行，或保留环境被另一个 Session 复用 |

**这三个都是"调用方用法错误"**，所以 `run()` 会 **reject** 而不是返回 `result.error`。而执行本身的失败走 `result.error`。**"用错了 API"和"程序跑失败了"必须能区分。**

### 一个必须钉死的免责声明

[`README.md:12`](../packages/ptc-runtime/ptc-runtime/README.md#L12) 和 [`:52`](../packages/ptc-runtime/ptc-runtime/README.md#L52)：

> **Language and isolation descriptors identify syntax and execution substrate, not security guarantees.**
>
> Backends expose `language` and `isolation` as **diagnostic descriptors; neither grants authority nor proves confinement.**

**`language: 'typescript'` 和 `isolation: 'process'` 只是诊断标签**——它们**不授予权限**，也**不证明**你真的被约束住了。真正的沙箱保证来自第 9 章的 `ctx.sandbox`（`enforcement: 'full' | 'partial'`）。

**把"看起来像隔离"的元数据和"实际被隔离"的证据分开**，这是一个容易混淆的地方，文档专门写了两次。

---

## 12.6 四者怎么组合

```
本地 Harness
  ├── 模型传输 + 会话存储（永远在本地）
  ├── ctx.terminal  →  terminal-bash backend  →  ctx.subprocess
  │                     （持久 PTY，进程本地）
  ├── ctx.ptcRuntime  →  ptc-runtime-node  →  ctx.sandbox
  │                     （写程序代替调工具）
  └── ctx.fs / ctx.subprocess / ctx.sandbox
        ├── 本地：fs-local / subprocess-local / sandbox-local
        └── 远程：fs-ssh / subprocess-ssh / sandbox-ssh  ──→  ctx.ssh ──→ 远端 helper
                                                                  ↑
                                          Bash / PTY / LSP 消费者不用改一行
```

`environment` 是**旁路**：它不走 `ctx.fs`，而是让特定函数通过 `ctx.environments.define()` 显式选择环境。

---

## 12.7 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 让终端会话跨工具调用保留状态 | `ctx.terminal` + backend + tool 三件套 | **进程本地**；持久数据写文件 |
| 给终端换底座 | 实现 `TerminalBackend` | 服务拥有身份/授权/清理，backend 只管机制 |
| 把执行世界搬到远端 | 挂 `ssh` + `fs-ssh`/`subprocess-ssh`/`sandbox-ssh` | 三个 provider 一起换；消费者无需改 |
| 加固 SSH 部署 | `BatchMode` + 严格 host-key + 禁 agent forwarding + `helperHash` | helper 运行时**必须在可写区之外** |
| 只把单个函数送到远端 | `ctx.environments.define()` | **实验性**；不改变既有工具 |
| 调取消的宽限期 | `cancelGraceMs` / `killGraceMs` | **`cancelGraceMs` 不大于 `killGraceMs` 会让结果报为未知** |
| 让模型写程序调用工具 | `dsh-tool-registry-ptc` 作为根注册表 | 只有 `run_code` 直接可见 |
| 保留程序的内存状态 | 同一个 `stateOwner` + `release(owner)` | 同一 owner 的调用不能重叠 |
| 准备新环境 | `registerEnvironmentInitializer(program)` | 第一个 run 被准入后注册即无效 |

---

## 12.8 本章自检

1. `terminal` 服务和 backend 的分工线划在哪？为什么 setup 成功才发布会话？
2. 终端会话的所有权绑在什么上？"知道 session id"为什么不够？
3. `inferred_idle` 这个 wait reason 名字说明了什么？
4. SSH 的包结构如何印证第 9 章"三个 provider 一起搬"的主张？
5. SSH 部署为什么要禁用 agent forwarding？
6. "程序 stdout 不能伪造管理回复"是靠什么实现的？
7. 每条流的 TLS 密钥为什么**不能**作为流的前言发送？
8. helper 运行时为什么必须放在可写区之外？这和沙箱的哪条规则同类？
9. "Digest verification ... does not make writable deployment files safe to execute"——这句话在否认什么？
10. 断连后 DSH 为什么不自动重连或重放？
11. `environment` 和 `ssh` 的粒度差别？为什么 remote 不需要跑完整 Harness？
12. `cancelGraceMs` 不大于 `killGraceMs` 会怎样？
13. `ptc-runtime` 的 `resolve → run` 拆分沿用哪个模板？
14. `result.value` / `result.output` / `result.error` 各服务谁？
15. `outputTruncated` 和 `result.error.kind === 'output-limit'` 有什么区别？
16. `PtcRuntimeError` 用 reject 而执行失败用 `result.error`——为什么必须分开？
17. 为什么说 `language` / `isolation` 描述符"不授予权限也不证明约束"？

---

## 下一章

第 13 章讲**持久化与投影**：`persistence`（JSONL provider、generation 目录、zstd、崩溃恢复）、`session-projection`（第 8 章那个 `systemSections` 折叠的机制）、`session-query`（跨会话检索）。第 5 章留下的"物理层面怎么落地"会在这里补齐。
