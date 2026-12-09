# 第 6 章 Agent 与 AgentLoop：轮次与步骤生命周期

> 对应代码：[`packages/core/agent/src/`](../packages/core/agent/src/)（1889 行，接口 + 注册表 + 事件）· [`packages/core/agent-loop/src/`](../packages/core/agent-loop/src/)（2146 行，唯一的默认驱动器）
> 官方参考：[`packages/core/agent/README.md`](../packages/core/agent/README.md) · [`packages/core/agent-loop/README.md`](../packages/core/agent-loop/README.md) · 时序图 [`docs/agent-lifecycle.zh.md`](../docs/agent-lifecycle.zh.md)

## 本章目标

第 5 章讲了日志，第 4 章讲了模型调用。本章讲**把它们串起来的那台机器**。读完你能回答：

1. 为什么 `Agent` 接口在 `dsh-agent`，而唯一的实现在 `dsh-agent-loop`？这样拆换来了什么？
2. `session/event`（持久）和 `agent/*`（实时）的分工边界在哪？
3. `agent/*` 一共几个事件？各自是什么分发模式？为什么这么选？
4. 一个 `followup()` 从进队列到 `turn/end`，中间**精确**经过哪些步骤？
5. 「取消在某个阶段什么都不提交」具体指哪两个 `await` 之间？
6. 步骤里的 `while (true)` 是什么？重试为什么**不重复** assembly 和用户准入？
7. `max-tokens` 为什么会「粘住」整个轮次的结果？
8. 工具调用结束后，什么决定这一轮是"继续"还是"结束"？

---

## 6.1 两个包的分工：接口与实现分离

