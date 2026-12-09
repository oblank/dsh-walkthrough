# 第 18 章 定制实战一：加包、加工具、加适配器、加设置卡

> 权威来源：[`docs/cookbook/`](../docs/cookbook/) —— 本章是**导读与索引**，具体清单以那些文件为准
> 相关：[`adding-a-package.zh.md`](../docs/cookbook/adding-a-package.zh.md) · [`adding-a-tool.zh.md`](../docs/cookbook/adding-a-tool.zh.md) · [`adding-an-llm-adapter.zh.md`](../docs/cookbook/adding-an-llm-adapter.zh.md) · [`adding-a-settings-card.zh.md`](../docs/cookbook/adding-a-settings-card.zh.md) · [`extension-cookbook.zh.md`](../docs/cookbook/extension-cookbook.zh.md)

## 本章目标

前 17 章讲机制。本章讲**动手**。读完你能：

1. 从零建一个合规的 `@deepseek-ai/dsh-<name>` 包，并知道哪些文件要改、哪些**不用**改。
2. 写一个工具，并知道哪些是硬约定、哪些是软建议。
3. 接一个模型提供方，知道**唯一的两条合法报错路径**。
4. 加一张设置卡，并说清哪些字段会同步到浏览器。
5. 从"我想加个功能"直接查到该用哪个扩展点。

---

## 18.1 先查这张表：功能 → 机制

