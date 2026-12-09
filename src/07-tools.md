# 第 7 章 Tool 系统：注册表、schema DSL 与执行流水线

> 对应代码：[`packages/core/tools/src/`](../packages/core/tools/src/)（4649 行，14 个文件）
> 官方参考：[`packages/core/tools/README.md`](../packages/core/tools/README.md) · 流水线图 [`docs/tool-execution-pipeline.zh.md`](../docs/tool-execution-pipeline.zh.md) · 完整类型 [`docs/subsystems/tools.zh.md`](../docs/subsystems/tools.zh.md)（1135 行）· 已交付工具目录 [`docs/tool-catalog.zh.md`](../docs/tool-catalog.zh.md)（87 个工具）

## 本章目标

模型能做的**每一件事**都从 `ctx.tools` 出去。读完本章你能回答：

1. `ctx.tools` 有哪 8 个公开方法？"根注册表"是什么，为什么要有两套（native / PTC）？
2. `ToolDefinition` 的哪些字段**永远不会送到模型**？`guidance` 为什么有独立的生命周期？
3. schema DSL 支持哪些类型？`InferValue` 的"16 层"是什么意思？
4. 一次工具调用经过哪八个阶段？为什么 `guard` 是**单调**的？
5. 取消为什么区分 `ABORTED_BEFORE_DISPATCH` 和 `ABORTED`？
6. 并发：默认是 parallel 还是 exclusive？为什么？
7. `value` / `content` / `meta` 三者的分工是什么？为什么不能只留一个？
8. `restrict()` 的 `allow` 和 `deny` 为什么规则不对称？

---

## 7.1 `ctx.tools` 的八个方法

[`index.ts`](../packages/core/tools/src/index.ts)：

