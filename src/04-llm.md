# 第 4 章 LLM 词汇表、流式线协议与适配器 seam

> 对应代码：[`packages/llm/llm/src/`](../packages/llm/llm/src/)（8 个文件，4273 行）
> 官方参考：[`packages/llm/llm/README.md`](../packages/llm/llm/README.md)（205 行，契约写得极完整）· [`docs/subsystems/llm-streaming.zh.md`](../docs/subsystems/llm-streaming.zh.md)（1350 行）

## 本章目标

这是内核的第一站，也是你接入任何模型提供方的唯一入口。读完你能回答：

1. `Message` / `ContentBlock` / `StreamChunk` 三族类型各自负责什么？为什么用**映射接口**而不是普通联合类型？
2. `StreamChunk` 只有 7 种帧，它们的不变式是什么？"每次流恰好一个终止 `finish`"是怎么保证的？
3. `BlockAssembler` 如何处理畸形的流（delta-only 协议、`block-end` 之后还来的散兵）？
4. 为什么 max-tokens 截断时要**丢掉 tool-call 块**？
5. `AssistantStreamAccumulator` 把 chunk 压成了什么？为什么不能只存原始列表？
6. 写一个 `LlmAdapter` 最少要实现什么？`prepareCall` 为什么存在？

---

## 4.1 一句话设计原则

