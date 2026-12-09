# 第 14 章 上下文治理：compaction / token-meter / spill / session-title

> 对应代码：[`packages/compaction`](../packages/compaction/)（5 个包）· [`packages/llm/token-meter`](../packages/llm/token-meter/) · [`packages/spill`](../packages/spill/) · [`packages/session/session-title`](../packages/session/session-title/)
> 官方参考：各包 README · [`compaction.zh.md`](../docs/subsystems/compaction.zh.md) · [`token-meter.zh.md`](../docs/subsystems/token-meter.zh.md) · [`spill.zh.md`](../docs/subsystems/spill.zh.md)

## 本章目标

第 5 章讲了日志、第 8 章讲了系统提示词。但**上下文窗口是有限的资源**——本章讲 DSH 怎么管理它。读完你能回答：

1. `compaction` 的三个抽象操作是什么？为什么"日志里的 `compaction/start`/`end` 括号**就是锁**"？
2. 为什么压缩的摘要骑在一条 **`user/message` 替换**上，而不是自己造一个事件类型？
3. 压缩边界为什么必须"工具配对平衡"？为什么安全边界靠**内容**判断而不是步骤标记？
4. `compaction/start` 到 `compaction/end` 之间崩溃会怎样？为什么这比"假称成功"好？
5. `compaction-basic` 的阈值公式是什么？`headroomTokens` 为什么是 65536？
6. `token-meter` 为什么叫"**重放测量**"？它凭什么便宜、确定、且不需要模型调用？
7. 什么时候可以复用 provider 报的 usage？条件为什么那么严？
8. `spill` 的"两端各得一半预算"是怎么切的？失败时为什么保留原始内容？

---

## 14.1 四个机制各管什么

| 机制 | 管什么 | 触发 |
|---|---|---|
| [`compaction`](../packages/compaction/) | **把旧历史换成摘要** | 压力阈值 / 上下文溢出 / 手动 |
| [`token-meter`](../packages/llm/token-meter/) | **测量压力** | 每次组装（纯折叠，无副作用） |
| [`spill`](../packages/spill/) | **超长工具输出溢出到文件** | 单次工具结果超预算 |
| [`session-title`](../packages/session/session-title/) | 会话标题（**永不进模型输入**） | 首条人类消息 / 异步生成 / 手动重命名 |

四者构成一个完整的"上下文经济"：

```
token-meter 测量压力  →  compaction 决定压缩
       ↓                        ↓
   单条超长结果 → spill 溢出到文件（不占窗口）
       ↓
   标题另存（不进模型）
```

---

## 14.2 `compaction`：一个 seam 加四个配套包