| 方法 | 行 | 作用 |
|---|---|---|
| `register(tool)` | [168](../packages/core/tools/src/index.ts#L168) | 注册工具，**返回 disposer** |
| `include(registry)` | [224](../packages/core/tools/src/index.ts#L224) | 组合另一个注册表，返回 disposer |
| `restrict(filter)` | [273](../packages/core/tools/src/index.ts#L273) | 对**本作用域继承的**工具加 allow/deny 掩码 |
| `get(name, scope?)` | [373](../packages/core/tools/src/index.ts#L373) | 按名取定义 |
| `getAll(scope?)` | [387](../packages/core/tools/src/index.ts#L387) | 取全部可见定义 |
| `setRoot(registry)` | [435](../packages/core/tools/src/index.ts#L435) | 安装**本作用域的根注册表** |
| `setEnvironments(registry)` | [512](../packages/core/tools/src/index.ts#L512) | 安装执行环境注册表 |
| `guard(guard)` | [583](../packages/core/tools/src/index.ts#L583) | 注册单调守卫 |

`include()` 的语义（[`README.md:71`](../packages/core/tools/README.md#L71)）：

> `include()` **reads another registry's entries at every query** and returns its disposer; **the source keeps ownership of its definitions.**

**"每次查询都读"** —— 所以被包含的注册表之后加了工具，这边立刻能看到。这是"活组合"而不是"快照复制"。

### 两套根注册表

| 根 | 模型看到什么 | 用途 |
|---|---|---|
| [`dsh-tool-registry-native`](../packages/core/tool-registry-native/)（20 行） | **每一个可见工具**直接可调 | 常规模式 |
| [`dsh-tool-registry-ptc`](../packages/core/tool-registry-ptc/)（1862 行） | 只有 `run_code`，工具变成生成的 SDK | 代码呈现模式 |

PTC 根还有个特殊规则（[`README.md:86`](../packages/core/tools/README.md#L86)）：

> A model-direct call to a tool the root binds **only in programs** fails as `UNKNOWN_TOOL` **before** `tools/pre-execute`, approval, guards, and execution wrappers, with a message **naming the entries the step can call**.

**在流水线之前就拒绝**，而且错误信息里告诉模型它**能**调哪些。

### 根可以按作用域选

[`README.md:73`](../packages/core/tools/README.md#L73)：

> `ctx.tools.setRoot(registry)` installs **the calling scope's root** and hands it the registrations its scopes see; an unscoped call installs the deployment default. **Agents use the nearest root, and each scope allows one.**

所以：**每个 agent 可以有自己的根**。这是"同一个进程里两种工具调用模式并存"的实现方式。

一条防御规则：**根不得 include 或读取 `ctx.tools`**（会形成环），违反即 `INVALID_TOOL_COMPOSITION`。

---

## 7.2 `ToolDefinition` 全字段

[`contracts.ts:57-173`](../packages/core/tools/src/contracts.ts#L57-L173)。这是工具作者要面对的核心类型。

### 会送到模型的

`ToolDefinition extends ToolSchema`（[`llm/types.ts:517-528`](../packages/llm/llm/src/types.ts#L517-L528)），所以只有三样：

```ts
name: string
description: string
parameters: Record<string, unknown>   // JSON Schema
deferLoading?: true                   // 请求延迟加载定义
```

[`README.md:119`](../packages/core/tools/README.md#L119) 明确列出了**永远不会上网**的：

> `output`, `execute`, `finalizeContent`, `timeoutMs`, `environment`, and presentation callbacks **never leak onto the wire**.

`projectToolSchema()` 就是从定义投影出这个"窄视图"的地方。**这条边界很关键**——工具的内部实现细节不可能意外泄漏给模型。

### 执行相关的

| 字段 | 作用 |
|---|---|
| `output`（必选） | 规范输出契约：`schema` + `render(args, value)` + 可选 `presentationMeta` |
| `execute(args, exec)`（必选） | 工具体，**只返回声明的 JSON 值** |
| `projectContent?(exec, result)` | 在 `tools/post-execute` **之前**安装准备好的内容 |
| `finalizeContent?(exec, result)` | **最后一道**仅内容变换；必须 total、不得抛错 |
| `timeoutMs?` | **纯声明**——注册表从不强制，要靠 `dsh-tool-call-timeout-policy` 包装器 |
| `environment?` | `'bound' \| 'explicit' \| 'independent'` |
| `isConcurrencySafe?(args)` | 只有返回**严格 `true`** 才算可并行 |
| `guidance?` | 系统提示词段 |
| `origin?` / `resolveEnvironment?` | 环境注册表派生用 |
| `presentCall?` / `presentResult?` | Host 本地呈现 |

`timeoutMs` 那条限制值得记（[`README.md:210`](../packages/core/tools/README.md#L210)）：

> **`timeoutMs` on a definition is declarative only** — the registry never enforces deadlines.

**声明与执行分离**：定义只说"我期望的预算"，强制由独立的策略包装器做。这符合 [`AGENTS.md`](../AGENTS.md#conventions) 的 "Explicit > implicit at package boundaries"。

### `guidance` 有独立的生命周期

[`contracts.ts:28-54`](../packages/core/tools/src/contracts.ts#L28-L54)。它的说明里有两层意思：

1. **它跟着工具的可见性走**：

   > ...renders **only while the viewing scope's registrations resolve the tool's definition**. ... so **a restriction or a nearer same-name definition hides it**.

   工具被 restrict 掉，它的提示词段也一起消失。

2. **但新工具不该加它**：

   > It keeps the prompt text that existing tools had; **adding guidance is discouraged**, and a new tool puts what the model needs into its **description and parameter descriptions**.

**新工具的正确做法是把信息写进 description 和参数描述**，而不是加一段系统提示词。`section` 字段让多个工具共享一段文本，文本可以是函数，接收"本作用域能解析到的工具名列表"。

还有一条已知限制（[`README.md:211`](../packages/core/tools/README.md#L211)）：

> **Some tool prompt text stays when its tool is restricted** — only a definition's `guidance` follows the tool's availability. Sections registered apart from their tool with `systemPrompt.section()` ... stay while their plugin is loaded.

即：**用 `guidance` 注册的会跟着走，用 `systemPrompt.section()` 单独注册的不会。**

---

## 7.3 schema DSL

[`schema.ts`](../packages/core/tools/src/schema.ts)（652 行）。这是一个**声明式 DSL**，最终投影成 JSON Schema。

### 支持的类型

[`schema.ts:86-96`](../packages/core/tools/src/schema.ts#L86-L96)：

| 类型 | 说明 |
|---|---|
| `string` / `number` / `integer` / `boolean` / `null` | 标量，都支持 `enum` 和 `const` |
| `array` | `items?: ValueSchemaSpec` |
| `object` | `properties` + **必填的 `additionalProperties: boolean`** |
| `json` | **仅供作者使用**的任意 JSON |
| `oneOf` | **恰好一个**匹配（元组至少两项） |

注意 `object` 的 `additionalProperties` 是**必填**的——不允许"忘了写"这种模糊状态。

所有类型都能带注解（[`schema.ts:13-22`](../packages/core/tools/src/schema.ts#L13-L22)）：`description`、`title`、`default`、`examples`。

### `InferValue`：把 schema 变成 TypeScript 类型

[`schema.ts:173-176`](../packages/core/tools/src/schema.ts#L173-L176)：

```ts
export type InferValue<S> = InferValueAt<S, []>
export type InferArgs<S> = InferProperties<S, []>
```

[`README.md:66`](../packages/core/tools/README.md#L66)：

> `InferValue` preserves exact types **through 16 container levels** before widening to `JsonValue`.

**16 层是深度上限**——超过就退化到 `JsonValue`。这是递归类型在 TypeScript 里的常规代价控制手段：设一个上界，避免编译器在深层嵌套上爆炸。**对实际工具来说 16 层远远够用**（工具参数很少嵌套超过 3-4 层）。

### `defineTool` 的实际写法

[`README.md:45-61`](../packages/core/tools/README.md#L45-L61) 的例子：

```ts
ctx.tools.register(defineTool({
  name: 'read_file',
  description: 'Read a file from disk.',
  parameters: {
    path:   { type: 'string', required: true, description: 'Absolute file path' },
    offset: { type: 'number' },
    limit:  { type: 'number' },
  },
  output: {
    schema: { type: 'string' },
    render: (_args, value) => [{ type: 'text', text: value }],
  },
  async execute(args, exec) {
    // args is typed: { path: string; offset?: number; limit?: number }
    return readFile(args.path, { encoding: 'utf8', signal: exec.signal })
  },
}))
```

三个要点：

1. **`args` 自动推断出精确类型**——不需要手写类型参数。
2. **`execute` 只返回规范值**（这里是 string），**不返回 content**。投影成模型可见内容由 `output.render` 负责。
3. **`exec.signal` 必须被传达**给底层 IO。这是协作式取消的契约。

`validateArgs()`（[`schema.ts:479`](../packages/core/tools/src/schema.ts#L479)）在**执行前**校验模型参数，无效输入变成一个**普通的错误结果**——注意不是抛异常终止轮次（见 §7.8）。

---

## 7.4 执行流水线的完整阶段

[`docs/tool-execution-pipeline.zh.md:8`](../docs/tool-execution-pipeline.zh.md#L8) 给出了主干顺序：

> `tools/pre-execute` 瀑布先执行，然后是**单调守卫**，再是 `tools/execute` 和 `tools/post-execute` 瀑布；三个瀑布可以转换调用。定义拥有的 `projectContent` 在后置策略之前安装准备好的内容，`finalizeContent` 和 `tools/result` 在之后执行。

完整展开是十个阶段（其中 **3 个可扩展瀑布 + 1 个守卫层 + 1 个只读事件**是插件能插手的部分）：

| # | 阶段 | 机制 | 能做什么 |
|---|---|---|---|
| 0 | 快照与解析 | `createExecution` | 冻结参数、分配 token、解析 definition 与环境 |
| 1 | `tools/pre-execute` | **waterfall** | allow / deny / cancel / **ask** |
| 2 | 审批 | `ctx.approval` 一次性提示 | `ask` 只有得到 `allowed-once` 才继续 |
| 3 | **守卫** | `checkGuards`，**单调** | 只能 deny 或弃权 |
| 4 | `tools/execute` | **waterfall（around）** | 超时、重试、指标——**只能换 `signal`** |
| 5 | 工具体 | `execute(args, exec)` | 真正干活 |
| 6 | `projectContent` | 定义拥有 | 安装"执行准备好的"内容 |
| 7 | `tools/post-execute` | **waterfall** | accept / replace / block / 附加 context |
| 8 | `finalizeContent` | 定义拥有，**同步、必 total** | 最后一道仅内容变换 |
| 9 | `tools/result` | **emit** | 只观察冻结后的最终结果 |

### 为什么守卫是"单调"的

[`contracts.ts:509-517`](../packages/core/tools/src/contracts.ts#L509-L517)：

> Returning a reason **denies** the call; returning `undefined` leaves it unchanged. **Because guards have no allow result, listener ordering cannot turn a denial back into permission.**

守卫的签名只有 `deny | undefined`——**没有 `allow`**。所以：

| | `tools/pre-execute` | `guard` |
|---|---|---|
| 类型 | `PreToolDecision`（allow/deny/cancel/ask） | `string \| ToolGuardDenial \| undefined` |
| 顺序敏感？ | 是（waterfall 短路） | **否**（只能加限制） |
| 谁该用 | **可重排的策略**（hook、审批） | **不得重排的所有者策略** |

[`docs/tool-execution-pipeline.zh.md:66`](../docs/tool-execution-pipeline.zh.md#L66) 把这层分工说得很清楚：

> 通用的前置／后置 waterfall 承载**钩子与审批**策略；`ctx.approval` 在单调守卫之前处理询问，而**不得重新排序的所有者策略仍作为已注册的守卫**。

**"可以重排的"和"不能重排的"用两种机制表达**——这比在文档里写"注意顺序"要可靠得多。

### `tools/execute` 只能换 `signal`

[`events.ts`](../packages/core/tools/src/events.ts) 里的 JSDoc：

> wrappers may **change only `exec.signal`**, while call identity remains immutable. The registry **re-fuses the original caller signal before the body**, so **replacement cannot detach caller cancellation**.

这是一个重要的安全性质：包装器可以为了超时/重试而创建新的 signal，但**调用方原来的取消不可能被丢掉**——因为执行器会把两者融合（`fuseToolSignals`，[`pipeline.ts:858`](../packages/core/tools/src/pipeline.ts#L858)）。

---

## 7.5 取消的精细语义

[`README.md:139`](../packages/core/tools/README.md#L139) 是一段很密集的契约，值得逐句拆：

> Cancellation is **cooperative and quiescent**: every tool body receives the caller-owned `exec.signal` and **must observe it**; cancellation before body invocation is `ABORTED_BEFORE_DISPATCH`, after invocation it **replaces only a successful outcome** with `ABORTED`, and a thrown signal reason or `Error` named `AbortError` without `HarnessError` identity **keeps its message but carries `ABORTED`**; a thrown reason object **without a string `message`**, such as an Agent cancellation cause, reports the canonical `tool call aborted` message, or `tool call aborted before dispatch` when the body never started.

拆成四条规则：

| 情况 | 结果 |
|---|---|
| 取消发生在**工具体调用前** | `ABORTED_BEFORE_DISPATCH` |
| 取消发生在**调用后**，且结果是成功 | 换成 `ABORTED` |
| 取消后抛出的是 signal reason 或无名 `AbortError` | **保留 message**，码为 `ABORTED` |
| 抛出的是**没有字符串 `message` 的对象**（如 Agent 取消原因） | 用规范文案 `tool call aborted` / `tool call aborted before dispatch` |

**为什么第 2 条是"只替换成功结果"？** 因为一个已经明确失败的结果（比如权限拒绝）比"被取消"更具体、更有信息量。**更具体的失败优先。**

为什么第 4 条要特判"没有字符串 message 的对象"？看 [`pipeline.ts:825`](../packages/core/tools/src/pipeline.ts#L825) 的函数名——`isMessagelessObject`，注释是：

> Whether a thrown value is a non-Error object without a string `message`; **its own `toString` is not consulted**.

即：**不调用不可信对象的 `toString()`**。`AbortSignal.reason` 就是这样一个对象（第 6 章讲过它是 Agent 的取消原因），直接 `String()` 它可能触发任意代码，也可能产出 `[object Object]` 这种无意义文本。

还有一条更具体的取舍（[`README.md:139`](../packages/core/tools/README.md#L139) 末尾）：

> Denials, other wrapper failures, tool failures, post-policy failures, and timeout-owned `TOOL_TIMEOUT` **remain more specific**.

**取消不是万能的覆盖**：已有的具体失败答案不会被"取消"抹掉。

---

## 7.6 并发：默认独占

[`pipeline.ts:170-180`](../packages/core/tools/src/pipeline.ts#L170-L180)：

```ts
executionMode(exec: ToolExecutionInput): ToolExecutionMode {
  try {
    const tool = this.resolveExecution(exec)
    if (!tool?.isConcurrencySafe) return { kind: 'exclusive' }
    const concurrencySafe: unknown = tool.isConcurrencySafe(exec.arguments)
    return concurrencySafe === true ? { kind: 'parallel' } : { kind: 'exclusive' }
  } catch {
    // Preparation repeats the lookup and settles the call with its failure.
    return { kind: 'exclusive' }
  }
}
```

**三种情况全部落到 `exclusive`**：

1. 没有 `isConcurrencySafe` 方法
2. 返回值**不是严格 `true`**（`1`、`'yes'`、真值对象都不算）
3. **抛异常**

再加上 [`contracts.ts:142-150`](../packages/core/tools/src/contracts.ts#L142-L150) 的说明：

> Only `true` opts in; **omission, exceptions, non-`true` returns, and invalid `defineTool` arguments are exclusive.**

**失败方向永远是"独占"**。因为并行是个危险操作——两个工具同时改同一个文件会互相破坏。所以默认保守，要并行必须显式、严格地声明。

而且声明并行等于接受一条契约（[`contracts.ts:146-150`](../packages/core/tools/src/contracts.ts#L146-L150)）：

> Opted-in executions **must not mutate parent-owned state**. Shared state must tolerate concurrent dispatch; **recorder races are permitted only when they commute or fail closed.**

### 屏障模型

[`docs/tool-execution-pipeline.zh.md:66`](../docs/tool-execution-pipeline.zh.md#L66)：

> 排他性调用形成**屏障**，并行安全调用使用**有界滚动池**；策略、持久结果和结果上下文**保持模型顺序**。

也就是说：**执行可以乱序并行，但结果按模型给出的顺序记录。** 这保证日志和 UI 里工具结果的顺序总是可预期的。

批量调度在 [`batch.ts`](../packages/core/tools/src/batch.ts)（285 行），上限来自 agent-loop 配置的 `maxParallelToolCalls`。

---

## 7.7 三个内容改写点

内容可以在三个不同位置被改写，权限和时机都不同：

| 位置 | 谁拥有 | 时机 | 约束 |
|---|---|---|---|
| `projectContent(exec, result)` | **定义** | `tools/post-execute` **之前** | 可被后续策略覆盖 |
| `tools/post-execute` | **任意插件** | 中间 | waterfall，可替换/阻断 |
| `finalizeContent(exec, result)` | **定义** | 最后，materialize 之前 | **必须 total、不得抛错** |

[`README.md:97`](../packages/core/tools/README.md#L97)：

> A tool's `projectContent` installs execution-prepared content **before** post-execute policies. Policies may still replace or block it; `finalizeContent` remains **the final content transform after those policies**.

`finalizeContent` 的严格约束来自 [`contracts.ts:81-92`](../packages/core/tools/src/contracts.ts#L81-L92)：

> The executor **snapshots this callback when execution starts** and invokes it **exactly once for every normalized outcome**, **including pipeline failures that bypass `tools/post-execute`**, immediately before lossless materialization. ... **The callback must be total and must not throw.**

**为什么它必须 total 且不能抛？** 因为它在"最后一米"——此时已经没有更外层的地方来捕获错误了。如果它抛，一次工具调用的结果就彻底没了。所以设计上要求它是**全函数**（对任何输入都有返回值）。

而且它**绕过 post-execute 也要跑**——包括流水线自身失败的路径。这样"模型看到的内容"永远经过同一个收尾变换。

---

## 7.8 `value` / `content` / `meta`：三分法

这是本章我认为**最值得记住**的一个设计。[`contracts.ts:445-470`](../packages/core/tools/src/contracts.ts#L445-L470)：

```ts
export interface ToolExecutionSuccess {
  readonly isError: false
  /** Execution-local canonical value; deliberately omitted from durable events. */
  readonly value: JsonValue
  readonly content: ContentBlock[]
  readonly error?: never
  readonly meta?: JsonValue
  readonly additionalContexts?: UserMessage[]
  readonly concludesTurn?: true
}
```

三个字段服务三类消费者：

| 字段 | 谁看 | 持久化？ | 可变？ |
|---|---|---|---|
| `value` | **程序化调用方**（如 PTC 里的子调用） | ❌ **故意不写事件** | —— |
| `content` | **模型** | ✅ 写进 `tool/result` | 可被策略替换/遮蔽 |
| `meta` | **UI / 渲染器** | ✅ 写进 `tool/result` | 工具私有形状 |

[`README.md:36`](../packages/core/tools/README.md#L36) 把这条边界说得极准：

> Canonical values belong to **execution**; the Session records **rendered content** and optional presentation metadata instead. **Replacing or redacting that content does not remove the canonical value available to a programmatic caller**; a policy that must deny that access **must block execution or replace the value**.

**这是安全相关的一条**：如果某个策略只是"把模型看到的内容打码"（比如遮蔽密钥），那么**程序化调用方仍然能拿到原始 `value`**。想真正阻止，必须**阻断执行**或**替换 `value`**。

而 `meta` 对应第 5 章讲的 `tool/result.meta`——**必须 JSON 可序列化**，所以"重放时 UI 卡片能一模一样地重建"。

### 失败也是一个"结果"

`isError: true` 的结果**照常写进 `tool/result`**，于是（[`README.md:139`](../packages/core/tools/README.md#L139)）：

> Unknown and throwing tools become structured errors (`UNKNOWN_TOOL`), so **a call fails without ending the turn**.

**工具失败结束的是这次调用，不是整个轮次。** 模型会看到错误内容，然后自己决定下一步——这是 agent 自我纠错的基础。

---

## 7.9 作用域：shadowing 与 restriction

### `restrict()` 的规则不对称

[`contracts.ts:497-507`](../packages/core/tools/src/contracts.ts#L497-L507)：

```ts
export interface ToolRestriction {
  /** Inherited tool names that stay visible; every other inherited tool is removed. */
  readonly allow?: readonly string[]
  /** Inherited tool names removed from visibility; a name nothing offers is accepted. */
  readonly deny?: readonly string[]
}
```

不对称在于（[`README.md:91`](../packages/core/tools/README.md#L91)）：

> An **`allow` name must be inherited**, while **`deny` accepts a name nothing offers yet**.

| | 要求 |
|---|---|
| `allow` 里的名字 | **必须已经继承到了**（否则是配置错误） |
| `deny` 里的名字 | **可以还不存在** |

**理由**：`allow` 是白名单——如果列了一个根本不存在的工具，说明作者搞错了，应该报错。`deny` 是黑名单——你可能想"提前禁止某个工具，即使它现在还没装"（比如某个插件可能被装上）。**允许未知的 deny 让策略可以预先表达意图。**

另外两条：

- **掩码取交集**（多个 `restrict` 组合）。
- **本作用域自己的注册和 include 不受影响**（[`contracts.ts:499-500`](../packages/core/tools/src/contracts.ts#L499-L500)）——restriction 只作用于**继承来的**工具。

### shadowing：最具体者胜

这是第 2 章 Cordis scope 机制的直接产物。规则来自 [`docs/glossary.zh.md:18`](../docs/glossary.zh.md#L18)：

> **shadowing**：最具体者胜出的名称解析：一个带作用域的工具／片段／变量**仅在该 scope 内替换同名的全局对应项**。这是按 agent 定制 persona 和按 agent 定制工具变体的机制。

**同名的更近的注册会遮蔽更远的**——这就是"给某个 agent 换一个 `bash` 工具实现"的做法。

### `ToolStep`：每步的工具集快照

[`README.md:85`](../packages/core/tools/README.md#L85)：

> Before each model step, AgentLoop captures `ctx.tools.getAll(agent)` as a **`ToolStep`**. The step's prompt declares those entries, and its batch and program calls **execute only those exact definitions**; a tool registered or replaced while the model responds **takes effect in the next step**.

**这一步的提示词里声明了哪些工具，这一步就只能调哪些。** 模型响应期间发生的注册变化要等下一步。这是"提示词与可执行集合严格一致"的保证——否则模型可能调用了一个它根本没被介绍过的工具（或者反过来，被介绍了一个已经消失的工具，报 `UNKNOWN_TOOL`）。

而且重试保留这一步的工具（[`README.md:85`](../packages/core/tools/README.md#L85)）："Request retries keep the step's tools."

### 按 agent 定制工具集

[`agent-tools.ts`](../packages/core/tools/src/agent-tools.ts)（50 行）提供 `AgentToolRegistry`：

```ts
register(tool: ToolDefinition): () => void
set(agent: Agent, names: readonly string[]): void
```

[`README.md:87`](../packages/core/tools/README.md#L87)：

> A provider whose tool depends on Agent state includes an `AgentToolRegistry`, registers the tool there, and calls `set(agent, names)` **when the state changes**.

Web、Plan、Office、Team 这些工具都这么做——**因为它们的可用性取决于会话当前的模型路由、凭据、环境或模式**（比如 Web 搜索是否可用取决于有没有配 provider）。

---

## 7.10 执行环境

[`contracts.ts:108-122`](../packages/core/tools/src/contracts.ts#L108-L122) 的 `environment` 有三种取值：

| 取值 | 含义 |
|---|---|
| **省略** | **只在本地环境跑**；调用若指向别的环境，在策略之前就 `ENVIRONMENT_UNSUPPORTED` |
| `'bound'` | 在每次调用指定的环境里跑，从 `exec.environment` 读 |
| `'explicit'` | 工具**在自己的参数里**接收环境 |
| `'independent'` | 调用不针对任何机器（规划、提问、web 工具），或工具自己找机器 |

一条重要的安全设计（[`README.md:101`](../packages/core/tools/README.md#L101)）：

> A call that targets an environment **fails as `ENVIRONMENT_UNSUPPORTED` before policy unless its tool declares `'bound'`**; **it never falls back to the local environment**.

**绝不回退到本地。** 如果模型想在一个沙箱/远程环境里执行，而工具只支持本地，那就**明确失败**——而不是默默在本地跑了。这是"永不静默降级"的又一实例。

`resolveEnvironment` 的调用时机也很讲究（[`contracts.ts:129-140`](../packages/core/tools/src/contracts.ts#L129-L140)）：

> Preparation calls it **once for a root call, after the arguments are snapshotted, and binds the returned target to the execution before `tools/pre-execute`**; a program call **inherits its parent's target** instead. **A throw refuses the call before policy.**

所以策略、审批、工具体、结果观察者**读到的都是同一个 `exec.environment`**——不会出现"策略看到 A 环境、实际跑在 B 环境"。

---

## 7.11 扩展点与定制指引

| 你想做的事 | 用哪个 | 关键约束 |
|---|---|---|
| 加一个工具 | `defineTool` + `ctx.tools.register()` | 只需 name/description/parameters/output/execute |
| 让工具出现在模型提示词里 | 写清楚 `description` 和参数 `description` | **不要加 `guidance`**（明确被劝阻） |
| 拦截/审批工具调用 | `tools/pre-execute`（waterfall） | 必须调 `next()`；不能改写 `exec.arguments` |
| 加不可重排的安全策略 | `ctx.tools.guard()` | 只能 deny，不能 allow |
| 加超时/重试/指标 | `tools/execute`（around） | **只能换 `signal`**，身份不可改 |
| 改写工具结果 | `tools/post-execute` | 可 accept / replace / block |
| 观察最终结果 | `tools/result`（emit） | 只读，冻结 |
| 按 agent 收窄工具集 | `ctx.tools.restrict({ allow, deny })` | allow 必须已继承 |
| 给某个 agent 动态工具 | `AgentToolRegistry` + `set(agent, names)` | 状态变化时调用 |
| 让工具支持远程/沙箱 | 声明 `environment: 'bound'` + 环境注册表 | 省略则**绝不**回退本地 |
| 并行执行工具 | 实现 `isConcurrencySafe` 并**严格返回 `true`** | 必须不mutate 父级状态 |

### 一个必须知道的限制

[`README.md:208`](../packages/core/tools/README.md#L208)：

> **`tools/pre-execute` deliberately cannot rewrite `exec.arguments`** — logged and rendered args would **desync from what ran**; the rewrite design is [a proposed Agent Note](../.agents/notes/proposed/feature/2026-06-30-pre-tool-input-rewrite.md).

**参数不可改写**，因为参数已经记进日志、也已经渲染给 UI 了。改了就会"日志显示的和实际跑的不是一回事"——那正好违反第 5 章的核心不变式。想改写必须先解决"如何持久记录改写"这个问题，所以它还是一篇**提案**。

---

## 7.12 本章自检

1. `ctx.tools` 有哪八个方法？`include()` 的"每次查询都读"意味着什么？
2. native 根和 PTC 根的差别？PTC 模式下模型直接调用一个只绑定在程序里的工具会怎样？
3. `ToolDefinition` 的哪些字段不会到模型？`projectToolSchema()` 的作用是什么？
4. 为什么 `guidance` 被劝阻使用？新工具应该把信息写在哪？
5. schema DSL 的 `object` 类型为什么要求 `additionalProperties` 必填？
6. `InferValue` 的"16 层"是什么？为什么需要上界？
7. 守卫和 `tools/pre-execute` 的本质区别是什么？为什么守卫没有 `allow`？
8. `tools/execute` 包装器为什么只能换 `signal`？调用方的取消怎么保证不丢？
9. `ABORTED_BEFORE_DISPATCH` 和 `ABORTED` 的区分依据是什么？
10. 为什么取消**只替换成功结果**，不覆盖已有的具体失败？
11. 默认并发模式是什么？有哪三种情况会落到独占？
12. `projectContent` / `tools/post-execute` / `finalizeContent` 三者的顺序和权限？
13. `value` / `content` / `meta` 各服务谁？"打码 content 但 value 还在"会有什么安全后果？
14. `restrict()` 的 `allow` 和 `deny` 规则为什么不对称？
15. `ToolStep` 解决了什么问题？模型响应期间新注册的工具什么时候生效？
16. 工具只支持本地、但调用指向远程环境时会怎样？为什么不能回退本地？
17. 为什么 `tools/pre-execute` 不能改写参数？

---

## 下一章

第 8 章讲**系统提示词组装**——模型每次看到的"人设与规则"是怎么拼出来的。你会看到 `PromptAssembly` 的结构、提示词**段落（section）的注册与生命周期**（替换、退役、重排）、`tool-provider` 如何把工具 schema 接进组装，以及 `agent.inject()` 注入的上下文走的是哪条路。
