# 第 17 章 多形态交付：headless / SDK / ACP / Desktop / Typert

> 对应代码：[`packages/bundle`](../packages/bundle/)（6 个包）· [`packages/sdk`](../packages/sdk/) · [`packages/acp`](../packages/acp/) · [`packages/typert`](../packages/typert/)（4 个包）· [`apps/desktop`](../apps/desktop/) · [`python/`](../python/)
> 官方参考：[`packages/bundle/README.md`](../packages/bundle/README.md) · 各包 README · [`docs/subsystems/typert.zh.md`](../docs/subsystems/typert.zh.md)（700 行）· [`docs/api-gateway.md`](../docs/api-gateway.md)

## 本章目标

同一套内核，五个交付形态。读完你能回答：

1. 五个 profile 各是什么？为什么 `sdk-minimal` 是**刻意的例外**？
2. headless 的边界是什么？退出码含义？
3. SDK 为什么用**换行分隔的 JSON-RPC over stdio**？
4. SDK 的 `timeZone` 校验为什么"显式错就拒绝、采样出来的错就不记"？
5. ACP 为什么定位成"**仅自动化**"？
6. Desktop 的凭据为什么"每个 Host 进程新生成一个随机值"？为什么 renderer **拿不到**它？
7. Desktop 退出前为什么要问 Host？**问不到**时按哪个方向处理？
8. Typert 的生成物为什么要让 `TYPERT` 暴露成 `unknown`？
9. `codec` 和 `strictCodec` 为什么要从同一个类型模型生成两份？
10. 「Host 与消费者产物**共享定义，不共享对象同一性**」是什么意思？

---

## 17.1 一个内核，五个载体

