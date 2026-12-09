# 第 5 章 Session：仅追加事件日志与模型历史投影

> 对应代码：[`packages/core/session/src/`](../packages/core/session/src/)（2358 行）· [`packages/core/session-store/src/`](../packages/core/session-store/src/)（1773 行）
> 官方参考：[`packages/core/session/README.md`](../packages/core/session/README.md) · [`docs/subsystems/session.zh.md`](../docs/subsystems/session.zh.md) · 决策记录：[`2026-06-18-session-surface.md`](../.agents/notes/implemented/architecture/2026-06-18-session-surface.md)

## 本章目标

DSH 的会话不是"一个消息数组"，而是**一个仅追加的事件日志 + 一套把日志投影成模型历史的规则**。读完本章你能回答：

1. 「Model-visible ⟺ logged」这条不变式在代码里是怎么强制的？
2. 核心只有 **14 个事件类型**，为什么这么少？
3. **Surface** 是什么？为什么压缩（compaction）不能直接改历史，必须走 `surfaceOp`？
4. `append` 和 `{ op: 'replace', startSeq, endSeq }` 的语义区别？为什么 replace 必须列出被遮蔽的节点？
5. `ignorable` 标记为什么**默认是"必须理解"**？这样设计吃亏在哪、换来什么？
6. `TurnEndReason` 的七种取值里，哪两种**从不实时发出**？为什么需要它们？
7. `deriveMessages()` 的缓存是怎么失效的？

---

## 5.1 核心不变式

