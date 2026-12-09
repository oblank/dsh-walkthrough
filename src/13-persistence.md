# 第 13 章 持久化与投影：persistence / session-projection / session-query

> 对应代码：[`packages/session/`](../packages/session/)（27 个包）· [`packages/session-query/`](../packages/session-query/)（4 个包）· [`packages/storage/`](../packages/storage/)
> 官方参考：[`docs/subsystems/persistence.zh.md`](../docs/subsystems/persistence.zh.md)（435 行）· [`session-projection.zh.md`](../docs/subsystems/session-projection.zh.md) · 各包 README

## 本章目标

第 5 章讲了"仅追加的**逻辑**模型"，第 8 章用到了一个叫 `systemSections` 的折叠。本章补齐两件事：**日志在磁盘上长什么样**，以及**那个折叠背后的通用机制**。读完你能回答：

1. `SessionPersistence` 的 5 个方法是什么？为什么 `append` 只是"尽力而为"，而 `flush` 才是耐久屏障？
2. 一个会话在磁盘上是什么结构？为什么文件名里带版本号？
3. 崩溃之后 DSH 怎么恢复？"撕裂的 zstd 帧"和"完整帧里的损坏"处理为什么不同？
4. 格式迁移为什么**只前进、不原地改**？"源文件保持逐字节相同"怎么做到？
5. `ProjectionDefinition` 的六个字段是什么？为什么 `apply` 必须对无关事件**返回同一个引用**？
6. 为什么 `init` **不能**从 `firstLiveSeq` 或 `session/end-seed` 推断 fork 切点？
7. 状态事件为什么必须携带**完整的新状态**，而绝不能是增量？

---

## 13.1 三个子系统的分工

| 子系统 | `ctx` 键 | 解决什么 |
|---|---|---|
| [`session-persistence`](../packages/session/session-persistence/) | `ctx.sessionPersistence` | **日志落盘**：写入、读取、耐久屏障、格式迁移 |
| [`session-projection`](../packages/session/session-projection/) | `ctx.sessionProjections` | **从日志派生当前值**：给客户端和 Host 读的折叠 |
| [`session-query`](../packages/session-query/session-query/) | `ctx.sessionQuery` | **检索**：列表、过滤、读取、全文搜索、关系追踪 |

还有一个仓储层（[`packages/storage`](../packages/storage/)）服务**非会话**的持久化（设置、凭据、插件市场索引……）。会话数据不走它——因为会话有"仅追加 + 格式版本 + fork 前缀共享"这些特殊需求。

---

## 13.2 `persistence`：5 个方法与 4 条共有语义

### 服务接口

[`session-persistence/src/index.ts`](../packages/session/session-persistence/src/index.ts)：