[`packages/llm/llm/README.md:113`](../packages/llm/llm/README.md#L113)：

> The service is built on one separation: **the logical contract is provider-neutral, adapters own the wire.**

拆开是三条：

1. **词汇表只定义一次**：规范的消息、内容块、流帧类型定义在 [`src/types.ts`](../packages/llm/llm/src/types.ts)。每个 provider 适配器**只做自己线格式到这个词汇表的翻译**。
2. **注册表是拓扑所有者**：adapter 路由、可配置 provider 目录、模型发现，都在 `ctx.llm` 上注册，随 fiber 一起销毁。
3. **请求是会话日志的纯函数**：loop 构建的请求到达时**深度冻结**（deep-frozen），监听器和适配器只能读，**不能改写**。

第 3 条对应 DSH 的核心不变式「**Model-visible ⟺ logged**」——任何能到达模型请求的东西都必须能从会话日志重建。冻结请求是这条不变式的运行时保障。

---

## 4.2 三个类型族

| 族 | 文件 | 回答的问题 |
|---|---|---|
| **Message** | [`message.ts`](../packages/llm/llm/src/message.ts) | 这条消息**谁**产生的、是什么形态 |
| **ContentBlock** | [`types.ts:144-157`](../packages/llm/llm/src/types.ts#L144-L157) | 消息内容**是什么** |
| **StreamChunk** | [`types.ts:496-508`](../packages/llm/llm/src/types.ts#L496-L508) | 模型**怎么**把内容流出来 |

三者的关系：**适配器产出 `StreamChunk` 流 → `BlockAssembler` 把它拼成 `ContentBlock[]` → 包成一条 `Message`**。

---

## 4.3 `ContentBlockMap`：用映射接口做可扩展联合

这是 DSH 里到处出现的类型模式，第一次遇到值得停下来看。

[`types.ts:144-157`](../packages/llm/llm/src/types.ts#L144-L157)：

```ts
export interface ContentBlockMap {
  'text': TextBlock
  'reasoning': ReasoningBlock
  'image': ImageBlock
  'file': FileBlock
  'tool-call': ToolCallBlock
  'tool-addition': ToolAdditionBlock
  'tool-removal': ToolRemovalBlock
}

/** The block `type` tag vocabulary; widens as plugins add entries to this map. */
export type ContentBlockType = keyof ContentBlockMap
/** Any known content block, derived from the map; switch on `type` and fall through unknowns. */
export type ContentBlock = ContentBlockMap[ContentBlockType]
```

### 为什么不用 `type ContentBlock = TextBlock | ReasoningBlock | ...`

因为**插件要能加新块类型**。`ContentBlockMap` 是一个 interface，任何插件都可以：

```ts
declare module '@deepseek-ai/dsh-llm/types' {
  interface ContentBlockMap {
    'my-block': MyBlock
  }
}
```

然后 `ContentBlock` 自动包含它，`ContentBlockType` 自动包含 `'my-block'`。

这是 DSH 的**标准模式**，[`AGENTS.md`](../AGENTS.md#conventions) 里那条「Typed events use declaration merging and **merge-extensible maps**」就是在说这套做法。你会在 `FinishReasonMap`、`ModelModalityMap`、`MessageSourceMap`、`SessionEventMap`、`Events` 上反复见到同一个形状。

### 代价：switch 必须兜底

[`AGENTS.md`](../AGENTS.md#conventions) 规定：

> **Switch on discriminant tags.** **Closed unions end in `assertNever`; merge-extensible unions fall through a documented default.**

所以在 `BlockAssembler.push` 里你会看到（[`assembler.ts:94`](../packages/llm/llm/src/assembler.ts#L94)）：

```ts
default: return assertNever(chunk, 'BlockAssembler.push')
```

`chunk` 是 **closed union**（`StreamChunk` 不是映射接口），所以用 `assertNever`——新增一种帧会编译报错。

而在 `assemble()` 里（[`assembler.ts:110-120`](../packages/llm/llm/src/assembler.ts#L110-L120)）用的是 `default: throw`：

```ts
switch (partial.blockType) {
  case 'text': return { type: 'text', text: partial.text }
  case 'reasoning': return { type: 'reasoning', text: partial.text }
  case 'tool-call': return { ... }
  default: throw new Error(`cannot assemble incomplete block of type "${partial.blockType}"`)
}
```

因为 `blockType` 来自**可扩展**的 `ContentBlockType`——插件可以加新类型，但插件必须自己用 `block-end` 关闭它。这就是 README 里那条已知限制的由来（[`README.md:187`](../packages/llm/llm/README.md#L187)）：

> **`BlockAssembler` handles core block kinds only** — a plugin-added block type whose stream is never closed by `block-end` makes `blocks()` throw.

### 加新核心块的隐性成本

[`types.ts:139-143`](../packages/llm/llm/src/types.ts#L139-L143) 的 JSDoc 有一条硬提醒：

> New core blocks must land with **adapter, UI, and compaction support**.

也就是：往 `ContentBlockMap` 加一个核心块，不是一个 PR 能完的事——适配器要能产出它、UI 要能渲染它、压缩要能处理它。**这条约束是对"类型系统开放 ≠ 产品开放"的清醒认识。**

---

## 4.4 Message 与 source：两条独立的轴

### `kind` 与 `form` 是正交的

[`message.ts:64-79`](../packages/llm/llm/src/message.ts#L64-L79) 的注释把设计意图讲得非常清楚：

> `MessageSource.kind` answers **who produced this**; `form` answers **what kind of thing it is**, and the two axes are deliberately independent — several producers share one form, and one producer may emit more than one form over a session.

`kind` 的取值来自 `MessageSourceMap`（[`message.ts:135-140`](../packages/llm/llm/src/message.ts#L135-L140)）：`user` / `model` / `tool` / `system-prompt`，且明确写着「**there is no shared catch-all `plugin` kind**」——每个生产者在自己模块里声明自己的 `kind`。

`form` 的取值是 `ContextForm`（[`message.ts:80-92`](../packages/llm/llm/src/message.ts#L80-L92)）：`instructions` / `catalog` / `snapshot` / `notice` / `relay` / `recall`。

### `ContextForm` 是语义词汇，绝不视觉

这是整章我最想让你注意的一条设计纪律（[`message.ts:72-78`](../packages/llm/llm/src/message.ts#L72-L78)）：

> The vocabulary is **SEMANTIC, never visual**: a value states that the content is a file's instructions or a catalog of available items, and a consumer decides what that looks like. **Colors, icons, ordering, and collapse defaults are the consumer's business and must not enter this union.**

「这个 block 是一份指令」是语义；「这个 block 显示成紫色、可折叠、带书本图标」是表现。**后者被明确禁止进入类型定义。** 这样同一份会话日志可以同时喂给 Web UI、终端、SDK 消费者，各自决定怎么画。

### 形式带来义务：`ContextFormed`

[`message.ts:111-126`](../packages/llm/llm/src/message.ts#L111-L126) 用判别联合把「选了 form 就得带对应字段」变成类型约束：

```ts
export type ContextFormed =
  | { readonly form?: never }
  | { readonly form: 'instructions' }
  | { readonly form: 'catalog' }
  | { readonly form: 'snapshot'; readonly sections: readonly ContextSnapshotSection[] }
  | { readonly form: 'notice'; readonly summary: string }
  | { readonly form: 'relay' }
  | { readonly form: 'recall' }
```

注释：

> a producer **cannot select a form without the fields needed to present it**: a `notice` must record its one-line account, a `snapshot` its sections.

**类型系统在这里承担了产品约束。** `notice` 的 `summary` 还有长度上限（`CONTEXT_SUMMARY_MAX_CHARS = 120`，[`message.ts:147`](../packages/llm/llm/src/message.ts#L147)），而且要求生产者**在写日志时就把它定好**——因为它的输入（任务标签、目标描述、工具参数）都是调用方文本，本身没有长度。

---

## 4.5 `StreamChunk`：只有 7 种帧

[`types.ts:496-508`](../packages/llm/llm/src/types.ts#L496-L508)：

```ts
export type StreamChunk =
  | { type: 'block-start';      index: number; blockType: ContentBlockType }
  | { type: 'text-delta';       index: number; text: string }
  | { type: 'reasoning-delta';  index: number; text: string }
  | { type: 'tool-call-delta';  index: number; id: ToolCallId; name?: string; argumentsDelta: string }
  | { type: 'block-end';        index: number; block: ContentBlock }
  | { type: 'usage';            usage: TokenUsage }
  | { type: 'finish';           reason: FinishReason; replayState?: ReplayEnvelope }
```

| 帧 | 作用 |
|---|---|
| `block-start` | 声明一个块开始，给出 `index` 和 `blockType` |
| `text-delta` / `reasoning-delta` | 增量文本（可见文本 / 思考） |
| `tool-call-delta` | 工具调用的增量：id、名字（可能只在首帧）、**参数是原始 JSON 字符串片段** |
| `block-end` | 该块组装完成，**携带权威的完整块** |
| `usage` | token 计量 |
| `finish` | **终止帧**，携带结束原因和可选的 replay 状态 |

### 三条协议不变式

[`README.md:145`](../packages/llm/llm/README.md#L145)：

> **Protocol ordering** — `usage` precedes `finish`, tool arguments stay raw JSON strings, and **nothing follows the terminal `finish`**.

- **`usage` 在 `finish` 之前**：消费者在收到 `finish` 时就已经有了计量数据，不需要额外等待。
- **工具参数保持原始 JSON 字符串**：整个 harness 都不解析它，只在工具执行边界解析一次。这样畸形的 JSON 能在正确的层被报错，而不是在流式解析中被吞掉。
- **`finish` 之后什么都没有**：终止是不可逆的。

### 终止结果唯一

[`types.ts:163-169`](../packages/llm/llm/src/types.ts#L163-L169) 的 `FinishReasonMap`：

```ts
export interface FinishReasonMap {
  'stop':       { kind: 'stop' }
  'tool-calls': { kind: 'tool-calls' }
  'max-tokens': { kind: 'max-tokens' }
  'aborted':    { kind: 'aborted'; failure: LlmFailure }
  'error':      { kind: 'error';   failure: LlmFailure }
}
```

注意 **`aborted` 和 `error` 都带 `failure`**。也就是说：**取消也是一种带结构化事实的终止**，而不是"什么都没有"。

`StreamChunk` 的 JSDoc（[`types.ts:488-495`](../packages/llm/llm/src/types.ts#L488-L495)）解释了谁来兜底：

> An adapter implementation may throw, but **`LlmRuntime.stream()` normalizes that failure to a terminal `error` or `aborted` finish** before exposing it to consumers.

实现就在 [`index.ts:1183-1191`](../packages/llm/llm/src/index.ts#L1183-L1191)：

```ts
/** Convert one adapter throw into the stream protocol's terminal outcome. */
function adapterFailureChunk(error: unknown, signal?: AbortSignal): StreamChunk {
  const failure = normalizeLlmFailure(error)
  return {
    type: 'finish',
    reason: signal?.aborted || failure.code === 'ABORTED'
      ? { kind: 'aborted', failure }
      : { kind: 'error', failure },
  }
}
```

**所以 adapter 作者不需要自己 catch 所有异常**——抛出去会被规范化。这条大幅降低了写适配器的门槛。

---

## 4.6 `BlockAssembler`：把流拼回消息

[`assembler.ts`](../packages/llm/llm/src/assembler.ts)（208 行），是整个 harness **唯一**的组装算法——loop 用它、UI 用它、`assembleAssistantStream` 也复用它。

### 状态只有三个字段

```ts
private partials = new Map<number, PartialBlock>()
private order: number[] = []
private _usage: TokenUsage | undefined
private _finish: FinishReason | undefined
private _replayState: ReplayEnvelope | undefined
```

`order` 单独记录索引的出现顺序，因为 `Map` 的迭代顺序虽然也保持插入序，但显式数组让"流顺序"成为可断言的事实。

### 容错：三条防御

[`assembler.ts:33-37`](../packages/llm/llm/src/assembler.ts#L33-L37) 的类注释：

> **Tolerant of delta-only protocols** (no block-start/end); deltas arriving for an index already closed by `block-end` are **ignored** (malformed stream) so a misbehaving adapter **cannot grow memory or corrupt a completed block**.

具体实现：

```ts
case 'text-delta':
case 'reasoning-delta': {
  const partial = this.ensure(chunk.index, chunk.type === 'text-delta' ? 'text' : 'reasoning')
  if (partial.block) return              // ← 已被 block-end 关闭，忽略散兵
  partial.text += chunk.text
  return
}
```

`ensure()`（[`assembler.ts:98-106`](../packages/llm/llm/src/assembler.ts#L98-L106)）会在没有 `block-start` 时**按需创建** partial——这就是"容忍 delta-only 协议"。

而 `block-end` 的处理是**首次关闭获胜**（[`assembler.ts:77-84`](../packages/llm/llm/src/assembler.ts#L77-L84)）：

```ts
case 'block-end': {
  const partial = this.ensure(chunk.index, chunk.block.type)
  // First close wins; ignoring re-close stragglers keeps streamed output
  // and the final assembled block in agreement.
  if (partial.block) return
  partial.block = chunk.block
  return
}
```

注释点出了原因：**流式已发出的内容和最终组装的块必须一致**。如果允许二次关闭，UI 已经渲染的内容会和最终消息不符。

### max-tokens 时为什么要丢掉 tool-call

[`assembler.ts:130-150`](../packages/llm/llm/src/assembler.ts#L130-L150)：

```ts
private assembled(): { blocks: ContentBlock[]; replay: ReplayEnvelope | undefined } {
  const all = this.order.map(index => this.assemble(this.mustGet(index), index))
  const kept = this.finish.kind === 'max-tokens'
    ? all.map(block => block.type !== 'tool-call')
    : undefined
  const blocks = kept === undefined ? all : all.filter((_, position) => kept[position])
  ...
}
```

理由写在 JSDoc：

> max-token truncation **drops tool calls that cannot be executed safely**.

**因为被截断的工具调用参数是不完整的 JSON。** 如果保留它，工具执行层会拿到残缺的参数去跑——那是最难排查的一类错误。所以宁可不执行。

注意 `kept` 同时用于**裁剪 replay 元数据**（[`assembler.ts:141-149`](../packages/llm/llm/src/assembler.ts#L141-L149)），而且是按**位置**裁剪：

```ts
replay: kept === undefined || blocks.length === all.length
  ? envelope
  : { response: envelope.response, blocks: envelope.blocks.filter((_, position) => kept[position]) },
```

注释说明了这个共享决策的意义：「Emitted blocks and replay metadata both derive from this result, so they **cannot disagree**」。如果块被丢了但 replay 元数据没丢，重放时块数量就对不上了——所以 `ReplayEnvelope.blocks` 的长度校验（[`types.ts:476-485`](../packages/llm/llm/src/types.ts#L476-L485)）和这里的同步裁剪是配套的。

### `interruptedBlocks()`：中断时能安全保留什么

[`assembler.ts:162-179`](../packages/llm/llm/src/assembler.ts#L162-L179)：

> Assemble the prefix an interrupted stream can safely finalize: **closed and open text/reasoning blocks with non-whitespace content**, in stream order. **Tool calls are omitted because interruption precedes dispatch**; retaining one would require a fabricated result. Open unknown blocks are also omitted.

三个过滤条件：只留 `text`/`reasoning`、内容非空白、开放块也算（因为是文本，可以安全截断）。**tool-call 一律丢**，理由很实在：中断发生在派发之前，保留它就得伪造一个工具结果。

---

## 4.7 `AssistantStreamAccumulator`：紧凑的时间流

这是 DSH 里比较独特的一个设计，值得单独讲。

### 问题：既要精确时间戳，又不想存两份

会话日志要保留每次尝试的**精确时间戳和 token 边界**（UI 要做流式回放、首 token 时间统计）。但原始 chunk 列表非常占空间，而 `assistant/message` 事件已经嵌了一个组装好的紧凑流（[`docs/architecture.zh.md:132`](../docs/architecture.zh.md#L132)）。

### 解法：把同类 delta 打包成"运行段"

[`assistant-stream.ts:19-43`](../packages/llm/llm/src/assistant-stream.ts#L19-L43)：

```ts
export type AssistantStreamRecord =
  | { type: 'text-chunks';      time0: number; index: number; dt: readonly number[]; texts: readonly string[] }
  | { type: 'reasoning-chunks'; time0: number; index: number; dt: readonly number[]; texts: readonly string[] }
  | { type: 'tool-call-chunks'; time0: number; index: number; dt: readonly number[]; id: ToolCallId; name?: string; args: readonly string[] }
  | { type: 'chunk';            time: number; chunk: StreamChunk }
```

看 `push` 的合并条件（[`assistant-stream.ts:112-127`](../packages/llm/llm/src/assistant-stream.ts#L112-L127)）：

```ts
case 'text-delta':
case 'reasoning-delta': {
  ...
  const gap = previous !== undefined && previous.type === type ? safeGap(previous.lastTime, time) : undefined
  if (previous !== undefined && previous.type === type && previous.index === chunk.index && gap !== undefined) {
    previous.dt.push(gap)          // ← 存时间增量，不是绝对时间
    previous.texts.push(chunk.text)
    previous.lastTime = time
  } else {
    this.records.push({ type, time0: time, index: chunk.index, dt: [], texts: [chunk.text], lastTime: time })
  }
  return timed
}
```

三个压缩手段：

1. **同类同 index 的连续 delta 合并成一条记录**。
2. **时间存增量（`dt`）而不是绝对值**——`time0` + 一串小整数。
3. `safeGap` 检查增量是安全整数且能精确还原（[`assistant-stream.ts:93-96`](../packages/llm/llm/src/assistant-stream.ts#L93-L96)），保证无损。

而**只有非 delta 帧**保留为原始 `chunk` 记录（[`assistant-stream.ts:52`](../packages/llm/llm/src/assistant-stream.ts#L52)）：

```ts
export type RawStreamChunkType = Exclude<StreamChunk['type'], 'text-delta' | 'reasoning-delta' | 'tool-call-delta'>
```

### 记录级读取器：回答常见问题而不展开

因为压缩后记录不能直接当 chunk 读，所以提供了一批**早退扫描**函数（[`assistant-stream.ts:311-430`](../packages/llm/llm/src/assistant-stream.ts#L311-L430)）：

| 函数 | 回答 |
|---|---|
| `assistantStreamFirstTokenTime` | 首个 token 的时间 |
| `assistantStreamHasVisibleContent` / `...VisibleText` | 有没有可见内容 / 可见文本 |
| `lastAssistantStreamChunk` | 从后往前找某类原始帧 |
| `joinAssistantStreamText` | 把整条流拼成文本 |
| `assembleAssistantStream` | 每段 delta 喂一次 `BlockAssembler`，得到与逐成员展开**完全相同**的块、usage 和 replay 状态 |

关键设计在 [`README.md:95`](../packages/llm/llm/README.md#L95)：

> **`expandAssistantStream` remains the validating path for records read at a durable boundary; it is not memoized, because a retained expansion costs roughly ten times the compact stream for as long as the event lives.**

也就是说：**压缩表示是常态，展开是有意的昂贵操作，而且绝不缓存**——因为缓存会把"10 倍体积"钉死在内存里，而这个事件可能活很久。

**这是一个很典型的 DSH 取舍模式**：为了长期内存占用，接受短期的展开开销；并且把"哪个读法信任静态类型、哪个读法要校验"明确分工（记录级读取器信任类型，`expandAssistantStream` 是持久化边界的校验路径）。

---

## 4.8 `LlmAdapter`：唯一必选的方法是 `stream()`

[`index.ts:190-285`](../packages/llm/llm/src/index.ts#L190-L285)。这是一个抽象类，不是 TypeScript `interface`——符合 [`docs/glossary.zh.md:9`](../docs/glossary.zh.md#L9) 对 Service Definition 的要求。

### 必选 vs 可选

| 方法 | 必选 | 默认行为 |
|---|---|---|
| `stream(options)` | **✅ `abstract`** | —— |
| `providerInfo(provider)` | ❌ | `{ id: provider, name: provider }` |
| `providerRetryPolicy(provider)` | ❌ | `undefined`（用默认策略） |
| `imageRequestPricing(provider, model)` | ❌ | `undefined`（消费者回退到自己的中性估算） |
| `imageRequestTarget(provider, model, image)` | ❌ | 保持归一化图像的尺寸与字节 |
| `listModels(provider)` | ❌ | `Promise.resolve([])` ← **空目录 = GUI 里不可选** |
| `resolveModel(provider, model, signal)` | ❌ | `{ provider, id: model, name: model }`（无能力信息） |
| `prepareCall(provider, model, signal)` | ❌ | 把 `resolveModel` 和 `this.stream` 打包 |

**所以最小可用适配器只需要一个方法。** 这解释了为什么 `dsh-llm` 的 base 实现"offers no GUI models"（[`README.md:28`](../packages/llm/llm/README.md#L28)）：

> The base implementation returns an empty list and therefore offers no GUI models. ... adapters intended for GUI use **must implement `listModels`**.

### `prepareCall` 为什么存在

这是这一章最微妙的一个设计。它的 JSDoc（[`index.ts:263-271`](../packages/llm/llm/src/index.ts#L263-L271)）：

> Bind exact model metadata and the eventual request dispatch to **one adapter generation**. **Dynamic adapters override this** so settings changes between preparation and dispatch **cannot combine one generation's capabilities with another's endpoint**.

场景：你在 `prepareCall` 时解析出「这个模型支持图像，预算 5MB」，但**在真正派发之前**用户改了设置（比如换了 endpoint）。如果没有代际绑定，就可能出现「用旧代际的图像能力 + 新代际的 endpoint」这种错配。

`PreparedLlmCall`（[`index.ts:151-174`](../packages/llm/llm/src/index.ts#L151-L174)）把整套事实冻结在一起：

```ts
export interface PreparedLlmCall {
  readonly config: LlmCallConfig                                  // 深度冻结，适配器默认值已落实
  readonly retryPolicy: ResolvedRetryPolicy
  readonly context?: LlmModelContext
  readonly inputModalities?: readonly ModelModality[]
  readonly systemPromptUpdate?: SystemPromptUpdate
  readonly toolUpdate?: ToolUpdate
  readonly adapterDefaults: LlmCallConfigAdapterDefaults
  stream(options: GenerateOptions): AsyncIterable<StreamChunk>
}
```

而且它**一次性**（[`README.md:142`](../packages/llm/llm/README.md#L142)）：

> **Prepared calls are one-shot** — a prepared call can be dispatched exactly once, and its call-config fields must match the prepared config.

复用或 config 不匹配会以 `INVALID_PREPARED_CALL` 失败。

### 硬契约：`attributionHeaders()`

[`index.ts:184-189`](../packages/llm/llm/src/index.ts#L184-L189)：

> Every provider HTTP request **must** include `attributionHeaders()`; prove the headers are added in the wire request or library header hook.

实现在 [`attribution.ts:86`](../packages/llm/llm/src/attribution.ts#L86)。还有一个限制值得注意（[`README.md:184`](../packages/llm/llm/README.md#L184)）：**只有 `attributionHeaders()` 会带 `DSH_USER_AGENT_SUFFIX`**，DeepSeek 的 web search / web API 插件发自己的固定 `User-Agent`，profile 后缀到不了那里。

---

## 4.9 失败分类：稳定 code，不靠 message 文本

[`error.ts:17`](../packages/llm/llm/src/error.ts#L17) 的 `LLM_FAILURE_CODES` 是一个大字典，从 `ABORTED` 到 `NO_ADAPTER` 几十个码。`LlmError` **只接受这些码或 `HTTP_<status>` 形式**。

[`README.md:99`](../packages/llm/llm/README.md#L99) 给了消费者规则：

> Failures carry stable codes such as `NO_ADAPTER`, `MISSING_CREDENTIAL`, `AUTH`, `RATE_LIMIT`, and `CONTEXT_WINDOW_EXCEEDED`; **consumers route on the code, never on message text.**

几个码的语义分工很有意思：

| 码 | 含义 |
|---|---|
| `NO_ADAPTER` | 请求了一个未注册的 provider |
| `INVALID_CREDENTIAL` | 凭据格式错误——**而不是**让它变成一个不透明的 fetch 错误 |
| `QUOTA` | provider 中立的额度耗尽 |
| `ACCOUNT_QUOTA` | 保留给**一方账户余额**，即当前产品能充值的那种 |
| `IMAGE_OFFLOAD_REQUIRED` | 携带 `offloadImages` 字段，告诉调用方还需卸载几张最老的图 |

`QUOTA` vs `ACCOUNT_QUOTA` 的区分很实用：前者你只能等或换 provider，后者用户可以去充值。**把"用户能做什么"编码进了错误分类。**

`retryChoice` 标记（如 `EMPTY_RESPONSE`、`INVALID_TOOL_ARGUMENTS`、`MALFORMED_RESPONSE`）的含义在 [`README.md:99`](../packages/llm/llm/README.md#L99)：

> Codes marked `retryChoice` are the choices a provider `retryPolicy.retryableCodes` schema **publishes to settings forms**; **being a choice does not add a code to the default retried set.**

即：它只决定"设置表单里能不能勾"，不改变默认行为。**这是把"可配置"和"默认"分开的一例**，呼应 [`AGENTS.md`](../AGENTS.md#conventions) 的 "No hardcoded tunables in plugins"。

### 本服务永不重试

[`README.md:99`](../packages/llm/llm/README.md#L99) 最后一句：

> **This service never re-runs a request**: retrying is the job of [`dsh-llm-retry`](../packages/llm/llm-retry/) at the agent's failed-step extension point.

一次 stream = **一次 provider 尝试**。这是职责划分，不是能力缺失。

---

## 4.10 事件与注册

### 两个事件

[`types.ts:13-32`](../packages/llm/llm/src/types.ts#L13-L32)：

```ts
'llm/adapters-updated'(): void                       // @mode emit
'llm/models-updated'(provider: string): void         // @mode emit
```

`llm/adapters-updated` **故意没有 payload**（[`README.md:203`](../packages/llm/llm/README.md#L203)）：

> The `llm/adapters-updated` event is **payload-free by design**; consumers re-read the registries instead of receiving the new topology in the event.

理由和 Cordis 的 `internal/service` 一致：拓扑变化是"去重新读"的信号，不是"把新拓扑塞给你"。

### `registerAdapter` 返回的不是普通 disposer

[`index.ts:291-308`](../packages/llm/llm/src/index.ts#L291-L308)：

```ts
export interface AdapterRegistrationHandle {
  (): void                                    // 仍可作为 disposer 调用
  replace(providers: string[]): void          // ← 原子替换路由
}
```

`replace` 的契约：

> The candidate set is **validated in full first** — a conflict with another adapter, an invalid name, or bad provider metadata **throws and leaves the current routes untouched** — and the swap itself is **one synchronous section**, so **no request can observe a gap**.

这就是 [`README.md:146`](../packages/llm/llm/README.md#L146) 那条不变式的实现：

> **Registry mutations are atomic** — route and directory registration validates the whole candidate set before anything moves, so a refused change leaves the previous state serving.

注意 `replace([])` 是**合法**的（"一个设置节被清空"），而**初始注册空数组不合法**——这个不对称是有意的。

### `llm/stream` 是一个 waterfall

[`index.ts:1169-1179`](../packages/llm/llm/src/index.ts#L1169-L1179)：

```ts
private streamWithRegistration(options: GenerateOptions, prepared?: PreparedDispatch): AsyncIterable<StreamChunk> {
  return this.ctx.waterfall(
    this,
    'llm/stream',
    options,
    () => this.adapterStream(options, prepared),
  )
}
```

**这是你拦截模型输出的官方入口**——第 2 章讲的 waterfall 语义在这里直接适用：你可以改写 `options`、包装返回的流，或者短路。当然，**记得调 `next()`**。

---

## 4.11 写一个适配器的最小清单

```ts
import { Context, Service } from '@deepseek-ai/cordis'
import { LlmAdapter, attributionHeaders, type GenerateOptions, type StreamChunk } from '@deepseek-ai/dsh-llm'

class MyAdapter extends LlmAdapter {
  constructor(private ctx: Context) { super() }

  async *stream(options: GenerateOptions): AsyncIterable<StreamChunk> {
    const res = await fetch(this.endpoint, {
      method: 'POST',
      headers: { 'content-type': 'application/json', ...attributionHeaders() },   // ← 硬契约
      body: JSON.stringify(this.translate(options)),                              // 你自己的线格式
      signal: options.signal,                                                     // ← 必须遵守
    })
    // 把 provider 的 SSE/JSON 翻译成 StreamChunk
    yield { type: 'text-delta', index: 0, text: '...' }
    yield { type: 'block-end', index: 0, block: { type: 'text', text: '...' } }
    yield { type: 'usage', usage: { inputTokens: 10, outputTokens: 5 } }           // ← usage 先于 finish
    yield { type: 'finish', reason: { kind: 'stop' } }                            // ← 终止帧
  }
}

// 注册：路由名 → 适配器实例
const dispose = ctx.llm.registerAdapter(['my-provider'], new MyAdapter(ctx))
```

**必须做的事**：

1. 实现 `stream()`，产出符合协议顺序的 `StreamChunk`。
2. 遵守 `options.signal`。
3. 每个 HTTP 请求带 `attributionHeaders()`。
4. 每个流**恰好一个**终止 `finish`。
5. 想在 GUI 里被选中 → 必须实现 `listModels()`。
6. 动态配置的 provider → 覆写 `prepareCall()` 做代际绑定。
7. 报错抛 `LlmError`，用 `LLM_FAILURE_CODES` 里的码（或 `HTTP_<status>`）。

**不用做的事**：不用自己组装消息（`BlockAssembler` 负责）、不用自己重试（`dsh-llm-retry` 负责）、不用自己 catch 所有异常（`adapterFailureChunk` 兜底）。

官方有两个可直接对照的实现：[`dsh-llm-deepseek`](../packages/llm/llm-deepseek/)（直接 fetch 的 Messages 实现）和 [`dsh-llm-pi-ai`](../packages/llm/llm-pi-ai/)（基于 pi-ai 库的多 provider 实现）。[`.agents/notes/implemented/architecture/2026-06-13-twin-llm-adapters.md`](../.agents/notes/implemented/architecture/2026-06-13-twin-llm-adapters.md) 解释了为什么 DeepSeek 一条路由要出两个结构不同的适配器。

---

## 4.12 本章自检

1. `ContentBlockMap` 为什么是 interface 而不是联合类型？加一个核心块要同时改哪些地方？
2. closed union 和 merge-extensible union 在 `switch` 里分别怎么兜底？
3. `MessageSource.kind` 和 `ContextForm` 各回答什么问题？为什么"紫色、可折叠"这类信息被禁止进入类型？
4. `StreamChunk` 的三条协议不变式是什么？为什么工具参数保持原始 JSON 字符串？
5. adapter 抛异常会怎样？谁来把它变成协议帧？
6. `BlockAssembler` 遇到 `block-end` 之后还来的 delta 会怎样？为什么不能报错？
7. max-tokens 截断时为什么要丢 tool-call？replay 元数据为什么要跟着按位置裁？
8. `interruptedBlocks()` 为什么只保留 text/reasoning？tool-call 为什么必须丢？
9. `AssistantStreamAccumulator` 用了哪三种压缩手段？为什么 `expandAssistantStream` 不缓存？
10. 写一个适配器最少要实现哪个方法？想上 GUI 还要实现哪个？
11. `prepareCall` 解决什么竞态？`PreparedLlmCall` 为什么是一次性的？
12. `QUOTA` 和 `ACCOUNT_QUOTA` 的区别是什么？为什么这个区分对用户有价值？
13. 想拦截每一次模型请求，应该监听哪个事件？它是什么分发模式？

---

## 下一章

第 5 章进入**会话日志** —— DSH 的核心不变式「Model-visible ⟺ logged」的载体。你会看到 `SessionEventMap` 的完整变体目录、`deriveMessages()` 如何从日志投影出模型历史、`TurnEndReason` 的取值，以及"仅追加"是怎么靠 generation 目录维护的。
