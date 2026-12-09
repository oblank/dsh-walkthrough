# 第 8 章 System Prompt 组装与上下文注入

> 对应代码：[`packages/core/system-prompt/src/`](../packages/core/system-prompt/src/)（1133 行，3 个文件）· [`packages/context/`](../packages/context/)（7 个上下文提供者）· [`packages/core/agent-loop/src/runtime-context.ts`](../packages/core/agent-loop/src/runtime-context.ts)
> 官方参考：[`packages/core/system-prompt/README.md`](../packages/core/system-prompt/README.md) · [`docs/subsystems/system-prompt.zh.md`](../docs/subsystems/system-prompt.zh.md)

## 本章目标

第 6 章留了一条线索：「压缩后重建系统头」。本章讲清整套机制。读完你能回答：

1. **sections 和 contexts 的根本区别**是什么？为什么分成两类而不是一类？
2. `SECTION_ORDERS` 那张常量表为什么必须**集中分配**？各自随便写数字会怎样？
3. `complete: true` 的段是什么语义？它怎么"接管"整个系统提示词，又怎么退场？
4. `assemble()` 的完整步骤是什么？`refreshContext()` 又解决了什么时序问题？
5. `systemUpdates()` 什么时候返回**增量追加**，什么时候返回**整体重建**？
6. `needsRebuild` 是谁设的？为什么它必须**跨重启存活**？
7. `{{}}` 插值找不到变量时会怎样？为什么这个选择很重要？
8. `agent.inject()` 和 `systemPrompt.section()` 是两条完全不同的路——区别在哪？

---

## 8.1 两类贡献：sections 与 contexts