[`packages/compaction/README.md:29-33`](../packages/compaction/README.md#L29-L33)：

| 包 | 角色 | `ctx` 键 |
|---|---|---|
| [`compaction`](../packages/compaction/compaction/) | 共享的压缩契约 | `ctx.compaction` |
| [`compaction-basic`](../packages/compaction/compaction-basic/) | 随压力自动压缩旧历史 | 注册 `ctx.compaction` |
| [`compaction-tool-result-pruner`](../packages/compaction/compaction-tool-result-pruner/) | **修剪超长工具输出**，让需要压缩的历史更少 | `ctx.toolResultPruner` |
| [`compaction-image-offload`](../packages/compaction/compaction-image-offload/) | 图片超出预算时替换为占位符 | 监听 `agent/request-error` |
| [`command-compact`](../packages/compaction/command-compact/) | `/compact` 命令 | 注册到 `ctx.commands` |

**注意第 3 行**：pruner 是对压缩的**替代**（更便宜的前置手段）——能修剪掉的东西就不用摘要。这体现了优先级的取舍：**摘要要花一次模型调用，修剪不要。**

### 三个抽象操作

[`compaction/src/index.ts`](../packages/compaction/compaction/src/index.ts)：

| 操作 | 行 | 用途 |
|---|---|---|
| `compactIfNeeded(agent, trigger, signal)` | [136](../packages/compaction/compaction/src/index.ts#L136) | 自动：`pressure` 或 `context-overflow` |
| `compactNow(agent, signal, sourceCommandId?)` | [162](../packages/compaction/compaction/src/index.ts#L162) | 手动，**低于阈值也压缩** |
| `compactRegion(start, end, agent, signal)` | [188](../packages/compaction/compaction/src/index.ts#L188) | 压缩**显式指定的平衡区间** |

`compactRegion` 的参数约束（[`index.ts:168-179`](../packages/compaction/compaction/src/index.ts#L168-L179)）：

> `start` and `end` name an inclusive span **by surface position, not numeric seq order**; **replacements can make visible seqs non-monotonic**. Both edges must be **balanced** so assistant tool calls remain paired with their results.

**"按 surface 位置，不是 seq 数值顺序"** —— 因为第 5 章的 `replace` 操作会让可见的 seq 变成**非单调**的。所以按"第几个节点"定位，而不是按"seq 多大"。这是一个很容易搞错的细节。

### 四条设计承诺

[`compaction/README.md:69-74`](../packages/compaction/compaction/README.md#L69-L74)：

| 承诺 | 内容 |
|---|---|
| **抽象契约 + 具体后端** | 接口只说"压缩做什么"；策略、保留、摘要归 provider |
| **Session 与 LLM 词汇是契约的一部分** | 操作作用于 `Session`，摘要用 `ContentBlock`——**刻意偏离"只依赖 Cordis"的通用指引** |
| **日志记录里的括号就是锁** | `compaction/start` 在摘要让出前追加，`compaction/end` 释放 |
| **surface 恰好被改一次** | 摘要在括号内骑在一条 `user/message` 替换上；**所有 `compaction/*` 事件都是 log-only** |

第 2 条值得单独说：[`README.md:72`](../packages/compaction/compaction/README.md#L72) 承认这是"a **deliberate deviation** recorded in the historical compaction capability-seam Agent Note"。也就是说——**DSH 有"Service Definition 只依赖 Cordis"的通用偏好，但这里有意违反了它，并把理由记在决策记录里。** 这是一个很好的示范：规则允许有例外，但例外必须留档。

### "日志里的括号就是锁"

[`README.md:73`](../packages/compaction/compaction/README.md#L73)：

> **The log-recorded bracket is the lock.** `compaction/start` is appended **before summarization yields** and `compaction/end` releases; **every failure makes exactly one close attempt**, and **a failed close leaves the unmatched start as the intentional `busy` signal**.

为什么这是个好设计：

- **锁在日志里**，所以跨进程、跨重启都有效（不像内存锁）。
- **`compaction/start` 在任何异步操作之前追加** —— 所以"让出"之后就不可能有两个并发压缩了。
- **失败的 close 留下一个未匹配的 start**，它**就是** `busy` 信号——不需要额外的状态。

崩溃时的行为（[`README.md:97`](../packages/compaction/compaction/README.md#L97)）：

> The replacement sits **inside** the lock bracket, so **a crash between `compaction/start` and `compaction/end` leaves a detectable orphaned lock rather than a `compaction/end` that falsely claims success**.

**崩溃留下一个可检测的孤儿锁，而不是一个谎称成功的结束标记。** 这正是第 5 章"仅追加"约束在并发控制上的应用：**你不能撤回一个错误的 `end`，但可以检测一个缺失的 `end`。**

### 怎么判断哪个 `start` 还是活的

[`compaction/README.md:111`](../packages/compaction/compaction/README.md#L111)：

> Tail inspection finds **the latest unmatched `compaction/start` and the newest `session/end-seed`**; **an unmatched start after that boundary is live and reports `busy`, while an older one is stale evidence from a prior process lifecycle**. A live bracket cannot cross a `turn/start` or `turn/end`.

**靠 `session/end-seed` 划界**——这正是第 5 章那个标记的用途："separates inherited or restored history from later lifecycle-owned work"。

而且有一条很细的说明（[`README.md:111`](../packages/compaction/compaction/README.md#L111)）：

> The markers are **lock time points, not an exclusive container**: an idle `inject()` may append unrelated context **between** a manual start and end, so the manual path **revalidates its selected span rather than demanding whole-surface equality**.

**括号是"时间点"，不是"排他容器"。** 中间可能有无关的上下文被注入（比如空闲时的 `inject()`），所以手动路径**重新校验它选中的区间**，而不是要求整个 surface 不变。这是一个"锁的粒度恰好够用"的例子——粗到能互斥，细到不误伤。

### surface 恰好被改一次

[`README.md:74`](../packages/compaction/compaction/README.md#L74)：

> **The surface is mutated exactly once.** The summary rides on a `user/message` replacement inside the bracket; **all `compaction/*` events stay log-only**.

**摘要不是一种新的事件类型**，而是一条带 `surfaceOp: { op: 'replace' }` 的 `user/message`。好处：

- 消费方（UI、导出、SDK）不需要理解"压缩"这个概念就能正确渲染历史。
- 第 5 章那套 surface 机制直接复用，不需要为压缩加特例。

而 `compaction/*` 事件**全是 log-only**——它们记录"发生了什么"，但**不参与模型历史**。

---

## 14.3 `tool-pairing`：安全边界靠内容判断

[`compaction/src/tool-pairing.ts`](../packages/compaction/compaction/src/tool-pairing.ts) 的模块注释开门见山：

> Tool-pairing balance over a session surface. **Compaction changes surface positions, so safe cuts are derived from tool-call/result content in current surface order rather than step markers.**

**为什么不能用步骤标记？** 因为压缩会改变 surface 位置——一个 `step/start` 的"位置"可能已经不在原来的地方了。而 **`tool/call` 与 `tool/result` 的配对关系是内容性质的**，不受位置变化影响。

[`tool-pairing.ts:99-108`](../packages/compaction/compaction/src/tool-pairing.ts#L99-L108) 的增量：

```ts
function eventDelta(event: SessionEvent): number {
  switch (event.type) {
    case 'assistant/message':
      return event.data.message.content.filter(block => block.type === 'tool-call').length
    case 'tool/result':
      return -1
    default:
      return 0
  }
}
```

**一个助手消息可能发起 N 个工具调用（+N），每个结果 -1。** 累计值不为零的地方就是"不平衡的切点"。

缓存结构（[`tool-pairing.ts:9-23`](../packages/compaction/compaction/src/tool-pairing.ts#L9-L23)）：

```ts
interface BalanceCache {
  /** Surface rewrite generation this state describes. */
  generation: number
  /**
   * Balance of every surface cut in current order: a surface of N sequences has
   * N + 1 cuts, entry `i` being the cut before sequence `i` and the final entry
   * the cut after the surface tail.
   */
  cutBalanced: readonly boolean[]
  indexBySeq: Map<SessionSeq, number>
  inProgressToolCalls: number
}
```

**N 个事件有 N+1 个切点**（包括首尾两侧），这是区间边界计数的标准做法。

而缓存**绑定到 surface 的重写代际**（[`README.md:91`](../packages/compaction/compaction/README.md#L91)）：

> Each helper validates that the event sequence is in the current surface and **answers from balances cached per cut in surface order, so repeated checks read no events**; **a replace generation rebuilds the cache**, and **missing seqs or an orphan `tool/result` reject as corrupt surface state**.

两个错误都指向同一件事（[`tool-pairing.ts:55-60`](../packages/compaction/compaction/src/tool-pairing.ts#L55-L60)）：

```
tool-pairing balance: surface seq <n> has no matching session event (corrupt surface)
tool-pairing balance: tool/result at surface seq <n> has no matching tool-call (corrupt surface)
```

**孤儿 `tool/result`（没有对应 call）被当成 surface 损坏**——因为第 5 章要求每个 `tool/call` 都有配对结果，反过来一个结果没有配对调用意味着日志不合法。

---

## 14.4 `compaction-basic`：阈值公式

[`compaction-basic/README.md:64`](../packages/compaction/compaction-basic/README.md#L64)：

> With context window `W`, effective request output cap `O`, and headroom `B`, the default trigger is **`floor(min(W × 0.8, W − O − B))`**, where `B = 65,536` tokens. **Retention keeps the newest 16% of `W − O` verbatim.**

**两个量的关系**：

| | 公式 | 含义 |
|---|---|---|
| **触发阈值** | `floor(min(W × 0.8, W − O − headroomTokens))` | 超过就开始压缩 |
| **保留量** | `retainRatio`（默认 0.16）× `(W − O)` | 保留多少最近历史**逐字不动** |

**为什么是 `min` 而不是其中一个？** 因为两个约束都要满足：

- `W × 0.8` —— "不要用到窗口的 80% 以上"（比例约束）
- `W − O − B` —— "必须给输出和余量留够空间"（绝对约束）

取较小者，**等于同时满足两个条件**。

`headroomTokens` 默认 **65536**，理由在注释里（[`README.md:68`](../packages/compaction/compaction-basic/README.md#L68)）："Additional pressure headroom **beyond the routed output reservation**"。也就是说，`O` 已经为输出留了空间，`B` 是在那之上**再留一层**——为了应对估算误差和 provider 侧的开销。

一条实用警告（[`README.md:90`](../packages/compaction/compaction-basic/README.md#L90)）：

> The default 65,536-token headroom **does not fit a window of that size or smaller**; set `modelPolicies[].headroomTokens` for that route.

**小窗口模型必须显式配 `headroomTokens`**——否则 `W − O − B` 会变成负数。

### 模型切换：在 pre-step 测量，失败不丢输入

这是本节我认为最精巧的一段（[`README.md:88`](../packages/compaction/compaction-basic/README.md#L88)）：

> When a step's selected provider/model differs from the latest durable route, automatic compaction measures the existing history **against the destination model's capacity, output reservation, and pressure policy at `agent/pre-step`**, **before the claimed input is committed to the step**, so **a failure returns that input to the queue instead of losing it**.

**时机选在 `agent/pre-step`** —— 这是第 6 章那个 waterfall，信息量在于：

- 此时**已经领取了消息，但还没提交**（第 6 章 §6.6 那条"取消什么都不提交"的同一个窗口）。
- 所以"目标模型装不下这段历史"时，**输入会被还回队列**，不会消失。

而摘要由哪个模型写，规则很讲究：

| 阶段 | 用哪个模型 |
|---|---|
| 会话已有助手消息之后 | **产生最新助手消息的那个模型** |
| 第一条助手消息之前 | 最新请求头 → `AgentOptions` 对 |
| 显式配置了摘要目标 | 显式配置优先 |

而且注释解释了为什么（[`README.md:88`](../packages/compaction/compaction-basic/README.md#L88)）：

> **a newly selected model is not used until it has answered**

**新选的模型在它答过一次之前不参与摘要** —— 因为你对它的行为还没有任何证据。这个保守取向和"未解析变量即失败"、"歧义即报错"是一致的。

失败时的行为也很明确：报 `MODEL_SWITCH_COMPACTION_FAILED`，**保留原来的请求头**，而"已完成的修剪或压缩**即使后续尝试失败也留在会话里**"。

---

## 14.5 配套：pruner 与 image-offload

### tool-result-pruner

[`packages/compaction/README.md:31`](../packages/compaction/README.md#L31)："Trims oversized tool outputs so less history needs condensing"。

**顺序很重要**：先在**低层**把单条超长结果裁掉（不需要模型调用），再在**高层**压缩整段（需要模型调用）。能省一次模型调用就省。

### image-offload

[`packages/compaction/README.md:32`](../packages/compaction/README.md#L32)："Replaces over-budget request images with placeholders when an image-capable route rejects a request"。

它监听的是 **`agent/request-error`**（第 6 章那个"重试的唯一官方入口"）。这正好对应第 4 章讲的那个错误码：

> `IMAGE_OFFLOAD_REQUIRED` ... naming the additional oldest occurrences (`requiredImageOffload()`)

**第 4 章负责检测并报出"还差几张图要卸载"，本包负责记录卸载决策并重试。** 这是一个跨章闭环。

---

## 14.6 `token-meter`：重放测量

### 为什么叫"重放"

[`token-meter/README.md:32`](../packages/llm/token-meter/README.md#L32)：

> Choose it when several plugins should agree on one replay-based measurement — compaction planning, occupancy UIs, and pressure checks **all read the same fold**. The measurements **replay the durable session log**, so they are **deterministic, cost no model calls, and reflect exactly what is logged**.

**三个性质**：

| 性质 | 价值 |
|---|---|
| **确定性** | 同一份日志 → 同一个数，不依赖时机 |
| **零模型调用** | 测量本身不花钱 |
| **精确反映日志** | 数的来源就是即将发出的请求 |

这就是"重放"的含义：**不是问 provider"你会花多少 token"，而是自己按日志重算一遍。**

### 两个操作

[`README.md:36`](../packages/llm/token-meter/README.md#L36)：

> `ctx.tokenMeter` exposes **two operations**. `measure(session, requestHeader?)` returns a detached, deeply immutable snapshot at one consumed-log revision: **`totalTokens` is request-and-response pressure**, and **`surfaceTokens` is the surface-only route-priced total** equal to the sum of `nodes[].tokens`. ... `estimateMessage(message)` prices one message with the fixed heuristic. **Every call clones the positional surface nodes, so measurement is O(surface).**

注意 `measure()` 有一个**可选的 `requestHeader` 覆盖**：

> An optional `requestHeader` override selects **the priced route and pressure fields**; **the node set still describes the current session**.

**可以"用 B 模型的价格给 A 会话的历史定价"** —— 这正是 §14.4 模型切换场景需要的：**换模型前先算一下目标模型装不装得下。**

### 锚点：什么时候能复用 provider 的 usage

这是测量层最讲究的一段（[`README.md:43-45`](../packages/llm/token-meter/README.md#L43-L45)）：

> Provider usage is reused **only when the latest successful call's canonical request envelope matches the measured envelope AND its total is no lower than that call's full route-priced anchor**; otherwise the complete current envelope and surface are estimated.
>
> Surface changes stay **signed relative to a matching anchor** repriced under the same route, **including negative deltas after shrinking replacements**.

**两个条件缺一不可**：

1. **envelope 完全匹配**（provider/model/参数/tools……都一样）
2. **provider 报的总数不低于全量路由定价的锚点**

第 2 条为什么需要？因为如果 provider 的数字**比**你算的完整成本还低，说明它没算全（比如没算某些开销）——那就不能用它当基准，否则会低估。

而"**Signed deltas**"（带符号的增量）说明了缓存策略（[`README.md:45`](../packages/llm/token-meter/README.md#L45)）：

> With unchanged durable output, **the completed call has zero surface delta: its prompt is already included in provider usage**. Later surface changes remain signed deltas against that anchor.

**成功的模型调用之后，surface 增量是零**——因为那次调用的 prompt 已经包含在 provider 的 usage 里了。之后的每次 surface 变化只记一个**增量**。这就是为什么整套测量能是 O(增量) 而不是每次全量重算。

而"**包括收缩替换后的负增量**"——压缩会让历史变小，所以增量可以是负的。

### 三处诚实的"近似"

[`README.md:68`](../packages/llm/token-meter/README.md#L68)：

> **Occupancy is a reference figure, not a billing record: nothing in the harness makes decisions from it, and compaction reads `measure()` instead.** A UI computes occupancy by dividing measured pressure by the separately resolved capacity for the selected model. The `contextBreakdown` figures are **estimates that will not sum to `projectedTokens`**, whose provider anchor **carries exactly the heuristic error — CJK text and JSON schemas underprice badly at four characters per token**.

三条：

1. **占用率是参考值，不是账单记录**；harness 里**没有任何东西**用它做决策——压缩读的是 `measure()`。
2. **`contextBreakdown` 的三个数加起来不等于 `projectedTokens`** —— 前者是启发式估算的构成，后者带 provider 锚点。
3. **四字符每 token 的启发式对中文和 JSON schema 严重低估** —— 明确点名了误差最大的两类内容。

[`estimate.ts`](../packages/llm/token-meter/src/estimate.ts) 的启发式就是"四字符每 token 加块与角色开销"。**DSH 没有假装它是精确的**，而是反复说明它的适用边界，并在需要精确计数时指向 provider tokenizer。

### 四个投影单元

[`README.md:49`](../packages/llm/token-meter/README.md#L49)：三个客户端视图 + 一个 host-only。

| 键 | 内容 |
|---|---|
| `tokenUsage` | 完整日志的 `uncachedInputTokens` / `outputTokens` / `cacheReadTokens` / `cacheWriteTokens` |
| `contextPressure` | 最新 provider 报的 prompt 大小、下一个请求的投影、`contextWindow` |
| `contextBreakdown` | 启发式的 `systemTokens` / `toolsTokens` / `messageTokens` |
| `tokenMeasurement`（host-only） | 头部引用、打开的步骤、最新成功调用的 usage 与输出价格 |

最后那个的状态设计很有意思（[`README.md:49`](../packages/llm/token-meter/README.md#L49)）：

> It contains **no message arrays, tool schemas, attachment data, or price caches**.

**只有定长的事实，没有可重建的位置价格。** 对应的设计原则（[`README.md:82`](../packages/llm/token-meter/README.md#L82)）：

> The service **separates fixed-size recovery facts from rebuildable positional prices**.

**该持久化的只有"小的、不可推导的"事实；可重建的价格缓存不持久化。** 这和第八章 effect 的"重启丢来源"是同一类取舍：把持久化状态压到最小。

还有一处容错（[`README.md:49`](../packages/llm/token-meter/README.md#L49)）：

> **Invalid measurement history records only its first failed position**; unrelated projection updates and checkpoints continue. `measure()` reports the original error at that event, **before committing prices or advancing its cursor**.

**坏记录只记第一个失败位置，其它投影照常工作**；而 `measure()` 在**提交价格或推进游标之前**报错——所以不会留下"半推进"的状态。

---

## 14.7 `spill`：超长输出溢出到文件

### 配置

[`spill-policy/README.md:43`](../packages/spill/spill-policy/README.md#L43)：`maxInlineTokens`（省略 = 禁用保留）。

### 怎么切

[`README.md:49-57`](../packages/spill/spill-policy/README.md#L49-L57)：

> Oversized results **keep their original order**. **Each end receives half the budget remaining after omission notices**; **text may be split, while each image is retained or omitted whole**. **Images inside the omitted interval are omitted too.**

三条：

1. **保序** —— 保留的头尾仍按原顺序。
2. **两端各得一半**（减去通知本身的预算）—— 头和尾通常都是最有信息量的（开头是命令/摘要，结尾是结果/错误）。
3. **文本可切分，图片整存整弃** —— 因为切一半的图片没有意义。

模型看到的通知：

```text
<retained head/tail preview>

(Omitted N bytes. Full formatted result stored at: /…/session-…/…-web_fetch.txt. Use read with offset/limit, or grep this path to search within it.)
```

**通知本身就是使用指引** —— 告诉模型路径、以及用 `read`/`grep` 读回来的方法。而那个溢出文件里"保留全部可接受文本，并在每个图片位置留下附件路径"，这样模型可以 `read` 再 `read_image`（[`README.md:57`](../packages/spill/spill-policy/README.md#L57)）。

### 失败时保留原样

[`README.md:63-65`](../packages/spill/spill-policy/README.md#L63-L65)：

> A missing owner or spill backend, failed storage, missing route image pricing, or unavailable execution-world image path **logs a warning and keeps the original content**. **The policy never substitutes an unreadable path for an image.**

**所有失败路径都退化为"不溢出"** —— 因为溢出是**优化**，不是正确性要求。而最后一句是一条硬规则：**绝不拿一个读不到的路径替换掉图片**。

### 边界情况

[`README.md:57`](../packages/spill/spill-policy/README.md#L57)：

> A notice-only result is allowed when no preview fits; **if the notice itself exceeds the cap, the original content stays visible**.

**如果连通知都超预算，就放弃溢出。** 这是一个"预算不足时不硬塞"的收敛条件——否则会陷入"为了压缩而生成的文本比原文还大"的荒谬情况。

---

## 14.8 `session-title`：不进模型输入的持久状态

[`session-title/README.md:12`](../packages/session/session-title/README.md#L12)：

> Use `dsh-session-title` to give each session a client-visible title from **the first eligible human message**, **an optional asynchronous generator**, or **an explicit user rename**. Accepted titles **persist through replay, resume, and paging but never enter model input**. Automatic generation **never delays the main agent response**, and **newer title requests supersede older work**.

三个来源，**最新者胜**：

| 来源 | 何时 |
|---|---|
| 内置兜底 | 首条合格人类消息的开头几个词（受长度上限约束） |
| 注册的 provider | 异步生成 |
| 显式 `rename()` | 用户手动 |

三条设计点：

1. **永不进模型输入** —— 所以它不影响 token、不影响缓存、不影响模型行为。
2. **异步生成不阻塞主响应** —— 标题是 UI 需求，不该让模型等待。
3. **只有 `user/message` 的文本块合格**，空或非文本提示词会**等后续合格输入**。

还有一条"钉住"语义（[`README.md:32`](../packages/session/session-title/README.md#L32)）：

> A user-sourced latest title **pins** the session — later user messages schedule no automatic revision, and **an explicit `refresh()` remains the deliberate unpin**.

**用户手动改了标题就"钉住"**，后续消息不会自动改它；想恢复自动生成必须显式 `refresh()`。这避免了"用户精心起的名字被下一条消息覆盖"。

---

## 14.9 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 换摘要后端（模板 / 远程服务） | 继承 `CompactionEngine`，实现三个操作 | 必须在摘要让出**之前**追加 `compaction/start` |
| 压缩显式区间 | `compactRegion(start, end, ...)` | 边界**按 surface 位置**；必须工具配对平衡 |
| 让压缩更早/更晚触发 | `thresholdRatio` / `headroomTokens` | 小窗口模型必须显式配 `headroomTokens` |
| 给单个模型单独设策略 | `modelPolicies[]` | 重复的 per-model 覆盖会在加载时报错 |
| 先裁长输出再压缩 | 挂 `compaction-tool-result-pruner` | 修剪不需要模型调用，优先于摘要 |
| 图片超预算时自动卸载 | 挂 `compaction-image-offload` | 它监听 `agent/request-error` |
| 让 UI 显示占用率 | 读 `contextPressure` 投影 | **占用率不是账单记录**；不要用它做决策 |
| 需要精确 token 数 | 用 provider 自己的 tokenizer | 内置启发式对中文和 JSON schema 严重低估 |
| 给超长工具结果溢出 | 挂 spill backend + `spill-policy` | 任何失败都保留原始内容 |
| 让标题不进模型 | 挂 `session-title` | 天然不进；用户 rename 会钉住 |

---

## 14.10 本章自检

1. `CompactionEngine` 的三个抽象操作分别服务什么场景？
2. 为什么说"日志里的 `compaction/start`/`end` 括号就是锁"？它比内存锁好在哪？
3. 压缩崩在括号中间会怎样？为什么这比"谎称成功的 end"好？
4. 怎么区分"活的 start"和"上一个生命周期遗留的 start"？
5. 为什么摘要骑在 `user/message` 替换上，而不是新造一个事件类型？
6. 压缩边界为什么按 surface 位置而不是 seq 数值定位？
7. `tool-pairing` 为什么用内容算平衡而不是步骤标记？
8. "N 个事件有 N+1 个切点"是什么意思？
9. `compaction-basic` 的阈值公式为什么用 `min` 而不是两个条件之一？
10. 模型切换时为什么在 `agent/pre-step` 测量？好处是什么？
11. 为什么"新选的模型在它答过一次之前不参与摘要"？
12. `token-meter` 的"重放"是什么意思？三个性质分别有什么价值？
13. 复用 provider usage 的两个条件是什么？为什么需要第二个？
14. 为什么"成功调用之后 surface 增量是零"？
15. 占用率为什么"不是账单记录"？
16. spill 为什么"两端各得一半"？图片为什么整存整弃？
17. spill 的失败为什么一律保留原始内容？"never substitutes an unreadable path for an image" 在防什么？
18. 什么情况下 spill 会放弃溢出？
19. 会话标题为什么可以随便生成而不影响模型？

---

## 下一章

第 15 章讲**目标与计划**：`goal` / `todo` / `plan` / `schedule` / `deliverables`。你会看到"同会话目标"作为**状态**（不是调度器）怎么跨轮次续行、`todo_write` 的整表语义、plan 模式的审查弧线、定时任务怎么落成普通对话投递，以及 `present` 交付的文件怎么被 Host 服务。
