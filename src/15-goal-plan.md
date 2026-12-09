# 第 15 章 目标与计划：goal / todo / plan / schedule / deliverables

> 对应代码：[`packages/goal`](../packages/goal/)（4 个包）· [`packages/todo`](../packages/todo/) · [`packages/plan`](../packages/plan/) · [`packages/schedule`](../packages/schedule/) · [`packages/deliverables`](../packages/deliverables/)（3 个包）
> 官方参考：[`docs/subsystems/goal.zh.md`](../docs/subsystems/goal.zh.md)（313 行）· [`plan.zh.md`](../docs/subsystems/plan.zh.md) · [`schedule.zh.md`](../docs/subsystems/schedule.zh.md) · 各包 README

## 本章目标

前 14 章讲的是一个 agent 怎么**做事**。本章讲它怎么**记住要做什么**。读完你能回答：

1. 为什么说 goal 是**状态**而不是调度器？`activation` 为什么**不持久**？
2. "Goal Round" 和普通轮次有什么区别？谁消耗 round 配额？
3. `goal-round-driver` 的"先预留、后准入"是什么意思？被拒的预留为什么不消耗轮号？
4. 为什么**任何 session-start 边界之后 goal 都是 disarmed**？这挡住了什么？
5. 取消为什么"**永不自动重启**"？不同取消原因的处理为什么不同？
6. `todo_write` 为什么每次都要发**整张表**？为什么不做增量？
7. `todo` 的提醒为什么**不能读面向客户端的投影**？
8. plan 模式为什么是"**软层**"——它靠文本约束而不是限制能力？这个取舍的代价是什么？
9. `exit_plan_mode` 为什么要**渐进披露**？
10. schedule 的"**提交是分开的，崩溃可能重复投递**"是什么意思？为什么不修？
11. `present` 为什么不复制文件内容？

---

## 15.1 五个机制的定位

| 机制 | 谁看 | 生命周期 | 持久位置 |
|---|---|---|---|
| [`goal`](../packages/goal/) | 模型 + 人类 | **跨重启、跨 fork** | 会话日志（`goal/change`） |
| [`todo`](../packages/todo/) | 模型 + UI | 单个会话 | 会话日志（`todo/write`） |
| [`plan`](../packages/plan/) | 模型 + 人类 | 跨重启 | 会话日志（`plan/mode`） |
| [`schedule`](../packages/schedule/) | 人类 + 模型 | **Host 级** | **Host 存储域**（不是会话日志） |
| [`deliverables`](../packages/deliverables/) | 人类 | 单个轮次 | 会话日志（两个事件） |

注意 **schedule 是唯一存在 Host 存储域而不是会话日志里的**——因为它的任务是跨会话的（可以投递到别的会话，甚至可以创建一个新会话）。

---

## 15.2 `goal`：状态，不是调度器

### 一句话说清边界