[`README.md:121`](../packages/core/system-prompt/README.md#L121) 用一句话点出了最关键的设计：

> Sections and dynamic contexts are **separate inputs**: sections become **prompt text**, while contexts become **sourced user-role snapshots in model history** under the loop.

| | **section** | **context** |
|---|---|---|
| 落到哪 | 系统消息（`system/message`） | **带来源的 user-role 快照**（`user/message`） |
| 在请求里的位置 | 系统提示词槽位 | 对话消息流中间 |
| API | `ctx.systemPrompt.section()` | `ctx.systemPrompt.context()` |
| 典型内容 | 人设、工具用法、策略 | 工作目录、沙箱策略、审批策略、时间 |
| 变化时 | 追加/替换系统消息 | 追加一条新的快照消息 |

### 为什么要分两类

关键在**缓存**。看 [`README.md:185`](../packages/core/system-prompt/README.md#L185)（KV Cache effect）：

> **Ordinary updates preserve earlier messages.** ... Compaction replaces the selected range with a summary; the next model attempt consolidates current instructions at the head.

以及 [`index.ts:238`](../packages/core/system-prompt/src/index.ts#L238) 在 `CONTEXT_ORDERS` 旁边留的注释：

```ts
// Process-specific paths and endpoints stay out of the cached system prompt.
HARNESS_SOURCE: 200,
WEB_SURFACE: 210,
PLUGIN_CLIS: 220,
```

**每个进程的路径和端点不进系统提示词，而是进运行时上下文。** 因为系统提示词在请求最前面——它一变，**整个前缀缓存全废**。而放在对话流中间，前面已经缓存的部分仍然可用。

所以这条分类规则可以总结成：

> **稳定的、所有人共享的 → 系统提示词；每个会话/进程/时刻不同的 → 运行时上下文。**

---

## 8.2 集中分配的 order 表

[`index.ts:191-228`](../packages/core/system-prompt/src/index.ts#L191-L228) 有一段很长的常量表：

```ts
const SECTION_ORDERS = {
  HARNESS_IDENTITY: -1000,
  DEPLOYMENT_PERSONA_PREFIX: 0,
  PLAN_POLICY: 500,
  TEAM_POLICY: 600,
  PTC_ONLY: 800,
  FILE_REFERENCE: 900,
  TOOL_BASH: 1000,
  TOOL_PWSH: 1010,
  TOOL_READ: 1100,
  TOOL_WRITE: 1200,
  TOOL_EDIT: 1300,
  TOOL_APPLY_PATCH: 1350,
  TOOL_GLOB: 1400,
  TOOL_GREP: 1500,
  ...
  TOOLS_SDK: 5000,
  DELIVERABLE_FILE_REFERENCES: 9000,
  STRUCTURED_OUTPUT: 9900,
  // Local paths and endpoints follow reusable instructions.
  HARNESS_SOURCE: 10000,
  WEB_SURFACE: 10100,
  DEPLOYMENT_PERSONA_SUFFIX: 10200,
} as const
```

运行时上下文有自己的一张表（[`index.ts:233-242`](../packages/core/system-prompt/src/index.ts#L233-L242)）：

```ts
const CONTEXT_ORDERS = {
  WORKING_DIRECTORY: 100,
  SANDBOX_POLICY: 110,
  APPROVAL_POLICY: 115,
  SUBAGENT_DELEGATION: 120,
  HARNESS_SOURCE: 200,
  WEB_SURFACE: 210,
  PLUGIN_CLIS: 220,
} as const
```

### 为什么必须集中分配

因为 **order 决定模型看到的顺序，而顺序是产品决策**。如果有两个插件各自选了 `100`，谁先谁后就不确定了——而"通用指令在前、具体路径在后"这类顺序是有理由的（表里那条注释就是在说明 `HARNESS_SOURCE: 10000` 为什么排在 5000 后面）。

插件通过 `getSectionOrder(name)` / `getContextOrder(name)`（[`index.ts:573`](../packages/core/system-prompt/src/index.ts#L573)、[`:582`](../packages/core/system-prompt/src/index.ts#L582)）读取，而**不自己写数字**。新增位置要改这张表——一次集中评审。

[`README.md:159`](../packages/core/system-prompt/README.md#L159) 指向了一篇 Agent Note 说明这个"稀疏命名分配"的由来。

排序规则在 [`index.ts:306-308`](../packages/core/system-prompt/src/index.ts#L306-L308)：

```ts
function comparePromptSections(a: PromptSection, b: PromptSection): number {
  return a.order - b.order || compareNames(a.name, b.name)
}
```

**同 order 时按名字的码元序**——所以结果是**完全确定的**，不依赖注册顺序。

---

## 8.3 `PromptSection` 全字段

[`index.ts:65-100`](../packages/core/system-prompt/src/index.ts#L65-L100)：

| 字段 | 作用 |
|---|---|
| `name` | **逻辑来源标识**，跨更新/插件重载/resume/fork 保持同一身份 |
| `order` | 排序 |
| `text` | 静态字符串，或 `(context) => string` 的提供者 |
| `interpolate?` | 默认 `true`；`false` 保留字面量（含 `{{...}}`） |
| `complete?` | **本段独占整个系统提示词** |
| `replacement?` | 变更文本前的**替换通告** |
| `retirement?` | 所有可见注册都消失时的**退役通告** |

### `complete: true` 的完整语义

[`index.ts:82-90`](../packages/core/system-prompt/src/index.ts#L82-L90)：

> Treat this contribution as **the complete system prompt**. Assembly **still runs the cooperative waterfall** so tools, contexts, and variables can be resolved, then **restores this exact section as the sole prompt section**. Admission appends prospective supersession notices on **entry, changes, and exit**; earlier messages retain their positions until compaction. **More than one effective complete section makes assembly fail.**

四条：

1. 它**不阻止** waterfall 跑（工具/变量/上下文仍要解析）——只是在最后**恢复成唯一的一段**。
2. **进入、变更、退出**都会产生取代通告。
3. 生效时 `sections` 被改写成 `[completeSection]`（[`index.ts:808-811`](../packages/core/system-prompt/src/index.ts#L808-L811)）：

   ```ts
   if (completeSection !== undefined) {
     // A registered complete prompt cannot be altered or supplemented by middleware.
     presentation.sections = [completeSection]
   }
   ```

4. **多于一个就报错**（[`index.ts:777-780`](../packages/core/system-prompt/src/index.ts#L777-L780)）——不会静默取一个。

那个注释 **"cannot be altered or supplemented by middleware"** 很重要：**`complete` 是连 waterfall 都改不了的**。这是给"兼容性部署要完全掌控系统提示词"准备的逃生舱（[`README.md:48`](../packages/core/system-prompt/README.md#L48) 的 `includeHarnessIdentity: false` 是同一目的的配置项）。

### `replacement` 与 `retirement` 的区别

| | 何时发 | 谁提供文本 |
|---|---|---|
| `replacement` | 文本**变了** | 该 section 自己 |
| `retirement` | **所有可见注册都消失**，且该 Session 之前提交过这个名字 | **最后被销毁的那个定义** |

`retirement` 的规则很细（[`index.ts:93-99`](../packages/core/system-prompt/src/index.ts#L93-L99)）：

> The **last disposed definition** captured by the Session supplies the notice; omission uses a notice naming the section. **A remaining or newly registered definition is compared as ordinary source text.**

实现见 [`index.ts:720-748`](../packages/core/system-prompt/src/index.ts#L720-L748)：遍历所有注册，只要有**任何一个**还活着就 `break`（不退役）；否则取 `disposedAt` **最大**的那个定义作为通告来源。

还有一条防"僵尸指令"的检查（[`index.ts:737-740`](../packages/core/system-prompt/src/index.ts#L737-L740)）：

```ts
if (!admittedNames.has(name)) {
  retained.delete(name)
  continue
}
```

**只有这个 Session 曾经提交过这个名字，才需要发退役通告**——从来没出现过的名字直接忘掉。

---

## 8.4 `assemble()` 的完整流程

[`index.ts:693-832`](../packages/core/system-prompt/src/index.ts#L693-L832)。这是本章的核心。逐步拆：

### ① 先捕获，再让出

```ts
// Committed names and provider values are captured before the waterfall can yield.
const session = context.session
const committed = session === undefined ? undefined : this.admission.stateOf(session)
const retained = context.session === undefined
  ? new Map<string, SectionRegistration[]>()
  : this.sessionSources.get(context.session) ?? new Map<string, SectionRegistration[]>()
if (context.session !== undefined) this.sessionSources.set(context.session, retained)
```

那条注释是**并发正确性的关键**：`assemble()` 后面会 `await` waterfall。如果在 await 之后才读已提交状态，期间别的写入就会让"比较的基准"和"捕获的内容"来自不同时刻。

### ② 遍历 scope 链：外层的先访问，后来的覆盖

```ts
const scopeLayers = this.layers.chainLayers(scope)
const visibleLayers = [this.layers.global, ...scopeLayers]
const sectionByName = new Map<string, PromptSection & { retire?: true }>()
const visibleRegistrations = new Map<string, SectionRegistration[]>()
for (const layer of visibleLayers) {
  for (const [name, registrations] of layer.sections) {
    const inherited = visibleRegistrations.get(name) ?? []
    visibleRegistrations.set(name, inherited.concat(registrations))
    for (const registration of registrations) sectionByName.set(name, registration.definition)
  }
}
```

**从全局开始，逐层向内，后来的覆盖先前的。** 所以"最近的 scope 胜出；同一 scope 内最新注册胜出"（[`README.md:28`](../packages/core/system-prompt/README.md#L28)）是这段循环的直接结果。**兄弟 scope 互不影响**——因为它们的链不重合。

### ③ 退役判定

见 §8.3。关键规则：**任何一个还活着就不退役；全死光了才由最后销毁的定义发通告。**

### ④ 变量求值

```ts
const variables: Record<string, string | undefined> = {}
for (const layer of visibleLayers) {
  for (const [name, provider] of layer.variables.entries()) {
    variables[name] = provider(context)
  }
}
```

同样是**外层先、内层覆盖**——这就是"带作用域的变量遮蔽同名全局变量"。

### ⑤ 收集工具 schema

```ts
const providers = visibleLayers.flatMap(layer => [...layer.toolProviders.values()])
const collected: ToolSchema[] = []
const knownNames = new Set<string>()
for (const provider of providers) {
  const result = provider(context)
  const schemas = result.schemas.map(({ name, description, parameters, deferLoading }): ToolSchema => ({
    name, description,
    parameters: structuredClone(parameters),
    ...deferLoading === true ? { deferLoading } : {},
  }))
  collected.push(...schemas)
  const acceptedKnownNames = result.knownNames ?? schemas.map(tool => tool.name)
  for (const name of acceptedKnownNames) knownNames.add(name)
}
```

注意两个刻意分开的集合：

| | 内容 |
|---|---|
| `collected`（= `schemas`） | 本次组装**实际可见**的工具 |
| `knownNames` | **restriction 之前的名字全集** |

`parameters` 被 `structuredClone` 了一份——**投影出窄视图时不做浅拷贝**，防止调用方改到原定义。

关于"系统提示词里为什么要包含工具 schema"（[`README.md:121`](../packages/core/system-prompt/README.md#L121)）：

> Tool schemas are part of the assembly **by design** — "what the model is told it can do" is **one coherent thing**, even though adapters transmit schemas as a separate wire field.

**"你被告诉能做什么"是一个整体**——虽然适配器最终把它放在 wire 的另一个字段里。

### ⑥ complete 唯一性检查 + 文本求值

```ts
const sectionDefinitions = [...sectionByName.values()].sort(comparePromptSections)
const completeSections = sectionDefinitions.filter(section => section.complete === true)
if (completeSections.length > 1) {
  throw new Error(`multiple complete prompt sections are active: ${...}`)
}
```

### ⑦ 工具排序

[`index.ts:284-304`](../packages/core/system-prompt/src/index.ts#L284-L304)：

```ts
function orderTools(tools: ToolSchema[], toolOrder: string[] | undefined, knownNames: ReadonlySet<string>): ToolSchema[] {
  const reserved = tools.find(tool => tool.name === TOOL_ORDER_REST)
  if (reserved !== undefined) {
    throw new Error(`tool provider returned reserved tool name "${TOOL_ORDER_REST}" ...`)
  }
  if (toolOrder === undefined) return tools.sort(compareToolNames)
  const unknown = toolOrder.filter(name => name !== TOOL_ORDER_REST && !knownNames.has(name))
  if (unknown.length > 0) {
    throw new Error(`toolOrder lists unregistered tool${unknown.length > 1 ? 's' : ''} ...; known tools: ${...}`)
  }
  ...
}
```

三条校验：保留名不能被工具占用、`toolOrder` 里的名字必须**已知**（用 `knownNames`，所以被 restrict 掉的也算已知）、**恰好一个** rest 条目（在配置加载时检查）。

### ⑧ 上下文过滤

```ts
const runtimeContextSuppressed = visibleLayers.some(layer => !layer.runtimeContextSuppressors.isEmpty())
...
const contexts = [...contextByName.values()]
  .filter(entry => !runtimeContextSuppressed || entry.required === true)
  .sort((a, b) => a.order - b.order)
  .map(entry => resolveContext(entry, context))
```

`suppressRuntimeContext()` 只隐藏**可选**上下文；`required: true` 的留着。多个 suppressor 组合（`some` 而非 `every`），但**只影响本 scope 链**。

### ⑨ waterfall 与收尾

```ts
const transformed = await this.ctx.waterfall(
  scopeTarget(this, scope), 'system-prompt/assemble', assembly, context,
  () => Promise.resolve(assembly),
)
```

然后按顺序做三件收尾：

1. **重新排序**（waterfall 可能打乱了顺序）。
2. **恢复 complete 独占**。
3. **重新过滤上下文**（waterfall 可能加了新的）。

最后是渲染阶段（[`index.ts:820-831`](../packages/core/system-prompt/src/index.ts#L820-L831)）：

```ts
const renderedSections = presentation.sections.map((section): RenderedSection => {
  const text = section.interpolate === false ? section.text : interpolate(section, presentation.variables, 'section')
  ...
})
assertDistinctSections(renderedSections)
```

**插值 → 修剪（`text.trim()`）→ 去重断言**。注意顺序：**先插值再修剪**，因为插进来的变量值可能带空白。

`assertDistinctSections`（[`admission.ts:72-79`](../packages/core/system-prompt/src/admission.ts#L72-L79)）保证名字非空且不重复——**因为名字是日志里追踪来源的唯一依据**。

---

## 8.5 `systemUpdates()`：增量还是重建

`assemble()` 返回的 `PromptAssembly` 带一个闭包（[`index.ts:181-188`](../packages/core/system-prompt/src/index.ts#L181-L188)）：

```ts
export interface PromptAssembly extends PromptPresentation {
  systemUpdates: (retry: boolean) => readonly SystemUpdate[]
  tools: ToolSchema[]
}
```

**注意它是一个函数而不是数组** —— 因为它要在**调用时**（而不是组装时）比较已提交状态。这解释了 [`README.md:135`](../packages/core/system-prompt/README.md#L135)：

> `PromptAssembly.systemUpdates()` compares the captured sections with the **Session's committed projection when called** ...

决策逻辑全在 [`admission.ts:87-147`](../packages/core/system-prompt/src/admission.ts#L87-L147)：

### 分支一：需要重建

```ts
if (state.needsRebuild) {
  return { kind: 'rebuild', message: rebuildSystemPrompt(previous, eligibleSections, complete) }
}
```

### 分支二：complete 状态变了

```ts
if (complete !== state.complete) {
  return { kind: 'append', messages: [replaceSystemPrompt(state, sections, eligibleSections)] }
}
```

### 分支三：算差集

```ts
const updates: RenderedSection[] = []
for (const section of eligibleSections) {
  const committed = previous.get(section.name)
  if (section.kind === 'retired') { updates.push(section); continue }
  if (committed === undefined) {
    if (complete || section.text.length > 0) updates.push(section)   // ← 新段
    continue
  }
  if (committed.text !== section.text || committed.order !== section.order) updates.push(section)
}
if (updates.length === 0) return { kind: 'append', messages: [] }
```

**只推送真正变化的段**：新段（空文本在非 complete 下不推）、文本变了、**order 变了**。

然后决定要不要给每段加替换通告（[`admission.ts:127-141`](../packages/core/system-prompt/src/admission.ts#L127-L141)）：

```ts
const committed = previous.get(section.name)
if (committed === undefined || committed.text === section.text) {
  // New sections and order-only updates need no replacement notice.
  appendSection(result, section)
  continue
}
```

**新段和"只改了 order"的段不发替换通告**——因为内容没变，模型不需要知道"它挪位置了"。

没有显式 `replacement` 时，通告文本按文本是否为空分两种：

```ts
notice = section.text.length === 0
  ? `The earlier instructions from ${section.name} no longer apply.`
  : `The following replaces the earlier instructions from ${section.name}.`
```

### 首次提交必须占一个 head

[`index.ts:840-845`](../packages/core/system-prompt/src/index.ts#L840-L845)：

```ts
if (admission.kind === 'append') {
  // The first commitment reserves a system head even without instructions.
  const messages = admission.messages.length === 0 && session.surface.nodes.length === 0
    ? [createMessage({ role: 'system', content: [], source: { kind: 'system-prompt', sections: [] } })]
    : admission.messages
  return messages.map(message => ({ message, intent: { surfaceOp: 'append' } }))
}
```

**即使一个段都没有，第一次组装也要写一条空系统消息。** 这对应第 5 章那条："The first accepted assembly reserves node 0, **even with empty content**."——**位置必须被占住**，否则之后所有 `replace` 的范围引用都无从谈起。

---

## 8.6 压缩后的重建

这是第 6 章那句"压缩后重建系统头"的完整实现。

### `needsRebuild` 从哪来

[`projection.ts`](../packages/core/system-prompt/src/projection.ts) 是一个 **session projection**（第 13 章会展开这个机制），从日志折叠出已提交的段状态。它的 `apply`：

```ts
function apply(state: SectionAdmissions, event: SessionEvent): SectionAdmissions {
  const eventType: string = event.type
  if (eventType === 'compaction/summary') {
    return state.needsRebuild ? state : { ...state, needsRebuild: true }     // ← 压缩 → 需要重建
  }
  if (event.type !== 'system/message') return state

  const message = event.data.message
  const source = message.source
  // Earlier releases, format migrations, and importers write whole prompts or placeholders without sections.
  if (source.sections === undefined) return { sections: [], complete: false, needsRebuild: true }  // ← 也算
  if (!source.reset && source.sections.length === 0) return state
  ...
  return {
    sections: [...sections.values()],
    complete: source.complete === true,
    // Only the reset that ends a rebuild is written while one is pending.
    needsRebuild: source.reset ? false : state.needsRebuild,
  }
}
```

**两个触发点**：`compaction/summary` 事件，或一条**没有 `source.sections` 的系统消息**（老版本、格式迁移、导入器写的整段提示词）。

**清除条件**：`source.reset`——也就是"重置型"的系统消息。而重建写出来的消息正是带 `reset: true` 的（[`admission.ts:172-176`](../packages/core/system-prompt/src/admission.ts#L172-L176)）。

### 重建的写法与顺序

[`index.ts:848-861`](../packages/core/system-prompt/src/index.ts#L848-L861)：

```ts
const [head, ...additions] = session.surface.systemNodes
const updates: SystemUpdate[] = []
for (const { seq, isEmpty } of additions) {
  if (isEmpty) continue
  const message = createMessage({ role: 'system', content: [], source: { kind: 'system-prompt', sections: [] } })
  updates.push({ message, intent: { surfaceOp: { op: 'replace', startSeq: seq, endSeq: seq }, sourceEventSeqs: [seq] } })
}
// A head reset completes recovery; write it last so interrupted cleanup stays pending.
updates.push({ message: admission.message, intent: head === undefined
  ? { surfaceOp: 'append' }
  : { surfaceOp: { op: 'replace', startSeq: head.seq, endSeq: head.seq }, sourceEventSeqs: [head.seq] } })
return updates
```

**顺序极其重要**：

1. 先把所有**非空的后继**系统消息**逐个替换成空消息**（清掉增量）。
2. **最后**替换 head。

注释说明了理由：**"write it last so interrupted cleanup stays pending"**。如果中途被打断，`needsRebuild` 仍然是 `true`（因为清尾还没做），下次会重来——**不会留下一个"头是新的、尾巴还是旧的"的错乱状态**。

这也解释了 [`README.md:139`](../packages/core/system-prompt/README.md#L139)：

> This requirement **survives discarded assemblies and restart** until the loop commits the rebuilt head; **idle inspection retains the previous instructions until then**.

### `systemUpdates(retry)` 的语义

[`index.ts:835-838`](../packages/core/system-prompt/src/index.ts#L835-L838)：

```ts
private systemUpdates(session: Session, sections: readonly RenderedSection[], retry: boolean): SystemUpdate[] {
  const state = this.admission.stateOf(session)
  // System changes that another writer logs between attempts wait for the next assembly.
  if (retry && !state.needsRebuild) return []
  ...
```

| 调用 | 行为 |
|---|---|
| 首次尝试（`retry: false`） | 算差集，追加普通增量 |
| **重试**（`retry: true`） | **默认返回空**——除非 `needsRebuild` |

**重试不重复提交系统增量**（第 6 章讲过："Retries reuse committed history without ... repeating ... user admission"），但**如果期间发生了压缩，就必须重建**。这正好对应第 6 章 `step()` 里那句 `assembly.systemUpdates(!firstAttempt)`。

---

## 8.7 变量插值：找不到就失败

[`index.ts:401-438`](../packages/core/system-prompt/src/index.ts#L400-L438)。四种失败模式：

| 情况 | 结果 |
|---|---|
| 有 `{{` 但**后面有 `}}`** 却构不成合法组 | `malformed prompt variable reference` |
| 有 `{{` 但**后面没有 `}}`** | 当作**字面散文**，原样保留 |
| 名字不匹配 `VARIABLE_NAME`（含 `{{}}` 空名） | `malformed prompt variable reference` |
| 名字合法但**未注册** | `unknown prompt variable ...; registered variables: ...` |
| 已注册但值为 `undefined` | `prompt variable ... has no value for this assembly` |

### 两个设计要点

**第一，未解析引用直接失败，不留空。** 这意味着"忘了注册变量"会在**第一次组装**就炸，而不是让模型收到一段 `{{cwd}}` 字面量。

**第二，用 `Object.hasOwn` 而不是 `in`**（[`index.ts:426`](../packages/core/system-prompt/src/index.ts#L426)）：

```ts
// Do not resolve unregistered names through Object.prototype.
if (!Object.hasOwn(variables, name)) {
```

否则 `{{constructor}}`、`{{toString}}` 之类会从原型链上取到东西——**一类典型的原型污染读取**。

### 一个真实踩过的坑：`{{cwd}}`

[`README.md:99`](../packages/core/system-prompt/README.md#L99) 专门警告了一条：

> Custom persona templates **must not depend on a built-in `{{cwd}}` variable**: the loop **does not register it**, so unresolved references **fail prompt assembly before any model request**. Remove the `Your working directory is {{cwd}}.` clause from home, profile, or invocation `personaSuffix` settings and preset `suffix` fields... The [working-directory service](../packages/session/working-directory/README.md) supplies the required current-directory context.

**工作目录是通过"运行时上下文"提供的，不是变量。** 而"未解析即失败"这条规则让这个误用**立刻可见**——这正是那条规则的价值。

### `interpolate: false`

用于整段保留字面花括号的场景（生成的工具文档、含 `{{}}` 的目录名）。注意限制（[`README.md:210`](../packages/core/system-prompt/README.md#L210)）：

> **No inline escape syntax in interpolated text** — use `interpolate: false` when a **whole section** must preserve literal braces.

**没有行内转义**，只有整段开关。

---

## 8.8 作用域与两个事件

### 两个事件的分发模式不同

[`index.ts:41-47`](../packages/core/system-prompt/src/index.ts#L41-L47)：

| 事件 | 模式 | 过滤 |
|---|---|---|
| `system-prompt/assemble` | **waterfall** | **scope-filtered** |
| `system-prompt/change` | **emit** | **unfiltered** |

`change` 不过滤的理由（[`README.md:145`](../packages/core/system-prompt/README.md#L145)）：

> Registry-change notifications (`system-prompt/change`) are **unfiltered because global changes affect every scope**.

**全局注册变了，每个 scope 的组装结果都可能变**——所以通知必须广播。而 `assemble` 只关心当前 scope 的监听器。

### 遮蔽规则

[`README.md:145`](../packages/core/system-prompt/README.md#L145)：

> Assembly resolves section names **from global to nearest scope, taking the latest live registration within each layer before evaluating text callbacks**. Scoped contexts and variables **shadow** enclosing values; tool providers **combine**.

三种输入三种合并策略：

| 输入 | 合并方式 |
|---|---|
| sections | **遮蔽**（最近胜出） |
| contexts | **遮蔽** |
| variables | **遮蔽** |
| **tool providers** | **合并**（全部叠加） |

工具是"合并"而不是"遮蔽"——因为工具是**加法式**的能力（多装一个插件就多几个工具），而提示词段是**占位式**的（同一个位置只能有一段）。

---

## 8.9 运行时上下文与 `agent.inject()`

### 两条完全不同的路

| | `systemPrompt.section()` | `agent.inject()` |
|---|---|---|
| 落到哪 | 系统消息 | **user-role 消息** |
| 谁组装 | `ctx.systemPrompt` | **AgentLoop 的 `RuntimeContextProjection`** |
| 何时生效 | 下次组装 | 下次**步骤边界**认领 |
| 唤醒驱动器 | —— | **不会** |

第 6 章讲过 `inject` 的一条宽松语义（[`runtime-types.ts:263-270`](../packages/core/agent/src/runtime-types.ts#L263-L270)）：

> It may **miss a request whose pre-step already claimed its batch**.

所以"注入"是**尽力而为**的，不是保证送达。

### `RuntimeContextProjection` 的三个机制

[`runtime-context.ts`](../packages/core/agent-loop/src/runtime-context.ts)（93 行）。

**① 从日志恢复**（[`runtime-context.ts:46-55`](../packages/core/agent-loop/src/runtime-context.ts#L46-L55)）：

```ts
const surface = new Set(session.surface.nodes)
for (const event of eventsNewestFirst(session)) {
  if (event.type !== 'user/message' || !isOwned(event.data)) continue
  this.retained ??= null
  if (surface.has(event.seq)) {
    this.retained = { seq: event.seq, sections: sectionsOf(event.data) }
    break
  }
}
```

**从最新往回扫，找最后一个还在 surface 上的 runtime-context 消息。** 注意 `this.retained ??= null` —— 它记录了"曾经存在过"和"现在没有"的区别（`undefined` vs `null`）。

**② 被替换时失效**（[`runtime-context.ts:57-66`](../packages/core/agent-loop/src/runtime-context.ts#L57-L66)）：

```ts
ctx.on('session/event', (subject, event) => {
  if (subject !== session) return
  if (event.type === 'user/message' && isOwned(event.data)) {
    this.retained = { seq: event.seq, sections: sectionsOf(event.data) }
  } else if (this.retained
    && isReplacementSurfaceEvent(event)
    && event.sourceEventSeqs?.includes(this.retained.seq) === true) {
    this.retained = null
  }
})
```

**如果某个替换操作把当前快照遮蔽了，就标记为"无"** —— 因为压缩可能把旧的运行时上下文摘要掉了。

**③ 只在真的不同才产出**（[`runtime-context.ts:76-92`](../packages/core/agent-loop/src/runtime-context.ts#L76-L92)）：

```ts
project(sections: readonly ContextSnapshotSection[]): UserMessage | undefined {
  const previous = this.retained?.sections
  if (this.retained === undefined && sections.length === 0) return
  if (previous !== undefined && deepEqualJson(previous, sections)) return
  const intro = this.retained === undefined
    ? 'The following information describes your current session:'
    : 'The following information describes your current session. It replaces earlier versions of this context, including any retained in conversation summaries.'
  const body = sections.map(section => section.text).join('\n\n')
    .replace(/<\/system-reminder\s*>/gi, tag => `<\\${tag.slice(1)}`)
  const snapshot = sections.length === 0
    ? CLEARED
    : `<system-reminder>\n${intro}\n\n${body}\n</system-reminder>`
  return createUserMessage({
    content: [{ type: 'text', text: snapshot }],
    source: { kind: SOURCE, form: 'snapshot', sections },
  })
}
```

四个细节：

1. **`deepEqualJson(previous, sections)` 做深比较**——所以比较的是"有序名字 + 文本"（[`agent-loop/README.md:128`](../packages/core/agent-loop/README.md#L128)：**"independently of reminder wording"**）。措辞变了但内容没变，**不发新快照**。
2. **首次和后续的措辞不同**：首次说"这是你当前会话的信息"，后续多一句 **"It replaces earlier versions of this context, including any retained in conversation summaries."**——因为后续快照要覆盖可能已被压缩进摘要的旧值。
3. **`sections.length === 0` 时发一条 `CLEARED`**——显式撤销，而不是沉默。
4. **`</system-reminder>` 被转义**（[`runtime-context.ts:84`](../packages/core/agent-loop/src/runtime-context.ts#L84)）：

   ```ts
   .replace(/<\/system-reminder\s*>/gi, tag => `<\\${tag.slice(1)}`)
   ```

   对应 [`agent-loop/README.md:128`](../packages/core/agent-loop/README.md#L128) 的一句重要澄清：

   > Closing `system-reminder` tags ... are escaped in message text while recorded sections retain their original text; **this framing is a formatting convention, not a security boundary**.

   **重要：这是格式约定，不是安全边界。** 不要指望用标签转义来防提示注入。

5. **`source.form === 'snapshot'`** —— 这正是第 4 章那个 `ContextFormed` 判别联合的落地：选了 `snapshot` 就必须带 `sections`。

---

## 8.10 扩展点与定制指引

| 你想做的事 | 用哪个 | 注意 |
|---|---|---|
| 加一段系统提示词 | `ctx.systemPrompt.section()` | **order 用 `getSectionOrder(name)`**，不要写裸数字 |
| 只对某个 agent 生效 | 在 `agent.ctx` 上注册 | 最近的 scope 胜出 |
| 完全接管系统提示词 | `complete: true` | 只能有一个；waterfall 改不了它 |
| 段落变更时通知模型 | `replacement` | 内容没变（只改 order）时不会发 |
| 插件卸载时收尾 | `retirement` | 只在"该 Session 提交过且全部注册消失"时发 |
| 加一个提示词变量 | `ctx.systemPrompt.variable(name, fn)` | 返回 `undefined` 会让组装**失败** |
| 让某段保留字面花括号 | `interpolate: false` | 只能整段，没有行内转义 |
| 注入每次变化的会话信息 | `ctx.systemPrompt.context()` | 进 user-role 快照，保住系统提示词缓存 |
| 暂时隐藏可选运行时上下文 | `ctx.systemPrompt.suppressRuntimeContext()` | `required: true` 的不受影响 |
| 提供工具 schema | 通常不用手动做 | `ToolRuntime` 自动注册 |
| 给某个 agent 注入一次性上下文 | `agent.inject(message)` | 尽力而为，可能错过已认领的步骤 |

### 三条已知限制

[`README.md:208-211`](../packages/core/system-prompt/README.md#L208-L211)：

- **部署文案只能来自配置/组合**：这个插件注册部署人设默认值，组合插件通过 `section()` 覆盖段名。**没有终端用户编辑提示词的 API。**
- **来源的生命周期是进程本地的**：重启会丢掉"已销毁但还没提交退役通告"的来源，所以重启后恢复的历史里**可能残留**某来源的旧指令。
- **`toolOrder` 配错在第一次组装（首轮）才暴露，不是启动时**——只有形状违规在配置加载时抛。

---

## 8.11 本章自检

1. section 和 context 分别落到请求的哪个位置？为什么这个区分对缓存重要？
2. `SECTION_ORDERS` 为什么要集中分配？插件该怎么拿 order？
3. `complete: true` 有哪四条语义？waterfall 能改它吗？
4. `replacement` 和 `retirement` 分别何时发？退役通告由谁提供文本？
5. `assemble()` 第一步为什么要"先捕获再让出"？
6. 为什么系统提示词里要包含工具 schema，而不是单独传？
7. `systemUpdates()` 为什么是函数而不是数组？
8. "新段和只改 order 的段不发替换通告"——为什么不发？
9. 第一次组装即使没有任何段也要写一条空系统消息，为什么？
10. `needsRebuild` 由哪两个来源设置？由什么清除？
11. 重建时为什么必须先清空后继、最后替换 head？顺序反了会怎样？
12. `systemUpdates(true)`（重试）什么时候仍然会返回内容？
13. `{{cwd}}` 为什么会导致组装失败？这个"失败"是好事还是坏事？
14. 为什么变量查找用 `Object.hasOwn` 而不是 `in`？
15. `RuntimeContextProjection` 怎么判断"内容真的变了"？为什么措辞变化不算？
16. `</system-reminder>` 转义是安全措施吗？
17. tool providers 是"合并"而 sections 是"遮蔽"——为什么策略不同？

---

## 下一章

第 9 章进入**能力 seam 与执行世界**：`fs` / `shell` / `subprocess` / `sandbox` / `approval`。你会看到 DSH 最重要的一条替换性主张——"把文件系统与进程提供方指向远程沙箱，Bash、PTY 和 LSP 就一起搬过去了，不需要提供方专用 fork"——是怎么靠 seam 做到的，以及 `resolve(request) → spec`、`ConfinedArgv`、fail-closed 沙箱策略的具体实现。
