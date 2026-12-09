# 第 10 章 委派与并行：subagent / workflow / agent-team / jobs

> 对应代码：[`packages/subagent`](../packages/subagent/)（5560 行，9 个包）· [`packages/workflow`](../packages/workflow/) · [`packages/team`](../packages/team/) · [`packages/jobs`](../packages/jobs/)
> 官方参考：[`docs/subsystems/subagent.zh.md`](../docs/subsystems/subagent.zh.md)（792 行）· [`workflow.zh.md`](../docs/subsystems/workflow.zh.md) · [`jobs.zh.md`](../docs/subsystems/jobs.zh.md) · [`agent-team.zh.md`](../docs/subsystems/agent-team.zh.md)

## 本章目标

这章讲**一个 agent 怎么让别的 agent 或后台任务替它干活**。读完你能回答：

1. `subagent` 的 9 个包分别是什么角色？"一个服务、多个 provider"具体怎么落地？
2. `SubagentProvider` 为什么只有**两个可选方法**？`prepareContinuable` 为什么被强调成"是数据，不是能力"？
3. 子 agent 的容量上限为什么"**不排队**"？slot 归属谁？
4. 子 agent 的命名规则是什么？为什么 `resolveName` **不授予任何权限**？
5. workflow 的 `WorkflowError.fatal` 标志解决什么问题？不区分会怎样？
6. agent-team 的任务板为什么用 `expectedRevision`？`writeScopes` 是**警告**还是**授权**？
7. `JobRegistry` 为什么要在构造函数里显式拒绝直接加载自己？
8. job 的输出环为什么要区分"消费游标"和"绝对偏移"？

---

## 10.1 四个子系统各解决什么

| 子系统 | `ctx` 键 | 解决什么 | 粒度 |
|---|---|---|---|
| [`subagent`](../packages/subagent/subagent/) | `ctx.subagents` | **把任务交给子 agent**，可继续、可发现 | 一次委派 / 一个子会话 |
| [`workflow`](../packages/workflow/workflow/) | `ctx.workflowEngine` | **脚本编排多个子 agent**（fan-out、pipeline） | 一段 JS 脚本 |
| [`agent-team`](../packages/team/agent-team/) | `ctx.agentTeam` | **共享任务 DAG**，多成员协作 | 一个任务板 |
| [`jobs`](../packages/jobs/jobs/) | `ctx.jobs` | **后台任务运行时**（进程/长时间操作） | 一个后台作业 |

它们的层次关系：

```
workflow   ──编排──→  subagent  ──创建/驱动──→  agent-loop（第 6 章）
   │                    ↑
   └──也用──→ jobs      └── team 在 subagent 之上加"任务板"这层协调
```