[`packages/bundle/README.md:25-31`](../packages/bundle/README.md#L25-L31)：

| bundle | profile | 形态 |
|---|---|---|
| [`base`](../packages/bundle/base/) | —— | **共享核心**（patch only，无 `ctx` 键） |
| [`headless`](../packages/bundle/headless/) | `headless` | 一次性命令行任务 |
| [`web-app`](../packages/bundle/web-app/) | `web` | 浏览器应用 |
| [`sdk-app`](../packages/bundle/sdk-app/) | `sdk` | **SDK JSON-RPC stdio** 应用 |
| [`acp-app`](../packages/bundle/acp-app/) | `acp` | **仅自动化**的 ACP 桥 |
| [`sdk-minimal`](../packages/bundle/sdk-minimal/) | `sdk-minimal` | **独立的完整最小 SDK 树（不含 base）** |

前四个都叠在 `dsh-base` 上（第 3 章讲过 base 那 576 行、103 个 `id` 的单次 insert），而 **`sdk-minimal` 刻意不叠 base**（[`bundle/README.md:12`](../packages/bundle/README.md#L12)：*"sdk-minimal supplies its complete tree in one bundle"*）。

**它存在的意义是"依赖面的下界"**：证明这个产品**不需要 base 那一整套**（模型适配器、持久化、沙箱、设置、遥测……）也能跑一个 SDK 会话。第 3 章引过的架构文档那句：

> `dsh-minimal` 是刻意保留的例外：一个组合包拥有完整的显式 SDK 配置树，不应用 `dsh-base`。

### 一条被门禁强制的入口规则

[`AGENTS.md`](../AGENTS.md)：

> **Application launch.** **Only `dsh` profiles launch supported Node apps**; **package bins, demos, and public SDK argv escapes are forbidden** ([rule](../docs/architecture.md#application-launch)).

而 [`scripts/verify-application-entrypoints.ts`](../scripts/verify-application-entrypoints.ts) 把每个包 bin、可执行源码、根 demo、以及根脚本 `start:web` / `dev:web` **归入显式类别**，并**拒绝任何绕过 `dsh` 的 Node 应用路径**。

**为什么这条规则值得存在？** 因为"能启动 Harness 的入口"如果有多条，那么：
- `--dump-config` 打印的树可能和实际跑的树不一致；
- 每个入口都要自己维护 profile/bundle/patch 的加载逻辑；
- 新加的 bundle 可能只被一部分入口支持。

**只留一个入口，等于让"启动方式"也成为单一真源。**

---

## 17.2 `headless`：一次性任务

[`headless/README.md:12`](../packages/bundle/headless/README.md#L12)：

> `dsh-headless` runs **one dsh task from the command line** and prints the final answer, then exits — **no GUI, no server, no browser**. ... It suits **scripts, CI, and one-off jobs**: **it opens no ports and leaves nothing running behind**. It also offers a **JSON event stream (`--json`)** and **`--session-id` to resume** a conversation. **Exit code 0 means the task completed; 1 means it aborted or errored.** The boundary: **one task per invocation, no interactive follow-up.**

四条契约：

| 点 | 内容 |
|---|---|
| **不开端口** | 适合 CI 和脚本 |
| **退出码** | `0` = 完成；`1` = 中止或出错 |
| 两个开关 | `--json`（事件流）、`--session-id`（续接） |
| **边界** | **一次调用一个任务，无交互追问** |

最后一条是"形态"而不是"限制"：**headless 不做多轮交互，需要交互就用别的载体。** 把边界写出来，比让它"碰巧也能将就"要好。

任务的来源规则（[`:30`](../packages/bundle/headless/README.md#L30)）：

> The task comes from **the positional argument**, or **from stdin when the argument is omitted or is a lone `-`**; **a blank positional argument or an empty pipe is rejected before anything runs**. **A positional task is used as-is and stdin is not read**, so **put the whole prompt in the pipe when you want piped input**; a piped task is **sent verbatim, its trailing newline included**.

**"位置参数存在时不读 stdin"** —— 这样就没有"两个来源混在一起"的歧义。而管道输入**连尾部的换行都原样保留**。

推理输出分离：**provider 的思考增量流到 stderr，最终答案打到 stdout**（[`:30`](../packages/bundle/headless/README.md#L30)）——所以 `dsh --profile headless "..." > answer.txt` 拿到的是干净答案。

---

## 17.3 SDK：换行分隔 JSON-RPC

[`sdk/README.md:12`](../packages/sdk/README.md#L12)：

> The SDK family lets **another process drive a complete DeepSeek Harness runtime over newline-delimited JSON-RPC**. Its protocol package defines the public messages, the TypeScript client launches `dsh` with **a named profile and ordered patches**, and the server accepts SDK requests **over stdio**. Clients can open sessions, send prompts, and observe session events, agent status changes, and subagent completions. **The TypeScript client and Python SDK use the same protocol**, and these packages **do not create developer projects or define another application**.

三个包：

| 包 | 角色 |
|---|---|
| [`protocol`](../packages/sdk/protocol/) | **线协议** |
| [`client`](../packages/sdk/client/) | TS 客户端（spawn 子进程并驱动） |
| [`server`](../packages/sdk/server/) | `jsonrpc` 插件，over stdio 服务外部客户端 |

**"do not create developer projects or define another application"** —— SDK 不引入第二套应用模型，它只是**驱动**已有的 runtime。

### 命令识别：精确到"整行唯一文本块"

[`sdk/server/README.md`](../packages/sdk/server/README.md) 这一段规则非常精确：

> **The first text block supplies the complete command line**; encoded images may precede or follow it. **When that line matches a supported command, it must be the only text block and every other block must be an encoded image.** **Additional text blocks, durable image references, and other content types reject with a JSON-RPC error before execution or enqueue, without prompt fallback.**

| 情况 | 处理 |
|---|---|
| 匹配支持的命令，且是唯一文本块 | 执行命令 |
| 匹配但有多余文本块 / 耐久图片引用 | **拒绝**（不执行也不当提示词） |
| 不匹配任何命令 | **走普通提示词路径** |

而一条硬规则：

> **A missing command also preserves the prompt path; a selected handler's failure never falls back.**

| 情况 | 会不会退化成"当提示词发给模型" |
|---|---|
| 命令不存在 | ✅ **会**（就是普通提示词） |
| 命令存在但**执行失败** | ❌ **永不回退** |

**这个不对称很重要**：如果"处理器失败"会退化成一个普通提示词，那么用户以为自己在执行 `/compact`，实际却发了一段文本给模型——**而且看起来像成功了**。所以失败必须暴露。

还有一条关于别名的细节：

> Host and Desktop adapters **share `dsh-commands/builtin` for definition identity and English/Chinese aliases**. The aliases `/压缩`, `/权限`, `/计划`, and `/目标` follow their official definitions **after renaming**; **execution uses the current registered name**. **Exact names take precedence, but an unrelated same-name definition is not an SDK builtin and remains an ordinary prompt.**

**别名归属的是"定义身份"，不是字符串。** 所以定义改名后别名跟着走；而一个碰巧同名的**无关**定义不会被当成内建命令。

### `timeZone` 的两种失败待遇不同

这是我认为 SDK 里最值得细看的一处：

> Each ordinary prompt records its user zone on its message source `{ kind: 'user', clientTimeZone }`. **An explicit `timeZone` must canonicalize through the same check the Web Host applies; otherwise the request fails with a `TypeError`**, which the transport answers as JSON-RPC `-32603`, **before a Session is created or input is routed**. **An omitted `timeZone` samples `Intl.DateTimeFormat().resolvedOptions().timeZone` when that prompt is accepted, not once per process.** **A sampled value that does not canonicalize, such as `+00:00` under `TZ=GMT` or `Etc/Unknown`, records no zone and does not fail the prompt.** The source carries **no `rpcId`** because the SDK has no Web submission identity.

| 来源 | 校验失败时 |
|---|---|
| **调用方显式传入** | **拒绝请求**（在创建会话或路由输入**之前**） |
| **从进程环境采样** | **不记录时区，但不失败** |

**为什么不同？** 因为显式传参是**调用方的意图**——写错了应该立刻知道。而从环境采样是**尽力而为的补充信息**——`TZ=GMT` 在某些平台上会采样出 `+00:00` 这种不规范值，**为此拒掉一个合法的提示词是不合理的**。

还有两点：

- **采样发生在"那条提示词被接受时"，不是"每进程一次"** —— 所以一个长时间运行的进程里 `TZ` 变了（或不同请求来自不同时区）能被正确记录。
- **`rpcId` 不记录** —— 因为 SDK 没有 Web 提交身份。**不记录"不存在的身份"**。

### 一条必须记住的 repo 级规则

[`AGENTS.md`](../AGENTS.md#conventions)：

> **Both SDKs project the loop.** Agent-loop, session-lifecycle, and `SessionEventMap` changes **update the TypeScript and Python SDK expected outputs in the same PR**; **`pnpm run test` covers neither**.

**改动循环/会话生命周期/事件表，必须同步更新两个 SDK 的期望输出** —— 而普通单测**不覆盖**它们（走的是另一套 snapshot 测试）。**这是第 4 章、第 6 章那些改动的隐性成本。**

---

## 17.4 ACP：仅自动化

[`acp/README.md:12`](../packages/acp/README.md#L12)：

> The acp group provides one package: a server that lets **programs and automation** run persistent DeepSeek Harness agents over the standard **Agent Client Protocol**. A client can create, list, resume, and close sessions; attach standard MCP servers; select model options; send text and image prompts; receive semantic updates; **answer permission prompts**; and cancel work **without a human in the loop**.

注意最后半句：**"没有人在回路里"** —— 但它**仍然能回答权限提示**。也就是说：权限那一步是**由程序回答**的，不是省掉的。

[`acp/README.md:41`](../packages/acp/README.md#L41) 指向的设计记录标题就是 [`ACP as an automation-only protocol`](../.agents/notes/implemented/simplification/2026-07-23-acp-automation-only-protocol.md) ——**"仅自动化"是明确定位的**，不是"也能给人类用"。

而配套的客户端在 subagent 组（[`subagent-acp`](../packages/subagent/subagent-acp/)）——**所以 DSH 既能做 ACP 服务器（被别的工具驱动），也能做 ACP 客户端（把任务委派给别的 ACP agent）**。第 10 章讲委派时提过 `subagent-acp` 这个 provider 包。

---

## 17.5 Desktop：Electron 外壳 + 一次性凭据

[`apps/desktop/README.md:40`](../apps/desktop/README.md#L40)：

> The desktop application is **an Electron shell around the complete dsh Web application**. An **Electron RunAsNode child** starts the shared profile runner, and Electron immediately loads **the packaged Web entry at `dsh-app://app/`**. Its shared loading page **waits for Host boot injections, then starts the client without navigating to another document**.

**关键结论：Desktop 不是"另一个前端"，它是"把 Web 应用装进 Electron"**：

| 组件 | 角色 |
|---|---|
| Electron 主进程 | 外壳：窗口、菜单、托盘、更新、原生对话框 |
| **RunAsNode 子进程** | **跑的是共享的 profile runner**（就是 `apps/cli` 那套） |
| `dsh-app://app/` | 打包的 Web 入口（自定义 scheme） |
| Node IPC | 启动注入、就绪、致命错误、关闭 |

**所以第 16 章讲的一切（boot graph、slots、模块系统）在 Desktop 里原样复用。**

### 凭据：每个 Host 进程新生成一个

[`apps/desktop/README.md:42`](../apps/desktop/README.md#L42) 这段是本章我最想让你读的：

> Electron generates **a fresh random credential for each owned Host process**. After the child's `starting` message, the main process sends it in **a private `desktop-auth` IPC message**. **The Host creates an owner Peer and registers a Desktop authentication Provider** before publishing its single `ready` message with the ordinary Host URL and that Peer's startup injections. **Electron keeps the credential in main-process memory and attaches it to HTTP and WebSocket requests for that Host; the renderer receives boot data rather than the credential.** Desktop proceeds **directly after readiness, without the browser Token URL-to-Cookie exchange**.

四个设计点：

| 点 | 含义 |
|---|---|
| **每进程一个新随机值** | 不是长期密钥；进程结束即作废 |
| **经私有 IPC，在 `starting` 之后** | 时序明确：凭据在 Host 就绪之前就已送达 |
| **只存在主进程内存** | **renderer 拿到的是 boot 数据，不是凭据** |
| **不走 Web 的 Token→Cookie 交换** | 因为不需要给浏览器一个可复用的凭据 |

**"renderer 拿不到凭据"是核心。** 渲染进程跑的是网页代码（以及插件代码）——**如果它拿得到凭据，任何一个客户端插件都能冒充这个 Host 的所有者。**

而 `ready` 消息里带的是"**普通 Host URL + 那个 Peer 的启动注入**"——所以渲染进程需要的一切都在 boot 数据里。

### 一条很细的历史清理

同一段还有一句非常具体的清理规则：

> each Host start **removes `dsh-auth-*` cookies that earlier releases left in the default session, because cookies ignore ports and would otherwise accompany every request to `127.0.0.1`**.

**Cookie 忽略端口。** 所以旧版本留在默认会话里的 `dsh-auth-*` cookie，会**跟着发往 `127.0.0.1` 上任何端口的每一个请求**——包括发往**另一个**本地服务。

**这是把"cookie 不隔离端口"这个事实当成安全影响来处理**，而不是只当成一个 HTTP 细节。

### 退出前问 Host：且失败按"有任务"处理

[`apps/desktop/README.md:80`](../apps/desktop/README.md#L80)：

> Every ordinary quit entry ... **asks the Host what it would interrupt**. The Host answers over the private IPC channel with **two facts**: **active tasks** under the same rule as the update restart check (running agents including subagents and approval waits, queued messages, running or stopping jobs), and **armed scheduled reminders** reported by the `schedule` family of `workspace/session-activity` for the sessions loaded during this run. **Neither fact, the quit proceeds silently.**

两条信息 → 三种提示（有一个、有另一个、两个都有）。

而一个关键的失败方向：

> **An inspection failure or a Host that misses the two-second deadline is treated as running tasks.**

| 情况 | 处理 |
|---|---|
| 问不到 / 超时 2 秒 | **按"有任务在跑"处理**（弹确认框） |

**这是 fail-safe 的方向选择**：宁可多问一次（代价是一次点击），也不要在用户以为"什么都没在跑"的情况下把任务掐掉。**和沙箱的 fail-closed、审批的 fail-closed 是同一个取向。**

还有几条考究的细节：

- **弹出的框不带属主窗口**（hidden 窗口保持 hidden）——所以不会把隐藏的窗口拽出来。
- **框开着时新的退出请求"加入"它而不是叠第二个**。
- **框打开后说明文字不随任务起落变化**、**点"退出"不再复查**——避免"确认框内容在你眼皮底下变了"。
- **`macOS` 把 Cancel 放在 Quit 左边、Windows 反过来**（跟随平台习惯）。

### 平台相关的窗口行为

- **关窗是隐藏不是退出**（[`:76`](../apps/desktop/README.md#L76)）：页面和 Host 继续跑，任务继续，下次显示还是同一个文档（会话、草稿、滚动位置都在）。Windows 首次隐藏前要确认一次。
- **托盘**（Windows 全程有，macOS 无菜单栏图标）。
- **`F12` / `Cmd+Opt+I` / `Ctrl+Shift+I` 在打包版里也能开 DevTools**（[`:60`](../apps/desktop/README.md#L60)）——**但在更新遮罩和打包的嵌入式浏览器来宾里禁用**。
- **麦克风访问只给了 `dsh-app://app` 主 frame**（[`:58`](../apps/desktop/README.md#L58)）。

---

## 17.6 Typert：让 Host 与 Client 共享类型而不共享实现

### 问题

第 16 章讲了 Gateway 怎么把 Host 方法暴露成 Client 的类型化调用。**但那些"类型化"是从哪来的？** 手写 wire 代码（每种方法一套序列化）显然不可接受——那会在 Host 和 Client 之间产生两份必须同步的契约。

**Typert 的答案是：从源码类型声明生成。**

[`typert/README.md:12`](../packages/typert/README.md#L12)：

> A **build-time generator** turns source type declarations into **compiler-independent models and runtime artifacts**, a **runtime registry** stores those artifacts, and a **Loader integration** registers them automatically. A shared **protocol package** supplies the Remote-call declarations — decorators, wire descriptors, codecs, and provider contracts — that business packages, generated artifacts, the Host Gateway, and the Client API all consume.

四个包：

| 包 | 角色 | `ctx` 键 |
|---|---|---|
| [`generator`](../packages/typert/generator/) | **构建期**分析源码类型，生成反射、schema、Remote 描述符 | —— |
| [`loader`](../packages/typert/loader/) | 从 Loader 组合里**自动注册**生成物 | 消费 `ctx.loader` |
| [`protocol`](../packages/typert/protocol/) | 装饰器、wire 描述符、codec、provider 契约 | —— |
| [`registry`](../packages/typert/registry/) | 运行时存生成物与实时 Zod schema | `ctx.typert` |

### 用法：一个装饰器

[`typert/protocol/README.md:34-42`](../packages/typert/protocol/README.md#L34-L42)：

```ts
import { Remote, TypertRemoteService } from '@deepseek-ai/dsh-typert-protocol'

export class GoalService extends TypertRemoteService {
  @Remote
  async create(agentId: string, objective: string): Promise<GoalResult> {
    ...
  }
}
```

**生成器把这个方法变成服务命名空间下的一个 wire endpoint**；Client 通过 `ctx.remote` 以类型化方法调用它。**没有一行手写的序列化代码。**

### 三个关键设计

**① 生成物让 `TYPERT` 暴露成 `unknown`**

[`generator/README.md:38`](../packages/typert/generator/README.md#L38)：

> The generated declaration file exposes **`TYPERT` as `unknown`**, so **contributing packages never depend on the runtime registry**.

**贡献包不需要依赖运行时注册表** —— 它们只是产出产物。这个解耦让"发布一个带 Remote 方法的包"不必把 registry 拖进依赖图。

**② 不支持的输入会**构建失败**，而不是被弱化**

同一段：

> The generator **fails the build** when a declaration is missing, points at the wrong file, or publishes Remote artifacts without Remote methods; **unsupported Zod projections fail with a `TypertEmitError` naming the construct instead of flattening or weakening the source type**.

**"宁可构建失败，也不弱化源类型。"** 因为弱化是**静默的契约缩小**——Client 会拿到一个比源码声明更宽的类型，而没人知道。这和第 16 章那条"`external` 不是功能插件的依赖机制"是同一类"不允许静默降级"。

**③ 两份 codec 从同一个类型模型生成**

[`generator/README.md`](../packages/typert/generator/README.md)：

> **Every generated parameter spec contains both `codec` and `strictCodec`, derived from the same checker-resolved type model**; the analyzer and model carry **no per-method input policy**. `method.input()` and `{ strict: false }` select **the normal codec used by Host dispatch, whose declared objects accept and strip unknown fields**. `method.input({ strict: true })` selects **recursively closed declared objects** for both parsing and supported JSON Schema. **Both named-argument envelopes reject extra arguments**; explicit JSON and dictionary keys remain open, while constrained dictionary values also validate named fields against their index value type.

| codec | 行为 | 谁用 |
|---|---|---|
| `codec`（普通） | 声明对象**接受并剥掉**未知字段 | **Host dispatch** |
| `strictCodec` | **递归拒绝**未声明字段 | 需要严格校验的消费者 |

**两个关键点**：

1. **输入策略不属于方法**（"the analyzer and model carry no per-method input policy"）——它是**消费者**的选择。方法上只标 `name` / `mode` / `resources`。
2. **两份 codec 出自同一个模型** —— 所以它们**不可能对同一个类型产生不同理解**。这比"两份手写校验"可靠得多。

而严格模式的实现细节很讲究：

> **Strict parsing distributes named-field and index-value unions before merging and closing each supported object combination**, including optional fields and nullable index values.

**先把联合分发开，再逐个闭合** —— 因为"`A | B` 里哪些字段是未声明的"取决于你走的是哪一支。

### 工具投影：一个刻意收窄的子集

[`generator/README.md`](../packages/typert/generator/README.md)：

> **Tool projection targets the tool-schema subset that [`@deepseek-ai/dsh-tools`](../packages/core/tools/src/json-schema.ts) enforces** on tool parameters, tool output, and the generated PTC SDK; it supports **scalars, objects, arrays, and disjoint unions**, while canonical `JsonValue` and string-keyed JSON dictionaries need no recursive references. **A type outside that subset is reported instead of projected more weakly.**

**"报告而不是更弱地投影"** —— 同一原则第三次出现。

而范围边界也很清楚：

> **Numeric bounds and other semantic rules absent from TypeScript remain with the owning operation.**

**TypeScript 类型表达不了的东西（比如数值范围）留在拥有该操作的地方。** 不要试图用你有的工具去表达你没有的信息。

### 共享定义，不共享对象

[`generator/README.md`](../packages/typert/generator/README.md)：

> **Host and consumer artifacts share definitions, not object identity across Programs or processes.**

以及（[`protocol/README.md`](../packages/typert/protocol/README.md)）：

> `createTypertRemoteInfo(spec, z)` ... returns **a class instance, not a constructor**. Construction **retains only the static spec and the caller-supplied Zod runtime**; **the first `descriptors` or `methods` read builds and caches their shared index**. Each input-policy view, its parser, and its optional JSON Schema projection are **independently lazy and cached**.

**"共享定义"意味着语义一致；"不共享对象同一性"意味着不需要跨进程/跨 Program 传递一个对象。**

这也解释了为什么工厂是**懒的**：`createTypertRemoteInfo` 只在第一次读 `descriptors`/`methods` 时才建索引，每个输入策略视图、parser、JSON Schema 投影都**各自独立懒加载并缓存**。而且（[`generator/README.md`](../packages/typert/generator/README.md)）：

> **Metadata and schema access never invokes the network**; the root also re-exports the factory but imports Cordis.

**读元数据不联网、不激活 Host 服务** —— 这让工具能**静态地**检查契约。

---

## 17.7 五个载体的能力对照

| | headless | SDK | ACP | Web | Desktop |
|---|---|---|---|---|---|
| 交互 | 一次性 | 程序驱动 | 程序驱动 | 人类（浏览器） | 人类（原生窗口） |
| 传输 | stdout/退出码 | stdio JSON-RPC | ACP | HTTP + WS | **IPC + 内部 HTTP** |
| 多轮 | ❌（但可续接） | ✅ | ✅ | ✅ | ✅ |
| 权限 | 无 | 程序回答 | **程序回答** | 人类 UI | 人类 UI |
| 特有能力 | `--json` 事件流 | 与 Python SDK 同协议 | 标准 ACP 生态 | 完整 GUI | 托盘、原生对话框、自动更新 |

**共同点**：全部叠在同一套内核上，全部走同一套 profile/patch 机制（第 3 章），全部消费同一套 session 事件（第 5 章）。

---

## 17.8 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 在 CI 里跑一个任务 | `dsh --profile headless "..."` | **不开端口**；退出码 0/1 |
| 拿结构化事件 | `--json` | 最终答案在 stdout，推理在 stderr |
| 从别的进程驱动 DSH | SDK（TS 或 Python） | 同协议；**改循环要同步两个 SDK 的期望输出** |
| 给 ACP 生态做服务端 | `dsh --profile acp` | **仅自动化**；权限由程序回答 |
| 加一个 Remote 方法 | `@Remote` + `@RemoteScope` | 输入策略在**消费者**侧选 |
| 发布 Remote 元数据 | 声明 `./typert` / `./remote` 导出 | 生成失败会让**构建失败**，不会弱化类型 |
| 需要严格入参校验 | `method.input({ strict: true })` | 与 Host dispatch 用的是同一份 `codec` |
| 用工具 schema 子集 | 生成器的 tool projection | 超出子集**会报告**，不会弱化 |
| 加一个老形态 | **加一个 bundle**，不要加一个新入口 | `verify-application-entrypoints` 会拒绝绕过 `dsh` 的 Node 入口 |

---

## 17.9 本章自检

1. 五个 profile 分别是什么？为什么 `sdk-minimal` 刻意不叠 `base`？
2. 为什么"只有 `dsh` profile 能启动受支持的 Node 应用"？多入口会带来什么问题？
3. headless 的边界是什么？退出码含义？位置参数和 stdin 的优先关系？
4. SDK 为什么用换行分隔的 JSON-RPC over stdio？
5. 命令"不存在"和"处理器失败"的回退行为为什么不同？
6. 命令别名归属"定义身份"而不是字符串，意味着什么？
7. `timeZone` 显式传错和采样出错为什么待遇不同？采样发生在什么时刻？
8. ACP 为什么叫"仅自动化"？它怎么处理权限提示？
9. Desktop 的凭据为什么每个 Host 进程新生成？为什么 renderer 拿不到？
10. 为什么每个 Host 启动要清掉旧的 `dsh-auth-*` cookie？
11. Desktop 退出前问 Host 什么？问不到时按哪个方向处理、为什么？
12. Typert 的生成物为什么让 `TYPERT` 暴露成 `unknown`？
13. "不支持的 Zod 投影让构建失败"而不是弱化——这个选择防的是什么？
14. `codec` 和 `strictCodec` 为什么要从同一个类型模型生成？
15. "严格解析先分发联合再闭合"解决什么问题？
16. 工具投影遇到超出子集的类型会怎样？"数值范围留在拥有该操作的地方"是什么意思？
17. "Host 与消费者产物共享定义，不共享对象同一性"——两者分别保证什么？

---

## 下一章

第 18 章进入**定制实战一**：把前 17 章的知识落到"我真的要加一个东西"上。会按 [`docs/cookbook/`](../docs/cookbook/) 的路径走一遍——加一个包、加一个工具、加一个模型适配器、加一张设置卡、加一条人类命令，每步都给出验证命令。
