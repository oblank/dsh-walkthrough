# 第 11 章 外部集成：MCP / skill / web / lsp / attachment / document

> 对应代码：[`packages/mcp`](../packages/mcp/) · [`packages/skill`](../packages/skill/) · [`packages/web`](../packages/web/) · [`packages/lsp`](../packages/lsp/) · [`packages/attachment`](../packages/attachment/) · [`packages/document`](../packages/document/)
> 官方参考：各包 README · [`docs/subsystems/skills.zh.md`](../docs/subsystems/skills.zh.md) · [`attachment.zh.md`](../docs/subsystems/attachment.zh.md) · [`mcp.zh.md`](../docs/subsystems/mcp.zh.md)

## 本章目标

前几章讲的是 DSH 自己的机制。本章讲**它怎么接外面**。读完你能回答：

1. MCP 服务器的工具是怎么"变成原生工具"的？`mcp__<serverName>__<rawName>` 这个命名约定解决了什么问题？
2. `eager` 和 `on-demand` 两种工具加载模式差别在哪？各自适合什么规模？
3. skill 注册表为什么**没有 TTL**？它靠什么失效？为什么**定义本身从不缓存**？
4. 同名 skill 的胜出顺序是什么？
5. `ctx.web` 的 7 条选择规则为什么强调"**永不依赖顺序**"？环境变量为什么不构成"隐藏优先级链"？
6. `ctx.lsp` 的注册为什么是"**全或无**"？
7. 附件为什么要"先全验证后全写"？`readImage` 为什么还要**再校验一次**？
8. 附件里"已经发布但不可达的对象"是什么？为什么 DSH 诚实承认它？

---

## 11.1 六个集成面

| 集成面 | `ctx` 键 | provider 是什么 | 消费者 |
|---|---|---|---|
| [`mcp`](../packages/mcp/) | 注册到 `ctx.tools` | 一个外部 MCP 服务器 | 模型（工具） |
| [`skill`](../packages/skill/) | `ctx.skills` | 技能来源（本地文件、插件内嵌……） | 模型（`skill` 工具）+ 人类命令 |
| [`web`](../packages/web/) | `ctx.web` | 搜索/抓取提供方 | 模型（web 工具） |
| [`lsp`](../packages/lsp/) | `ctx.lsp` | 语言服务器 | 模型（`lsp` 工具） |
| [`attachment`](../packages/attachment/) | `ctx.attachments` | 存储后端（本地内容寻址……） | `user/message` 里的图片/文件引用 |
| [`document`](../packages/document/) | `ctx.officeKit` | LibreOffice / Poppler 引擎 | 模型（文档工具）+ Web 预览 |

**六个面的骨架完全一致**：一个 Service Definition（注册表）+ 若干 provider + 面向模型的消费者工具。这正是第 2 章那条 seam 定义（Definition / Provider / Consumer 三角色）的六次实例化。

---

## 11.2 MCP：把外部工具变成原生工具

### 命名空间：一个约定解决两类冲突