[`AGENTS.md`](../AGENTS.md#conventions) 里的一句话，是整个会话系统存在的理由：

> **Model-visible ⟺ logged**: anything that reaches a model request must be reconstructable from the session log; a new model-visible input requires a session event.

翻译成工程约束：**每个模型请求都必须能从日志重建。** 由此推出：

- 新增任何"模型能看见"的输入 → **必须新增一个 session 事件**，不能只在内存里拼。
- 日志是**唯一真源**（source of truth），UI、transcript、fork、遥测、持久化全部从中派生。
- 因此日志必须**只追加**——历史一旦写错，重建就不可信。

[`packages/core/session/README.md:168`](../packages/core/session/README.md#L168) 补充了包的边界设计：

> The package contains the definitions that every writer and reader of a Session log shares, and **no object that owns a log**. ... The package **never imports the Session Store**, at run time or in a type position, so a consumer of these definitions does not load the implementation of the store.

这就是**接口和实现分两个包**的原因（[`interface Session`](../packages/core/session/src/session.ts) 在 `dsh-session`，实现在 `dsh-session-store`）。好处是：只想读事件类型定义的插件，不需要把整个 store 实现加载进来。

---

## 5.2 十四条核心事件

[`types.ts:274-420`](../packages/core/session/src/types.ts#L274-L420) 的 `SessionEventMap` 核心只有 **14 个成员**：

| 分类 | 事件 | 关键语义 |
|---|---|---|
| **轮次边界** | `turn/start` | 在 loop 领取排队输入**之前**打开轮次 |
| | `turn/end` | 带 `TurnEndReason` 关闭；**loop 在轮次边界不 await flush** |
| **步骤边界** | `step/start` / `step/end` | 一次模型调用 + 它引发的工具执行 |
| **模型可见消息** | `user/message` | 直接人类提示 / `agent.inject()` 注入 / goal 续行轮 |
| | `developer/message` | 增量会话变更（工具增减） |
| | `system/message` | 系统指令与通告；**首次组装就占据节点 0，即使内容为空** |
| | `assistant/message` | 组装好的助手消息 + **精确的紧凑流** + `usage` |
| | `tool/result` | 工具结果 + 可选失败身份 + 可选 `meta` |
| **尝试记录** | `assistant/attempt` | 到达终态但**没有产生模型可见消息**的尝试 |
| **工具调用** | `tool/call` | 模型请求一次工具调用，`arguments` 是**未解析的原始 JSON** |
| **请求状态** | `request/header` | 下一次请求的完整头部快照（log-only） |
| | `request/context` | 路由元数据（log-only） |
| **生命周期** | `session/end-seed` | 分隔继承来的历史与后续本会话的工作 |

而**本 build 实际的完整词汇表有 66 个**（[`known-event-types.ts`](../packages/core/session/src/known-event-types.ts)）：其余 52 条是插件通过声明合并加进来的——`compaction/*`、`goal/change`、`approval/*`、`image/offload`、`llm/retry`、`schedule/change`、`session/title`……

**核心只保留"任何 agent 都需要"的事件**，这是很克制的设计。

### 几个注释里藏着的契约

**`turn/end`**（[`types.ts:282-290`](../packages/core/session/src/types.ts#L282-L290)）：

> The loop **does not await a flush at turn boundaries**: `dsh-session-checkpoint-policy` owns the per-request durability checkpoint, and consumers that read storage after `whenIdle()` flush themselves.

即：**轮次边界不是持久化屏障**。持久化的时机由单独的策略包拥有——这是一个刻意解耦，避免把"逻辑轮次"和"物理落盘"绑死。

**`system/message`**（[`types.ts:311-321`](../packages/core/session/src/types.ts#L311-L321)）：

> The first accepted assembly **reserves node 0, even with empty content**. ... **Empty active text withdraws its instructions while preserving the source.** ... **Empty system nodes remain in the surface but produce no model message.**

三条都很微妙：空内容节点**保留位置但不产生消息**。这保证了后续的 `replace` 范围引用稳定——节点身份不会因为内容为空而消失。

**`tool/result` 的 `meta`**（[`types.ts:354-366`](../packages/core/session/src/types.ts#L354-L366)）：

> `meta` is **opaque to the core** (the producing tool owns its shape and reads it back in `presentResult`) but **MUST be JSON-serializable**: `Session.append` runtime-validates all event data with `isJsonValue`, so a **non-serializable `meta` is rejected at the source**, and the durable log reproduces the identical card on replay.

这条把"运行时验证"和"产品效果"连起来了：因为 `meta` 必须可序列化，所以**重放时 UI 卡片能一模一样地重建**。第 7 章讲工具呈现时会回到这里。

---

## 5.3 "仅追加"的物理含义

### 序号连续不变式

[`session.ts:116-117`](../packages/core/session/src/session.ts#L116-L117)：

> The next event's sequence number — **always the log length** (the `seq = log.length` contiguity contract).

序号不是自增计数器，而是**数组长度**。这意味着：

- 序号天然连续，中间不能有洞。
- `seq` 直接就是日志数组的下标——所以 [`session-store/src/index.ts:571`](../packages/core/session-store/src/index.ts#L571) 可以写 `this.log[seq]!` 并注明「Surface sequences are built from this.log — seq is always a valid index **by construction**」。

### 单次 append 的契约

[`session.ts:133-173`](../packages/core/session/src/session.ts#L133-L173) 的单事件 `append` JSDoc 信息量极大，挑几条：

> The hot path **never blocks on I/O** — persistence plugins buffer asynchronously.
>
> Once the event enters the log, **the append is committed**: observer failures are **logged and contained per listener**, so they do not change the return value or prevent later listeners from observing the same accepted event.
>
> @throws ... if `data` or surface metadata is **not losslessly JSON-serializable** (BigInt, function, symbol, undefined, negative zero, non-finite number, circular reference, sparse array, or an exotic object such as Map/Set/Date/class instance)
>
> **One iterative pass reads, validates, and copies each nested value once**, so a **stateful getter cannot supply one value to validation and another to storage**.
>
> The event log is the durable source of truth, so **a bad event fails at the append site rather than later during a backend flush**.

最后一条是核心取舍：**验证成本前置**。在 append 点拒绝坏事件，而不是等几个小时后的 flush 才发现——那时已经无法定位是谁写的了。

"stateful getter"那条是防御性编程的好例子：一个对象如果 `get x()` 每次返回不同值，朴素实现会在校验时读一次、存储时再读一次，于是**存进去的东西和校验通过的东西不是同一个**。

### 批量 append 的原子性

[`session.ts:122-131`](../packages/core/session/src/session.ts#L122-L131)：

> Append consecutive events together after **validating every candidate** and dispatch. Observers read the **complete committed log** and final message surface.

多事件 append 是"全验证 → 全提交 → 再广播"，所以 observer 看到的永远是完整的一批，不会看到中间态。

---

## 5.4 Surface：唯一的派生路径

**这是本章最重要的机制。**

### 问题：在 surface 之前，历史改写是"顺序敏感的监听器"

[`.agents/notes/implemented/architecture/2026-06-18-session-surface.md:9`](../.agents/notes/implemented/architecture/2026-06-18-session-surface.md#L9) 记录了动机：

> The event log is authoritative, but history manipulation had no durable shared mechanism. Without one, plugins such as compaction would **rewrite derived requests through order-sensitive listeners** without recording which events each replacement used. **Every new history manipulation would also require changes to `deriveMessages()`**.

三个痛点：**监听器顺序脆弱**、**改动无法持久记录**、**每加一种历史操纵就要改核心**。

### 解法：把"历史怎么摆"变成日志里的一条标记

[`types.ts:441-470`](../packages/core/session/src/types.ts#L441-L470)：

```ts
export type SurfaceOp =
  | 'append'
  | { op: 'replace'; startSeq: SessionSeq; endSeq: SessionSeq }
```

- **`'append'`** —— 加到尾巴。用户/助手/工具消息的正常路径。
- **`{ op: 'replace', startSeq, endSeq }`** —— 用这个节点**替换**从 `startSeq` 到 `endSeq`（含两端）的 surface 节点。用于压缩；**任何**做 surface 替换的生产者都可以用。

而 `SurfaceIntent` 把"哪个事件类型必须带什么"编码进类型（[`types.ts:462-470`](../packages/core/session/src/types.ts#L462-L470)）：

```ts
export type SurfaceIntent<T extends SurfaceEventType = SurfaceEventType> = {
  surfaceOp: SurfaceOp
} & (T extends 'assistant/message' ? {
  /** Assistant messages embed their provider stream instead of citing source events. */
  sourceEventSeqs?: never
} : {
  /** Complete non-empty set of known earlier source-event seqs. */
  sourceEventSeqs?: SessionSeq[]
})
```

**只有 5 种事件能进 surface**（[`types.ts:431-436`](../packages/core/session/src/types.ts#L431-L436)）：`system/message`、`developer/message`、`user/message`、`assistant/message`、`tool/result`。

其余 9 种（轮次/步骤边界、`assistant/attempt`、`request/*`、`session/end-seed`）是 **log-only**：它们进日志，但**不产生模型消息**。`SessionEvent` 的条件类型（[`types.ts:509-512`](../packages/core/session/src/types.ts#L509-L512)）在编译期就禁止它们携带 surface 元数据。

### 为什么 replace 必须列出被遮蔽的节点

[`surface.ts:317-352`](../packages/core/session/src/surface.ts#L317-L352) 的 `assertSourceEventReferences`：

```ts
const missing = shadowedSeqs.filter(seq => !sources.has(seq))
if (missing.length > 0) {
  throw new Error(`surface replace: sourceEventSeqs must include every shadowed surface node; missing ${missing.join(', ')}`)
}
```

**替换操作必须声明它吃掉了哪些节点。** 意义有两条：

1. **可审计**：事后能回答"这个替换把什么挤掉了"。
2. **可校验**：声明范围和实际被遮蔽的节点必须一致，否则报错。

同一个函数还检查了引用只能是**更早**的事件（[`surface.ts:344-346`](../packages/core/session/src/surface.ts#L344-L346)）：

```ts
if (nonEarlierSource !== undefined) {
  throw new Error(`sourceEventSeqs must reference earlier events: ${nonEarlierSource} >= current seq ${event.seq}`)
}
```

以及 `assistant/message` **禁止**携带 `sourceEventSeqs`（[`surface.ts:322-324`](../packages/core/session/src/surface.ts#L322-L324)）——因为它嵌入的是自己的 provider stream，引用关系是另一套。

### fold：从存储日志重建 surface

[`session-store/src/surface.ts:278-293`](../packages/core/session-store/src/surface.ts#L278-L293)：

```ts
export function foldSurface(events: readonly SessionEvent[], projections: readonly SessionMessageProjection[] = []): SurfaceFoldResult {
  const state = createFoldState()
  const replacements: SurfaceFoldReplacement[] = []
  for (const [index, event] of events.entries()) {
    const replacement = applySurfaceEvent(state, event, SessionSeq(index), events, SessionLogOffset(0), projections)
    if (replacement !== undefined) replacements.push(replacement)
  }
  return { nodes: [...state.nodes], replacements, projectedMessages: new Map(state.projectedMessages) }
}
```

**一次线性遍历，就重建出模型可见顺序。** 返回三样东西：

- `nodes` —— 当前的 surface 节点 seq 数组（**模型可见顺序**）
- `replacements` —— 替换历史（谁替换了谁）
- `projectedMessages` —— 纯插件投影后的消息（`ReadonlyMap<SessionSeq, Message>`）

### 运行时：SurfaceManager 与两代计数器

[`session-store/src/surface.ts:296-370`](../packages/core/session-store/src/surface.ts#L296-L370)。两个单调计数器（[`surface.ts:252-261`](../packages/core/session/src/surface.ts#L252-L261)）：

| 计数器 | 含义 |
|---|---|
| `replaceGeneration` | 已提交的**位置替换**次数 |
| `contentGeneration` | 已提交的替换 + **插件拥有的消息改动**次数 |

`contentGeneration` 比 `replaceGeneration` 多算一类，因为它还要覆盖 `SessionMessageProjection`（[`surface.ts:35-47`](../packages/core/session/src/surface.ts#L35-L47)）——插件可以注册一个纯函数，在**不改节点身份**的前提下改变某个消息的内容。这就是"修改现有消息内容的插件注册纯消息投影"（[`docs/architecture.zh.md:136`](../docs/architecture.zh.md#L136)）。

`prepareBatch`（[`surface.ts:337-370`](../packages/core/session-store/src/surface.ts#L337-L370)）还做了一个优化：如果整批都是纯 append 且没有插件投影参与，就走**共享状态**的快速路径；否则在**隔离的 fold 状态**上先算一遍，全部成功后再一次性 adopt。**这就是"批量 append 原子性"在 surface 层的实现。**

### `deriveMessages()` 的缓存靠代际失效

[`session-store/src/index.ts:551-579`](../packages/core/session-store/src/index.ts#L551-L579)：

```ts
/** The derived-message cache: frozen projections, extended per unseen node. */
private derived: Message[] = []
/** Surface position (nodes projected) the cache has reached. */
private derivedNodes = 0
/** {@link SurfaceManager.contentGeneration} the cache was built under. */
private derivedGeneration = 0

deriveMessages(): Message[] {
  const surface = this.surface
  const nodes = surface.nodes
  const generation = surface.contentGeneration
  if (generation !== this.derivedGeneration) {     // ← 代际变了就整体重来
    this.derived = []
    this.derivedNodes = 0
    this.derivedGeneration = generation
  }
  for (const seq of nodes.slice(this.derivedNodes)) {
    const msg = this.deriveEventMessage(this.log[seq]!)
    if (msg) this.derived.push(msg)
  }
  this.derivedNodes = nodes.length
  return [...this.derived]                          // ← 每次返回新数组
}
```

两条规则：

- **纯尾部增长（`append`）**：只投影 `nodes.slice(derivedNodes)` 的新节点，**O(新增节点)**。
- **一旦发生替换或插件消息投影**（`contentGeneration` 前进）：**整个缓存作废重建**。因为 replace 会删除中间的节点，增量维护一个被"抠掉一段"的数组得不偿失。

还有两个细节对应 `Session.deriveMessages()` 的 JSDoc（[`session.ts:215-222`](../packages/core/session/src/session.ts#L215-L222)）：

> The returned array is a **fresh snapshot per call** (later appends never grow an array a caller already holds); the `Message` objects in it are **SHARED and deep-frozen**.

即：**数组是新的，元素是共享且深冻结的**。调用方拿到的数组不会被后续 append 撑大；而因为 `Message` 深冻结，也不可能通过它反向改到日志。

---

## 5.5 `deriveEventMessage`：投影规则

[`surface.ts:120-152`](../packages/core/session/src/surface.ts#L120-L152)，规则短得惊人：

```ts
export function deriveEventMessage(event: SessionEvent, projectedMessages?: ReadonlyMap<SessionSeq, Message>): Message | null {
  const projected = projectedMessages?.get(event.seq)
  if (projected !== undefined) return projected           // ① 插件投影优先
  // Intentionally non-exhaustive: only message-producing events derive
  // history; turn/step boundaries, failed attempts, and errors are trace/replay data.
  switch (event.type) {
    case 'user/message': {
      return event.data                                      // ② 原样用
    }
    case 'system/message':
    case 'developer/message':
    case 'assistant/message': {
      if (event.data.message.content.length === 0) return null   // ③ 空内容 → 无消息
      return event.data.message
    }
    case 'tool/result': {
      return event.data.message
    }
    default:
      // A non-surface event (boundary, attempt, log-only record) projects to
      // no message. Merge-extensible union: no assertNever here.
      return null
  }
}
```

三点：

1. **插件投影优先**。这是 `contentGeneration` 缓存失效的触发源。
2. **空内容节点投影为 `null`**，但（如前所述）它**仍然占据 surface 位置**。所以"位置"和"是否产生消息"是两件事。
3. **`default: return null` 而不是 `assertNever`** —— 因为这是 merge-extensible union，插件可以加事件类型，核心必须容忍。

注释（[`surface.ts:126-128`](../packages/core/session/src/surface.ts#L126-L128)）明确说这些是 **trace/replay data**：轮次/步骤边界、失败的尝试、错误。

### 一个重要的区分：surface 不是 transcript

[`surface.ts:78-93`](../packages/core/session/src/surface.ts#L78-L93) 的 `isAppendSurfaceEvent` 注释：

> The model-visible surface **deliberately shadows replaced ranges**, so it is **the wrong source for a human transcript** — a landed replacement would **erase conversation the user already saw**. **Append-origin events are that transcript's durable source material**; replacement copies stay model-only.

**这一条极重要**：压缩会替换掉旧节点，模型看不到它们了。但**用户已经看过这些对话**，如果 UI 用 surface 渲染，压缩一发生用户的历史就消失了。

所以有两个视图：

| 视图 | 数据源 | 谁用 |
|---|---|---|
| **模型历史** | surface（含 replace 遮蔽） | 发给 provider 的 `messages` |
| **人类 transcript** | append-origin 事件 | 聊天界面 |

---

## 5.6 `ignorable`：默认要求，宁可过度拒绝

[`types.ts:498-508`](../packages/core/session/src/types.ts#L498-L508)：

```ts
/**
 * Marks an event a reader may safely skip when it does not recognize `type`.
 * **Absent means required**: a reader meeting an unrecognized type without this
 * marker MUST refuse to reconstruct the session instead of silently dropping the
 * event, because an unrecognized required event may change how the rest of the
 * log is interpreted. ... **defaulting to required means a forgotten marker
 * over-refuses (an inconvenience) rather than silently resuming a gutted session.**
 */
ignorable?: true
```

**默认是"必须理解"**，理由写在最后一句——这是典型的"失败方向选择"：

| 选择 | 忘了标记的后果 |
|---|---|
| 默认 ignorable | **静默**跳过一个可能影响全局解读的事件 → 重建出一个残缺但看起来正常的会话 |
| 默认 required（DSH 的选择） | 拒绝打开 → 用户看到明确报错 |

`KNOWN_SESSION_EVENT_TYPES`（[`known-event-types.ts`](../packages/core/session/src/known-event-types.ts)）是配套的：本 build 认识的 66 个类型。遇到集合外的类型且没有 `ignorable`，读取路径**拒绝**。

同一个文件的注释还解释了**为什么不用"事件名注册表"**：

> event-name registration was rejected because it **does not classify omission safety** and would make **reads composition-dependent**.

即：知道事件名 ≠ 知道"跳过它是否安全"；而且注册表方案会让"能不能读这个会话"取决于你装了哪些插件——那太脆弱了。

---

## 5.7 `TurnEndReason`：七种，其中两种从不实时发出

[`types.ts:193-222`](../packages/core/session/src/types.ts#L193-L222)：

| 取值 | 是谁写的 |
|---|---|
| `completed` | loop |
| `aborted`（带 `reason`） | loop |
| `blocked` | loop |
| `error`（带结构化 `LlmFailure`） | loop |
| `max-tokens` | loop |
| **`interrupted`** | **agent-loop resume / session-query 冷读时补写** ← 从不实时 |
| **`forked`** | **fork seed 构造时补写** ← 从不实时 |

两个"从不实时"的标记承载了**事后修复**的语义。

**`interrupted`**（[`types.ts:208-214`](../packages/core/session/src/types.ts#L208-L214)）：

> A **crash-orphaned turn** was closed after the fact: agent-loop resume appends this closer for a stored log whose last turn never ended, and session-query **synthesizes it on cold reads**. The loop never emits this marker live, and **the events recorded before the crash remain intact**.

**`forked`**（[`types.ts:215-221`](../packages/core/session/src/types.ts#L215-L221)）：

> Fork-seed construction closed a turn that **was still open at the fork boundary** in the source session. Only fork seeds carry this marker.

**设计要点：修复是"追加一个收尾事件"，而不是"改写历史"。** 崩溃前记录的事件原样保留——这直接由"仅追加"不变式保障。

`aborted` 的 `reason` 类型也值得看一眼（[`types.ts:180-188`](../packages/core/session/src/types.ts#L180-L188)）：

```ts
export type AgentCancelCause =
  | { readonly kind: 'user' }
  | { readonly kind: 'parent' }
  | { readonly kind: 'hook'; readonly reason: string }
  | { readonly kind: 'disposed' }

/** Durable cancellation cause, including imports whose original coarse record carried no cause. */
export type TurnEndCancelCause = AgentCancelCause | { readonly kind: 'legacy' }
```

`legacy` 的存在说明了一件事：**旧的持久化记录里"取消"没有原因**，迁移时不能编一个，只能如实标记为 legacy。

---

## 5.8 一次尝试 = 一条持久记录

[`packages/core/session/README.md:170`](../packages/core/session/README.md#L170)：

> Each model attempt that reaches settlement commits **one event**: `assistant/message` carries the assembled model-visible message plus its compact timed stream, while `assistant/attempt` retains a failed, retried, cancelled, or stream-error attempt **without adding model history**. **A hard process loss before settlement leaves no durable attempt stream.**

三句话三条规则：

| 情况 | 写什么 | 进历史吗 |
|---|---|---|
| 成功（或中断但有可见前缀） | `assistant/message` | ✅（中断时带 `interrupted: true`） |
| 失败 / 重试 / 取消 / 流错误 | `assistant/attempt` | ❌ |
| 进程在终态前硬崩 | 不写 | ❌ |

**为什么成功时要把整个紧凑流塞进 `assistant/message`？** 因为要满足"重放保真"——第 4 章的 `AssistantStreamAccumulator` 就是为这个服务的。而且 `usage` **跟着这条事件一起走**（[`types.ts:323-341`](../packages/core/session/src/types.ts#L323-L341)）：

> Carries the step's `usage` when the adapter reported token accounting, so **the model output and its accounting travel together (there is no separate usage record)**.

**没有独立的 usage 记录**——这是刻意的：模型输出和它的计量必须一致，分成两条事件就可能对不上。

`interrupted: true` 的语义（[`types.ts:327-331`](../packages/core/session/src/types.ts#L327-L331)）：

> A turn cancelled mid-stream finalizes its **delivered text/reasoning prefix** as this event with `interrupted: true`; **undispatched tool calls are absent**. The marker distinguishes that prefix without **re-deriving interruption from turn boundaries**.

这直接对应第 4 章的 `interruptedBlocks()`：中断时保留文本前缀、丢弃未派发的工具调用。

---

## 5.9 `request/header` 与 `request/context`

### header 是完整快照，不是增量

[`types.ts:233-244`](../packages/core/session/src/types.ts#L233-L244) 的 `EpochHeader`：调用配置（provider/model/推理强度/采样标量）、适配器落实的默认值、工具 schema。

注意这个被明确保留的字段（`@persistenceReserved`）：

```ts
/** Retired request text; system prompts belong to system/message events.
 * @persistenceReserved
 */
system?: never
```

**`system` 曾经在 header 里，现在禁止了**——系统提示词属于 `system/message` 事件。这保证了"系统提示词的每一次变化都是历史的一部分"。

### 四种 reason

[`types.ts:258-266`](../packages/core/session/src/types.ts#L258-L266)：

```ts
export type RequestHeaderReason = 'initial' | 'resume' | 'change' | 'series'
```

| reason | 何时 |
|---|---|
| `initial` | 日志的第一个 header（新会话） |
| `resume` | 一个 loop 实例在**已有 header 的日志**上的第一个请求（进程重启、fork seed） |
| `change` | 后续请求用了**不同的** header |
| `series` | header **没变**，但开启了一段显式不同的消息序列，或跟在 surface 替换之后 |

`RequestHeaderReason` 与 `startsSeries` 的组合规则（[`session/README.md:178`](../packages/core/session/README.md#L178)）：

> An explicit message-series start, a surface replacement, or a plugin-owned message change writes a **`series`** snapshot when the envelope is unchanged; a **simultaneous change** uses **`startsSeries: true`**.

**为什么要为"没变的 header"也写一条？** 因为它的作用不是记录变化，而是**标记序列边界**——一次压缩之后，之前的消息序列和之后的不再是同一个上下文，这个边界必须持久化。

### `request/context` 不参与重建

[`types.ts:388-394`](../packages/core/session/src/types.ts#L388-L394)：

> It **does not participate in request reconstruction, header equality, or system-section admission**.

它是给 UI 和诊断看的路由元数据（上下文窗口、`systemPromptUpdate` 模式）。**明确声明"不参与重建"**避免了它变成一个隐性依赖。

---

## 5.10 `session/*` 事件：store 层的四个钩子

[`packages/core/session/src/index.ts:40-86`](../packages/core/session/src/index.ts#L40-L86)：

| 事件 | 模式 | 语义 |
|---|---|---|
| `session/created(scoped, session)` | `emit` | 只读的创建通告；**新事件在全部同步监听器成功返回前拒绝** |
| `session/disposed(scoped, session)` | `emit` | 已通告的会话离开 store 时发一次（含发布回滚） |
| `session/event(scoped, session, event)` | `emit` | **post-commit、fire-and-forget** 的追加feed |
| `session/flush(scoped, session)` | **`parallel`** | **被 await 的**持久化检查点，没有 waterfall veto |

三个细节：

1. **`session/created` 的同步失败会否决创建并回滚**（配对的 disposal），但返回 promise 的 rejection **只记日志**——因为它无法追溯否决一个已经完成的同步边界。这是"同步契约"和"异步副作用"的清晰分界。
2. **`session/event` 的回调在日志 push 之后才跑**，且失败被容纳。批量 append 时**每个成员都先提交，再按序广播**。
3. **`session/flush` 是 `parallel` 模式**（[`docs/cordis-primer.zh.md:21-27`](../docs/cordis-primer.zh.md#L21-L27)）：所有监听器并行、全部被 await、**没有 waterfall 拦截**。持久化检查点不应该允许任何一个插件否决。

四个事件都标注了 **Scope-filtered dispatch**：agent 作用域的监听器只会收到**通过该 agent 上下文进入的会话**的事件。这是第 2 章 filter 机制的直接应用。

---

## 5.11 格式版本（概览）

[`types.ts:92`](../packages/core/session/src/types.ts#L92)：`export const SESSION_FORMAT_VERSION = 4`

它的 JSDoc 是一份完整的迁移政策，摘要几条：

> The version is a **single monotonic integer with no major/minor split**. Retain it when older readers resume correctly, **preserve safely ignorable records**, or refuse required features before execution, mutation, or tail repair.
>
> **Bump when an existing discriminator cannot prevent unsafe interpretation; a structural difference alone is insufficient.**
>
> **Same-version readers retain earlier representations**: the adjacent migration chain does not run when stored and current versions match.

物理层面（JSONL 文件、generation 目录、zstd、相邻迁移链）在第 13 章展开。这里只需记住逻辑层的结论：**版本号不是"结构变了就升"，而是"现有判别式无法防止不安全解读才升"**。

---

## 5.12 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 加一个模型可见的输入 | **新增 session 事件**（声明合并进 `SessionEventMap`） | 这是不变式的强制要求 |
| 加一个纯记录型事件 | 设 `ignorable: true` | 只在"丢掉它不影响重建"时才设 |
| 修改已有消息内容（不改身份） | 注册 `SessionMessageProjection` | 必须纯函数；会推进 `contentGeneration` |
| 替换一段历史（如压缩） | `surfaceOp: { op: 'replace', startSeq, endSeq }` | **必须用 `sourceEventSeqs` 列出全部被遮蔽节点** |
| 渲染人类 transcript | 用 `isAppendSurfaceEvent` 过滤 | **不要用 surface**，replace 会吃掉用户看过的内容 |
| 观察每次追加 | 监听 `session/event` | post-commit，失败被容纳 |
| 参与持久化检查点 | 监听 `session/flush` | `parallel` 模式，必须全部 await |
| 读日志 | 用 `readEvents()`，不要 `eventAt`/`snapshotEvents` | 后两者已 deprecated（[决策记录](../.agents/notes/implemented/architecture/2026-09-09-deprecate-synchronous-session-event-reads.md)） |

### 一条容易犯的错误

`session/end-seed` 的 JSDoc（[`types.ts:408-410`](../packages/core/session/src/types.ts#L408-L410)）明确警告：

> **Only the `Session` constructor and `buildForkSeed` may create this marker.** Session append does not reject other writers, so **a plugin appending one would silently classify every live bracket before it as seed history**.

也就是说：**这个标记写错位置不会被拒绝，但会静默地把此前所有内容变成"继承来的历史"**。它给出了一个很好的例子——运行时校验覆盖不到的地方，靠文档和约定守住。

---

## 5.13 本章自检

1. 「Model-visible ⟺ logged」这条不变式，对"加一个新工具"意味着什么？
2. `seq` 为什么等于 `log.length`？这让哪些代码变简单了？
3. `append` 为什么要求"一次遍历完成读取、校验、复制"？stateful getter 会造成什么后果？
4. Surface 出现之前，历史改写是怎么做的？三个痛点分别是什么？
5. `append` 和 `replace` 的区别？只有哪 5 种事件能进 surface？
6. `replace` 为什么必须用 `sourceEventSeqs` 列出全部被遮蔽节点？
7. 为什么人类 transcript 不能直接用 surface 渲染？
8. `ignorable` 默认是哪一边？这个默认选择在"忘了标记"时会导致什么？
9. `TurnEndReason` 里哪两种从不实时发出？它们各自是谁补写的？为什么这种修复符合"仅追加"？
10. 一次成功的模型调用写几条事件？`usage` 为什么不单独记录？
11. `assistant/attempt` 和 `assistant/message` 的分工是什么？进程在终态前崩掉会留下什么？
12. `request/header` 的四种 `reason` 分别何时写？为什么 header 没变也要写一条 `series`？
13. `session/flush` 为什么是 `parallel` 而不是 waterfall？

---

## 下一章

第 6 章讲**驱动这一切的循环**：`Agent` 接口与默认实现 `AgentLoop`。你会看到 `turn/step` 状态机怎么运转、`agent/*` 事件在哪个精确时刻触发（waterfall 还是 serial）、请求如何构建与冻结、重试保留了什么、以及取消在哪个阶段"什么都不提交"。