在动手写代码前，先看 [`extension-cookbook.zh.md:147`](../docs/cookbook/extension-cookbook.zh.md#L147) 那张映射表。它的开头有一句**宣言**：

> 每个产品功能都映射到一个文档化扩展点上的监听器——**微内核声明由此可验证**。**没有任何一行修改循环本身。**

摘几条最常用的（完整表见原文）：

| 你想做的 | 用哪个机制 |
|---|---|
| 加一个模型能调的工具 | `ctx.tools.register()` |
| 拦截/审批工具调用 | `tools/pre-execute` waterfall |
| 加不可重排的安全策略 | `ctx.tools.guard()` |
| 给分发加超时/重试/指标 | `tools/execute`（around） |
| 改写工具结果 | `tools/post-execute` |
| 观察最终结果 | `tools/result`（emit） |
| 让工具提前结束轮次 | `ToolExecution.concludeTurn()` |
| 改系统提示词 | `ctx.systemPrompt.section()` |
| 注入变化的会话信息 | `agent.inject()` |
| 加模型提供方 | `ctx.llm.registerAdapter()` |
| 加子 agent 后端 | `ctx.subagents.registerProvider()` |
| 加 UI 行 | `ConversationNodeDefinition` + keyed renderer |
| 加定时任务 | `followup(..., { source: { kind: 'schedule' } })` |
| 每个注册都可热重载 | **每个注册都是一个 `ctx.effect`** |

**这张表就是"微内核"的可验证形式**：如果某个功能找不到映射，那说明它需要新的扩展点——**而不是去改循环**。

---

## 18.2 加一个包

[`adding-a-package.zh.md`](../docs/cookbook/adding-a-package.zh.md) 是**逐文件清单**。六步，其中最重要的是"哪些是自动的"。

### 要建的文件

```
packages/<group>/<pkg>/
  package.json     # 从 packages/core/tools 拷，改 name/description/deps
  tsconfig.json    # extends ../../../tsconfig.base.json，rootDir src，outDir lib/types
  src/index.ts     # service default export 或插件 (name/inject/apply/Config)
  locale/en.json   # 可选展示元信息
  locale/zh.json
  README.md        # 服务 API、事件、扩展点 + 门禁要求的两个章节
```

【[`adding-a-package.zh.md:9-23`](../docs/cookbook/adding-a-package.zh.md#L9-L23)】

### 哪些要手动注册

| 文件 | 改什么 |
|---|---|
| [`tsconfig.base.json`](../tsconfig.base.json) | **已有分组不用改**；新分组要加一条 `paths` 候选 |
| [`tsconfig.host.json`](../tsconfig.host.json) 或 [`tsconfig.client.json`](../tsconfig.client.json) | 在 `references` 里加一条。**普通包恰好属于一个 aggregate，绝不两个都加** |

【[`:31-38`](../docs/cookbook/adding-a-package.zh.md#L31-L38)】

**"绝不两个都加"** 直接对应第 1 章 §1.4 那个"一个 `ts.Program` 不能同时看到 Host 和 Client 的 `Context` 合并"。文档还专门警告：

> `api/remotes` 因 Host 生成约定与 Client 消费约定之间存在**顺序依赖**而使用仓库专属拆分，**新增包不得仿照**。

**一个既有的例外不能当成先例** —— 这个态度在 DSH 文档里反复出现（第 16 章那条"`ui-slots` 的值导出是历史例外，不是新导出的先例"是同一个写法）。

### 哪些**不用**改

【[`:40`](../docs/cookbook/adding-a-package.zh.md#L40)】：

> 以下内容由 glob 或包 manifest 发现机制自动覆盖，无需手动编辑：根 `package.json` workspaces、`scripts/publint-all.ts`、`tsdown.config.ts`、`.oxlintrc.json`、`scripts/check-workspace-constraints.ts`。

**这一条是第 1 章那个"包目录名在全仓库唯一"设计的回报**：因为唯一，所以一条通配就能解析，所以新增包不需要改一堆聚合配置。

### `package.json` 的不变式（门禁强制）

【[`:27`](../docs/cookbook/adding-a-package.zh.md#L27)】列了 8 条，其中三条最容易错：

| 不变式 | 为什么 |
|---|---|
| `version` **与根 `package.json` 一致** | 全体包同版本发布 |
| **`@deepseek-ai/cordis` 同时在 `peerDependencies` 和 `devDependencies`**（相同范围） | 保证共享同一份 Cordis 实例（第 3 章那个 `nodeLinker: hoisted` 的理由） |
| 每个 dsh 对等依赖都要在 `devDependencies` 里镜像 | pnpm 严格链接下才能解析 |

### 命名：给现有角色起名

【[`:46-72`](../docs/cookbook/adding-a-package.zh.md#L46-L72)】有一张 15 行的**角色词表**，规定了 `Controller` / `Store` / `Directory` / `Presenter` / `Registry` / `Runtime` / `Resolver` / `Binder` / `Engine` / `Policy` / `Executor` / `Gateway` / `Provider` / `Backend` / `Handle` / `Config` / `Service` 各自**适用与不适用**的条件。

几条特别实用的判据：

| 词 | 用它的条件 | **不要**用它 |
|---|---|---|
| `Store` | 拥有一组数据 + CRUD/snapshot/subscription | 校验状态机、裁决权限、分派工作。"**类中有 map 不等于 store**" |
| `Registry` | 拥有一组动态具名注册 + 查询 + 优先级 + 生命周期 | 主要约定是分派、执行、取消、策略或编排 |
| `Runtime` | 运行实时工作，跨调用拥有分派/取消 | 只存储记录、返回目录、解析一个值 |
| `Policy` | **决定**允许/选择/限制什么 | **执行**该决定所允许的机制 |
| `Presenter` | 纯把领域值/工具参数转为渲染意图 | 执行 I/O、订阅、修改状态 |
| `Service` | 无法用更精确的词诚实描述 | **只因为继承了 Cordis `Service`** |

而 `ctx` 键的单复数也有规则【[`:50`](../docs/cookbook/adding-a-package.zh.md#L50)】：

> 一个 engine、runtime、policy、controller、resolver、store 或当前配置使用**单数** `ctx` key。**registry 或拥有多个具名成员的服务使用复数** key。类的角色与 key 的单复数必须一致。

以及一条容易踩的【[`:50`](../docs/cookbook/adding-a-package.zh.md#L50)】：

> **不得让不兼容的 host 与 client 声明复用同一个 Cordis `Context` key。即使二者使用独立的运行时 context，TypeScript 声明合并仍会同时看到两种类型。**

**声明合并是全仓库可见的** —— 所以"两端 Context key 冲突"不是运行时问题，是**编译期**问题。

### README 的强制结构

【[`:80-106`](../docs/cookbook/adding-a-package.zh.md#L80-L106)】规定包 README 以固定序列结尾：

```markdown
## Model Experience

### <每个模型上下文条目的 H3>

#### What the model sees      ← 模型看到什么（引用稳定文本）
#### Token effect             ← token 影响：固定/条件/保留/替换/封顶/零
#### KV Cache effect          ← 缓存影响，以及会失效的确切条件

## Known Limitations and Deferred Work

- **Consumer-visible gap** — 缺什么操作、后果、维护者约束
```

**`KV Cache effect` 的填写要求特别细**【[`:108`](../docs/cookbook/adding-a-package.zh.md#L108)】：

> 应区分**仅追加增长、稳定重复的前缀、替换既有请求 token 和独立模型请求**，并列出会使缓存复用失效、且由本包拥有的变化。**"不使缓存失效"仅表示本包保留了已有的可复用前缀；缓存是否可用以及何时淘汰不属于本包约定。**

**最后那句是在划边界**：一个包只能说"我没破坏可复用前缀"，**不能说"缓存会命中"**——后者不是它能决定的。

---

## 18.3 加一个工具

[`adding-a-tool.zh.md`](../docs/cookbook/adding-a-tool.zh.md) 是**约定清单**，不是教程（教程在 [`docs/user/develop/basic/tool.zh.md`](../docs/user/develop/basic/tool.zh.md)）。生产级参考是 [`packages/shell/tool-bash`](../packages/shell/tool-bash/)（三包示例）。

### 最小形态

```ts
import { readFile } from 'node:fs/promises'
import type { Context } from '@deepseek-ai/cordis'
import { defineTool } from '@deepseek-ai/dsh-tools'

export const name = 'my-tool'
export const inject = ['tools']

export function apply(ctx: Context) {
  ctx.tools.register(defineTool({
    name: 'read_file',
    description: 'Read a file from disk.',          // 模型看到的
    parameters: {
      path: { type: 'string', required: true, description: 'Absolute path' },
      limit: { type: 'number' },                     // 默认可选
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    async execute(args, exec) {
      // args 由 schema 推断出类型：{ path: string; limit?: number }
      return readFile(args.path, { encoding: 'utf8', signal: exec.signal })
    },
  }))
}
```

【[`:9-37`](../docs/cookbook/adding-a-tool.zh.md#L9-L37)】

### `execute()` 的七条硬约定

【[`:43-50`](../docs/cookbook/adding-a-tool.zh.md#L43-L50)】：

| # | 约定 | 要点 |
|---|---|---|
| 1 | **参数已为你校验** | 但 schema 表达不了的约束（非空字符串、正数、跨字段）仍要自己检查并抛 `ToolArgsError` |
| 2 | **注册借用你的只读定义** | 注册后**不要改 schema 或换回调**；要热替换就 dispose 再注册 |
| 3 | **执行身份受保护** | `callId` / `name` / `arguments` / `agent` / `token` / `signal` **全程不可变** |
| 4 | **只返回规范 JSON 值** | `execute` 不返回内容块；`output.render` 负责模型可见文本 |
| 5 | **抛异常或返回无效值 ⇒ `isError`** | 想要 `error.name` / `error.code` 保留，就必须抛 `HarnessError` 子类 |
| 6 | **遵守 `exec.signal`** | 让 signal reason 或 `AbortError` **直接传播**，不要替换成普通 `Error` |
| 7 | **`presentationMeta` 投影可回放的卡片数据** | 让卡片在重放中重现，而**不必持久化规范值** |

第 5 条有一条很实在的分界【[`:47`](../docs/cookbook/adding-a-tool.zh.md#L47)】：

> **成功的领域结果即使表示不理想的状态，也应写入规范值**；其 Native 渲染器可以解释该状态，例如**进程以非零状态退出**。

**"命令失败"不是"工具失败"** —— 一个返回非零退出码的命令是一次**成功的调用**，它的结果里包含退出码。这条区分让模型能区分"我的命令失败了"和"工具坏了"。

第 7 条的用途【[`:49`](../docs/cookbook/adding-a-tool.zh.md#L49)】：

> 核心将其持久化在 `tool/result` 上并传给 `presentResult`，因此需要结果期事实的卡片——例如 `write`/`edit` 的**已应用 hunk**——**无需持久化规范值也能在回放中重现**。

这和第 7 章讲的 `value` / `content` / `meta` 三分法接上了：`meta` 必须 JSON 可序列化，所以重放时卡片能一模一样地重建。

### 长时间运行的工作

【[`:54-56`](../docs/cookbook/adding-a-tool.zh.md#L54-L56)】用 `ctx.jobs.start(...)`。其中一条时序规则很容易错：

> **`ctx.jobs.start()` 发布 id 之后，应使用任务自有的取消信号，而不是 `exec.signal`**：之后取消外层调用只会停止等待本次调用，**不会终止已经发布的工作**。

**"取消等待"和"取消工作"是两件事** —— 发布之后，生命周期归 `job_kill` / owner dispose / 服务 teardown 所有。前台工作则仍与 `exec.signal` 耦合。

### 扩展点选择的优先级

【[`:62`](../docs/cookbook/adding-a-tool.zh.md#L62)】：

> **尽量不要把部署策略内建到工具中。**

| 需求 | 用哪个 |
|---|---|
| 可扩展的允许/拒绝/询问 | `tools/pre-execute` |
| **最终的单调拒绝** | `ctx.tools.guard()` |
| 截止时间、重试、指标 | `tools/execute`（around） |
| 替换展示内容/返回值、附加模型可见上下文 | `tools/post-execute` |
| 观察不可变结果 | `tools/result` |

还有一条安全提醒（和第 7 章那个三分法同源）：

> **替换内容不会阻止程序化访问 `value`；保密策略会屏蔽或替换该值。**

### PTC 模式自动覆盖你的工具

【[`:66`](../docs/cookbook/adding-a-tool.zh.md#L66)】：

> 在 PTC mode 中，**每个可见的已注册工具都可通过 `await tools.<name>(args)` 调用，无需额外集成**。生成的 `ToolArgsMap` 和 `ToolOutputMap` 会根据**同一组 schema** 分别派生精确的参数类型与规范返回类型。

所以工具的 `output.schema` 应该按"**实用的程序化 API**"来设计【[`:68`](../docs/cookbook/adding-a-tool.zh.md#L68)】：

> 直接返回句柄与字段；当标量、数组或 null 确实就是结果时，允许采用相应的根类型；**将面向人类的解释放入 `output.render`**。

### UI 卡片：四个硬规则

工具卡片的卡片类型（`generic` / `terminal` / `diff` / `read` / `search` / `web`）见【[`:74-86`](../docs/cookbook/adding-a-tool.zh.md#L74-L86)】。四条硬规则【[`:90-92`](../docs/cookbook/adding-a-tool.zh.md#L90-L92)】：

| 规则 | 内容 |
|---|---|
| **纯函数** | 展示器在**实时流式**和**日志回放**时都跑，所以不做 I/O、不读会话状态、不用时钟/随机数 |
| **UI 格式不进入模型结果** | 围栏代码块、diff、相对化路径不应仅为服务 UI 而进入规范值或 Native 内容 |
| **软校验** | 畸形参数让包装器返回 `undefined`（通用回退）**而非抛异常**——**展示绝不能导致回放崩溃** |
| **工具绝不导入 UI 或传输类型** | 中性词汇定义在 `dsh-tools`；消费方把每个 `card` 映射到自己的视图 |

第 1 条给了一个很实用的自我检查（[`:90`](../docs/cookbook/adding-a-tool.zh.md#L90)）：

> **如果你发现自己想在 `presentCall` 内获取文件旧内容或工作目录，请停下**：那属于持久结果元数据或适配器，不属于展示器。

而 Web Client 的边界【[`:98-100`](../docs/cookbook/adding-a-tool.zh.md#L98-L100)】：

> **内置 Web Client 不消费 `presentCall` 或 `presentResult`。** Session `page` 与 `follow` 运输原始 `tool/call` 和 `tool/result` 事件，包括持久化的 `result.meta`。Client 插件在 keyed slot `tool.call.toolview` 中注册自己的 wire 工具名称...

**卡片的展示是客户端从原始事件派生的** —— Host 侧只提供**可回放的数据**，不提供"怎么画"。这是第 16 章那条"web 层是纯展示"的另一半。

---

## 18.4 加一个模型适配器

[`adding-an-llm-adapter.zh.md`](../docs/cookbook/adding-an-llm-adapter.zh.md)。两个参考实现：[`llm-deepseek`](../packages/llm/llm-deepseek/)（直接 HTTP + SSE）和 [`llm-pi-ai`](../packages/llm/llm-pi-ai/)（封装 LLM 库）。

### 基本形态

```ts
class MyAdapter extends LlmAdapter {
  async * stream(options: GenerateOptions): AsyncIterable<StreamChunk> { … }
}

export const name = 'llm-myprovider'
export const inject = ['llm']
export const Config: z<Config> = z.object({ apiKey: z.string(), … })

export function apply(ctx: Context, config: Config) {
  ctx.llm.registerAdapter(['my-provider'], new MyAdapter(…))
}
```

【[`:9-21`](../docs/cookbook/adding-an-llm-adapter.zh.md#L9-L21)】

三条注册语义：

- **注册基于副作用**，可安全支持 HMR。
- **每个提供方路由仅对应一个适配器，重复注册会抛出异常**（第 2 章的 provide 冲突）。
- **多路由注册要么全部成功，要么全部失败**（就是 `AdapterRegistrationHandle.replace` 的"整批校验"）。

而密钥管理【[`:23`](../docs/cookbook/adding-an-llm-adapter.zh.md#L23)】：

> schemastery Config 带环境变量回退，通过 cordis.yml 的 `!!js process.env.MY_KEY` 注入。**切勿在代码中读取自行约定的密钥文件。**

### 七条协议义务

【[`:27-33`](../docs/cookbook/adding-an-llm-adapter.zh.md#L27-L33)】——这些就是第 4 章那些不变式的施工版：

| # | 义务 |
|---|---|
| 1 | **`usage` 在 `finish` 之前**；`finish` 之后**不再发任何内容** |
| 2 | 工具调用 `arguments` **全程是原始 JSON 字符串**；块结束时才 stringify |
| 3 | **按首次出现顺序**分配块 `index`；同块复用同一 index |
| 4 | **错误只有两条合法路径**（见下） |
| 5 | 遵守 `options.signal` |
| 6 | 不支持的选项**抛 `UNSUPPORTED_OPTION`，而非静默丢弃** |
| 7 | 需要原生元数据的提供方，把最小无损 JSON 投影作为 `finish.replayState` 发出 |

第 1 条有一个很实用的实现建议：

> 稳健做法：**缓冲 finish/usage 直到提供方的流结束标记，再统一 flush**（可处理提供方在末尾发送仅含 usage 的分片的情况）。

**"提供方在最后单独发一个只有 usage 的分片"是真实存在的行为** —— 缓冲区能自然处理它。

第 4 条是本章我认为最重要的一条约定：

> **错误有且仅有两条合法路径**：从 `stream()` **抛出**（传输与协议故障——用带稳定 code 的 `LlmError`），或以 `finish {kind: 'error' | 'aborted'}` 结束流（提供方带内故障）。消费方两者都处理；**按故障类别选择路径并加以文档化**。

| 路径 | 适用 |
|---|---|
| **抛 `LlmError`** | 传输/协议故障（连不上、格式不对） |
| **发 `finish {kind:'error'\|'aborted'}`** | 提供方**带内**故障（它回了一个"请求被拒"的响应） |

第 6 条呼应第 4 章那个"显式 > 隐式"：

> 如果提供方不支持 `stop` 列表：**抛 `LlmError(..., 'UNSUPPORTED_OPTION')`，而非静默丢弃。**

**静默丢弃意味着"我按你要求做了"，实际没做。**

第 7 条有一句重要的免责【[`:33`](../docs/cookbook/adding-an-llm-adapter.zh.md#L33)】：

> **状态缺失时，切勿仅根据提供方/模型名称推断原生回放。**

**同名不等于同一份状态。** 第 4 章讲过，`LlmRuntime` 只在"同一个适配器实例同时拥有历史和目标路由"时才传递 `replayState`——就是为了防这种推断。

### 推理强度：不透明的有序 ID

【[`:35`](../docs/cookbook/adding-an-llm-adapter.zh.md#L35)】：

> 推理强度是**由适配器映射到提供方请求的有序不透明 ID**。请保留适配器给出的权威可选列表，包括适配器在支持时定义的 `off`；**不得暴露最终协议值的具体拼写，也不得自动调整不支持的值**。**ID 无需与其协议表示相同。**

三条：**不暴露协议拼写**（那是实现细节）、**不自动调整**（静默降级）、**ID 可以与协议值不同**（映射是适配器的职责）。

---

## 18.5 加一张设置卡

[`adding-a-settings-card.zh.md`](../docs/cookbook/adding-a-settings-card.zh.md)。核心是**声明 volatile 字段**。

### 声明

```ts
import type { Context, Volatile } from '@deepseek-ai/cordis'
import z from '@deepseek-ai/schemastery'

export interface Config {
  endpoint: Volatile<string | undefined>
  retries: Volatile<number>
}

export const Config = z.object({
  endpoint: z.string().volatile(),
  retries: z.number().step(1).min(0).default(3).volatile(),
})

export function apply(ctx: Context, config: Config): void {
  ctx.on('loader/volatile-update', () => {
    ctx.logger.info('Retry limit: %d', config.retries.get())
  })
}
```

【[`:9-28`](../docs/cookbook/adding-a-settings-card.zh.md#L9-L28)】

三条使用规则：

| 规则 | 内容 |
|---|---|
| **在操作开始时读 `.get()`** | 不要缓存（值可变） |
| **需要一致快照的请求一次性捕获** | 避免"读一半时值变了" |
| **跨字段校验用 `.check()`** | 这些检查在**持久化前由 Host 执行**，不进入序列化的表单 schema |

### 哪些会到浏览器

这一条直接接上第 16 章 §16.4【[`:36`](../docs/cookbook/adding-a-settings-card.zh.md#L36)】：

> **`role('secret')` 阻止值进入表单响应。** 对于凭据域管理的值，使用**凭据引用**。**普通字段不进入设置 schema。**

| 字段 | 到表单/浏览器？ |
|---|---|
| `.volatile()` 顶层 | ✅ |
| `role('secret')` | ❌ |
| 普通字段 | ❌ |

### 验证编辑（这是清单，不是建议）

【[`:40`](../docs/cookbook/adding-a-settings-card.zh.md#L40)】：

> 在插件页面修改字段并保存。验证 **profile patch、消费者下一次操作、插件实例标识不变，以及重启后的恢复**。**提交无效值，并确认文件和即时值均未改变。**

四条验证点：**patch 写对了、下一次操作生效、实例标识不变（没有重挂）、重启能恢复**。最后还要**反向验证**：坏值不改变任何东西。

### 自定义插件页面

【[`:42`](../docs/cookbook/adding-a-settings-card.zh.md#L42)】：

> 自定义插件页面从 Plugins 页面所有者接收 `form.state` 和 `form.mutate(operations, expectedRevision)`。**Host 校验完整 Config**，并通过 ConfigEditor 和 volatile HMR 应用修改。

**`expectedRevision`** 又是乐观并发（第 9/10/13/15 章反复出现的那个模式）。

### 浏览器半侧挂在哪一行——一个容易踩的规则

【[`:58`](../docs/cookbook/adding-a-settings-card.zh.md#L58)】：

> 它扫描已启用的 Loader 条目，找出声明了 `dsh.client` 的包，送出每个包构建好的 `./client` 导出——**但它只把一个包的半侧挂在说明符恰为裸包名的那一行上**。**从子路径导出挂载的行永远不带半侧**，因此把一个包拆成多行的组合包，其半侧留在根行上，**它注册的每个页面都随根行关闭而消失**。需要在其他行关闭时仍保留页面的子插件，**应作为独立的包发布**。

**`@scope/pkg` 有半侧；`@scope/pkg/sub` 没有。** 而且半侧的生命周期绑在**那一行**上。

还有一条对仓库外作者的提醒：

> 生成 `./client` 的 `clientBundle` tsdown 预设位于 `packages/client/tsdown.client.ts`，**而不在任何已发布的包里，因此仓库之外的包要自己复刻这一步构建**。

**这是仓库内外的真实差异**，文档明确说了。

---

## 18.6 一条贯穿全章的原则：注册即 effect

从第 2 章到现在，这条规则在每个实战场景里都会出现：

| 场景 | 表现出来 |
|---|---|
| 注册工具 | `ctx.tools.register()` 返回 disposer |
| 注册适配器 | `registerAdapter()` 返回 handle |
| 注册 prompt 段 | `ctx.systemPrompt.section()` 返回 disposer |
| 注册 UI slot | 随调用方 plugin fiber 一起走 |
| 注册进别人的 slot | `ctx.slots.inject()` 在声明塌掉时自动摘掉 |

而 [`extension-cookbook.zh.md:174`](../docs/cookbook/extension-cookbook.zh.md#L174) 的表里最后一行写得很直接：

| 插件热重载 | **每个注册都是一个 `ctx.effect` → 随仓库提供的 HMR 直接生效** |

**你不需要为热重载写任何代码** —— 只要每个注册都走 effect，HMR 自然就对了。

---

## 18.7 本章自检

1. 在动手加功能前，第一件事应该查什么？
2. 新增一个包时，哪些配置**不用**手动改？为什么？
3. 为什么普通包"恰好属于一个 aggregate，绝不两个都加"？
4. `Store` 和 `Registry` 的判据分别是什么？"类里有 map"算不算 store？
5. 为什么"不兼容的 host 与 client 声明不能复用同一个 `Context` key"？
6. 包 README 的两个强制章节是什么？`KV Cache effect` 里"不使缓存失效"到底承诺了什么？
7. 工具 `execute()` 为什么不返回内容块？谁负责模型可见文本？
8. "命令返回非零退出码"应该算工具成功还是失败？为什么？
9. 用 `ctx.jobs.start()` 发布任务后，为什么不该继续用 `exec.signal`？
10. 加一个"可重排的审批策略"和"不可重排的最终拒绝"分别用哪个扩展点？
11. 工具卡片展示器为什么要"纯函数"？违反会怎样？
12. 为什么"内置 Web Client 不消费 `presentCall`/`presentResult`"？
13. 模型适配器"错误只有两条合法路径"——分别适用什么情况？
14. 提供方不支持 `stop` 列表时应该怎么办？为什么不能静默丢弃？
15. 为什么"状态缺失时不能仅根据 provider/model 名称推断原生回放"？
16. 推理强度的 ID 为什么要"不透明"？"不暴露协议拼写"防的是什么？
17. 三类配置字段哪些会到浏览器表单？
18. 为什么 `@scope/pkg/sub` 这样的子路径行**没有浏览器半侧**？想在别的行关闭后保留页面该怎么办？
19. 为什么"你不需要为热重载写任何代码"？

---

## 下一章

第 19 章是最后一章：**agent preset 隔离、写自己的 bundle、以及改完之后跑哪些门禁**。你会看到 preset 怎么在 `config.plugins` 里用同一套 patch 语言组装一个 agent 的能力集合、bundle 怎么打包成可分发的一层，以及那 97 个 `verify-*` 里**哪些管你的事**。