[`goal/README.md:10-12`](../packages/goal/README.md#L10-L12)：

> The goal group lets one agent session pursue a **durable completion objective** across restarts, resumes, and forks. ... **Each session has only one current goal, and that goal records completion state rather than scheduling work; automatic continuation must therefore be enabled separately.**

以及 [`goal/README.md:28`](../packages/goal/goal/README.md#L28)：

> The package is a service: the model tools, the `/goal` command, and the continuation driver are **separate packages that consume the same goal state**, so **mounting only this package stores and serves the goal without starting any work.**

**这是本章最重要的一条分界：`ctx.goals` 只存状态。** 自动续行是另一个包（`goal-round-driver`）。第 1 章那份术语表也把这层说死了：

> 目标是一种**状态，不是调度器**，也不是一段独立对话；会话日志仍是其真源。

### 四个持久阶段 + 一个不持久的标志

[`goal/README.md:56-56`](../packages/goal/goal/README.md#L56)：

> A goal moves through **four durable phases** — `active`, `paused`, `blocked`, `complete` — plus a **process-local flag** that says whether automatic continuation is **armed**.

七个动词：

| 操作 | 做什么 |
|---|---|
| `create` | 开一个 active 目标（含目标与轮次上限） |
| `edit` | 改目标/上限，**不改阶段** |
| `pause` | 停自动续行，保留状态 |
| `resume` | 重启续行；也用于在 resume/fork 之后**重新 arm** 一个 active 目标 |
| `complete` | 标记达成并停续行 |
| `block` | 记一个稳定的阻塞码与说明 |
| `clear` | 移除当前目标；**历史留在日志里** |

前四个（pause / complete / block / clear）都**解除续行**。

### `block` 为什么要带"策略拥有的码"

[`goal/README.md:68`](../packages/goal/goal/README.md#L68)：

> **Blocking is the one phase that keeps a policy-owned lower-kebab-case code and a free-form explanation**, so **provider limits, exhausted budgets, execution errors, and requests for human input share a single durable phase instead of multiplying lifecycle states.**

**只用 `blocked` 一个阶段，而不是为每种原因各造一个阶段**——比如"额度耗尽""需要人回答""执行出错"共用 `blocked` + 一个码。这是一个克制的设计：**阶段数量不随原因数量增长。**

而 `resume` 会**清掉之前的阻塞原因**：

> Resume accepts a stopped goal, or an active but disarmed one, **only while the round cap has remaining capacity**, and it **clears any former blocker reason**.

### 什么活下来、什么不活

[`goal/README.md:72`](../packages/goal/goal/README.md#L72)：

> Every accepted change is recorded durably in the session log — **the only store of goal state** — so goal state **never depends on transient message delivery**. After session resume or fork, the goal, its phase, its revisions, and its admitted-round count are all still there. **Automatic continuation is the exception**: an active goal is **disarmed after any session-start edge**, so **the agent does not continue on its own until someone explicitly resumes it.**

两半：

| | 持久 |
|---|---|
| 目标、阶段、修订号、已准入轮数 | ✅ |
| **`activation`（armed / disarmed）** | ❌ **进程本地** |

[`goal/README.md:82`](../packages/goal/goal/README.md#L82) 的代码块里明确标了：

```text
view.activation    // 'armed' | 'disarmed' — not persisted
```

**这是刻意的安全设计。** 第 1 章的术语表把这层意义写全了：

> 激活态为 `armed` 或 `disarmed`；它**有意不参与持久回放**，因此在**恢复或 fork 后，只有随后通过 `/goal` 或模型工具执行一次经人类授权的恢复变更**，自动工作才能开始。

**理由**：一个自动续行的目标如果持久化了 arming 状态，那么"桌面端崩溃重启 → 自动继续烧 token"就成了默认行为。而**要求一次显式 resume**，等于要求一个人类（或明确授权的一步）重新确认。

### 陈旧修订号必须报错

[`goal/README.md:76`](../packages/goal/goal/README.md#L76)：

> Mutations must carry the exact `{ id, revision }` from that view, so **a consumer holding older state receives a clear stale-revision error instead of silently overwriting newer state**.

**又是乐观并发**（第 9 章 `FS_STALE_VERSION`、第 10 章 `TEAM_TASK_STALE_REVISION`、第 13 章 revision 是同一族）。**"不能静默覆盖更新状态"在 DSH 里是反复出现的原则。**

### 投影与合规点

[`goal/README.md:52`](../packages/goal/goal/README.md#L52)：

> `GoalService` **requires** `ctx.sessionProjections` and registers the `goal` projection unit at startup; a composition that omits the projection registry **cannot activate** `ctx.goals`.

投影单元的 host 状态保留"最新有效目标、**每个曾用过的 goal id**、**第一个严格重放失败**"。第 2、3 项很值得注意：

- **保留所有曾用过的 goal id** —— 这样"一个被 clear 的旧帽子不能在之后被复用"，也保证了 `goal` 引用在重放时稳定。
- **保留第一个重放失败** —— 坏数据只记第一个位置，后续照常（第 14 章 token-meter 用了同一个模式）。

---

## 15.3 `goal-round-driver`：自动续行怎么不出竞态

### 一次 round 做什么

[`goal-round-driver/README.md:49`](../packages/goal/goal-round-driver/README.md#L49)：

> With an **exact live agent idle**, an **active armed goal**, and **remaining capacity**, the driver queues **one goal-round prompt**. It names the JSON-quoted objective, round number, and cap, and tells the model to **use current workspace, tool results, and durable state as authority**. An accepted round **starts a distinct request series**, so Chat renders its **self-contained request header** before the goal message. The round enters history as a **goal-sourced user message**; **only an entered goal message consumes the cap**, while human messages and stale reservations do not.

四个条件缺一不可：**确切的活跃 agent** + **idle** + **active 且 armed 的目标** + **还有配额**。

而"**只有真正进入历史的 goal 消息才消耗配额**"是个重要细节——**预留不算**。

### 三个机制

[`goal-round-driver/README.md:71-74`](../packages/goal/goal-round-driver/README.md#L71-L74)：

**① 先预留，后准入**

> At idle the driver **reserves** `roundsStarted + 1` for the current `{ goalId, revision }`, queues one `<goal_round>` prompt with a goal message source, and **only an entered `user/message` increments `roundsStarted`**. **A reservation rejected as stale does not consume the round number.**

**② 竞态栅栏**

> The `agent/pre-step` listener **verifies the complete claimed record against the current goal both before and after downstream listeners**, so a **stale, cancelled, or competing prompt is rejected before its step enters**. **Human work that arrives before a reservation makes automatic work yield until the agent is idle again.**

**"前后各校验一次"** —— 这对应第 6 章那个窗口：`agent/pre-step` 是 waterfall，下游监听器可能改动消息甚至改写 `enter` 决策。**校验点的选择直接决定了竞态能不能漏过去。**

而第二条是**礼让**：人类的活儿先到，自动工作就让路。

**③ 耐久性检查点**

> `goal/changed` creates **a durability obligation**: before queuing work the driver **awaits `ctx.sessions.flush()` and rechecks the goal revision and competing input after the await**. **A flush failure arriving through `agent/error` disarms continuation before another round can start.**

**await 之后还要复查** —— 因为"等落盘"期间可能有人改了目标或塞了输入。

**④ fail-closed 拆除**

> Teardown **closes admission, disarms every live goal, cancels active work with the `parent` cause**, and awaits the driver plus agent quiescence **while its event fence remains installed**.

**先关准入、再解除所有目标的 arm、再取消活动工作、再等静默——而事件栅栏一直装着。** 顺序是"从外到内"的：任何新工作都进不来，然后才拆内部的。

### 什么时候停

[`goal-round-driver/README.md:53`](../packages/goal/goal-round-driver/README.md#L53) 是一段信息量很大的规则集合：

> A round starts only at **whole-agent idle** and, when the subagent service is loaded, **only after the agent's progressing descendants settle**; **completion, pause, and blocking suppress continuation**; a **host-initiated pause also aborts the turn already running**, while a **model-initiated pause inside its own turn finishes normally**. An edit only invalidates an in-flight round through the **revision fence**. The driver also stops on its own when a turn ends on **max tokens**, a **durability write fails**, the agent is **cancelled**, the **plugin unloads**, or the **round cap is exhausted** — at the cap it records a blocker with the stable code `round-limit`.

拆成几组：

| 条件 | 行为 |
|---|---|
| agent 不空闲 / 有子 agent 在跑 | 不开新一轮 |
| complete / pause / block | 抑制续行 |
| **host 发起的 pause** | **连正在跑的轮次也中止** |
| **模型自己在轮次内发起的 pause** | **让轮次正常跑完** |
| 一轮因 **max-tokens** 结束 | 停（对应第 6 章那个"粘性"结果） |
| 耐久写入失败 | 停 |
| 插件卸载 | 停 |
| 轮次用尽 | 停，并记 `round-limit` 阻塞码 |

**"host 发起的 pause 会中止当前轮次，模型自己发起的 pause 会让当前轮次跑完"** —— 这个不对称很有道理：人类想立刻停，模型只是表示"这一轮做完就别继续了"。

### 取消的三种命运

[`goal-round-driver/README.md:53`](../packages/goal/goal-round-driver/README.md#L53) 继续：

> **Cancellation never auto-restarts a round**: a goal whose round was under way is **paused at the next idle point**, and a **cancellation unrelated to a goal attempt only disarms continuation**. **Agent disposal, such as a graceful process shutdown or a reload of the plugin that owns the Agent, aborts the round with the `disposed` cause and only disarms continuation, so the goal stays active**, as on plugin unload; **user, parent, and hook cancellations still pause it.**

| 取消原因 | 目标结局 |
|---|---|
| 用户 / 父级 / hook 取消 | **暂停**（paused） |
| **agent 被销毁**（优雅关闭、插件重载） | **只解除 arm，目标保持 active** |

**为什么"销毁"不暂停目标？** 因为销毁是**环境事件**（进程关了、插件重载了），不是"有人决定放弃这件事"。**如果把环境事件也当成用户意图，那么每次重启都会把一个目标暂停掉。**

还有一条很细的收尾：

> A round prompt still queued when the agent reaches idle is **removed from the inbox**, so **later human input does not wait behind it**; when the cancelled turn belonged to other work, **continuation is disarmed rather than paused**.

**队列里还没跑的 goal 提示会被撤掉** —— 否则人类的输入要排在一个已经无意义的提示后面。

### 恢复、fork、卸载之后

[`goal-round-driver/README.md:57`](../packages/goal/goal-round-driver/README.md#L57)：

> Mounting the driver over an existing agent **never arms a goal**, and after session resume or fork **an active goal stays disarmed until an explicit human-authorized resume** — **the driver never revives work on its own**. **Unloading the plugin cancels any in-flight round and ensures no later round starts.**

**"driver 从不自己复活工作。"** 这句话是整段的核心。和第 18-19 章会讲的 `cancel` / `dispose` 语义一起，构成了一条一致的原则：**自动化的边界必须由一次显式动作打开。**

---

## 15.4 `todo`：整表替换

### 为什么是整表

[`tool-todo/README.md:32`](../packages/todo/tool-todo/README.md#L32)：

> Choose it when **one agent session should own the task list and whole-list updates are fine** — the common shape for planning tools. **Avoid it when several agents must share one list or when you need per-item edits**: the list belongs to one agent and **every update replaces the whole list**.

[`README.md:61`](../packages/todo/tool-todo/README.md#L61)：

> The agent sends the **ENTIRE list on every update**; the new list replaces the previous one, so **there are no partial updates or per-item edits**. Each item is **a short task description plus a status** of `pending`, `in_progress`, or `completed`. A successful update returns the new counts — **`Updated todo list: <pending> pending, <inProgress> in progress, <completed> completed.`**

**整表替换换来的是"没有并发合并问题"**：新状态完全由这一次调用决定。代价是"必须重发全部"，但对于一个规划工具（通常 3-15 项）这个代价可忽略。

而且**记录会持久化整个新状态**——这正好满足第 13 章投影那条硬规则（"状态事件必须携带完整新状态，绝不能是裸增量"）：

[`README.md:73`](../packages/todo/tool-todo/README.md#L73)：

> The session log is **the scheduling authority**. When reminders are enabled, the plugin registers a **host-only `todoReminder` unit** on `ctx.sessionProjections` that folds `todo/write`, its own `todo-reminder` snapshot messages, and `assistant/message` records **without adding a wire view**. A reopened Session, a compacted conversation, and a checkpoint-restored Session therefore preserve both the current writer-authored list and reminder cadence **without a second authoritative Todo copy or a new session event**.

**不新增事件类型、不搞第二份权威副本** —— 提醒的节奏完全从日志折叠出来。

### `allowParallelInProgress` 必须显式配置

[`README.md:36`](../packages/todo/tool-todo/README.md#L36)：

> `allowParallelInProgress` is **required with no default**: **a composition that omits it fails at load, and a non-boolean value is rejected.**

**没有默认值，漏了就在加载时失败。** 为什么这么严？因为它**同时决定模型描述里的措辞**（[`README.md:52`](../packages/todo/tool-todo/README.md#L52)：`also selects the active-status clause of the model description`）——也就是说它影响**模型看到的东西**。**影响模型可见内容的配置不能有隐式默认值**，否则同类部署之间的模型行为会不一样而没人知道。

### 提醒的三个触发条件

[`README.md:69`](../packages/todo/tool-todo/README.md#L69)：

> a reminder becomes due **only when** the latest `todo/write` contains **at least one `pending` or `in_progress` item**, **at least `reminder.intervalSteps` later `assistant/message` records exist**, and **the current agent's tool view still exposes `todo_write`**.

**三个条件**：还有未完成项、已经过够多步、而且这个 agent 现在**确实还能调** `todo_write`。第三条很实际——如果工具被 restrict 掉了，提醒它去更新清单是没意义的。

重置规则（[`README.md:71`](../packages/todo/tool-todo/README.md#L71)）：

> Every `todo/write` resets the count. A replacement containing **only `completed` items, or an empty replacement**, also **disarms reminders until a later unfinished list is written**. A delivered reminder resets the count again.

**全是完成项或空表都会解除提醒** —— 因为没什么要提醒的。

### 提醒为什么不读客户端投影

[`README.md:73`](../packages/todo/tool-todo/README.md#L73)：

> The client-facing `todos` projection **clears at the next `turn/start`**, and **reminders deliberately do not read it because an unfinished writer-authored list can still need reconciliation in a later turn**.

**客户端投影在新轮次开始时清空**（UI 上"这一轮的清单"翻页了），但**写入者那份未完成的清单仍然需要被对账**。所以两者是不同的数据，提醒必须读日志折叠出来的那一份。

---

## 15.5 `plan`：软层约束

### 它是产品包，不是 seam

[`plan-mode/README.md:81`](../packages/plan/plan-mode/README.md#L81)：

> Plan mode is **a product package, not a capability seam**: there is **no swappable backend**, so the state, guidance, command, and exit tool live in one place.

**不是每个东西都该做成 seam。** 换不了的东西做成 seam 只会增加间接层。

### 它不限制能力

[`README.md:32`](../packages/plan/plan-mode/README.md#L32)：

> **It does not restrict the agent: every tool stays callable**, so **use sandbox mode and approval prompts when you need enforced limits.**

以及设计哲学那段（[`README.md:81`](../packages/plan/plan-mode/README.md#L81)）：

> **Guidance is a soft layer** — the package registers **one prompt section and one tool**, and **restrains through text rather than filtering capabilities**.

**这是本章最需要想清楚的一个取舍。**

| 方案 | 效果 | 代价 |
|---|---|---|
| 用 `tools.restrict` 禁掉写操作 | **强制** | 探索阶段也没法写临时文件了 |
| 只加一段提示词 | **软**，可能不遵守 | 需要"审查"这一步兜底 |

DSH 选了后者，并把兜底放在**审查弧线**上：agent 走完规划后必须调 `exit_plan_mode` 把它交出来给人审批。**约束不靠能力限制，靠流程上的一个必经节点。**

这也解释了它为什么强调"需要强制限制就用沙箱和审批"——**plan 模式解决的是"流程顺序"，不是"权限"。**

### 状态是一个 log-only 整值事件

[`README.md:85`](../packages/plan/plan-mode/README.md#L85)：

> The package persists **one log-only whole-value event, `plan/mode`**, and **the last logged value is the state**. A mode change **appends immediately when no turn is open**; **during an open turn it stays pending until the next accepted in-turn pre-step** — the only append point while an agent runs — and **an append failure cannot block the turn**.

三个点：

1. **整值事件**（符合第 13 章那条投影规则）。
2. **追加时机受轮次状态约束**：没有打开的轮次就立刻追加；有打开的轮次就**等到下一个被接受的 in-turn pre-step**——因为那是"agent 运行期间唯一的追加点"（第 6 章讲过）。
3. **追加失败不能阻塞轮次** —— 状态记录失败不该让模型的工作停下来。

而 `pending` 是**纯重放量**（[`README.md:99`](../packages/plan/plan-mode/README.md#L99)）：

> derives `{ active, pending }` for `view`, where `pending` is true **only while an unsettled or successful selection differs from the logged state** — **a pure replay quantity recoverable from the log alone**.

**"你点的模式切换还没生效"也是一个可以从日志推导出来的状态**，不需要额外的内存状态。

### `/plan` 的三种输入

[`README.md:89`](../packages/plan/plan-mode/README.md#L89)：

> It maps **bare `/plan`** to active, **the exact argument `off`** to inactive without model input, and **any other non-empty argument** to active plus the trimmed text submitted through **`agent.steer()`** as the next step's ordinary logged user message.

| 输入 | 效果 |
|---|---|
| `/plan` | 进入 plan 模式 |
| `/plan off` | 直接退出（无模型输入） |
| `/plan <文本>` | 进入 + 把文本作为下一步的用户消息 |

第三条用的是第 6 章的 `agent.steer()`——**所以它是一条正常的、被记入日志的用户消息**，不是特殊通道。

而 `/plan off` 带附件会被拒（[`README.md:57`](../packages/plan/plan-mode/README.md#L57)）："rejected **before** the mode changes, so the draft and cards remain available"——**在改变状态之前拒绝，草稿不会丢**。

### 渐进披露的 `exit_plan_mode`

[`README.md:93`](../packages/plan/plan-mode/README.md#L93)：

> `exit_plan_mode` is **disclosed progressively**: the service registers it in an `AgentToolRegistry` and **adds it for an Agent once the Agent's selected plan state is active or its Session has entered plan mode**, so **entering plan mode the first time adds it together with the guidance, and later transitions change only the guidance**; **cancelling a first entry before it is appended removes it again**.

**模型的工具列表里只在 plan 模式激活时才有 `exit_plan_mode`。** 好处是：

- **不在 plan 模式时，模型甚至不知道这个工具存在**（省 token，也减少误用）。
- 第一次进入时"工具 + 指引"一起加；之后的模式切换只改指引文字。

而审查是通过**用户问题通道**（[`README.md:93`](../packages/plan/plan-mode/README.md#L93)）：

> An approved review records a **silent pending exit** that the next accepted in-turn pre-step appends, **keeping plan guidance for the rest of the current tool batch**. Without a user-questions channel (`ToolContextUnavailableError`), or after a service reload while the review is pending (`PLAN_REVIEW_INTERRUPTED`), **the call fails closed and `/plan off` remains the manual escape**.

**批准之后不立刻退出，而是记一个"静默待退出"**，等下一个 pre-step 才追加——**这样当前这批工具调用仍然在 plan 指引下跑完**。而**没有交互审查通道时 fail closed**，`/plan off` 是手动退路。

### 一个必须等的加载顺序

[`README.md:97`](../packages/plan/plan-mode/README.md#L97)：

> The package **requires** `ctx.sessionProjections` and **awaits registration of the `plan` unit during activation**. Its prompt section is registered **before** that wait. Agent prompt assembly, the `/plan` command, and `exit_plan_mode` **fail with `PlanModeError` `PLAN_STATE_UNAVAILABLE` while the reader is unavailable**, so **a restored plan cannot run without its guidance**.

**投影不可用时，所有入口都失败**——因为一个"恢复了 plan 状态但没有 plan 指引"的 agent 会以错误的方式行动。**宁可不跑，也不在缺指引的情况下跑。**

---

## 15.6 `schedule`：Host 级定时任务

### 七种时间规格

[`schedule/README.md:63`](../packages/schedule/schedule/README.md#L63)：`timing.kind` 可选 `after` / `at` / `every` / `daily` / `weekly` / `cron` / `rrule`。

**纯解析与有界递推算术在** [`packages/util/time`](../packages/util/time/)（[`README.md:177`](../packages/schedule/schedule/README.md#L177)）：

> **Shared `Cron` and `RRule` own pure parsing and bounded recurrence arithmetic**; Schedule maps refusal reasons to its input errors and owns task policy, targets, and delivery floors.

**又是"纯计算"与"策略/所有权"分离**——和第 13 章"重放测量"是一致的取向：**可以纯函数化的部分就纯函数化**（好测试、可复用），策略和副作用留在拥有者。

### 三种投递目标

[`README.md:68`](../packages/schedule/schedule/README.md#L68)：

| 目标 | 行为 |
|---|---|
| `session` | 复用一个已存在、未归档、非委派的会话 |
| **`new_once`**（默认） | **预留一个会话 id，首次投递时创建，之后复用** |
| `new` | **每次投递都新建一个会话** |

而**投递下限**（[`README.md:61`](../packages/schedule/schedule/README.md#L61)）：`newSessionIntervalSeconds` 默认 60——**防止 `new` 目标被高频重复触发而疯狂建会话。**

### 一条 FIFO 串起所有写入

[`README.md:179`](../packages/schedule/schedule/README.md#L179)：

> **Management and delivery writes share one Host FIFO.** Mutations **recheck cancellation and revisions before persistence**; **arming rechecks Session-target availability inside that queue.**

**同一个 FIFO**——所以"检查目标可用"和"写入"之间不会被别的操作插进来。这和第 10 章那个"到上限就拒绝不排队"的取向不同：**这里排队是对的，因为串行化是正确性要求而不是瓶颈管理。**

### 诚实承认"崩溃可能重复投递"

这是本节最值得学的一句（[`README.md:179`](../packages/schedule/schedule/README.md#L179)）：

> Delivery stores a `new` target reservation before creation, enqueues a `schedule` message, awaits Session flush, then saves the receipt, stored instruction snapshot, and next occurrence or ended status. **These separate commits can duplicate delivery after a crash.**

**这几步提交是分开的，所以崩溃后可能重复投递一次。** DSH 没有假装这是原子的，而是**明确写出来**。

为什么不能修？因为跨"会话写入"和"Host 任务状态写入"的原子性需要分布式事务——**而付出这个代价换取"极小概率的重复提醒"并不划算。** 这是一个把成本与收益摊开来讲的取舍。

配套的两条：

- **执行槽**（[`README.md:179`](../packages/schedule/schedule/README.md#L179)）："Reused targets hold an execution slot until the Agent is idle; per-delivery targets can run concurrently."
- **没有通用重试**（[`packages/schedule/AGENTS.md`](../packages/schedule/AGENTS.md)）："Failed delivery **leaves the task stored and reports the failure**. **No generic retry loop.**"

**失败就留着任务并报告，不搞自动重试** —— 因为重复投递已经是已知风险，再加自动重试会放大它。

### 回执不是完成

[`packages/schedule/AGENTS.md`](../packages/schedule/AGENTS.md)：

> **A receipt is not model completion.**

**收到投递回执不等于模型完成了工作。** 这句话提醒不要把"送达"当成"达成"。

### 归档准入与不激活会话

[`README.md:185`](../packages/schedule/schedule/README.md#L185)：

> `archiveAdmission()` reports active tasks whose `session` or reserved `new_once` target has the matching Session id. ... **Delivery refuses archived destination Sessions, including reserved retries. Reads and deletion never activate Sessions.**

**读和删除永不激活会话**（对应 [`:68`](../packages/schedule/schedule/README.md#L68) 那句"unloaded targets are validated through the **header-only** `SessionPersistence.stat()` read **without activation or history replay**"）。**因为查看一个定时任务不该把它的目标会话唤醒。**

### Source 投递

[`README.md:190`](../packages/schedule/schedule/README.md#L190)：插件可以声明 `schedule` 依赖并调 `ctx.schedule.submit(id, candidate)` 把一段文本投给一个已有任务。

一些约束（[`:228`](../packages/schedule/schedule/README.md#L228)）：

> Target, provider, and persistence failures **propagate to the source without delivery-error aggregation**. **Session and task commits are separate, so a failure can follow inbox acceptance; submission does not retry automatically.** Producers own output rate, persistence of observation state, and stop/drain cleanup.

**会话提交和任务提交是分开的**——所以"已经进了收件箱，但任务状态写失败"是可能的。**不自动重试，由生产者自己负责频率和清理。**

---

## 15.7 `deliverables`：一个轮次交给人的东西

[`deliverables/README.md:25-29`](../packages/deliverables/README.md#L25-L29)：

| 包 | 角色 |
|---|---|
| [`deliverable-file-references`](../packages/deliverables/deliverable-file-references/) | 文件链接与结果交付的**共享指引** |
| [`tool-present`](../packages/deliverables/tool-present/) | `present` 工具：声明既有文件为最终交付物 |
| [`workspace-changes`](../packages/deliverables/workspace-changes/) | **每个顶层轮次的改动文件摘要** + 提供逐文件对比 |

### `present`：只记路径，不复制内容

[`tool-present/README.md:12`](../packages/deliverables/tool-present/README.md#L12)：

> Use `present` to declare final files accessible through the **Session filesystem**, **including files created through shell commands**. Users **open the current source files in their default application**. **The tool records paths and optional descriptions without copying file contents.**

三条：

1. **"用户打开的是当前源文件"** —— 不是一份快照副本。所以 `present` 之后文件再被改动，用户看到的是新版本。
2. **不复制内容** —— 大文件（视频、数据集）也能交付。
3. **校验路径**（[`README.md`](../packages/deliverables/tool-present/README.md#L31)）：

> `present` validates paths against the Session's **current working directory** and **records absolute paths, so later directory changes do not redirect delivered files**.

**记录绝对路径** —— 否则之后 cwd 变了，同一个相对路径会指向别的地方（第 12 章那条"绝不从远端路径字符串推断本地访问"的同类警惕）。

它还精确列了各种失败（[`README.md`](../packages/deliverables/tool-present/README.md#L31)）：

| 情况 | 错误 |
|---|---|
| 文件不存在 | `FS_NOT_FOUND` |
| 是目录 / 是最终符号链接 | `FS_NOT_REGULAR_FILE` |
| provider 拒绝 | `FS_PERMISSION_DENIED` |
| 空路径 / 数量超限 | `ToolArgsError` `INVALID_ARGS` |
| 没有 agent 会话或没有打开的轮次 | `ToolContextUnavailableError` `TOOL_CONTEXT_UNAVAILABLE` |

**"final symbolic links 也要拒绝"** 是一个细节：交付一个指向别处的符号链接，等于交付一个"内容由别人决定"的东西。

还有一条沙箱相关的限制：**"Files in a shell sandbox's private `/tmp` must first be written somewhere the Session filesystem can access."** —— 呼应第 9 章那条"沙箱私有 `/tmp` 是隔离的"，以及第 12 章那条"远端路径不能当本地路径用"。

### `workspace-changes`：两条腿的来源

[`workspace-changes/README.md:12`](../packages/deliverables/workspace-changes/README.md#L12)：

> This plugin summarizes **which files each top-level turn changed**, with **per-file line counts**, and serves each listed file's **turn-start and turn-end comparison**. **Git snapshots of the working tree at turn start and turn end are diffed**; **every file a file tool edits is copied whole before its first edit and again at turn end, covering the files git does not**. **Without a repository or git, only file-tool edits are listed.**

**两条腿的设计很实用**：

| 来源 | 覆盖 |
|---|---|
| **git 工作树快照 + diff** | 仓库内的一切改动（包括 shell 命令改的） |
| **文件工具编辑前后的整文件拷贝** | **git 覆盖不到的**（没有仓库、或在仓库外的文件） |

第三条则是优雅降级：**没有 git 就只列文件工具的改动**，而不是报错或什么都不给。

配置里有三个保护性上限（[`README.md`](../packages/deliverables/workspace-changes/README.md#L22)）：

| 字段 | 默认 | 作用 |
|---|---|---|
| `timeoutMs` | `3000` | 一条 git 命令的时限，超时**放弃该轮记录** |
| `outputMaxBytes` | `8388608` | git 输出保留上限，超出**放弃记录** |
| `maxFiles` | `500` | 一份摘要最多带多少文件；**`total` 仍报完整数量** |

**"超时就放弃这一轮的记录"而不是无限等待** —— 因为这是一个**展示性功能**，不该拖慢轮次。而最后一条很细：**摘要里只列 500 个，但 `total` 报真实总数**——所以用户知道"还有更多"，而不是被误导成"就这些"。

---

## 15.8 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 让会话记住一个长期目标 | `ctx.goals.create(...)` / `create_goal` 工具 | **只存状态**；自动续行要另挂 driver |
| 自动续行 | 挂 [`goal-round-driver`](../packages/goal/goal-round-driver/) | 恢复/fork 后**默认 disarmed**，需显式 resume |
| 人类直接看/改目标 | `/goal` 命令 | 不花模型轮次 |
| 让 agent 维护任务清单 | 挂 `tool-todo` | `allowParallelInProgress` **必须显式配** |
| 长任务定期提醒对账 | `reminder.enabled: true` | 提醒读日志折叠，不读客户端投影 |
| 让 agent 先规划后执行 | 挂 `plan-mode` + 配 `section` 指引 | **软约束**；要强制限制用沙箱/审批 |
| 定时/周期任务 | `ctx.schedule.create(...)` | Host 存储域；**崩溃可能重复投递** |
| 把观测结果投给某个任务 | `ctx.schedule.submit(id, candidate)` | **不自动重试**，生产者自己控频率 |
| 声明最终交付物 | `present` 工具 | **只记绝对路径，不复制内容** |
| 展示一轮改了哪些文件 | 挂 `workspace-changes` | 需要 `subprocess` + git；无 git 则只列文件工具改动 |

---

## 15.9 本章自检

1. goal 是状态还是调度器？这句话对"装什么包"意味着什么？
2. 四个持久阶段是哪些？`activation` 为什么不持久？
3. `block` 为什么要带一个策略码，而不是给每种原因造一个阶段？
4. "Goal Round"和普通轮次的关系？谁消耗 round 配额？
5. `goal-round-driver` 的"先预留后准入"是什么？被拒的预留为什么不消耗轮号？
6. 为什么 `agent/pre-step` 里要在下游监听器**前后各校验一次**？
7. 为什么"host 发起的 pause"和"模型发起的 pause"处理不同？
8. agent 被销毁时目标为什么不暂停？如果不这样会怎样？
9. `todo_write` 为什么每次发整张表？这个取舍换来了什么？
10. `allowParallelInProgress` 为什么必须显式配置、且不能有默认值？
11. todo 提醒为什么不读面向客户端的 `todos` 投影？
12. plan 模式为什么不限制工具能力？这个选择的代价是什么、用什么兜底？
13. `exit_plan_mode` 为什么"渐进披露"？
14. 批准 plan 之后为什么记"静默待退出"而不是立刻退出？
15. schedule 的三种投递目标各是什么？`newSessionIntervalSeconds` 防什么？
16. "These separate commits can duplicate delivery after a crash"——为什么不修？
17. "A receipt is not model completion" 在提醒什么？
18. `present` 为什么不复制文件内容？记录绝对路径防的是什么？
19. `workspace-changes` 的两条腿分别覆盖什么？没有 git 时怎么办？

---

## 下一章

第 16 章讲 **Web 服务端与客户端**：`host` / `client` / `api` 三大组。你会看到 Host 侧的会话控制器与 Typert RPC 网关、`window.__DSH_BOOT__` 启动注入、客户端插件与 slots 系统，以及 Chat 的 conversation node 如何从会话事件渲染。