| 方法 | 行 | 作用 |
|---|---|---|
| `create(header, options?)` | [180](../packages/session/session-persistence/src/index.ts#L180) | 建会话并取得**写所有权** |
| `open(id, 'read'\|'write', options?)` | [197](../packages/session/session-persistence/src/index.ts#L197) | 打开已有会话 |
| `flush()` | [210](../packages/session/session-persistence/src/index.ts#L210) | **一次性 flush 本实例所有写句柄** |
| `stat(id)` | [226](../packages/session/session-persistence/src/index.ts#L226) | **不读事件日志、不取所有权**地观察 |
| `list()` | [233](../packages/session/session-persistence/src/index.ts#L233) | 列出本进程可见的会话 |

`SessionHandle` 只有两个抽象成员（[`handle.ts:97,116`](../packages/session/session-persistence/src/handle.ts#L97-L116)）：`append(events)` 和 `close()`。

**导出不在这个 seam 里**——那属于独立的 [`session-log-export`](../packages/session-query/session-log-export/) 包。

### 四条共有语义

[`index.ts:140-159`](../packages/session/session-persistence/src/index.ts#L140-L159) 的类 JSDoc：

> Storage semantics shared by every backend: events are **contiguous from seq 0 and never rewritten**; a **torn physical tail is never returned to a reader** and is **truncated by the write path before its first append**; reads **validate current-format records only and refuse unknown vocabulary fail-closed**. **`append` persists best-effort; `flush` — per handle or service-wide — is the durability barrier.**

| 语义 | 含义 |
|---|---|
| 从 seq 0 连续、**永不重写** | 第 5 章那条不变式的物理版 |
| **撕裂的尾部永不返回给读者** | 半个字节的 JSON 行不会被当成事件 |
| 只校验当前格式，**未知词汇 fail-closed** | 未知事件类型默认拒绝（对应第 5 章的 `ignorable`） |
| **`append` 尽力而为，`flush` 才是屏障** | 异步缓冲 vs 耐久边界 |

第 4 条值得展开。`append` 是"进了内存队列"，`flush` 才是"落盘了"。这对应第 5 章 `session/flush` 事件是 `parallel` 模式且必须全部 await 的设计——**耐久性检查点是一个显式动作，不是 append 的副作用**。

### 可见性：本进程 vs 其他进程

[`index.ts:150-155`](../packages/session/session-persistence/src/index.ts#L150-L155)：

> **Visibility**: a created session is observable through `stat`/`list`/`open` **in this process from the moment `create` resolves**, **even while a backend defers physical materialization** (a pure optimization); **other processes see the session only once it materializes, and a session that never materialized before a crash never existed**. `SessionHandle.flush` forces materialization.

**这是"懒物化"的完整语义**：本进程立刻能看到，其他进程要等真正落盘。而最后一句很关键——**崩溃前从未物化的会话等于从未存在过**。这不是 bug，是明确的语义。

### `stat` 的 `revision` 契约

[`index.ts:212-225`](../packages/session/session-persistence/src/index.ts#L212-L225)：

> The snapshot's `revision` is an **opaque change token comparable only against revisions from the same service instance and session id: equal revisions may be treated as an unchanged log; unequal revisions promise nothing**. **Write-ownership churn does not change a revision.** It exists for derived read-model caches keyed off `stat`/`list`; it plays **no part** in open, read, or resume.

三条要读准：

1. **只能和同一实例、同一 session id 的比较**。
2. **相等 ⇒ 没变；不等 ⇒ 什么都不保证**（不是"变了"，只是"不保证没变"）。
3. **写所有权的变更不算变化**——因为那不影响日志内容。

**这是一个刻意弱化的契约**：它只承诺单向的"相等意味着没变"，把"不等"的解释权留给后端。

---

## 13.3 物理布局：版本化文件名

### 目录结构

[`session-persistence-jsonl/README.md:61-73`](../packages/session/session-persistence-jsonl/README.md#L61-L73)：

```text
<root>/
  --<normalized-cwd>--/          # readable project directory (or _no-cwd/)
    <encoded-id>/                # session-owned directory
      session.jsonl.zstd         # released v0, compressed root
      session.v1.jsonl.zstd      # released v1, compressed root
      session.v2.jsonl.zstd      # released v2, compressed root
      session.v3.jsonl.zstd      # released v3/current, compressed root
      session.jsonl              # released v0, raw root
      session.v1.jsonl           # released v1, raw root
      session.v2.jsonl           # released v2, raw root
      session.v3.jsonl           # released v3/current, raw root; later versions use vN
```

三个设计点：

**① cwd 目录只是为了"可导航"。** 注释（[`README.md:75`](../packages/session/session-persistence-jsonl/README.md#L75)）：

> The normalized cwd keeps the project directory **readable for navigation**; cwd strings that normalize alike **share** a project directory while session ids still select distinct session directories.

**归一化后相同的 cwd 共用一个项目目录**——这不是冲突，因为会话目录名是 id 编码。

**② session id 被单射转义成一个安全路径段**（[`README.md:75`](../packages/session/session-persistence-jsonl/README.md#L75)）：

> Session ids are **injectively escaped** to one safe path segment before use (**no traversal, no collision**).

**"单射"是关键**——不同 id 必须映射到不同目录（无碰撞），且不能包含路径穿越。

**③ 文件名带版本号。** 注释（[`README.md:59`](../packages/session/session-persistence-jsonl/README.md#L59)）：

> Every canonical generation **starts with a physical header whose version equals its filename**.

**文件名即版本**——所以一个只认识 v3 的旧构建看到 `session.v4.jsonl.zstd` 时，能立刻知道"这是我不认识的版本"，而不需要读文件内容再猜。

运行时选择规则（[`README.md:75`](../packages/session/session-persistence-jsonl/README.md#L75)）：

> Runtime operations select the **numerically highest canonical generation**, and format-refusal diagnostics **name that absolute path** so an operator can find the raw log a build refused to interpret.

**"报错时给出绝对路径"** —— 加上文件名里的版本号，运维能立刻知道"哪个文件、哪个版本"。

### 编码：独立 zstd 帧的拼接

[`README.md:113`](../packages/session/session-persistence-jsonl/README.md#L113)：

> The default artifact is a standard concatenation of **independent Zstandard frames**: **one checksummed frame containing only the header line**, then **one checksummed frame per durable append batch**, using Node's built-in Zstandard API at its **default compression level (no level knob)**.

设计意图很清楚：

| 选择 | 好处 |
|---|---|
| **每批一个帧** | 追加不需要重压缩整个文件 |
| **每帧带 checksum** | 单帧损坏可被检测和局部处理 |
| **header 单独一帧** | `list`/`stat` **只读第一帧**就能拿到头部（[`README.md:113`](../packages/session/session-persistence-jsonl/README.md#L113)："Listing reads and validates only the header frame"） |
| **没有压缩级别旋钮** | 少一个"部署相关的可调项" |

最后一条呼应 [`AGENTS.md`](../AGENTS.md#conventions) 的 "No hardcoded tunables in plugins"——**反过来，也不该有无意义的旋钮**。压缩级别改变不了产品行为，只需要一个合理默认。

`compression: 'none'` 则写"同样的逻辑行但不做帧压缩"，这样外部工具能直接读。

### `sourceEventSeqs` 的压缩存储

[`README.md:113`](../packages/session/session-persistence-jsonl/README.md#L113)：

> `sourceEventSeqs` uses a **lossless storage representation** in which **consecutive runs of at least three sequence numbers become `[start, end]` pairs**, any other list stays verbatim, and reading expands the exact in-memory array.

这就是第 5 章提到的 [`seq-ranges.ts`](../packages/core/session/src/seq-ranges.ts) 的用途：`[1,2,3,5,6,9]` → `[[1,3],5,6,9]`。

**为什么这个值得单独做？** 因为压缩会替换掉几十上百个连续的 surface 节点，`sourceEventSeqs` 会变成一个很长的连续序列。**用区间表示把 O(n) 的列表变成 O(1) 的、个位数的区间。**

而"**至少三个**连续才合并"是个成本判断：把两个连续数变成 `[a,a+1]` 反而更长。

---

## 13.4 耐久性与崩溃语义

### 懒物化：`create` 什么都不写

[`README.md:79`](../packages/session/session-persistence-jsonl/README.md#L79)：

> A session is materialized **lazily**: **`create(header)` writes nothing** and returns the owned write handle, and the handle's **first `append` writes and `fsync`s the encoded header and first batch through a no-overwrite publish** — so a **created-but-never-appended session leaves nothing on disk** unless its owner calls `handle.flush()`, which publishes one header frame without an event.

三种情况：

| 动作 | 磁盘结果 |
|---|---|
| `create` 后什么都没做 | **什么都没有** |
| `create` 后第一次 `append` | 头部 + 第一批，一起 `fsync` |
| `create` 后调 `flush` | **只有头部帧，没有事件** |

### 每批都 fsync

[`README.md:79`](../packages/session/session-persistence-jsonl/README.md#L79)：

> Each subsequent batch appends lines or one compressed frame and **`fsync`s before the append resolves**; **a caught write or sync failure rolls the file back to its prior length**. **Committed events are never rewritten.**

三点：

1. **`fsync` 在 append resolve 之前**——所以 append 返回就意味着真的落盘了（与 §13.2 那句"append 是 best-effort"不矛盾：这里说的是 JSONL 后端把 append 做成同步落盘的，而 seam 层面的契约允许后端缓冲）。
2. **写或同步失败会回滚文件长度**——不会留下半行。
3. **已提交的事件永不重写**。

### 崩溃之后的三种尾部

[`README.md:79`](../packages/session/session-persistence-jsonl/README.md#L79)：

> After a crash, the stored log **keeps its interrupted final turn** — every record in the committed prefix survives, and **the resuming reader appends synthetic closers through its write handle**. **An incomplete final raw line is discarded. A torn final Zstandard frame contributes only its complete decoded JSONL records; a write handle truncates the torn bytes and durably rewrites those recovered records before its first new batch.** **Checksum, decompression, or structural failure in a complete committed frame rejects as corruption.**

这段是整个持久化层最精细的部分。三种尾部要分开处理：

| 尾部情况 | 处理 |
|---|---|
| **不完整的原始行** | **丢弃** |
| **撕裂的 zstd 帧** | **只取它完整解码出的记录**；写句柄会截断撕裂字节并把这些恢复的记录**持久重写**后才开始新批次 |
| **完整帧里的 checksum/解压/结构失败** | **判定为损坏，拒绝** |

**为什么"撕裂"和"损坏"待遇不同？** 因为**撕裂是崩溃的正常后果**（写到一半断电），而**完整帧里的 checksum 失败不是**——它意味着数据被改过或损坏了，而不是没写完。**前者可以恢复，后者必须报警。**

而"恢复的记录要先持久重写再开始新批次"是一个很重要的一致性动作：如果直接往撕裂帧后面追加，新的帧会和撕裂字节混在一起，下次读就更难分辨了。

有一条硬约束（[`README.md:81`](../packages/session/session-persistence-jsonl/README.md#L81)）：

> The current-generation scanner applies the current codec owner's **structural admission checks before recoverable-tail handling**. **Retired required PTC tags and `request/header.header.system` refuse the file even after an earlier malformed row; recovery never truncates them as ordinary damaged tail data.**

**有些"不该出现的东西"不能被当成尾部垃圾截掉。** 比如一个已退役但仍属必需的事件标签、或者曾经被禁用的 `request/header.header.system` 字段——它们出现在日志里意味着**这不是简单的半写**，所以要拒绝整个文件，而不是把它们当损坏尾部清理掉。

**这是一条防"用恢复机制掩盖语义问题"的规则。**

### 恢复是追加，不是改写

注意"the resuming reader **appends synthetic closers** through its write handle"——**恢复动作是追加收尾事件**，正是第 5 章 `interrupted` / `forked` 那两个 `TurnEndReason` 的用法。**崩溃前的记录原样保留。**

---

## 13.5 格式迁移：相邻链，只前进

### 四个迁移包

[`packages/session/`](../packages/session/) 里有四个格式包，每个只管一步：

| 包 | 从 → 到 | 说明 |
|---|---|---|
| [`session-format-v0-to-v1`](../packages/session/session-format-v0-to-v1/) | v0 → v1 | **冻结的** released-v0 解码器 + 恒等迁移 |
| [`session-format-v1-to-v2`](../packages/session/session-format-v1-to-v2/) | v1 → v2 | 冻结的 v1 解码器 + **改变基数**的 Assistant-stream 迁移 |
| [`session-format-v2-to-v3`](../packages/session/session-format-v2-to-v3/) | v2 → v3 | 冻结的 V2 解码器 + 系统提示词、信封、PTC 迁移 |
| [`session-format-v3-to-v4`](../packages/session/session-format-v3-to-v4/) | v3 → v4 | V3 恒等迁移 + V4 编解码器（带 generation 感知的投递校验） |

「**相邻**」的意思很明确：**每个包只负责一个 `vN → vN+1` 步骤**，串成一条链。

这和 [`AGENTS.md`](../AGENTS.md) 里那条一致（第 5 章引过）：

> Adjacent migration may **add a version-named successor but never move, overwrite, or delete committed generations**.

### 读打开与写打开的区别

[`README.md:89`](../packages/session/session-persistence-jsonl/README.md#L89)：

> `open(id, 'read'|'write')` selects the highest canonical generation. Current input follows the ordinary fast path. **For historical input, a read open decodes and migrates the source once, validates the current logical result, and returns it without publishing a successor.** A write open **reuses that revision-keyed preparation** when available, or performs the same preparation, then: encodes a same-directory temporary file in bounded chunks, **verifies it in a Worker Thread**, **rechecks the source revision**, and **publishes the current successor without overwrite** before returning. **The source remains byte-identical.**

| | 读打开 | 写打开 |
|---|---|---|
| 解码迁移 | ✅ | ✅ |
| 校验结果 | ✅ | ✅ |
| **发布后继** | ❌ | ✅（无覆盖） |
| **源文件** | **逐字节不变** | **逐字节不变** |

四个关键动作：

1. **同目录临时文件、分块编码** —— 大日志不会一次性读进内存。
2. **Worker Thread 里校验** —— 校验是 CPU 密集的，放到 Worker 不阻塞主线程（[`README.md:91`](../packages/session/session-persistence-jsonl/README.md#L91)："Verification accepts a successful Worker response only after the **Worker exits naturally with code 0**"）。
3. **发布前复查源 revision** —— 防"迁移期间源被改了"。
4. **无覆盖发布** —— 如果目标已存在就失败，绝不覆盖。

**"源文件逐字节不变"是"只前进"的物理保证。** 旧版本文件一直留着，所以一个旧构建仍然能读它认识的那一代。

### 源漂移

[`README.md:89`](../packages/session/session-persistence-jsonl/README.md#L89)：

> **Source drift after preparation rejects that write open without replacing the logical history already returned to readers**; a later write open prepares the new revision.

以及（[`README.md:93`](../packages/session/session-persistence-jsonl/README.md#L93)）：

> **Source drift retries a read open once and refuses a write open.**

**读打开重试一次，写打开直接拒绝。** 理由：读是幂等的，重试安全；写会**发布新文件**，基于一个已经变化的源去发布后继是不安全的。

### 成本：为什么"当前格式直通"很重要

[`README.md:95`](../packages/session/session-persistence-jsonl/README.md#L95)：

> Historical `stat` and `list` revisions require **metadata work proportional to the root's Session count**. Fresh body preparation scans all selected headers and decodes direct-child bodies; memo reuse still scans membership and checks revisions. **Read-only access never publishes an upgrade, so cold processes and evicted preparations repeat that work.** **Current V4 body reads and revisions avoid the historical corpus scan.**

**只读访问永远不会发布升级**——所以只要有一个老会话存在，每次冷启动的 `list` 都要付那次全量扫描。而**当前格式直通**（V4 走快路径）是避免这个成本的唯一方式。

这是一个诚实的成本说明，还给了测量数据的链接。

---

## 13.6 `session-projection`：第 8 章那个折叠的通用机制

第 8 章那个 `systemSections` 折叠（[`system-prompt/src/projection.ts`](../packages/core/system-prompt/src/projection.ts)）就是本节的 `ProjectionDefinition` 的一个实例。

### 六个字段

[`session-projection/README.md:36`](../packages/session/session-projection/README.md#L36)：

> A domain contributes one `ProjectionDefinition` per state key: **a key, a state schema, an initial state, a synchronous fold `apply(state, event)`, an optional `wire` block that projects state to a client view, and a `stateVersion` for checkpoint invalidation.**

```ts
const definition = {
  key: 'todo',
  stateSchema: todoStateSchema,
  stateVersion: 1,
  init: (_header, _inheritedEventCount) => ({ items: [] }),
  apply: (state, event) => event.type === 'todo/upsert'
    ? { items: event.data.items }
    : state,
  wire: {
    viewSchema: todoViewSchema,
    view: state => ({ items: state.items }),
  },
}
```

职责分离很干净：

| 角色 | 谁 |
|---|---|
| **注册单元**（`ProjectionDefinition`） | 领域插件 |
| **驱动单元**（在已提交事件上折叠） | 注册表 |
| **读快照 / 订阅变更** | 载体（客户端） |

[`README.md:28`](../packages/session/session-projection/README.md#L28)：

> Domain plugins register units; carriers read snapshots and subscribe to the change feed; **neither knows the other**.

### 四条硬规则

**① `apply` 必须同步，且无关事件必须返回同一引用**

[`README.md:54`](../packages/session/session-projection/README.md#L54)：

> `apply` must be **synchronous** and must **return the same state reference for events that do not concern the unit** — **an unchanged reference means zero downstream work**.

**引用相等就是"没变"的信号。** 所以一个只关心 `todo/*` 的单元，在收到 `assistant/message` 时必须原样返回传入的 state（而不是新建一个等值的对象）。这直接把"每个事件都要深比较所有投影"的成本变成了 O(1) 的指针比较。

**② `wire.view` 用 `Object.is` 比较**

[`README.md:54`](../packages/session/session-projection/README.md#L54)：

> The registry **compares consecutive raw `wire.view` results with `Object.is`**; **an object or array view must reuse its reference to suppress publication across internal-only state changes**, while **a structurally equal new object is still a change**.

**规则和 ① 一致，但有个重要补充**：内部状态变了但对外视图没变时，`view` **必须复用引用**才能抑制发布。而"新建一个结构相同但引用不同的对象"**仍然会被当成变化**——所以不能偷懒。

**③ `init` 不能从别的地方推断 fork 切点**

[`README.md:54`](../packages/session/session-projection/README.md#L54)：

> `init(header, inheritedEventCount)` receives **both lightweight metadata and the exact fork-inherited cut**; it must **not infer that cut from `firstLiveSeq` or `session/end-seed`**.

**切点是显式传进来的参数**——不能从 `firstLiveSeq`（进程内偏移，不持久）或 `session/end-seed`（可能不止一个）去猜。第 6 章讲过 `firstLiveSeq` 是"进程内偏移、不持久"，`session/end-seed` 可能是"fork seed 已经包含自己的标记和合成收尾"。**两者都不等于继承切点。**

**④ 状态事件必须携带完整新状态**

[`README.md:54`](../packages/session/session-projection/README.md#L54)：

> **A state-carrying log event must carry the complete post-change state, never a bare delta.**

**不能写增量。** 理由：投影单元是**纯折叠**——它只看 `(state, event)`。如果事件是增量，`apply` 就必须维护"自上次以来"的上下文，那它就不再是纯折叠了。

而且这条规则还保证了**从任意 checkpoint 恢复都正确**——因为每个状态事件都能独立还原出"那一刻的完整状态"。

### `stateVersion` 与 checkpoint 失效

[`README.md:36`](../packages/session/session-projection/README.md#L36)：

> **Bump it when state fields or fold semantics change.** An optional addition may **retain the version only when absence preserves historical meaning and a regression test verifies that restoring an old checkpoint plus its suffix matches full replay**; **schema acceptance alone is insufficient**.

**改状态字段或折叠语义就要升 `stateVersion`。** 想不升有个严格条件：**必须有回归测试证明"恢复旧 checkpoint + 追加后缀"等于"完整重放"**——光有 schema 能通过是不够的。

**"schema 通过 ≠ 语义等价"** 这句话值得记。它是"检查机制不能替代正确性论证"的一个明确表述。

### 句柄、快照与检查点

[`README.md:58`](../packages/session/session-projection/README.md#L58)：

> `await register(definition)` infers the host state type from `stateSchema`, installs the unit, and returns a handle with synchronous **`stateOf(session)`** reads and **`dispose(): Promise<void>`**.
>
> ... Carriers use **`snapshot(session)`** for a consistent client-view cut, **`onChanged(listener)`** for one call per changed unit, and **`onEventChanged(listener)`** for one call per committed event that lists every client-visible unit whose view it changed.

三个读法对应三种需求：

| 方法 | 用途 |
|---|---|
| `stateOf(session)` | Host 读**单个**单元的当前状态 |
| `snapshot(session)` | 客户端要**一致的一刀**（带 `asOfSeq`） |
| `onChanged` / `onEventChanged` | 变更通知（按单元 / 按事件） |

检查点（[`README.md:104`](../packages/session/session-projection/README.md#L104)）：

> **Every unit's state is checkpointed — client-visible and host-only alike** — through `checkpoint(session)`, and the sibling [session-projection-cache](../packages/session/session-projection-cache/) **persists those checkpoints so cold folds skip checkpointed prefixes**. **Checkpoint watermarks use `SessionSeqCursor` (`-1` for an empty log), while replay starts use `SessionLogOffset`**; `restoreFloor` and `restore` implement the read recipe **without conflating an existing event with a log gap**.

**`SessionSeqCursor`（可以是 `-1`）和 `SessionLogOffset`（非负）是两个不同的类型**——就是为了不把"不存在的第 0 个事件"和"从位置 0 开始"混为一谈。这是第 5 章那两个 brand 类型的实际用途。

### 一个兼容性陷阱

[`README.md:90`](../packages/session/session-projection/README.md#L90)：

> `register(definition)` keeps its public return type `Promise<ProjectionHandle<S>>`, but **the runtime value is a callable thenable, not a native `Promise`** (`typeof` is `"function"`; **`instanceof Promise` is false**). Awaiting it delivers the retained handle; **calling it releases the registration** through the original Cordis effect disposer.

**返回值是一个"可调用的 thenable"，不是原生 Promise。** 所以：

- `await` 它 → 拿到句柄 ✅
- **调用**它 → 释放注册（已废弃的旧用法）
- `instanceof Promise` → **false**
- 需要原生 Promise 的地方（比如某些测试断言）→ `Promise.resolve(registration)`

以及一条 Cordis 交互坑（[`README.md:92`](../packages/session/session-projection/README.md#L92)）：

> **Returning the registration from an async function assimilates the thenable into a handle, which Cordis rejects as `Invalid effect`.**

**从一个 async 函数里 `return register(...)` 会被 thenable 同化成一个句柄**，Cordis 会以 `Invalid effect` 拒绝它。正确做法是 **await 它然后 `return void`**，由所属 fiber 自动释放。

### Summary keys：避免为列表行加载一切

[`README.md:108`](../packages/session/session-projection/README.md#L108)：

> A Session summary is **every registered client view except the keys whose non-nullish `SessionProjectionMap` entry carries the `SessionProjectionSummaryExcluded<T>` mark**.
>
> A list row carries the **summary** projection and **never the full projection**.

当前被排除的六个键（[`README.md:110`](../packages/session/session-projection/README.md#L110)）：`turnOutline`、`sessionStats`、`todos`、`imageLimits`、`contextPressure`、`contextBreakdown`。理由写得很具体：

> **an outline grows with the whole log**, no list row renders the stats, todo list, or context meter, and the image limits are **one host-wide boot constant every Session shares**.

**会话列表要列很多会话**——如果每个都算"完整投影"，光大纲就够慢了。所以有一个"摘要"子集专门给列表行用。

而且这个集合是**注册表派生的**（`summaryKeys()`），所以"摘要消费者无法通过派生集合请求被排除的键"——**排除是结构性的，不是调用约定**。

---

## 13.7 `session-query`：检索

[`session-query/README.md:12`](../packages/session-query/session-query/README.md#L12)：

> `dsh-session-query` lets application code **list, filter, read, and search** session history, **inspect bounded event context**, and **trace session or event relationships**. **Reads prefer live sessions over persisted copies** and return **detached clones from one consistent observation**. **Exact reads, filters, and traces work with any supported storage setup; ranked full-text search requires a backend** such as `dsh-session-query-sqlite`.

三条设计点：

| 点 | 含义 |
|---|---|
| **优先读活跃会话** | 不必先落盘再查 |
| **从一次一致观察返回游离克隆** | 调用方拿到的是一份快照，不会被后续写入影响 |
| **精确读/过滤/追踪与全文搜索分层** | 前者任何后端都行，后者需要专门后端 |

第 3 条是很实用的工程取舍：**基础检索能力不应该被"要不要索引"绑架**。所以全文搜索作为一个**可选后端**（SQLite），而不是 query 的前置条件。

同组的 [`session-log-export`](../packages/session-query/session-log-export/) 负责把会话导出成归档——它被拆成 Host/Client 两个 tsconfig leaf（第 1 章 §1.4 那 7 个拆分包之一），因为"Node 侧归档生产"不该进浏览器包。

---

## 13.8 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 换存储后端 | 实现 `SessionPersistence` 的 5 个方法 | 必须保证"从 seq 0 连续、永不重写、撕裂尾不返回" |
| 强制落盘 | `handle.flush()` 或服务级 `flush()` | `append` 只是尽力而为 |
| 观察但不打开 | `stat(id)` / `list()` | **不读事件日志、不取所有权** |
| 加一个派生状态 | `ctx.sessionProjections.register(definition)` | `apply` 必须同步；无关事件返回**同一引用** |
| 改投影的状态字段 | **升 `stateVersion`** | 想不升必须用回归测试证明"旧 checkpoint + 后缀 = 全量重放" |
| 给客户端看的视图 | `wire` 块 | 视图不变时**必须复用引用**才能抑制发布 |
| 让投影持久化跳过前缀 | [`session-projection-cache`](../packages/session/session-projection-cache/) | 用 `SessionSeqCursor`（`-1` 表示空日志）而非 offset |
| 列会话时避免重算 | 用 `summaryKeys()` 的摘要集合 | 排除是注册表派生的，调用方无法绕过 |
| 加一个新的日志格式版本 | 新写一个 `vN → vN+1` 包 | **只前进**：不移动、不覆盖、不删除已提交的 generation |
| 检索历史 | `ctx.sessionQuery` | 精确读任何后端都行；全文搜索需要 SQLite 后端 |

---

## 13.9 本章自检

1. `SessionPersistence` 的 5 个方法是什么？导出为什么不在里面？
2. 为什么 `append` 是"尽力而为"而 `flush` 是"耐久屏障"？第 5 章的哪个设计与此呼应？
3. "本进程可见"和"其他进程可见"的分界在哪？"崩溃前从未物化的会话"算什么？
4. `stat` 的 `revision` 契约承诺了什么、不承诺什么？为什么写所有权变更不算变化？
5. 为什么会话目录下的文件名要带版本号？旧构建看到不认识的版本会怎样？
6. 为什么把日志编码成"每批一个 zstd 帧"而不是一个大文件？
7. `list()` 为什么只读第一帧就够？
8. `sourceEventSeqs` 为什么要用区间表示？为什么"至少三个连续"才合并？
9. "撕裂的 zstd 帧"和"完整帧里的 checksum 失败"处理为什么不同？
10. 为什么已退役的必需标签、`request/header.header.system` 不能被当损坏尾部截掉？
11. 读打开和写打开在格式迁移上有什么差别？为什么读打开也要迁移却不发布？
12. "源漂移"时为什么读重试、写拒绝？
13. 只读访问为什么永远不发布升级？这带来什么成本？
14. 投影的 `apply` 为什么必须对无关事件返回**同一引用**？`wire.view` 的 `Object.is` 比较有什么反直觉之处？
15. `init` 为什么不能从 `firstLiveSeq` 或 `session/end-seed` 推断 fork 切点？
16. 状态事件为什么必须携带完整新状态而不能是增量？
17. `stateVersion` 什么时候必须升？"不升"的条件为什么要求测试而不只是 schema？
18. `SessionSeqCursor` 和 `SessionLogOffset` 为什么要分成两个类型？
19. 为什么 `register()` 的返回值不是原生 Promise？从 async 函数 `return` 它会怎样？
20. Summary keys 解决什么问题？为什么排除是"结构性的"？

---

## 下一章

第 14 章讲**上下文治理**：`compaction` / `token-meter` / `spill` / `session-title`。你会看到压缩怎么用第 5 章的 `surfaceOp: replace` 真正替换一段历史、token 计量怎么处理"重放"、以及超长工具输出怎么"溢出到文件"再让模型按需读回来。