注意 **`agent-team` 不拥有任何 agent**（[`team/agent-team/README.md:146`](../packages/team/agent-team/README.md#L146)）：

> Team **owns no Agent**: teammates remain under the subagent runtime, which owns their capacity, settlement, and teardown.

它只负责"任务和归属关系"。

---

## 10.2 `subagent`：一个服务，多个 provider

### 9 个包的角色分工

[`packages/subagent/README.md:25-35`](../packages/subagent/README.md#L25-L35)：

| 包 | 角色 | 注册到 |
|---|---|---|
| [`subagent`](../packages/subagent/subagent/) | **Service Definition**：provider 注册表、一次性运行、可继续子会话、发现 | `ctx.subagents` |
| [`subagent-spawn-in-process`](../packages/subagent/subagent-spawn-in-process/) | 全新 in-process 子 agent | `ctx.subagents` |
| [`subagent-fork-in-process`](../packages/subagent/subagent-fork-in-process/) | 从父级已完成历史播种的 in-process 子 agent | `ctx.subagents` |
| [`subagent-acp`](../packages/subagent/subagent-acp/) | 通过 ACP 的 out-of-process 子 agent | `ctx.subagents` |
| [`subagent-codex`](../packages/subagent/subagent-codex/) | **真的 Codex**（官方 app-server 协议） | `ctx.subagents` |
| [`subagent-claude-code`](../packages/subagent/subagent-claude-code/) | **真的 Claude Code**（官方 Agent SDK） | `ctx.subagents` |
| [`subagent-dsh-sdk`](../packages/subagent/subagent-dsh-sdk/) | 通过 TS SDK 的 out-of-process DSH 子 agent | `ctx.subagents` |
| [`tool-subagent`](../packages/subagent/tool-subagent/) | 面向模型的委派工具 | `ctx.tools` |
| [`tool-subagent-control`](../packages/subagent/tool-subagent-control/) | 相邻 agent 的消息、中断、列表 | `ctx.tools` |

**注意第 5、6 行**：`subagent-codex` 和 `subagent-claude-code` 让 DSH 能把一个轮次**委派给另一个产品**。第 1 章说过"subagent 提供方在同一个接口之后同样千差万别，从新建一个子 agent，到把一个轮次委派给另一个产品"——这就是那 6 个 provider 包。

设计原则（[`subagent/README.md:109`](../packages/subagent/subagent/README.md#L109)）：

> **One service, many providers.** The service is a named-provider registry; each backend registers under a unique name and a request picks one by name.

### `SubagentProvider` 契约

[`types.ts:331-374`](../packages/subagent/subagent/src/types.ts#L331-L374)。只有**两个可选方法**：

```ts
export interface SubagentProvider {
  readonly name: string                     // 唯一注册名（spawn / fork / acp / ...）
  readonly capabilities: SubagentCapabilities
  readonly inheritsParentContext: boolean
  readonly agentRouteDefaults?: Readonly<{ provider: string; model: string }>

  /** 建立一个外部执行并返回它的 handle。一次性。 */
  start?(request: ResolvedSubagentStartRequest): Promise<SubagentRun>

  /** 可选（可继续创建能力）：贡献"区分本 provider 可继续子会话"的创建输入。 */
  prepareContinuable?(request: ContinuableCreateRequest): Promise<ContinuableCreateSpec>
}
```

`capabilities` 是**可选能力的显式声明**（[`types.ts:140-146`](../packages/subagent/subagent/src/types.ts#L140-L146)）：

```ts
export interface SubagentCapabilities {
  readonly agentOptions: boolean
  readonly agentPreset: boolean
  readonly outputSchema: boolean
  readonly depthLimit: boolean
}
```

`SubagentStartRequest` 里对应的四个可选字段（`agentOptions` / `agentPreset` / `outputSchema` / `maxDepth`）**在启动前被逐项校验**——不支持就报 `UNSUPPORTED_CAPABILITY`，而不是静默忽略。

```ts
/** This is DATA, never a capability. */
```

### `prepareContinuable`：为什么强调"是数据，不是能力"

[`types.ts:228-242`](../packages/subagent/subagent/src/types.ts#L228-L242) 的 JSDoc 是本章最值得细读的一段：

> A provider's detached contribution to one continuable child's creation. This is **DATA, never a capability**: it carries **no Agent, `AgentHandle`, prompt delivery, result, disposal, or resume operation**, because **the continuation manager owns the child's whole lifecycle after preparation**.

而 [`types.ts:359-373`](../packages/subagent/subagent/src/types.ts#L359-L373) 补充：

> This is **the provider's ONLY participation in a continuable child**. The continuation manager owns **identity reservation, composition, Agent creation, prompt delivery, cold resume, ownership, and disposal**, so **a provider never sees the child's Agent, handle, turns, or teardown**.

对比 `start()`：外部 provider **拿到一个 handle 并负责驱动**。而 `prepareContinuable()` 的 provider **只交出一份数据**：

```ts
export interface ContinuableCreateSpec {
  /** 父级日志中未修改的已完成轮次前缀；全新子会话时缺省。 */
  readonly seed?: readonly SessionEvent[]
}
```

**两种 provider 的差别就是"交出一个 handle"和"交出一份初始状态"。** 后者让 manager 能统一负责生命周期——这正是 in-process 和 out-of-process 子 agent 能被同一套逻辑管理的原因。

`seed` 的约束也很硬（[`types.ts:236-240`](../packages/subagent/subagent/src/types.ts#L236-L240)）：

> **Unmodified** completed-turn prefix of the parent's log, contiguous from seq 0 with lossless JSON and balanced steps and turns... **The manager uses its length as the fork cut and stores the prefix as supplied, so a transformed prefix would diverge from the parent history.**

**前缀必须原样**——因为 manager 拿它的长度当 fork 切点（第 5 章的 `inheritedEventCount`），改造过的前缀会让"继承"和"父级历史"对不上。

---

## 10.3 三个关键机制

### ① 容量：为什么不排队

[`subagent/README.md:53-59`](../packages/subagent/subagent/README.md#L53-L59)：

> Set `maxActiveSubagents` on the host plugin to limit live and materializing children in each subagent tree. **It defaults to `8`**... **A top-level parent starts a pool shared by its local and external descendants; the root parent consumes no slot.** Creation and cold resume **reserve before yielding**, and disposal returns the slot **only after cleanup**.

两条反直觉的规则：

**第一，`running` 的计数口径很宽**（[`README.md:57`](../packages/subagent/subagent/README.md#L57)）：

> `running` counts occupied slots, including **starting, idle resident, stopping, and external** children; it excludes the root and **may exceed `limit` after a decrease**.

**第二，到上限时直接拒绝，不排队**（[`README.md:59`](../packages/subagent/subagent/README.md#L59)）：

> At capacity, creation or cold resume **rejects with `ACTIVATION_LIMIT_REACHED`**... **Admission does not queue, because a parent waiting for descendants must not wait for its own occupied slot.**

**这就是不排队的理由**：如果一个父 agent 占着 slot 等子 agent，而子 agent 在排队等 slot——**死锁**。所以宁可让调用方显式处理"容量不足"，也不引入一个可能自锁的隐式队列。

而 `capacityOf(caller)` **读容量不占 slot**（[`README.md:57`](../packages/subagent/subagent/README.md#L57)）——查询本身是安全的。

### ② 命名：解析不等于授权

[`subagent/README.md:70-72`](../packages/subagent/subagent/README.md#L70-L72) 定义了完整的命名模型：

| 规则 | 内容 |
|---|---|
| 格式 | 1–32 个小写字母/数字/连字符，**以字母开头**，**不能叫 `lead`** |
| 唯一性 | **在创建者的子级中唯一** |
| 缺省 | 取第一个空闲的 `agent-N` |
| 根 | 永远是 `lead` |
| 全名 | 从根开始的斜杠路径（去掉 `lead/` 前缀），如 `reviewer/checker` |

两条防御：

- **重名报 `DUPLICATE_AGENT_NAME`，格式错报 `INVALID_AGENT_NAME`**，而且**都在启动前拒绝**，「the runtime **never substitutes another name**」。
- 名字在**准入时同步预留**，目录项提交或启动失败时释放——所以并发的两次创建不会抢到同一个名字。

而 `resolveName` 有一条关键约束（[`README.md:72`](../packages/subagent/subagent/README.md#L72)）：

> **Resolution grants no authority**: messaging, interruption, and task assignment **authorize the resolved Session id**.

**解析名字只是查找，真正的授权检查发生在拿到 Session id 之后。** 而且：

> Any other text that names no member is **returned unchanged as a Session id**, because a single token can be one; a slash-separated address never is, so an unmatched path fails with `AGENT_NAME_NOT_FOUND`.

**单 token 可能是合法 Session id，所以未匹配的单 token 原样返回；带斜杠的路径不可能是 Session id，所以未匹配就报错。** 这是一个"语法歧义靠形状消解"的判定规则。

### ③ 冷恢复

可继续子会话最特别的能力是**冷恢复**——子 agent 已经不在内存里，但仍能被唤醒继续。规则（[`README.md:87`](../packages/subagent/subagent/README.md#L87)）：

> Selecting a cold child's model **restores the child for maintenance under its live root**, records the choice through the restored Agent, and **releases it before returning**. The restoration **takes no capacity slot, publishes no `subagent/start` or `subagent/end`, sends no completion notice, and refuses manager-routed input**.

**恢复是为了改配置，不是为了执行**——所以它不占容量、不发事件、不接受输入。这避免了"只是想改个模型却触发了一堆生命周期事件"。

代价是一条诚实的失败码（[`README.md:87`](../packages/subagent/subagent/README.md#L87)）：

> `PERSISTENCE_UNCONFIRMED` ... means **the choice may have changed without confirmed persistence**; **reload the child state before retrying**.

**它承认"可能改了但没落盘"**，而不是谎报成功或谎报失败。

---

## 10.4 `workflow`：脚本编排

### Service Definition

[`workflow/workflow/src/index.ts:163-174`](../packages/workflow/workflow/src/index.ts#L163-L174)：

```ts
export abstract class WorkflowEngine extends Service {
  constructor(ctx: Context) { super(ctx, 'workflowEngine') }

  abstract start(request: WorkflowStartRequest): WorkflowRun
}
```

**只有一个抽象方法。** 契约（[`index.ts:156-162`](../packages/workflow/workflow/src/index.ts#L156-L162)）：

> Invalid requests throw **before publication**; a live run is **holder-owned**, its **result never rejects**, and disposal waits for script and child cleanup. Lifecycle listener failures are **contained**, and `workflow/end` fires **exactly once** as the result settles.

四条：请求校验在发布前、结果永不 reject、销毁等待清理、事件恰好一次。

### 六个事件

[`index.ts:40-90`](../packages/workflow/workflow/src/index.ts#L40-L90)：

| 事件 | 何时 |
|---|---|
| `workflow/start` | 运行建立 |
| `workflow/phase(title)` | 脚本调用 `phase()` —— **只用于观察分组，无语义** |
| `workflow/log(message)` | 脚本调用 `log()` |
| `workflow/agent-start` | 一次 `agent()` 调用建立了已发布的子运行 |
| `workflow/agent-end` | 该调用结算 —— **每条启动路径上恰好一次** |
| `workflow/end` | 运行结算 —— 与 `start` 配对 |

`agent-end` 的注释里有一条很细的保证（[`index.ts:70-79`](../packages/workflow/workflow/src/index.ts#L70-L79)）：

> exactly once per started call **on every stop path** — on an engine termination path **the end is engine-synthesized with outcome `'cancelled'`**.

**即使引擎被强制终止，也会补发一个 `cancelled` 的结束事件**——否则监听方的"启动/结束"配对账目就永远不平。这和 `JobRegistry` 的"结算"思路一致。

而且事件发射**容纳监听器失败**（[`index.ts:181-189`](../packages/workflow/workflow/src/index.ts#L181-L189)）：

```ts
protected emitWorkflowEvent(name: WorkflowEventName, ...args: unknown[]): void {
  for (const callback of this.ctx.events.dispatch('emit', [name, ...args])) {
    try {
      const returned: unknown = (callback as (...payload: unknown[]) => unknown)(...args)
      void Promise.resolve(returned).catch((error: unknown) => {
        this.ctx.logger.warn(`workflow: ${name} listener rejected: ${renderListenerError(error)}`)
      })
    } catch (error: unknown) {
      this.ctx.logger.warn(`workflow: ${name} listener threw: ${renderListenerError(error)}`)
    }
  }
}
```

**一个观察者抛错不能影响脚本执行。** 注意它用的是 `events.dispatch('emit', ...)` 而不是 `ctx.emit(...)`——因为要**逐个容纳**，而不是让 Cordis 的 `emit` 把错误聚合成 `AggregateError` 抛出来。

### `WorkflowError.fatal`：为什么需要显式区分

[`index.ts:125-137`](../packages/workflow/workflow/src/index.ts#L125-L137)：

```ts
export class WorkflowError extends HarnessError {
  override readonly code: WorkflowErrorCode
  /** Whether combinators must propagate this error instead of nulling the item. */
  readonly fatal: boolean

  constructor(message: string, code: WorkflowErrorCode, options?: ErrorOptions & { fatal?: boolean }) {
    super(message, code, options)
    this.name = 'WorkflowError'
    this.code = code
    this.fatal = options?.fatal ?? true
  }
}
```

JSDoc 解释了它解决的语义问题：

> `fatal` drives the combinator discipline: **`parallel()`/`pipeline()` re-throw a fatal error** (a typo'd option or a tripped cap **must kill the script loudly**), and **reserve the per-item `null` for child-run failures and ordinary in-stage script errors**.

**两种失败必须区分**：

| 失败 | 处理 |
|---|---|
| **致命**（选项写错、超出配额） | **抛出，整个脚本死掉** |
| **子运行失败 / 阶段内普通异常** | 该项变成 `null`，其它项继续 |

**如果不区分**：把"选项拼错了"当成"某个子任务失败了"，脚本会安静地跑完并且**结果看起来像正常的部分失败**——你永远不知道自己的脚本根本没生效。所以设计上让"配置错误"必须响亮地杀死脚本。

还有一条关于"无法伪造"的说明（[`index.ts:147-154`](../packages/workflow/workflow/src/index.ts#L147-L154)）：

> fatality is **host `instanceof`** (**unforgeable from a script realm**).

**判定用的是宿主侧的 `instanceof`**，所以脚本里造一个长得一样的对象不能伪装成致命错误。

---

## 10.5 `agent-team`：共享任务 DAG

### Team 的边界

[`team/agent-team/README.md:65`](../packages/team/agent-team/README.md#L65)：

> Every root agent and its descendants form **one Team**. Task assignment accepts the root or any reachable continuable descendant discovered by the subagent runtime, **at any depth**. **Historical roster records remain readable but grant no assignment authority.**

四条承诺（[`README.md:101-106`](../packages/team/agent-team/README.md#L101-L106)）：

| 承诺 | 含义 |
|---|---|
| **One tree identity** | 成员关系由 subagent 运行时决定，**Team 不维护第二套成员权威** |
| **Durable log, derived state** | Lead 日志拥有任务和子级目录事实；每个目标 Agent 拥有它接受的消息 |
| **Explicit authority** | 每个服务方法都取**确切的活跃调用 Agent** |
| **Bounds that fail loud** | `maxTasks` 是校验过的部署值，耗尽时报**类型化错误**而不是复用 id |

第 1 条是关键：**不复制成员权威**。否则两套成员列表迟早会不一致。

### 任务快照与 DAG

[`team/agent-team/src/types.ts:64-90`](../packages/team/agent-team/src/types.ts#L64-L90)：

```ts
export interface TeamTaskSnapshot {
  readonly id: TeamTaskId
  readonly revision: number
  readonly subject: string
  readonly description: string
  readonly status: TeamTaskStatus
  readonly ownerId?: SessionId
  readonly ownerName?: string
  readonly blockedBy: TeamTaskId[]        // ← 依赖（DAG 的边）
  readonly writeScopes: string[]          // ← 会碰哪些文件
}

export type TeamTaskStatus = 'pending' | 'in_progress' | 'completed' | 'deleted'
```

**`blockedBy` 就是 DAG 的入边。** 认领规则（[`README.md:73`](../packages/team/agent-team/README.md#L73)）：

> A task is claimable **only while pending and when every dependency is complete**. A rejected claim identifies a non-pending status or unfinished dependencies with `TEAM_TASK_BLOCKED`; **ownership checks still run first**.

**先查所有权，再查依赖**——所以授权失败不会被伪装成"任务被阻塞"，反之亦然。

### `writeScopes` 是警告，不是授权

这一点必须说清楚（[`README.md:77`](../packages/team/agent-team/README.md#L77)）：

> Pending and in-progress tasks report **advisory warnings** when their write scopes overlap another in-progress task. Completed and deleted tasks report no overlap warnings. **Warnings never block operations.**

以及实现层的表述（[`README.md:134`](../packages/team/agent-team/README.md#L134)）：

> Normalized workspace-relative `writeScopes` **warn about overlapping in-progress work without blocking claims or authorizing writes**.

**`writeScopes` 既不阻止认领，也不授权写入。** 它只是一个**协调提示**——告诉两个并行的队友"你们可能碰同一个文件"。

真正的写入授权仍然是第 9 章那套（沙箱策略 + fs 守卫）。**把"提示"和"授权"分开，避免让一个声明位置变成权限系统。**

### compare-and-set

[`README.md:75`](../packages/team/agent-team/README.md#L75)：

> Every change is **compare-and-set**, so **stale updates cannot overwrite newer work**.

实现层（[`README.md:134`](../packages/team/agent-team/README.md#L134)）：

> Mutations require `expectedRevision`; stale updates report `TEAM_TASK_STALE_REVISION`. Numeric `task-<n>` ids stay within the **safe-integer range**. **Deleted tasks remain replay tombstones but do not consume `maxTasks` or appear in `listTasks()`.**

三个细节：

1. `revision` 是乐观并发的版本号（和第 9 章 `FS_STALE_VERSION` 同一个思路）。
2. **id 保持安全整数范围**——因为可能有消费者把它当数字处理。
3. **删除的任务留成"墓碑"但不占配额**——重放时能看到"它曾经存在并被删除"，但活跃列表里没有。

### 持久化的诚实

[`README.md:140`](../packages/team/agent-team/README.md#L140)：

> Task mutations honor cancellation before appending `team/task` to the exact live root Session, then await the flush. **Cancellation cannot retract an appended record.** A failed flush or one with no participating listener raises `TEAM_TASK_PERSISTENCE_UNCONFIRMED` with the task id and revision: **the task is already visible, but durability is unknown. Read that task before retrying.**

**这正是第 5 章"仅追加"约束的直接后果**：事件一旦 append 就不能撤回。所以当 flush 失败时，唯一诚实的回答是"已经可见了，但不知道落没落盘"——并且**让调用方先去读再决定重试**。

如果换成"报失败"，调用方可能重试并创建第二条记录；如果换成"报成功"，调用方可能以为已经安全落盘。**报"未知"并给出任务 id 和版本号，是把判断权交给唯一能判断的人。**

另外：**投影失败不会连累日志**（[`README.md:150`](../packages/team/agent-team/README.md#L150)）：

> A failed projection **rejects task reads and mutations with `TeamError` `TEAM_STATE_CORRUPT` without appending task events**. Mode selections can still be saved and applied, including disabling Team; **the projection failure remains visible**.

**坏状态不写日志、不掩盖，而是让读取和变更失败并保持可见。**

---

## 10.6 周边：消息与等待

两个易混的能力边界：

| 能力 | 归属 |
|---|---|
| 成员发现（`list_agents`）与消息（`send_message`） | **subagent 运行时**（路由、发送者归因、冷恢复） |
| 任务板操作 | **agent-team** |

而 `wait_agent`（[`README.md:81`](../packages/team/agent-team/README.md#L81)）：

> The standard `wait_agent` tool waits for the **exact caller's next-step inbox** and works **without Team mode**. **Task changes and Team mode changes do not end waits, add inbox input, or start idle Agents.** Use `send_message` when an Agent needs to act on an update.

**"等收件箱"和"等任务状态变化"是两件不同的事。** 任务板更新**不会**唤醒一个空闲 agent——想让它行动，必须显式 `send_message`。这对应 `.agents/notes/implemented/simplification/2026-10-29-inbox-only-agent-wait.md` 记录的决策。

---

## 10.7 `jobs`：后台任务运行时

### 8 个方法

[`jobs/jobs/src/index.ts:89-197`](../packages/jobs/jobs/src/index.ts#L89-L197)：

| 方法 | 作用 |
|---|---|
| `start(spec)` | 预检 + 原子注册，返回 `<kind>-<short-uuid>` |
| `list(caller?)` | 列出调用者自己拥有的 + 无主的作业 |
| `get(id, caller?)` | 投影一个作业（**不动游标**） |
| `read(id, caller?)` | **从模型游标消费**并推进到当前总量 |
| `readAt(id, from, caller?)` | 读保留的输出，**不动模型游标** |
| `kill(id, caller?, reason?)` | 请求取消并标记停止 |
| `wait(id, timeoutMs, caller?, signal?)` | 等结算或超时，**不取消作业** |
| `remove(id, caller?)` | 丢弃一个已结算作业的记录 |
| `attachController(name)` | 挂一个 effect 作用域的控制器 |

注意 `read` 和 `readAt` 的分工：**前者服务模型（推进游标），后者服务观察者（绝对偏移）**。

### 一个漂亮的防御：抽象类在运行时被擦除

[`jobs/jobs/src/index.ts:89-101`](../packages/jobs/jobs/src/index.ts#L89-L101)：

```ts
export abstract class JobRegistry extends Service {
  constructor(ctx: Context) {
    // `abstract` erases at runtime, so a composition row naming this package
    // would register a ctx.jobs with no method implementations and fail far
    // from the misconfiguration. Fail loud at load instead.
    if (new.target === JobRegistry) {
      throw new Error('@deepseek-ai/dsh-jobs is the abstract job registry seam; load an implementation such as @deepseek-ai/dsh-jobs-local instead')
    }
    super(ctx, 'jobs')
    installJobArchiveAdmission(ctx, this)
  }
```

**TypeScript 的 `abstract` 关键字在运行时不产生任何东西。** 所以在 `cordis.yml` 里写 `@deepseek-ai/dsh-jobs` 会注册一个**没有任何方法实现**的 `ctx.jobs`——然后调用时才会炸，而且错误点离配置错误很远。

**一行 `new.target` 检查把"运行到一半才炸"变成"加载时立即报错，并告诉你该装哪个包"。** 这是 [`AGENTS.md`](../AGENTS.md#conventions) 那条 "**Misconfiguration fails loud** at load when self-contained" 的教科书式实现。

### 输出环：两种读法互不干扰

[`jobs/jobs/src/index.ts:80-88`](../packages/jobs/jobs/src/index.ts#L80-L88)：

> Every job owns **one output ring**. Pull sources named by the spec are pumped by the registry and **drained once more before settlement**; pushed appends **land whole**. **The model's consuming cursor and observers' absolute offsets read the same bytes and never disturb each other.**
>
> Ring retention is **bounded**. Appends past the live cap **drop the oldest retained bytes**; a reader below the retained window gets a **lossy read, never an error**. Settlement **trims retention to the settled cap and ends the stream**; the ring has **no separate lifecycle**.

四条设计：

| 点 | 含义 |
|---|---|
| **两种游标** | 模型消费游标（`read`）vs 观察者绝对偏移（`readAt`），**互不干扰** |
| **有界保留** | 超过上限就丢最老的字节 |
| **有损读不是错误** | 读不到的部分报 `lossy` 标志，**不报错**（因为"丢老数据"是设计行为，不是故障） |
| **环没有独立生命周期** | 结算时裁剪保留量并结束流——**不需要单独销毁它** |

第 2 条和第 3 条合起来是一个明确的取舍：**宁可丢最老的输出并如实告知，也不无限增长内存**。而且它把这件事做成**正常的读结果**而不是异常——因为它是预期行为。

这和 [`AGENTS.md`](../AGENTS.md#conventions) 那条"Applies bounds to the complete result"、以及第 4 章 `AssistantStreamAccumulator` 的取舍是同一个模式：**有界 + 如实报告截断**。

### 归档准入

[`jobs/jobs/src/index.ts:98-100`](../packages/jobs/jobs/src/index.ts#L98-L100)：

```ts
// Archive admission: the Workspace registry asks what still runs for a
// Session before hiding it; owned jobs answer here for every implementation.
installJobArchiveAdmission(ctx, this)
```

**与前缀无关的能力也在抽象类里统一装好** —— 这样每个实现（`jobs-local` 等）都自动具备归档准入，不需要各写一遍。

---

## 10.8 四者的关系与选择

| 你想做的事 | 用哪个 | 为什么 |
|---|---|---|
| 交给一个子 agent 做，可能要追问 | `subagent`（`spawn`/`fork`） | 可继续、可发现 |
| 委派给 Claude Code / Codex 跑 | `subagent`（`claude-code`/`codex` provider） | 同一接口，换 provider |
| 多阶段 fan-out / 流水线，需要程序化控制 | `workflow` | 脚本 + `parallel`/`pipeline` |
| 多个 agent 协作、任务有依赖关系 | `agent-team` | 任务 DAG + 归属 |
| 跑一个长时间进程并读它的输出 | `jobs` | 有界输出环 + 游标 |
| 真正的隔离执行 | 不是这四个 —— **换第 9 章的三个 provider** | 见第 9 章 §9.1 |

一条容易搞混的边界：

> **`agent-team` 是 `subagent` 之上的一层协调，不是替代品。** 它不创建也不拥有 agent。

---

## 10.9 扩展点与定制指引

| 你想做的事 | 怎么做 | 关键约束 |
|---|---|---|
| 加一个子 agent 后端 | 实现 `SubagentProvider` + `registerProvider` | 要么 `start()`（交出 handle），要么 `prepareContinuable()`（交出数据） |
| 声明支持的可选能力 | `capabilities` 四个布尔字段 | 声明 false 时对应请求会被**启动前**拒绝 |
| 限制子 agent 数量 | `maxActiveSubagents` | 默认 8；到顶**拒绝而不是排队** |
| 让子 agent 用不同 preset | `agentPreset` | 只有 in-process spawn 支持；fork 和 external 拒绝 |
| 写一段多 agent 脚本 | `WorkflowEngine.start(request)` | 注意 `WorkflowError.fatal`：配置错误会杀掉整个脚本 |
| 观察 workflow 进度 | `workflow/*` 六个事件 | 每个 `agent-start` 保证有配对的 `agent-end` |
| 加共享任务板 | `ctx.agentTeam` | `writeScopes` 只是**警告**，不是授权 |
| 改任务 | 带 `expectedRevision` | 陈旧更新报 `TEAM_TASK_STALE_REVISION` |
| 注册后台作业 | `JobRegistry.start(spec)` | 预检失败**不留任何资源** |
| 读作业输出 | `read`（推进游标）/ `readAt`（不动游标） | 读不到会报 `lossy`，**不是错误** |

---

## 10.10 本章自检

1. subagent 的 9 个包分别是什么角色？哪两个让 DSH 能委派给别的产品？
2. `SubagentProvider` 的两个可选方法分别对应哪两种子 agent？为什么后者被强调成"是数据，不是能力"？
3. 为什么 `ContinuableCreateSpec.seed` 必须**原样**提供？
4. 子 agent 容量到顶时为什么拒绝而不是排队？不排队避免了什么？
5. 子 agent 全名是怎么构成的？为什么单 token 未匹配会原样返回而斜杠路径会报错？
6. `resolveName` 为什么"不授予权限"？真正的授权在哪一步？
7. 冷恢复为什么"不占容量、不发事件"？
8. `WorkflowError.fatal` 区分了哪两类失败？不区分会导致什么？
9. workflow 的 `agent-end` 为什么在强制终止时也要引擎补发？
10. `team` 为什么不维护自己的成员权威？
11. `writeScopes` 是授权系统吗？真正的写入授权在哪？
12. `TEAM_TASK_PERSISTENCE_UNCONFIRMED` 为什么不是"失败"也不是"成功"？
13. `JobRegistry` 为什么要在构造函数里检查 `new.target`？不加会怎样？
14. job 的 `read` 和 `readAt` 有什么区别？为什么要有两种？
15. 作业输出读不到为什么报 `lossy` 而不报错？

---

## 下一章

第 11 章讲**外部集成**：`mcp` / `skill` / `web` / `lsp` / `attachment` / `document`。你会看到 MCP 服务器怎么被"注册成原生工具"、技能是怎么被发现和加载的、以及附件（图片/文件）如何做到"耐久身份 + 校验 + 只读投影"。