[`packages/core/agent/README.md:98`](../packages/core/agent/README.md#L98)：

> The package is built on one separation: **the public `Agent` surface and registry live here, while construction and driving live in the loop package behind a registered factory.** Consumers therefore depend on `dsh-agent` and **never** on `dsh-agent-loop`, keeping the driver swappable.

| 包 | 内容 | 依赖它的人 |
|---|---|---|
| [`dsh-agent`](../packages/core/agent/) | `Agent` 接口、`Inbox` 接口、`Model` 接口、`AgentRegistry`、**全部 `agent/*` 事件声明** | 所有插件 |
| [`dsh-agent-loop`](../packages/core/agent-loop/) | `ReactLoopAgent`（唯一默认实现），注册为 `ctx.agents` 上的 `AgentFactory` | 只有 profile 组装层 |

[`agent-loop/README.md:89`](../packages/core/agent-loop/README.md#L89) 补充了一句关键设计约束：

> **package internals are never part of the public surface.** 每个可观察的效果都通过 session 事件和 `agent/*` 事件分类法发生。

**这就是"可替换的 loop"的真实含义**：你写一个自己的 driver，实现 `Agent` 接口、注册成 factory，`dsh-agent-loop` 完全可以不装。UI、工具、hook 全都只依赖 `dsh-agent`，不需要改一行。

### `Agent` 接口全貌

接口被拆成两处拼合：

- [`types.ts:16-19`](../packages/core/agent/src/types.ts#L16-L19) 只有 `id`
- [`runtime-types.ts:190-273`](../packages/core/agent/src/runtime-types.ts#L190-L273) 通过 declaration merging 补上运行时能力

合并后是：

| 成员 | 作用 |
|---|---|
| `id` | 会话身份（`SessionId`） |
| `session` | 它驱动的会话；**日志是持久真源** |
| `options` | 路由兜底与输出控制（`provider`/`model`/`reasoningEffort`/`maxTokens`） |
| `model: Model` | 未来步骤的模型选择（`current()` / `select()`） |
| `inbox: Inbox` | 待处理工作（两条队列 + splice 操作） |
| `status` | `'idle' \| 'running'` |
| `ctx` | **agent 作用域上下文** |
| `cancel(cause, options?)` | 中止当前活动 |
| `whenIdle()` | 等到整体静默 |
| `runMaintenance(task)` | 从真正空闲态跑一个非轮次维护任务 |
| `send(message, target, wakeup)` | 按目标把消息送进收件箱边界 |
| `followup(message)` | 排一个**独立轮次**并唤醒 |
| `steer(message)` | 就近步骤的中途引导 |
| `inject(message)` | 队列模型可见上下文，**不唤醒** |

四个投递方法的差别非常值得记住：

| 方法 | 目标队列 | 唤醒？ | 语义 |
|---|---|---|---|
| `followup` | `next-turn` | ✅ | **独占一个轮次** |
| `steer` | `next-step` | ✅ | 就近的步骤边界消费 |
| `inject` | `next-step` | ❌ | 空闲时不唤醒，等下次唤醒才处理 |
| `send` | 自定 | 自定 | 底层通用形式 |

`inject` 的 JSDoc 特别提醒（[`runtime-types.ts:263-270`](../packages/core/agent/src/runtime-types.ts#L263-L270)）：

> It **may miss a request whose pre-step already claimed its batch**. Cancellation or disposal may discard pending context.

**注入不是保证送达的**——如果某个步骤的 pre-step 已经领取了批次，这次注入就赶不上了。这是一个有意接受的宽松语义。

---

## 6.2 持久 vs 实时：两套事件的边界

[`docs/agent-lifecycle.zh.md:8`](../docs/agent-lifecycle.zh.md#L8)：

> 持久的回放事实保存在 `session/event` 中，实时控制与状态则保存在 `agent/*` 中。

[`agent-lifecycle.zh.md:92`](../docs/agent-lifecycle.zh.md#L92) 把消费者规则说死了：

> 需要**可回放 transcript** 数据的 SDK 用户应当消费 `session/event`；**`agent/*` 是用于队列与状态、提示词拦截、请求构造、steering、继续执行和错误处理的实时协调接口**。

| | `session/event` | `agent/*` |
|---|---|---|
| 持久？ | ✅ 写进日志 | ❌ 进程本地 |
| 可回放？ | ✅ | ❌ |
| 用途 | transcript、重放、持久化 | 拦截、观察、控制 |
| 断线重连后 | 从日志重建 | 已丢失，需要重新协商 |

**规则很简单**：想"事后还能查到"用 `session/event`；想"当场插一手"用 `agent/*`。

---

## 6.3 `agent/*` 的 12 个事件

[`runtime-types.ts:275-431`](../packages/core/agent/src/runtime-types.ts#L275-L431)。按分发模式分组：

### `serial`（按序 await，有返回值）

| 事件 | 何时 | 关键契约 |
|---|---|---|
| `agent/created` | agent 进入注册表后 | **listeners 按序 await；throw 会让创建失败并跳过后续监听器**；AgentLoop 在此期间**扣住排队输入** |
| `agent/turn-stopping` | 轮次即将关闭 | 见下 |

`agent/created` 的 JSDoc 有一条很实用的警告（[`runtime-types.ts:283-284`](../packages/core/agent/src/runtime-types.ts#L283-L284)）：

> listeners must **not** await `agent.whenIdle()` or their own owner's disposal.

——在创建回调里等自己静默，会死锁。

`agent/turn-stopping`（[`runtime-types.ts:401-418`](../packages/core/agent/src/runtime-types.ts#L401-L418)）的设计很值得看：

> The turn is about to close: the model owes no response (no live tool calls, no fresh steering). Awaited before the boundary commits — a listener that objects **steers (`agent.steer(...)`) and the machine re-reads its inbox**: fresh steering runs another step, none closes the turn. **Data decides, so listener order cannot change the outcome.**

**"Data decides, so listener order cannot change the outcome"** —— 这句话是这段设计的全部理由。监听器不是通过返回值否决，而是通过**往收件箱里放数据**表达异议；机器重新读收件箱，结果由数据决定。

注意它是 `serial` 而**不是 waterfall**：没有 `next()`，没有短路。多个监听器都会被 await。

### `waterfall`（环绕中间件，必须 `next()`）

| 事件 | 何时 | 能做什么 |
|---|---|---|
| `agent/pre-step` | 步骤被提议后 | **reject 或替换进入步骤的消息**；`next()` 保留当前消息 |
| `agent/request` | `step/start` 之后 | 替换冻结的调用配置（**已废弃**） |
| `agent/request-error` | 模型请求失败后 | 返回 `{ kind: 'retry' }`（**不调 `next()`**）或委托 |

`agent/pre-step`（[`runtime-types.ts:339-351`](../packages/core/agent/src/runtime-types.ts#L339-L351)）的返回值就是第 5 章那个判别联合：

```ts
export type PreStepDecision =
  | { kind: 'reject' }
  | { kind: 'enter'; messages: UserMessage[]; startsRequestSeries?: true }
```

`agent/request` 已经**废弃**（[`runtime-types.ts:363-366`](../packages/core/agent/src/runtime-types.ts#L363-L366)）：

> @deprecated Retained for existing listeners; **do not add new listeners.** Use `agent.model.select()` before step preparation for model and reasoning choices, and `AgentOptions.maxTokens` for the output cap.

它有一条硬约束：**替换 config 时不能改 provider / model / reasoning effort**——那三样在步骤准备时就已经捕获并记入日志了。

`agent/request-error` 是**重试的唯一官方入口**——第 4 章说过 `dsh-llm` 自己从不重试。

### `emit`（同步观察，不 await）

`agent/disposed`、`agent/status`、`agent/inbox/inserted`、`agent/inbox/claimed`、`agent/inbox/discarded`、`agent/assistant-stream`、`agent/error`。

其中两个值得单独说：

**`agent/assistant-stream`**（[`runtime-types.ts:391-400`](../packages/core/agent/src/runtime-types.ts#L391-L400)）：

> Chunk frames are **transient**; the loop appends one final v2 `assistant/message` or `assistant/attempt` with the same stream **before** a committed end frame.

即：**实时 chunk 是瞬态数据，唯一持久的结算在日志里。** 帧有三种（`start` / `chunk` / `end`），`end` 的 `outcome` 有两种（`committed` 带事件类型和 seq，或 `abandoned`）。

**`agent/inbox/claimed`**（[`runtime-types.ts:319-329`](../packages/core/agent/src/runtime-types.ts#L319-L329)）：

> If the proposed step is rejected, the claimed message ends here: it is **neither discarded nor re-emitted** as a `user/message`, and the turn closes without a step.

**被拒绝的步骤，消息就停在那里**——不进历史，也不回到队列。这是"拒绝"的完整语义。

### 全部事件都标注了 Scope-filtered dispatch

12 个事件每一个都有这一行：

> Scope-filtered dispatch (`@deepseek-ai/dsh-scope`): agent-scoped listeners receive only that agent.

这就是第 2 章 Cordis filter 机制的直接应用：**agent 作用域的监听器只收到"自己这个 agent"的事件**。而 `this: Scoped<Agent>` 的类型签名让这件事在编译期就可见。

---

## 6.4 驱动状态机

[`agent.ts:52-60`](../packages/core/agent-loop/src/agent.ts#L52-L60)：

```ts
type Phase =
  | { kind: 'idle'; lastTurn: number }
  | { kind: 'maintenance'; abort: AbortController; lastTurn: number; wakeRequested: boolean }
  | { kind: 'running'; abort: AbortController; turn: number; step: number; wakeRequested: boolean }
```

三个相位。**`status` 只有两个公开值**（[`agent.ts:154-156`](../packages/core/agent-loop/src/agent.ts#L154-L156)）：

```ts
get status(): AgentStatus {
  return this.phase.kind === 'idle' || this.phase.kind === 'maintenance' ? 'idle' : 'running'
}
```

**`maintenance` 对外仍然显示 `idle`** —— 因为维护任务不是轮次工作，UI 不应该显示"忙碌"。

主循环极短（[`agent.ts:271-284`](../packages/core/agent-loop/src/agent.ts#L271-L284)）：

```ts
private async kick(): Promise<void> {
  try {
    while (await this.turn()) {}
  } catch (_error) {
    // Reported failures and cancellation are contained at the driver boundary.
  } finally {
    if (this.phase.kind === 'running') {
      const { turn, wakeRequested } = this.phase
      this.setPhase({ kind: 'idle', lastTurn: turn })
      if (wakeRequested && this.inbox.hasPending) this.wakeDriver()
    }
  }
}
```

`turn()` 返回 `true` 表示"还有待处理输入，再跑一轮"。所有失败和取消都在这个边界被容纳——**一个失败的人轮次不应该杀死驱动器**。

---

## 6.5 `turn()`：一个轮次的完整生命周期

[`agent.ts:315-421`](../packages/core/agent-loop/src/agent.ts#L315-L421)。逐步拆：

### ① 开轮次

```ts
const turn = phase.turn + 1
try {
  this.session.append('turn/start', { turn })
} catch (error: unknown) {
  this.throwError(error)
}
phase.turn = turn
let turnEnds: TurnEndReason | null = null
let target: InboxTarget = 'next-turn'
```

注意 `target` 初值是 `'next-turn'`，**循环里随后变成 `'next-step'`**（[`agent.ts:383`](../packages/core/agent-loop/src/agent.ts#L383)）。这对应第 5 章说的：

- 轮次开始时：领取**待处理的下一步输入 + 一条排队提示**
- 轮次中间的步骤：**只领取下一步输入**

### ② 提议一个步骤

```ts
while (true) {
  signal.throwIfAborted()
  const step = phase.step + 1
  const decision = await this.preStep(target, { turn, step })
  if (decision.kind === 'reject') {
    turnEnds = { kind: 'blocked' }
    return false
  }
  if (turnEnds && decision.messages.length === 0) break
  if (phase.step === 0 && decision.messages.length === 0) {
    turnEnds = { kind: 'completed' }
    return false
  }
  ...
```

三种"不花模型调用"的退出路径：

| 情况 | 结果 |
|---|---|
| `agent/pre-step` 返回 reject | `blocked`，轮次无步骤 |
| 首条消息被移除 / enter 被改写成空 | `completed`，轮次无步骤 |
| 已经有结论且收件箱空 | 直接 break |

第二和第三种的区别在于：**首轮为空时"打开了轮次边界但不花模型调用"**（[`agent.ts:341-342`](../packages/core/agent-loop/src/agent.ts#L341-L342) 的注释）。

### ③ 开步骤 + 工具结果恢复监听

```ts
this.session.append('step/start', { turn, step })
phase.step = step
const toolRecovery = new ToolCallRecovery()
const stopRecovery = this.ctx.on('session/event', (session, event) => {
  if (session === this.session) toolRecovery.observe(event)
})
```

**每开一个步骤就挂一个 `session/event` 监听器**，喂给 `ToolCallRecovery`。这是第 5 章 `ToolCallRecovery` 的运行时用法——它只保留"未回答的工具请求"，不保留事件历史。

### ④ 执行步骤

```ts
try {
  const stepEnd = await this.step(decision)
  if (turnEnds === null || turnEnds.kind !== 'max-tokens') turnEnds = stepEnd
} catch (error: unknown) {
  try {
    for (const event of toolRecovery.results()) {
      this.session.append('tool/result', event.data, { surfaceOp: 'append', ... })
    }
  } catch (recoveryError: unknown) {
    throw new AggregateError([error, recoveryError], 'Step failed and its pending tool results could not be recorded', { cause: error })
  }
  throw error
} finally {
  stopRecovery()
  this.session.append('step/end', { turn, step })
}
```

两个关键点：

**`max-tokens` 是粘性的**（[`agent.ts:355-356`](../packages/core/agent-loop/src/agent.ts#L355-L356)）：

```ts
// max-tokens is sticky: once any step hits the ceiling, later steps
// that complete normally must not downgrade the turn outcome.
```

**为什么**：如果第 3 步因为输出上限被截断，第 4 步正常完成，轮次结果**不应该**变成 `completed`——因为那次截断造成的损失还在。这是一个"降级不允许覆盖升级"的设计。

**失败步骤必须补齐未回答的工具结果**：`toolRecovery.results()` 会为未回答的工具调用生成错误结果（`TOOL_OUTCOME_UNKNOWN` / `TOOL_NOT_STARTED`，见第 5 章），然后才允许失败传播。理由（[`agent-loop/README.md:144`](../packages/core/agent-loop/README.md#L144)）：

> These results let **later requests use paired tool history** without automatically retrying uncertain operations.

**每个 `tool/call` 都必须有配对的 `tool/result`**，否则下一次请求的历史是畸形的——哪怕这一轮已经失败了。

### ⑤ 轮次停止检查

```ts
if (turnEnds && this.inbox.nextStep.length === 0) {
  await this.dispatch.serial('agent/turn-stopping', { turn, signal })
  signal.throwIfAborted()
}
if (turnEnds && this.inbox.nextStep.length === 0) break
target = 'next-step'
```

**`agent/turn-stopping` 只在前一步骤已有结论、且 next-step 收件箱为空时才跑**；跑完后**重新检查一次收件箱**——因为它可能刚刚塞了新数据（这正是它表达异议的方式）。

### ⑥ 失败与取消

```ts
} catch (error: unknown) {
  const cause = abortedCancelCause(signal)
  turnEnds = cause === undefined
    ? {
      kind: 'error',
      error: error instanceof LlmError
        ? error.failure
        : { message: errorChain(error), code: 'UNKNOWN' },
    }
    : { kind: 'aborted', reason: cause }
  try {
    this.inbox.returnClaims()
  } catch (returnError: unknown) {
    this.throwError(returnError)
  }
  if (cause !== undefined) throw error
  this.throwError(error)
} finally {
  try {
    this.session.append('turn/end', { turn, reason: turnEnds! })
  } catch (error: unknown) {
    this.throwError(error)
  }
}
```

三个要点：

1. **`abortedCancelCause` 只复制 `turn/end` 要记的字段**（[`agent.ts:85-108`](../packages/core/agent-loop/src/agent.ts#L85-L108)）。注释解释了原因：

   > The live reason stays the caller's object, and **Node's fetch assigns a `stack` onto it** that `Session.append` would either log or reject as data JSON cannot hold.

   ——`AbortSignal.reason` 会被 Node 的 fetch **挂上一个 `stack` 属性**（一个 Error 对象），而这是不可序列化的。所以记日志时必须**拷贝成干净的纯数据**。**这是一个非常隐蔽的坑**。

2. **失败也要结构化**：`LlmError` 保留它的 facts，其它任何错误被 `errorChain()` 拍平成文本并归到 `UNKNOWN` 码。

3. **失败时先把认领的消息还回队列**（`returnClaims()`），再记 `turn/end`。对应 [`agent-loop/README.md:140`](../packages/core/agent-loop/README.md#L140)：

   > If a turn ends before `step/start` because of a failure or a Stop that keeps the queue, the inbox **returns the entire claimed batch to the head of next-turn in claim order before the loop records `turn/end`**; the inbox decides from its own `clear()` and `claim()` calls, and the loop keeps no return state.

   **"the loop keeps no return state"** —— 这个决策由收件箱自己根据 `clear()` / `claim()` 的历史做出，loop 不维护额外状态。这是"单一真源"的一个漂亮应用。

### ⑦ 下一轮

```ts
if (!this.inbox.hasPending) return false
phase.abort = new AbortController()     // ← 新的取消信号
phase.wakeRequested = false
phase.step = 0
return true
```

**每个轮次换一个新的 `AbortController`**。注释点出原因：

> A fresh controller makes a latch set on the old one stale: the live driver claims the queue itself.

---

## 6.6 `step()`：重试循环与"取消什么都不提交"

这是全章最需要精确理解的一段。`step()` 是一个 `while (true)`——**它就是步骤内的重试循环**。

### 关键时序

[`agent.ts:431-461`](../packages/core/agent-loop/src/agent.ts#L431-L461)：

```ts
while (true) {
  const { config, preparedCall } = await this.prepareRequest(turn, step, decision.selection, signal)
  const currentContext = this.loopCtx.systemPrompt.refreshContext(assembly, {...})
  const sections = renderContextSections(currentContext)
  const context = this.runtimeContext.project(sections)
  signal.throwIfAborted()
  const startsRequestSeries = firstAttempt && decision.startsRequestSeries === true
  let contextAdmitted = false
  // A retry writes only the rebuild that an intervening compaction requires.
  for (const { message, intent } of assembly.systemUpdates(!firstAttempt)) {
    this.session.append('system/message', { turn, step, message }, intent)
  }
  if (firstAttempt) {
    for (const message of decision.messages) { ... this.session.append('user/message', message, { surfaceOp: 'append' }) }
  }
  ...
  const request = this.buildRequest(config, preparedCall, assembly.tools, { turn, step }, startsRequestSeries, signal)
```

**`prepareRequest` 内部包含 `agent/request` waterfall 和 `prepareCall()`——两个都是异步的。** 而 `system/message` 和 `user/message` 的提交在它们**之后**、且是**同步的**。

于是 [`agent/README.md:102`](../packages/core/agent/README.md#L102) 那句话有了精确含义：

> after assembly and `step/start`, the deprecated `agent/request` hook adjusts controls..., and `prepareCall()` binds the adapter **before** the loop commits the system prompt and user batch. **Cancellation during either async phase commits neither.**

**「两个异步阶段中的任何一个被取消，系统提示词和用户消息都不会提交」** —— 这是"取消不留半成品"的实现方式：把不可回滚的写操作放在所有可能失败的异步操作之后，并保持同步。

### 重试保留什么、不重复什么

[`agent-loop/README.md:124`](../packages/core/agent-loop/README.md#L124)：

> **Retries reuse committed history without capturing tools again or repeating assembly, `agent/pre-step`, or user admission.** After a logged compaction summary, the next attempt, including a retry, appends the rebuild that `systemUpdates()` returns from the same captured sections.

即重试时：

| 重复吗 | 项目 |
|---|---|
| ❌ | 工具捕获（`ToolStep.capture`） |
| ❌ | 系统提示词组装 |
| ❌ | `agent/pre-step` waterfall |
| ❌ | 用户消息准入 |
| ✅ | `prepareRequest`（重新绑定适配器） |
| ✅ | `systemUpdates(!firstAttempt)`（只写压缩必需的**重建**） |

`assembly.systemUpdates(!firstAttempt)` 的参数叫 `rebuild`——重试时只写"中间发生了压缩所以必须重建"的那部分。这就是为什么第一次尝试和重试传的布尔值不同。

### 流式执行与三种结算

[`agent.ts:470-522`](../packages/core/agent-loop/src/agent.ts#L470-L522)。`live` 是 `AssistantStreamAttempt`，它同时做两件事：**发实时帧**和**累积紧凑流**。

捕获异常时的分支：

```ts
} catch (error: unknown) {
  if (!started) throw error          // ← 还没开始发帧，直接抛，不结算
  try {
    if (signal.aborted) {
      const content = live.interruptedBlocks()
      if (content.length > 0) {
        live.settle('assistant/message', () => this.session.append('assistant/message', {
          turn, step, message: createAssistantMessage({ content, source: {...} }),
          interrupted: true,
          ...live.usage === undefined ? {} : { usage: live.usage },
          stream: live.stream,
        }, { surfaceOp: 'append' }).seq)
      } else {
        live.settle('assistant/attempt', () => this.session.append('assistant/attempt', { turn, step, stream: live.stream }).seq)
      }
    } else {
      live.settle('assistant/attempt', () => this.session.append('assistant/attempt', { turn, step, stream: live.stream }).seq)
    }
  } catch (settlementError: unknown) {
    throw new AggregateError([error, settlementError], 'Assistant stream failed and its durable settlement was rejected', { cause: error })
  }
  throw error
}
```

这正是第 5 章 §5.8 那张表的实现：

| 情况 | 写什么 |
|---|---|
| **没开始过**（`!started`） | 什么都不写——没有流可记 |
| 取消 **且有**可见前缀 | `assistant/message` + `interrupted: true`（第 4 章的 `interruptedBlocks()`） |
| 取消但**没有**可见内容 | `assistant/attempt` |
| 非取消的错误 | `assistant/attempt` |

注意 `live.settle(...)` 接收的是一个**闭包**——它保证"发 committed end 帧"发生在**日志 append 之后**（[`agent.ts:462-469`](../packages/core/agent-loop/src/agent.ts#L462-L469) 构造时传入的 publish 回调，配合 [`runtime-types.ts:180-186`](../packages/core/agent/src/runtime-types.ts#L180-L186) 的 `outcome.committed.seq`）。

### 一个容易被忽略的时序事实：实时帧不跑在持久化前面

[`agent-loop/README.md:124`](../packages/core/agent-loop/README.md#L124) 里有一句很容易读漏的话：

> Each model attempt emits one process-local `start`, emits every `chunk` **only after the matching durable assistant-frame settlement**, and emits exactly one terminal `end`; final assembly or message-append failure settles it as **`aborted`**, while **`committed` follows the durable `assistant/message`**.

**实时 `chunk` 帧是在对应的持久结算**之后**才发出的。** 也就是说 UI 看到的流，永远不会领先于日志里已经落下的内容。

同一段还给了 `interrupted: true` 的一个更实用的理由：

> a cancelled stream appends an `interrupted: true` anchor with the delivered prefix **so the next request contains what the user saw**.

即：中断时必须把已经**展示给用户**的文本前缀写进历史——否则用户看到了、模型却不知道，下一轮请求就会出现"用户和模型对同一段对话的记忆不一致"。

### 终止帧与重试入口

[`agent.ts:523-546`](../packages/core/agent-loop/src/agent.ts#L523-L546)：

```ts
const finish = live.finish
if (finish.kind === 'error' || finish.kind === 'aborted') {
  live.settle('assistant/attempt', () => this.session.append('assistant/attempt', { turn, step, stream: live.stream }).seq)
  const action = await this.dispatch.waterfall(
    'agent/request-error', { turn, step, provider: request.provider, failure: finish.failure, retryPolicy: preparedCall?.retryPolicy, signal },
    () => Promise.resolve<RequestErrorAction>(undefined),
  )
  signal.throwIfAborted()
  if (action?.kind !== 'retry') {
    throw LlmError.fromFailure(finish.failure)
  }
  continue        // ← 回到 while(true) 顶部，重试
}
```

**先记 `assistant/attempt`，再问 `agent/request-error`。** 顺序很重要：无论重试与否，这次失败的尝试都留下了持久记录。

`continue` 回到循环顶部 → 重新 `prepareRequest` → 重新走准入路径（但 `firstAttempt` 已是 false）。

### 成功路径与工具执行

[`agent.ts:548-590`](../packages/core/agent-loop/src/agent.ts#L548-L590)：

```ts
const message = createAssistantMessage({ content: live.blocks(), source: {...} })
live.settle('assistant/message', () => this.session.append('assistant/message', {
  turn, step, message,
  ...live.usage === undefined ? {} : { usage: live.usage },
  stream: live.stream,
}, { surfaceOp: 'append' }).seq)
if (finish.kind === 'max-tokens') return { kind: 'max-tokens' }

const toolCalls = message.content.filter(block => block.type === 'tool-call')
if (toolCalls.length === 0) return { kind: 'completed' }
const maxParallelToolCalls = this.loopCtx.agentLoop.config.maxParallelToolCalls.get()
try {
  const result = await this.loopCtx.tools.execute({
    calls: toolCalls, signal, agent: this, log: { turn, step },
    maxParallelToolCalls, toolStep: decision.toolStep,
  })
  for (const context of result.additionalContexts) {
    this.inbox.splice('next-step', this.inbox.nextStep.length, 0, [context])
  }
  return result.concluded ? { kind: 'completed' } : null
} catch (error: unknown) {
  if (!(error instanceof ToolBatchExecutionError)) throw error
  for (const context of error.partial.additionalContexts) {
    this.inbox.splice('next-step', this.inbox.nextStep.length, 0, [context])
  }
  throw error.cause
}
```

三个返回值决定**这一轮接下来怎么走**：

| 返回值 | 含义 |
|---|---|
| `{ kind: 'max-tokens' }` | 到输出上限了 |
| `{ kind: 'completed' }` | 无工具调用，或工具说 `concluded` |
| **`null`** | **模型欠着后续工作 → 再跑一个步骤** |

**"轮次何时结束"的两个决定点**：

1. **`agent/turn-stopping`（serial）**——第 5 章/本节 §6.5 讲的"通过往收件箱塞数据表达异议"。
2. **工具结果的 `concludesTurn`**——`result.concluded`（[`runtime-types.ts:406-411`](../packages/core/agent/src/runtime-types.ts#L406-L411)）：

   > The inverse control (stop a tool loop early) is **data too**: a tool result carrying `concludesTurn` ends the turn at its step.

**两者都是数据驱动的，不是顺序驱动的。** 这是这个 loop 的一个重要性质：**相同的数据必然得到相同的结果，无论插件以什么顺序注册**。

注意 `ToolBatchExecutionError` 的处理：即使批量工具执行失败了，**已经产生的 `additionalContexts` 仍然会被排进收件箱**（[`agent.ts:582-584`](../packages/core/agent-loop/src/agent.ts#L582-L584)），然后才抛出真正的原因。部分成功的信息不丢。

---

## 6.7 取消：三个层次

### `cancel(cause, options)`

[`runtime-types.ts:205-213`](../packages/core/agent/src/runtime-types.ts#L205-L213)：

> Clear queued and steering work — **unless `keepInbox`** — and abort the active turn or between-turn task. **The first cause wins for that activity.** With no active activity, cancellation is a no-op and **does not arm later work**.

四条语义：

1. 默认**清空队列**（steering 和 pending）。
2. `keepInbox: true` 保留待处理工作——**活动轮次照样中止，但未开始的工作活到后续轮次**，且**不记取消性的收件箱 splice**。
3. **首个原因获胜**——同一活动上的后续取消不覆盖原因。
4. **空闲时取消是 no-op，且不会"预支"给未来的工作**。

第 4 条很重要：取消不是"下一个轮次也不要跑"的意思。

### 取消时的未派发工具调用

[`agent-loop/README.md:134`](../packages/core/agent-loop/README.md#L134)：

> **Undispatched model tool calls after cancellation receive synthetic `tool/call` plus `ABORTED_BEFORE_DISPATCH` result pairs.**

因为第 5 章的规则要求"每个 `tool/call` 必须有配对结果"，所以被取消但**从未派发**的调用也要补一对合成记录。

### 失败步骤的未回答调用

[`agent-loop/README.md:144`](../packages/core/agent-loop/README.md#L144)：

> A recorded `tool/call` without a committed result receives `TOOL_OUTCOME_UNKNOWN`; a request **without a call record** receives `TOOL_NOT_STARTED`.

| 情况 | 补的结果码 |
|---|---|
| 有 `tool/call` 记录但没有结果 | `TOOL_OUTCOME_UNKNOWN` |
| 连 `tool/call` 记录都没有 | `TOOL_NOT_STARTED` |

**区分这两种情况的理由是安全**：前者表示"可能已经执行了"，后者表示"确定没开始"。**不确定的操作不应该被自动重试。**

---

## 6.8 Inbox：用日志持久化队列

收件箱不是内存结构，而是**从日志折叠出来的投影**。两个事件（[`types.ts:103-122`](../packages/core/agent/src/types.ts#L103-L122)）：

```ts
'agent/inbox/spliced': {
  target: InboxTarget          // 'next-turn' | 'next-step'
  start: number
  removedCount?: number
  inserted: UserMessage[]
  outcome?: 'canceled'
}
'model/selection': ModelSelection
```

**每一次队列变更都被记成一条 splice**，所以队列在重启后可重建。

### 实时通知是刻意"最小"的

[`agent/README.md:108`](../packages/core/agent/README.md#L108)：

> Live notifications are **deliberately per-message and minimal**: `agent/inbox/inserted { message }`, `agent/inbox/claimed { message, turn }`, and `agent/inbox/discarded { message }`.

**三个事件，每次一条消息**，不广播整个队列状态。UI 通过这三个事件增量更新，冷启动时读投影。

### 读投影而不是读事件

[`agent-loop/README.md:138`](../packages/core/agent-loop/README.md#L138)：

> The `inbox` projection derives queues and claims from the **same splices**. The Host checkpoint stores the queues and claims for unopened steps. Those claims come from the current turn or **from the most recent closed turn if it ended as interrupted**.

**崩溃恢复的关键**：如果最后一个轮次以 `interrupted` 结束，那么它的认领（claims）会被恢复——因为那些消息"已经离开队列但从未被处理"。

### 返回认领的规则

[`agent-loop/README.md:140`](../packages/core/agent-loop/README.md#L140) 还有一条：

> When a Session resumes after an interrupted turn, the inbox restores claims for an unopened step **before `agent/created`**; a fork **keeps its parent's queue but never restores a claim the parent's turn left unopened**.

**fork 复制队列但丢弃未开启步骤的认领**——因为子会话不应该继承父会话"半途被中断的这一步"。

---

## 6.9 两个横切机制

### initiator scope：不用传参就能定位 agent

[`agent/README.md:98`](../packages/core/agent/README.md#L98)：

> The second idea is the **initiator scope**: an `AsyncLocalStorage` chain that carries the exact live `Agent` through the asynchronous driver work it starts, so **helpers below a driver can attribute their work without forwarding the agent through every call**.

每个 driver 的完整生命周期都跑在 `ctx.agents.withInitiator(agent, ...)` 里。`withoutInitiator()` 用于隐藏它（比如共享定时器）。

但有一条硬边界（[`agent/README.md:134`](../packages/core/agent/README.md#L134)）：

> The boundary is **process-local attribution only** — ambient presence is **neither liveness proof nor authorization**, and **explicit identity stays authoritative** at worker, process, persistence, and wire boundaries.

**它是"归因"，不是"授权"。** 跨进程/持久化/wire 边界时必须用显式身份。

### AgentHandle 是一个 capability

[`agent/README.md:138`](../packages/core/agent/README.md#L138)：

> The `AgentHandle` disposer is a **capability**: among consumers, **only its holder can tear the agent down**. The registered factory provider is a structural co-owner... `ctx.agents.get(id)` still returns a **bare `Agent`** — the handle is exposed only to the consumer that created it.

**拿到 `ctx.agents.get(id)` 只能读到 agent，不能销毁它。** 只有创建者拿到的 handle 才能销毁。这是一个用类型/API 形状表达的权限模型，比运行时检查更难绕过。

---

## 6.10 扩展点与定制指引

| 你想做的事 | 用哪个 | 注意 |
|---|---|---|
| 拒绝或改写进入步骤的消息 | `agent/pre-step`（waterfall） | 必须调 `next()`；`{ ...decision, messages }` 保留 `startsRequestSeries` |
| 换模型 / 推理强度 | **`agent.model.select()`**（步骤准备前） | 不要用已废弃的 `agent/request` |
| 换输出上限 | `AgentOptions.maxTokens` | 同上 |
| 实现重试 | `agent/request-error`（waterfall） | 返回 `{ kind: 'retry' }` 且**不调 `next()`** |
| 在轮次即将结束时塞新工作 | `agent/turn-stopping`（serial）里 `agent.steer(...)` | 不要试图用返回值否决 |
| 提前结束工具循环 | 让工具结果带 `concludesTurn` | **数据驱动，不是顺序驱动** |
| 观察实时流 | `agent/assistant-stream` | 瞬态数据；持久结算在日志里 |
| 拿可回放的 transcript | **`session/event`** | 不要用 `agent/*` |
| 给某个 agent 加专属注册 | `agent.ctx` | 作用域绑定生命周期 |
| 替换整个 loop | 实现 `Agent`、注册新 `AgentFactory` | 消费者只依赖 `dsh-agent`，无需改动 |

---

## 6.11 本章自检

1. 为什么消费者依赖 `dsh-agent` 而不是 `dsh-agent-loop`？这样做的收益是什么？
2. `followup` / `steer` / `inject` / `send` 四者的差别？哪个不唤醒驱动器？
3. 什么时候该用 `session/event`，什么时候该用 `agent/*`？
4. `agent/created` 是 `serial` 还是 `emit`？为什么不能在它的监听器里 `await agent.whenIdle()`？
5. `agent/turn-stopping` 为什么不设计成 waterfall？它如何表达"不同意轮次结束"？
6. 「取消在两个异步阶段中的任何一个都不提交」——这两个阶段是什么？提交为什么必须放在它们之后？
7. 重试会重复哪些步骤、不重复哪些步骤？为什么用户准入不能重复？
8. `max-tokens` 为什么是"粘性"的？不粘会怎样？
9. `step()` 返回 `null` 意味着什么？谁决定这一轮是否继续？
10. 工具批量执行失败时，`additionalContexts` 会被丢弃吗？
11. `TOOL_OUTCOME_UNKNOWN` 和 `TOOL_NOT_STARTED` 的区别？为什么这个区分对安全重要？
12. 为什么 `turn/end` 记录取消原因时要**拷贝**而不是直接用 `AbortSignal.reason`？
13. `returnClaims()` 为什么由收件箱自己决定，而不是 loop 维护状态？
14. 空闲时调用 `cancel()` 会怎样？这符合直觉吗？
15. `AgentHandle` 的"capability"设计挡住了什么？

---

## 下一章

第 7 章讲**工具系统**——模型能做的所有事情都从这里出去。你会看到 `ToolDefinition` 的完整字段、schema DSL 怎么写、**作用域注册表**（shadowing / restriction / 按 agent 定制工具集）、`tools/*` 执行流水线的三个 waterfall 关卡，以及工具结果如何携带 UI 呈现信息。