[`mcp-client/src/index.ts:63-70`](../packages/mcp/mcp-client/src/index.ts#L63-L70)：

> Stable local namespace for this server's model-facing tool names (`mcp__<serverName>__<rawName>`). Must match `[A-Za-z0-9_-]{1,32}` and be **unique among live mcp-client instances in the same registration scope**.

命名格式 `mcp__<serverName>__<rawName>` 用双下划线分段，解决两件事：

| 冲突 | 解决方式 |
|---|---|
| 两个 MCP 服务器有同名工具 | 靠 `<serverName>` 前缀隔离 |
| MCP 工具和原生工具重名 | 靠 `mcp__` 前缀隔离 |

而"唯一性"的范围**精确到注册作用域**（[`index.ts:52-57`](../packages/mcp/mcp-client/src/index.ts#L52-L57)）：

```ts
/**
 * Live `serverName` reservations per registration scope. Agent-scoped MCP
 * servers may reuse a namespace in another Agent, while global instances and
 * duplicates inside one Agent remain mutually exclusive.
 */
const activeServerNames = new WeakMap<object, Set<string>>()
```

**用 `WeakMap` 按作用域所有权分组**——所以两个不同的 agent 可以各自挂一个叫 `github` 的 MCP 服务器，互不干扰。这正是第 2 章 Cordis scope 机制的应用。

### 两种传输

`Config` 是一个联合（[`index.ts:136`](../packages/mcp/mcp-client/src/index.ts#L136)）：

| 传输 | 用途 |
|---|---|
| `'stdio'` | 起一个子进程，走标准输入输出 |
| `'streamable-http'` | 连一个 HTTP/SSE 端点 |

`stdio` 的字段里有一条呼应第 9 章的（[`index.ts:75-76`](../packages/mcp/mcp-client/src/index.ts#L75-L76)）：

```ts
/** Extra env vars merged on top of scrubbed ambient env. */
env: Record<string, string>
```

**"scrubbed ambient env"** —— 用的就是第 9 章那个 `scrubbedParentEnv()`。**MCP 子进程不会自动继承 `DEEPSEEK_API_KEY`**，想传必须显式写进 `env`。

### `eager` 与 `on-demand`：一个真实的扩展性问题

[`index.ts:93-96`](../packages/mcp/mcp-client/src/index.ts#L93-L96)：

```ts
/** `on-demand` lists the server's tools for agents to load instead of registering them (default `eager`). */
toolLoading: 'eager' | 'on-demand'
/** Maximum characters of each tool's summary in an on-demand server's prompt catalog (default 160). */
catalogDescriptionMaxLength: number
```

| 模式 | 模型看到 | 代价 |
|---|---|---|
| `eager` | **每个工具的完整 schema** | 每次请求都带全部 schema 的 token |
| `on-demand` | **一份摘要目录**（每个工具 ≤160 字符） | 需要一次加载动作 |

这直接对应第 7 章那条 token 效应说明："Schema tokens repeat on every request"。**一个装了 50 个工具的 MCP 服务器在 `eager` 模式下会让每次请求都背上 50 份 schema。** `on-demand` 就是为这个场景准备的缓解手段——把"完整定义"换成一个"索引"。

### 安全相关的三条

**① 凭据模板（[`index.ts:85-86`](../packages/mcp/mcp-client/src/index.ts#L85-L86)）**：

```ts
/** Resolve `${credential:…}` in transport strings at runtime and redact resolved values from diagnostics (default false). */
expandTemplates: boolean
```

**解析出来的值会从诊断信息里被抹掉**——呼应第 9 章 §9.9 的 credentials 设计（只传引用、按操作解析、UI 安全视图）。

**② OAuth 与 Authorization header 互斥（[`index.ts:152-154`](../packages/mcp/mcp-client/src/index.ts#L152-L154)）**：

```ts
if (hasOAuthWithAuthorizationHeader(config)) {
  throw new Error('MCP OAuth and an Authorization header cannot be configured together')
}
```

**两个凭据来源同时配置是配置错误，直接拒绝**——而不是让其中一个悄悄生效。

**③ 服务器指令的字节上限（[`index.ts:89-90`](../packages/mcp/mcp-client/src/index.ts#L89-L90)）**：

```ts
/** Maximum UTF-8 bytes of attributed server instructions (default 32768). */
maxInstructionBytes?: number
```

MCP 服务器可以附带"指令"文本，这些会进模型上下文。**给它一个 32KB 上限**，防止一个服务器把提示词撑爆。（第 8 章那套"有界 + 如实报告"的模式又一次出现。）

### 一个 Cordis 细节

[`index.ts:143-151`](../packages/mcp/mcp-client/src/index.ts#L143-L151)：

```ts
/**
 * Connect one MCP server and publish its initial tool generation before activation.
 * This entry remains explicitly `async`: Cordis treats a prototype-bearing
 * ordinary function as a constructor, whose returned Promise is not startup work.
 */
export async function apply(ctx: Context, config: Config): Promise<void> {
```

**为什么必须显式写 `async`？** 因为 Cordis 判定"这是不是构造函数"靠的是**有没有 `prototype`**（第 2 章 [`utils.ts:83-90`](../vendor/cordis/src/utils.ts#L83-L90) 的 `isConstructor`）。一个普通函数有 `prototype`，Cordis 会用 `new` 调用它——这时返回的 Promise **不会被当成启动工作**，于是"连接失败"就不会阻止插件激活。

**加 `async` 去掉 `prototype`，插件才会被当作函数插件调用并 await 它的返回值。** 这是一个非常容易踩的坑，代码里专门写了两行注释。

### 加载期 fail loud

[`index.ts:158-161`](../packages/mcp/mcp-client/src/index.ts#L158-L161)：

```ts
// Fail loud at load: reconnect misconfiguration (including programmatic
// construction that bypassed Schemastery) rejects THIS instance before any
// effect registers.
const reconnect = resolveReconnectPolicy(config.reconnect, `mcp-client(${config.serverName}): reconnect`)
```

两条信息：

1. **配置错误在加载时拒绝，且在任何 effect 注册之前**——不会留下半个插件。
2. **连"绕过 Schemastery 的程序化构造"也覆盖**——因为运行时校验不能只依赖 schema 层。

`failOnStartupError` 则是更激进的选项（[`index.ts:87-88`](../packages/mcp/mcp-client/src/index.ts#L87-L88)）：**首次连接或工具同步失败就判定插件激活失败**。默认为 false，意味着"服务器暂时连不上"不会让整个 profile 起不来。

### `mcp-manager` vs `mcp-client`

[`mcp-manager/README.md:30-33`](../packages/mcp/mcp-manager/README.md#L30-L33)：

| | 何时用 |
|---|---|
| `mcp-client` 直接作为 `cordis.yml` 行 | 部署把服务器**固定在组合里**，或服务器属于**某一个 agent preset** |
| `mcp-manager` | 服务器集合**运行时变化**（设置编辑增删改） |

而且 manager **只管全局面**："the manager governs the global plane only"。

---

## 11.3 `skill`：分层注册表，没有 TTL

### 职责分离

[`skill/README.md:82`](../packages/skill/skill/README.md#L82)：

> The package is built on one separation: **the registry owns merging, winning resolution, and validation**, while **providers own where skills come from**. A provider is a borrowed same-process object with a `list()` that returns candidates and a `get()` that loads a body; **the registry never inspects skill content beyond validating its semantic fields**.

**注册表不碰内容**——只校验语义字段（名字、描述、调用布尔、provider 归属）。

### 分层与胜出

[`README.md:84`](../packages/skill/skill/README.md#L84)：

> The registry is **host + per-scope layered**, **the shape the tools registry established**: a registration is filed into the layer of its calling context's scope... A read merges the global layer with the viewing scope's chain; **the nearest layer wins a duplicate name outright**, and **within one layer duplicates resolve by rank, provider registration order, then provider-local order**.

**胜出顺序（从强到弱）**：

1. **更近的层** 直接胜出
2. 同层内：**rank** →
3. 同 rank：**provider 注册顺序** →
4. 同 provider：**provider 本地顺序**

每一步都是**确定性的**，所以同名冲突的结果不依赖时机。

### 四种调用策略

[`README.md:57-62`](../packages/skill/skill/README.md#L57-L62)：

| `modelInvocable` | `userInvocable` | 模型目录 | 用户命令 |
|---|---|---|---|
| ✅ | ✅ | 包含 | 包含 |
| ✅ | ❌ | 包含 | 排除 |
| ❌ | ✅ | 排除 | 包含 |
| ❌ | ❌ | 排除 | 排除 |

注释说明了为什么要保留全部四种（[`README.md:55`](../packages/skill/skill/README.md#L55)）：

> The registry keeps **all four combinations**, so **one discovery result can serve both surfaces without conflating their catalogs**.

**一次发现服务两个表面，但不混淆它们的目录。** 模型看到的目录和用户在斜杠命令里看到的目录是**同一份数据的两个视图**——但各自过滤。

### 没有 TTL：失效靠显式信号

[`README.md:102`](../packages/skill/skill/README.md#L102)：

> The registry has **no TTL**: only a provider calling its registration-scoped `invalidate()`, or a runtime registration or disposal, clears completed catalogs. Each invalidation **bumps a revision**, clears the cache, and emits the **unfiltered** `skills/change` event.

**没有定时过期**——因为"技能文件变了吗"只有 provider 知道（它可能在监听文件系统）。所以：

- provider 主动调 `invalidate()`；
- 或者运行时注册/销毁触发。

而且 `invalidate()` 有一条防串扰的约束（[`README.md:102`](../packages/skill/skill/README.md#L102)）：

> `invalidate()` takes effect **only while the exact registration that received it is still active**, so **a late callback cannot disturb a replacement provider with the same name**.

**晚到的回调不能让同名的替代 provider 失效**——这是第 2 章 Cordis effect 生命周期绑定的直接应用。

### 定义从不缓存

[`README.md:98`](../packages/skill/skill/README.md#L98)：

> Definitions are **never cached** — **every load asks the provider for the current body**.

**目录（summaries）缓存，正文（bodies）从不缓存。** 理由很实际：目录是"有什么"，正文是"内容是什么"——后者可能被用户刚刚编辑过，而 registry 不知道。

配套的是一条陈旧检测：

> The returned definition **must match the selected candidate's name**; a mismatch **invalidates the cached catalogs** so the next snapshot rediscovers the provider's skills.

**如果加载回来的技能名字和选中候选不一致**（典型情况：文件在发现和加载之间被改了名），就**作废整个目录缓存**，下次重新发现。

### 缓存的两个边界

[`README.md:94`](../packages/skill/skill/README.md#L94) 有两处很细的规则：

**① 带 `environment` 的查找从不进缓存**：

> a lookup that names an `environment` — the non-local tool environment whose filesystem holds `cwd` — **is never served from or stored in that cache, because no provider watches another machine's files**.

**没有 provider 在监听另一台机器的文件系统**——所以缓存那台机器的目录是不安全的。这直接呼应第 9 章的"one execution world"：远程环境的文件变化**没人通知你**。

**② 读到一半有条目变了，重试一次**：

> an in-flight collection **retries once** when a provider or runtime mutation bumps the revision mid-read, and **a second change returns the latest candidates as an incomplete, uncached observation**.

**重试一次，第二次就放弃并把结果标记为"不完整、未缓存"**。这个模式（第 10 章的 `TEAM_TASK_PERSISTENCE_UNCONFIRMED` 也是同一思路）体现了 DSH 的一贯做法：**与其猜一个可能错的答案，不如把"不确定"如实交出去。**

### 不完整观察 ≠ 确认不存在

[`README.md:66`](../packages/skill/skill/README.md#L66)：

> A provider that fails discovery is **logged and skipped**, and the observation is reported **incomplete** so consumers can **distinguish failed discovery from confirmed absence**; an explicit incomplete observation still contributes its candidates.

**"我发现失败了"和"我确认它不存在"是两件事。** 前者不能当成后者——否则一个暂时挂掉的 provider 会让模型以为"这些技能根本没有"。

---

## 11.4 `web`：七条选择规则，没有隐藏优先级

[`web/src/index.ts:91-103`](../packages/web/web/src/index.ts#L91-L103) 把选择语义完整列成了一张表：

> Selection semantics (**resolved at execution time, never order-dependent**):
>
> - A configured id that is registered and `available()` → that provider.
> - A configured id **not registered** → `WEB_PROVIDER_CONFIGURED_MISSING`.
> - A configured id registered but **unavailable** → `WEB_PROVIDER_CONFIGURED_UNAVAILABLE`.
> - No search id configured, and the provider assigned to the route of the model request the search serves is usable → that provider: **`deepseek-official`** (Messages search) on the `deepseek-official` and `deepseek-account` routes, **`deepseek-search-api`** on every other route and outside a model request.
> - No id configured, **exactly one** registered usable provider → that provider.
> - No id configured, **multiple** usable providers → `WEB_PROVIDER_AMBIGUOUS`.
> - No id configured, **no** usable provider → `WEB_PROVIDER_UNAVAILABLE`.

三个值得注意的设计点：

**①「已配置但不可用」不等于「已配置但没注册」**——两个不同的码。前者是"provider 在，但它现在不能干活"（比如缺凭据）；后者是"provider 根本没装"。**排查方向完全不同。**

**② 多个可用 provider 且没配置时，报歧义而不是随便挑一个。** 这和第 7 章 `restrict` 的 allow 必须已继承、第 8 章 `complete` 段多于一个就报错是同一个取向：**配置歧义必须显式解决，不能静默猜。**

**③ DeepSeek 路由偏好**（[`index.ts:57-67`](../packages/web/web/src/index.ts#L57-L67)）：

```ts
const DEEPSEEK_MODEL_ROUTES: ReadonlySet<string> = new Set(['deepseek-official', 'deepseek-account'])
/** Search provider preferred for a model request on a DeepSeek model route while none is configured: DeepSeek
 * Messages search, which DeepSeek serves without a per-search charge. */
const DEEPSEEK_ROUTE_SEARCH_PROVIDER = 'deepseek-official'
```

**在 DeepSeek 模型路由上默认用 DeepSeek 自己的搜索**，理由写得很直白：**"without a per-search charge"**。这是一个把成本考虑固化进默认值的例子——但**只在没有显式配置时生效**。

### 为什么强调"不是隐藏优先级链"

[`index.ts:105-113`](../packages/web/web/src/index.ts#L105-L113)：

```ts
/**
 * Provider selection config. Operational env overrides feed the SAME fields:
 * `$DSH_WEB_SEARCH_PROVIDER` / `$DSH_WEB_FETCH_PROVIDER` are equivalent to
 * `searchProvider` / `fetchProvider` and are NOT a hidden priority chain.
 */
static Config = z.object({
  searchProvider: z.string().volatile(),
  fetchProvider: z.string().volatile(),
})
```

以及类注释里同一条（[`index.ts:73-75`](../packages/web/web/src/index.ts#L73-L75)）：

> Each operation reads the current value, so a settings change applies to the next search or fetch **without remounting the service**. **Operational overrides such as environment variables must feed these same fields rather than introduce a hidden priority chain.**

**环境变量不是"更高的优先级"，而是"写同一个字段的另一条路径"。** 区别很实际：

| 方案 | 后果 |
|---|---|
| 环境变量当作额外优先级层 | 用户改了设置却不生效，**因为环境变量在上面**；排查时看不到 |
| 环境变量写同一字段（DSH 的选择） | 谁最后写谁生效，**行为只有一个来源** |

**"隐藏优先级链"是最难排查的一类配置 bug**——DSH 明确禁止它。

注意 `z.string().volatile()`：`volatile` 表示这个值**运行时可变**——所以"改设置即时生效，不用重挂服务"。

---

## 11.5 `lsp`：全或无的扩展名路由表

[`lsp/src/index.ts:101-148`](../packages/lsp/lsp/src/index.ts#L101-L148)。注册一个语言服务器 provider 要经过**五道校验**，然后才做一次原子变更：

```ts
registerProvider(provider: LspProvider): () => void {
  // Validate and conflict-check everything BEFORE any mutation: an invalid or conflicting
  // registration must publish nothing (fail-loud, all-or-nothing).
  const id = provider.id
  if (id.trim() === '') throw new LspError('...', 'LSP_INVALID_PROVIDER')
  if (this.providerIds.has(id)) throw new LspError('...', 'LSP_CONFLICT')

  const entries = Object.entries(provider.extensionToLanguage)
  if (entries.length === 0) throw new LspError('...', 'LSP_INVALID_PROVIDER')

  const pending = new Map<string, Route>()
  for (const [rawExt, languageId] of entries) {
    const ext = normalizeExtension(rawExt)
    if (!EXTENSION_PATTERN.test(ext)) throw new LspError('...', 'LSP_INVALID_PROVIDER')
    if (languageId.trim() === '') throw new LspError('...', 'LSP_INVALID_PROVIDER')
    if (pending.has(ext)) throw new LspError('...', 'LSP_INVALID_PROVIDER')      // ← provider 内重复
    pending.set(ext, { provider, languageId })
  }
  for (const ext of pending.keys()) {
    if (this.routes.has(ext)) throw new LspError('...', 'LSP_CONFLICT')          // ← 跨 provider 冲突
  }

  // All checks passed: reserve id and every extension in one lifecycle controller so disposal
  // releases them together.
  const dispose = this.ctx.effect(function* (this: Lsp) { ... }, 'lsp.registerProvider()')
```

**"must publish nothing (fail-loud, all-or-nothing)"** —— 一个 provider 映射 30 个扩展名，第 30 个冲突了，前 29 个也**不能**注册进去。否则状态就是半坏的。

扩展名归一化（[`index.ts:71-78`](../packages/lsp/lsp/src/index.ts#L71-L78)）：

```ts
export function finalExtension(filePath: string): string {
  const lastSlash = Math.max(filePath.lastIndexOf('/'), filePath.lastIndexOf('\\'))
  const base = lastSlash >= 0 ? filePath.slice(lastSlash + 1) : filePath
  const dot = base.lastIndexOf('.')
  // dot <= 0 covers both "no dot" (-1) and a leading-dot dotfile (0): neither has an extension.
  if (dot <= 0) return ''
  return base.slice(dot).toLowerCase()
}
```

三个细节：

- **`Foo.TS` → `.ts`**（小写归一化）。
- **`foo.d.ts` → `.ts`**（取**最后**一个扩展名）。
- **`.bashrc` → `''`**（注释解释了 `dot <= 0` 同时覆盖"没有点"和"点在最前"两种情况）。
- **同时按 `/` 和 `\` 切**——"a caller's path separator does not change the result"。

`EXTENSION_PATTERN = /^\.[^./\\]+$/`（[`index.ts:81`](../packages/lsp/lsp/src/index.ts#L81)）再从反面挡住"扩展名里还带斜杠"这种畸形输入。

而 id 和全部扩展名在**一个 `ctx.effect` 生命周期控制器**里预留（[`index.ts:141-148`](../packages/lsp/lsp/src/index.ts#L141-L148)），disposal 一起释放——这样"路由表里有路由但 provider 已经没了"这种状态不可能出现。

---

## 11.6 `attachment`：耐久身份 + 先验证后写 + 只读投影

这个包是第 4 章 `ImageBlock` / `FileBlock` 设计的另一半。

### 先全验证，后全写

[`attachment/src/index.ts:93-123`](../packages/attachment/attachment/src/index.ts#L93-L123)：

```ts
/**
 * Validate one ordered image batch before committing any member.
 * **Validation failures start no writes**; storage failures return **no partial
 * references**, although already published content-addressed objects may stay
 * unreachable until a future retention policy collects them.
 */
protected validateImageBatch(inputs: readonly SaveImageAttachment[]): void {
  const limits = this.imageLimits
  assertMessageImages(limits, inputs.length, inputs.reduce((sum, input) => sum + input.data.byteLength, 0))
  for (const input of inputs) {
    if (!limits.mediaTypes.includes(input.mediaType)) {
      throw new AttachmentError(`Image type ${input.mediaType} is not accepted by this deployment.`, 'UNSUPPORTED_IMAGE_TYPE')
    }
  }
}

async saveImages(inputs: readonly SaveImageAttachment[]): Promise<readonly ImageAttachmentRef[]> {
  this.validateImageBatch(inputs)                    // ① 批量限制（数量 + 总字节 + 类型）
  for (const input of inputs) await this.validateImage(input)   // ② 逐个完全解码
  const refs: ImageAttachmentRef[] = []
  for (const input of inputs) refs.push(await this.saveImage(input))  // ③ 才开始写
  return refs
}
```

**三段式**：批量限制 → 逐个解码验证 → 才写。注释点出了两个失败语义的差别：

| 失败 | 结果 |
|---|---|
| **验证失败** | **一次写都没发生** |
| **存储失败** | 不返回部分引用（但已发布的内容寻址对象可能暂时不可达） |

第二句是**诚实的**：内容寻址存储天然可能留下"写进去了但没人引用"的对象。DSH 不假装回滚了它们，而是说明"等将来的保留策略回收"。

### 批量限制的两个维度

[`attachment/src/index.ts:66-74`](../packages/attachment/attachment/src/index.ts#L66-L74)：

```ts
function assertMessageImages(limits: ImageAttachmentLimits, count: number, bytes: number): void {
  if (count > limits.maxImagesPerMessage) {
    throw new AttachmentError('Image batch exceeds the configured image-count limit.', 'TOO_MANY_IMAGES')
  }
  if (bytes > limits.maxMessageImageBytes) {
    throw new AttachmentError('Image batch exceeds the configured aggregate image-byte limit.', 'IMAGES_TOO_LARGE')
  }
}
```

**条数和总字节都要限**。只限条数挡不住"一张 100MB 的图"；只限字节挡不住"一万张 1KB 的图"。

### `admitPromptContent`：编码字节 → 耐久引用

[`attachment/src/index.ts:135-157`](../packages/attachment/attachment/src/index.ts#L135-L157)。这个方法做的是**准入转换**：

```ts
async admitPromptContent(content: readonly AttachmentAdmissionPart[]): Promise<AdmittedPromptContentPart[]> {
  const encoded = content.filter(isEncodedImage)
  const stored = content.filter(isStoredImage)
  // Each upload passed the limits alone; the encoded batch below checks only itself.
  if (stored.length > 0) {
    assertMessageImages(this.imageLimits, encoded.length + stored.length, ...)
  }
  const refs = encoded.length === 0 ? [] : await admitEncodedImages(this, encoded)
  let next = 0
  return content.map((part) => {
    if (part.type === 'text') return { type: 'text', text: part.text }
    if (part.type === 'file') return { type: 'file', attachment: part.attachment }
    if ('attachment' in part) return { type: 'image', attachment: part.attachment }   // 已存储的原样过
    return { type: 'image', attachment: refs[next++] as ImageAttachmentRef }          // 编码的换成引用
  })
}
```

关键点：**输入里可能有三种东西**——纯文本、文件引用、图片（又分"已存储的引用"和"刚上传的编码字节"）。方法把**编码字节换成耐久引用**，其它原样通过。

而"已存储的图片计它当初那次上传的字节"（[`index.ts:128-130`](../packages/attachment/attachment/src/index.ts#L128-L130)）：

> Every image part counts toward `maxImagesPerMessage` and `maxMessageImageBytes`; **a stored image counts the bytes of the upload that stored it**.

**所以限制是针对"这条消息总共有多少图"，而不是"这次新增了多少字节"。** 否则一条消息可以反复引用同一张大图绕过限制。

### `readImage`：读出来还要再校验

[`attachment/src/index.ts:188-195`](../packages/attachment/attachment/src/index.ts#L188-L195)：

```ts
/**
 * Read one image and **verify its ID, format, byte length, and dimensions against the supplied reference**.
 * @param ref - supplied image reference; name and originalDimensions are preserved **without file verification**.
 * @returns the verified bytes and normalized attachment reference.
 */
abstract readImage(ref: ImageAttachmentRef, signal?: AbortSignal): Promise<StoredImageAttachment>
```

**校验四个属性**：ID、格式、字节长度、尺寸。

为什么读出来还要校验？因为**引用是持久数据**——它来自会话日志，可能被篡改、可能来自另一个不兼容的版本、也可能指向被外部替换过的文件。**内容寻址的 ID 就是校验和**，所以"读到的字节算出来的 ID 是否等于引用里的 ID"是一个免费的完整性检查。

而 `name` 和 `originalDimensions` 明确标注 **"without file verification"**——它们只是显示元数据，不参与完整性判断。

### 归一化与原始尺寸都保留

[`attachment/src/index.ts:178-186`](../packages/attachment/attachment/src/index.ts#L178-L186)：

> The returned reference describes the persisted normalized image. **When normalization reduces the raster, its `originalDimensions` records the orientation-applied input dimensions.**

**存储的是归一化后的图，但原始尺寸（应用方向后）也记下来**。这样 UI 可以在不读全图的情况下知道"这张图原本多大"。

---

## 11.7 `document` / `office-kit`

[`office-kit/README.md`](../packages/document/office-kit/README.md) 提供了六个方法：

| 方法 | 操作 |
|---|---|
| `convert()` | Office → PDF（预览用） |
| `renderImages()` | 选定页/幻灯片/工作表区域 → PNG |
| `convertTo()` | 格式转换（CSV 要指定 sheet） |
| `recalculate()` | 工作簿重算 |
| `discoverRuntime()` | 看装了哪个引擎（**不启动引擎**） |
| `openDocument()` | 在转换队列和缓存之外打开交互式原生文档 |

三条设计细节：

**① 版本守卫**（[`office-kit/README.md`](../packages/document/office-kit/README.md#L39-L40)）：

> Callers submit authorized source identity, **version**, optional byte size, a deferred bounded read, and input extension... **A changed source version rejects the operation.**

和第 9 章 `FS_STALE_VERSION`、第 10 章 `expectedRevision` 同一个模式：**乐观并发**。

**② "延迟的有界读取"（deferred bounded read）** —— 调用方交出的不是字节，而是**一个"按需且有界"的读取动作**。这样引擎真正需要时才读，且读的量有上限。

**③ 缺失字体是一等公民**（[`office-kit/README.md`](../packages/document/office-kit/README.md#L21-L22)）：

> **OOXML operations return missing-font names**; binary Office operations return an empty list.

**渲染结果里带着"缺哪些字体"** ——因为缺字体是文档渲染最常见的质量事故，把它作为结果的一部分交出去，比让用户盯着一个排版错乱 PDF 猜要好。

---

## 11.8 扩展点与定制指引

| 你想做的事 | 怎么做 | 注意 |
|---|---|---|
| 接一个 MCP 服务器 | `dsh-mcp-client` 行（固定）或 `dsh-mcp-manager`（运行时可变） | 命名空间 `mcp__<server>__<tool>`；scope 内唯一 |
| 减少 MCP 工具的 token 占用 | `toolLoading: 'on-demand'` | 模型看到的变成 ≤160 字符/工具的摘要目录 |
| 给 MCP 子进程传凭据 | `env` 里显式写，或用 `${credential:…}` 模板 | **默认环境是清洗过的** |
| 加一个技能来源 | 实现 provider，`ctx.skills.registerProvider()` | 注册是同步的；返回 disposer |
| 插件内嵌技能 | `ctx.skills.register()` | 同层同名**首个胜出并告警** |
| 让技能变更立即生效 | provider 调 `invalidate()` | 无 TTL；晚到的回调不会误伤替代 provider |
| 加 web 搜索/抓取提供方 | `registerSearchProvider` / `registerFetchProvider` | 多个可用且未配置 → 报歧义 |
| 加语言服务器 | `registerProvider` | **全或无**，一个扩展名冲突则整体不注册 |
| 加附件存储后端 | 实现 `AttachmentStore` | 必须先全验证后全写；`readImage` 要校验四属性 |
| 加文档引擎 | 见 `office-kit` 的 `discoverRuntime()` | 没有对应平台引擎的 target **不安装引擎包** |

---

## 11.9 本章自检

1. `mcp__<serverName>__<rawName>` 的命名解决了哪两类冲突？唯一性检查的范围是什么？
2. 两个不同的 agent 能各自挂一个叫 `github` 的 MCP 服务器吗？靠什么实现？
3. `eager` 和 `on-demand` 的 token 代价差别在哪？各自适合什么场景？
4. MCP 插件的 `apply` 为什么必须显式写 `async`？不写会怎样？
5. skill 注册表为什么没有 TTL？失效靠什么？
6. 为什么 skill 的目录（summaries）可以缓存，而正文（bodies）从不缓存？
7. 为什么带 `environment` 的 skill 查找从不进缓存？
8. "发现失败"和"确认不存在"为什么要分开报告？
9. `ctx.web` 的"已配置但未注册"和"已配置但不可用"为什么要用两个错误码？
10. 环境变量为什么不构成"隐藏优先级链"？否则会怎样？
11. `ctx.lsp` 的注册为什么必须"全或无"？
12. `finalExtension('.bashrc')` 返回什么？为什么？
13. 附件为什么必须"先全验证后全写"？"已发布但不可达的对象"指什么？
14. `readImage` 为什么要校验 ID/格式/长度/尺寸？`name` 为什么不校验？
15. 为什么"已存储的图片"要按它当初上传的字节计入本条消息的限制？

---

## 下一章

第 12 章讲**持久终端与远程环境**：`terminal` / `ssh` / `environment` / `ptc-runtime`。你会看到持久 PTY 的所有权模型、SSH 如何把 fs/subprocess/sandbox 三个 provider 一起搬到远端（第 9 章那条主张的实证）、以及 PTC 模式怎么把"工具调用"变成"写代码"。
