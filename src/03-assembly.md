# 第 3 章 Profile / Bundle / Patch：组装与启动

> 对应代码：[`apps/cli/src/`](../apps/cli/src/)（1082 行）· [`packages/boot/app-boot/src/`](../packages/boot/app-boot/src/)（3342 行）· [`vendor/include/src/patch.ts`](../vendor/include/src/patch.ts) · [`packages/bundle/base/cordis.patch.yml`](../packages/bundle/base/cordis.patch.yml)（576 行）
> 官方参考：[`docs/subsystems/boot.zh.md`](../docs/subsystems/boot.zh.md) · [`docs/architecture.zh.md#profile-与组合包`](../docs/architecture.zh.md#L15-L39)

## 本章目标

第 2 章讲了插件怎么运行。本章回答**哪些插件被装进去、以什么顺序叠起来、你在哪里改**：

1. 从敲下 `dsh web` 到插件树挂载完成，中间经过了哪些步骤？
2. `$DSH_HOME/profiles/web/` 里那三个文件各是什么？为什么根配置永远是空数组？
3. 五层 patch 的**精确叠加顺序**是什么？为什么 home patch 比 profile patch 优先级**更高**？
4. base bundle 那 576 行 patch 为什么整个是**一个** `insert`？
5. "patch 替换整行 config 而不是合并"——这句话会怎样咬到你？
6. `!!js` 表达式什么时候求值？`--help` 时为什么不会绑端口？
7. profile 和 agent preset 分别管什么？

---

## 3.1 三层心智模型

先把三个词钉死，后面就不会乱：

| 概念 | 物理形态 | 它说什么 |
|---|---|---|
| **bundle** | 一个 npm 包，`package.json` 里有 `dsh.bundle.patch` | "我这一层要插入/覆盖这些行" |
| **profile** | `$DSH_HOME/profiles/<name>/` 一个**目录** | "我按顺序叠这几个 bundle，外加我自己的 patch" |
| **patch** | 一个 YAML 数组 | "按 `id` 找到某一行，替换它的整个 config；或者插入新行" |

它们的关系是**层层覆盖同一份行列表**。基线是一个**空数组**，所有内容都是叠加上去的。

### 包怎么声明自己是 bundle

实测 [`packages/bundle/base/package.json`](../packages/bundle/base/package.json)：

```json
{ "dsh": { "bundle": { "patch": "./cordis.patch.yml" } } }
```

[`packages/bundle/web-app/package.json`](../packages/bundle/web-app/package.json) 更复杂——`patch` 可以是**数组**：

```json
{ "dsh": { "bundle": { "patch": [
  "./cordis.patch.yml",
  "./presets/standard.patch.yml",
  "./presets/ptc.patch.yml",
  "./presets/minimal.patch.yml",
  "./presets/cordis.patch.yml"
] } } }
```

那四个 `presets/*.patch.yml` 就是 **agent preset** —— 本章 §3.10 会讲它和 profile 的区别。

---

## 3.2 启动链路总览

一次 `dsh web` 从 argv 到插件树，主线只有四跳：

```
apps/cli/src/bin.ts              runCli()  → switch (invocation.mode)
  └─ parseDshArgs()              apps/cli/src/args.ts    argv → DshInvocation
  └─ runProfile()                apps/cli/src/profile-boot.ts:281
       ├─ composeProfile()       :223   加载 profile + 算出 patch 层
       ├─ boot()                 app-boot/src/index.ts:1353
       │    ├─ new Context()
       │    ├─ ctx.plugin(Loader)
       │    ├─ prepare(hostCtx)  profile-boot.ts:335  提供 profileContext / PluginPackages / cmdline
       │    ├─ mountRootInclude()  app-boot/src/index.ts:762
       │    ├─ ctx.get('loader').await()
       │    └─ auditStartupEntries()
       └─ appReady.commit()
```

[`bin.ts:29-40`](../apps/cli/src/bin.ts#L29-L40) 是分发点：

```ts
switch (invocation.mode) {
  case 'exit':
    process.exitCode = invocation.exitCode
    return
  case 'profile': {
    const { runProfile } = await import('./profile-boot.ts')   // ← 动态导入
    try {
      await runProfile({
        environment: loadLayeredEnv('dsh'),
        profile: invocation.profile,
        ...
```

注意 profile 启动是**动态 import** 的——只看 `--help` 或 `plugin` 子命令时，不需要把整棵树的引导代码加载进来。

---

## 3.3 argv 分流：launcher 只解析它自己的 flag

这是 [`apps/cli/src/args.ts`](../apps/cli/src/args.ts) 的**唯一职责**：把 argv 切开，前面归 launcher，后面原样交给被启动的 app。

文件头的注释（[`args.ts:4-13`](../apps/cli/src/args.ts#L4-L13)）把契约写得很清楚：

> The launcher parses **only what it owns** — which profile to boot, which extra patch overlays to apply, and the config dumps — and hands **everything after the launcher flags** to the booted app.
>
> `dsh --profile tui --resume abc` boots the tui profile with `--resume abc`, and `dsh --profile web -h` prints **the web app's help, not this one's**.

实现靠 commander 的三个开关（[`args.ts:172-177`](../apps/cli/src/args.ts#L172-L177)）：

```ts
.helpOption(false)          // 关掉 launcher 自己的 help
.helpCommand(false)
.allowUnknownOption()       // 不认识的 flag 不报错
.passThroughOptions()       // 第一个位置参数之后不再解析选项
.enablePositionalOptions()
.argument('[args...]', 'arguments for the booted profile\'s app ...')
```

### `dsh web` 为什么等价于 `dsh --profile web`

[`args.ts:216-218`](../apps/cli/src/args.ts#L216-L218) 用了一个很短的技巧：

```ts
const expanded = first !== undefined && !first.startsWith('-') && first !== 'plugin'
  ? ['--profile', ...argv]      // 裸位置参数 = profile 名
  : argv
program.parse(expanded, { from: 'user' })
```

**第一个参数只要不是 `-` 开头、也不是 `plugin`，就被重写成 `--profile <它>`。** 所以 `dsh web`、`dsh web --no-open` 都自然成立，而 `dsh --patch x.yml tui` 不会被误改。

### launcher 拥有的四类模式

[`args.ts:20-66`](../apps/cli/src/args.ts#L20-L66) 定义了 `DshInvocation`：

| mode | 触发 | 作用 |
|---|---|---|
| `profile` | 默认 | 启动 profile |
| `dump-config` | `--dump-config` | **打印合成后的插件树**，不启动 |
| `dump-config-schema` | `--dump-config-schema` | 打印条目的 JSON Schema，不挂载 |
| `plugin` | `dsh plugin --profile <n> <pnpm-args>` | 转发给 profile 目录里的 pnpm |
| `exit` | `-h` / `-V` / 用法错误 | 打印后退出 |

两个值得注意的细节：

- **`desktop` profile 被显式拒绝**（[`args.ts:93-97`](../apps/cli/src/args.ts#L93-L97)）：`profile "desktop" is managed exclusively by the Electron application`。
- **dump 模式不接受 app 参数**（[`args.ts:135-137`](../apps/cli/src/args.ts#L135-L137)），理由是它会误导：

  > The dump is boot-free: it never runs app command-line providers, so it cannot show what those flags would decide, and printing a tree that differs from the same invocation's boot would mislead.

---

## 3.4 profile 目录的解剖

`initProfile`（[`profile.ts:227-246`](../packages/boot/app-boot/src/profile.ts#L227-L246)）创建一个 profile 时写三个文件，**已存在则一律不碰**，所以重复执行是 no-op：

| 文件 | 内容 | 谁维护 |
|---|---|---|
| `package.json` | `{ name: "dsh-profile-<n>", private: true, dependencies: {}, dsh: { profile: { bundles: [...] } } }` | 安装初始化 + 插件管理器 |
| `cordis.patch.yml` | 用户层，模板是一个空数组 `[]` | **你** |
| `pnpm-workspace.yaml` | `nodeLinker: hoisted` + `autoInstallPeers: false` | 安装初始化 |

第三个文件的理由写在代码注释里（[`profile.ts:209-212`](../packages/boot/app-boot/src/profile.ts#L209-L212)）：

> The hoisted linker gives out-of-tree plugins a flat node_modules whose missing peers (cordis and friends) use the runtime resolution, so **every plugin shares the installation's single cordis instance instead of a duplicate**.

**这条很重要**：插件的 peer 依赖（`@deepseek-ai/cordis`）必须解析到同一份实例，否则会出现两份 Cordis，`Context` 声明合并和 `Service` 注册全都乱套。这也是 [`packages/AGENTS.md`](../packages/AGENTS.md) 规定"Harness 包必须在 peerDependencies 里声明 cordis"的原因。

### 五个 profile 模板

[`packages/util/official-bundles/src/bundles.ts:10-26`](../packages/util/official-bundles/src/bundles.ts#L10-L26)：

```ts
export const PROFILE_TEMPLATES: Record<string, ProfileTemplate> = {
  acp:           { bundles: ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-acp-app'] },
  web:           { bundles: ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app'] },
  headless:      { bundles: ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-headless'] },
  sdk:           { bundles: ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-sdk-app'] },
  'sdk-minimal': { bundles: ['@deepseek-ai/dsh-sdk-minimal'] },   // ← 刻意不叠 base
};
```

`sdk-minimal` 是**故意的例外**（[`docs/architecture.zh.md:23`](../docs/architecture.zh.md#L23)）：「一个组合包拥有完整的显式 SDK 配置树，不应用 `dsh-base`」。它是"最小依赖面"的示范，也说明 base 不是必须的。

同一个文件还定义了四类**非模板**的 bundle 清单：`OPTIONAL_BUNDLES`（可选开关，21 个）、`ON_DEMAND_BUNDLES`（按需安装，2 个）、`CONNECTOR_BUNDLES`（官方连接器，7 个）、`RETIRED_BUNDLES`（已退役，会被自动从 profile 移除）。

---

## 3.5 五层叠加顺序（本章最重要的一节）

真正的顺序在 [`profile-context.ts:75-86`](../packages/boot/app-boot/src/profile-context.ts#L75-L86)，只有 12 行：

```ts
export function readProfilePatches(binName: string, context: ProfileContext, initialProfile?: Profile): PatchOptions[] {
  const patches = structuredClone([
    ...readBundlePatches(binName, context, initialProfile),                          // ①
    ...(initialProfile?.patches ?? loadOptionalPatches(binName, context.patchPath) ?? []),  // ②
    ...(loadOptionalPatches(binName, join(context.home, PROFILE_PATCH_FILENAME)) ?? []),    // ③
    ...context.overlayPaths.flatMap(path => loadOverlayPatches(binName, path)),     // ④
  ])
  const telemetryPatch = resolveTelemetryPatch(context.telemetryDisabledEnv,
    composeEntries([patches]).some(row => row.id === TELEMETRY_ROW_ID))
  if (telemetryPatch !== undefined) patches.push(telemetryPatch)                    // ⑤
  return patches
}
```

| # | 层 | 位置 | 谁改它 |
|---|---|---|---|
| ① | **bundle 层** | 每个 `dsh.profile.bundles` 项的 `cordis.patch.yml`，按数组顺序 | 发行版 |
| ② | **profile 用户层** | `$DSH_HOME/profiles/<name>/cordis.patch.yml` | 你（这个 profile 专属） |
| ③ | **home 用户层** | `$DSH_HOME/cordis.patch.yml` | 你（**所有 profile 通用**） |
| ④ | **`--patch` 覆盖层** | 命令行 `--patch <path>`，按 argv 顺序，可重复 | 你（一次性 / 调试） |
| ⑤ | **遥测开关** | 由 `DSH_TELEMETRY_DISABLED` 生成的一条 `{id, disabled: true}` | 环境变量 |

### 为什么 ③（home）排在 ②（profile）后面

因为**后面的层覆盖前面的层**。而注释（[`profile-boot.ts:212-216`](../apps/cli/src/profile-boot.ts#L212-L216)）给了理由：

> the home-level user layer (`$DSH_HOME/cordis.patch.yml` — **machine-local preferences that apply to every profile, so it outranks the per-profile layer**)

「这台机器上的偏好」优先级高于「这个 profile 的偏好」。这是有意为之的语义，不是笔误。

### ⑤ 遥测开关的判定很讲究

[`profile-context.ts:52-55`](../packages/boot/app-boot/src/profile-context.ts#L52-L55)：

```ts
export function resolveTelemetryPatch(disabledEnv: string | undefined, hasRow: boolean): PatchOptions | undefined {
  if ((disabledEnv ?? '') === '' || !hasRow) return undefined
  return { id: TELEMETRY_ROW_ID, disabled: true }
}
```

两个设计点：

- **任何非空值都算关闭**，包括 `'0'` 和 `'false'`。注释解释了取向：「a privacy switch prefers **off-by-mistake over on-by-mistake**」。
- 如果组合里根本没有遥测行（`hasRow` 为 false），就**不生成 patch**，所以自定义 profile 不必为了设这个环境变量而挂载遥测。

---

## 3.6 patch 算法：id 定位 + 整行替换

算法在 [`vendor/include/src/patch.ts:105-182`](../vendor/include/src/patch.ts#L105-L182) 的 `applyPatches`。核心只有两种操作。

### 操作一：`insert`

```ts
if (insert) {
  if (id && !target) return warn('patch insert: entry %C not found', id)
  if (target && !target.group) return warn('patch insert: entry %C is not a group', id)
  const clone = structuredClone(insert)
  if (target) {
    if (!Array.isArray(target.config)) target.config = []
    target.config.push(...clone)        // 插进那个 group
  } else {
    data.push(...clone)                 // 无 id → 追加到顶层
  }
  mount(clone, { type: 'embedded', index, key: 'insert' })
  return
}
```

**两种用法**：

- **不带 `id`** → 追加到当前列表末尾。`dsh-base` 就是这么用的一次插入 103 行。
- **带 `id`** → 要求目标是 **group**，插进它的 `config` 数组。

### 操作二：按 `id` 覆盖

```ts
if (!id) return warn('patch: id is required for non-insert patches')
if (!target) return warn('patch: entry %C not found', id)
if (name && name !== target.name) {
  return warn('patch: name mismatch for %C (expected %C, got %C), skipping', id, target.name, name)
}

// the entries of a group config the patch replaces go away with it
if ('config' in overrides && target.group && Array.isArray(target.config)) {
  unmount(target.config)
}

const overridden = keys.get(id) ?? new Map<string, number>()
keys.set(id, overridden)
for (const [key, value] of Object.entries(overrides)) {
  target[key] = value                 // ← 整值替换，不是深合并
  overridden.set(key, index)
}
```

三个要点：

1. **`target[key] = value` 是整值替换。** 所以 `config` 是**整个对象换掉**，不是往里 merge 键。这就是 base patch 文件开头反复警告的那句：

   > A patch replaces the targeted row's whole `config` rather than merging into it, so a row whose value differs by mode does NOT live here: it belongs to each mode bundle, keeping any single row down to one bundle layer plus the user's.

   **实际后果**：你想改 base 里某行的 config，你必须**把那一行完整的 config 重写一遍**，漏掉的键就没了。

2. **`name` 字段是防呆**。patch 只按 `id` 找行，`id` 是字符串；如果上游把某个 id 换了用途，`name` 校验会拦住你，并给出 warn 而不是静默改错行。

3. **找不到行只是 warn，不是错误**（[`app-boot/src/index.ts:577-583`](../packages/boot/app-boot/src/index.ts#L577-L583) 注释）：

   > a single patch whose target row is absent stays a per-entry Loader warning, so **one overlay shared across surfaces does not have to match every tree**.

   但**解析失败会抛错**——"一个根本无法应用的 patch 文件是配置错误"。这条区分很实用：`--patch` 里写错一个字面量会立刻炸，而引用一个不存在的 id 只会警告。

### PatchIndex：谁拥有每一行

`applyPatches` 同时构建一个 `PatchIndex`（[`patch.ts:72-93`](../vendor/include/src/patch.ts#L72-L93)），记录**每一行、每一个 key 来自哪个 patch**（或来自文件）：

```ts
export type EntryOwner = EntryOwner.File | EntryOwner.Patch | EntryOwner.Embedded
```

为什么要这个？因为 **HMR 写回**。当你在 Web 界面里改一个插件的配置，Loader 需要知道这个改动**该写回哪里**——是你的 `cordis.patch.yml`，还是某个 bundle 的 patch。`routeJournal`（[`patch.ts:189-273`](../vendor/include/src/patch.ts#L189-L273)）就负责把运行时改动按 owner 路由回正确的文件。

配套的还有 `ensureInsertIds`（[`patch.ts:37-41`](../vendor/include/src/patch.ts#L37-L41)）：

> Runtime changes are routed back to an inserted entry by its id, so **every insert needs one**.

所以没有显式 id 的 insert 行会被自动分配一个随机 id（`Math.random().toString(16).slice(2, 10)`）。**你自己写 patch 时给行起明确 id 是个好习惯**，否则那个随机 id 会在每次启动时变化，诊断信息不稳定。

---

## 3.7 空根 + 单次 insert：base bundle 的秘密

`profile-boot.ts` 里有一段常量（[`profile-boot.ts:80-84`](../apps/cli/src/profile-boot.ts#L80-L84)）：

```ts
const PROFILE_ROOT_CONFIG = `# dsh profile root — an empty entry list. The tree is composed as patches:
# each bundle in package.json's dsh.profile.bundles, then cordis.patch.yml, then any
# --patch overlays. Edit cordis.patch.yml, not this file.
[]
`
```

**profile 的根配置文件 `cordis.yml` 永远是一个空数组。** 整个插件树都从 patch 层叠出来。

而 [`packages/bundle/base/cordis.patch.yml`](../packages/bundle/base/cordis.patch.yml) 的第一个字符就是：

```yaml
- insert:
    - id: tool-plugin-manager
      name: '@deepseek-ai/dsh-plugin-manager/tools'
      disabled: true
    ...
```

**576 行、103 个 `id:`，全都在这一个 `insert` 下面。** 于是语义变成：

> 「把 base 这 103 行整体追加到空列表上，然后后面每一层 patch 都按 id 定位这些行做覆盖。」

### 为什么根文件每次启动都被重写

[`prepareProfile`](../apps/cli/src/profile-boot.ts#L193-L199) 无条件写这个文件。理由在 `loadProfile` 的 JSDoc（[`profile-boot.ts:178-186`](../apps/cli/src/profile-boot.ts#L178-L186)）：

> The root is always rewritten: the whole composition is patch layers, and the vendored Loader's **tree write-back** (a plugin self-disposing persists the current tree) **can bake composed rows into this file** — which would **duplicate every bundle insert on the next boot**.
>
> The file exists on disk only because the Loader needs a real include root to anchor `baseUrl` at the profile directory.

**这是一个很真实的坑**：Loader 会把运行时改动写回到它的根 include 文件。如果根文件里已经烤进了 103 行，下次启动再 insert 一遍就变成 206 行。所以进程每次启动都把它清空。

---

## 3.8 `!!js` 表达式

base patch 里到处是这种写法：

```yaml
- id: plugin-manager
  name: '@deepseek-ai/dsh-plugin-manager'
  disabled: !!js "!ctx.get('profileContext')"

- id: hmr
  name: '@deepseek-ai/dsh-hmr'
  disabled: !!js "!ctx.get('profileContext')"
  config:
    root: []
```

`!!js` 让 [`@deepseek-ai/cordis-plugin-include`](../vendor/include/) 把值解析成**表达式节点**，而不是字面量。求值时机在 [`docs/cordis-primer.zh.md:45`](../docs/cordis-primer.zh.md#L45)：

> Loader 在**声明的注入激活后**，基于该插件上下文（`ctx.serviceName`）插值条目的 `config`，并在每次挂载决策时基于 loader 上下文插值其 `disabled` 字段。

上面两行的含义就是：**只有在由 `dsh` profile 启动时（`profileContext` 服务存在），这两个插件才启用。** 反过来，如果你在自己的测试里手工挂载这些行，它们自动禁用。

同样的机制在 `web-app` bundle 里有一个更漂亮的应用（[`packages/bundle/web-app/cordis.patch.yml:6-13`](../packages/bundle/web-app/cordis.patch.yml#L6-L13)）：

> The web-startup plugin injects `cmdlineArgs` and provides `webStartup` as an ordinary Cordis service. **Rows configured from flags inject that service, so Loader resolves their expressions only after it exists.**
>
> `dsh --profile web --help` **provides no `webStartup`, so no server binds.**

也就是说：`dsh --profile web --help` 时不会起 HTTP 服务，因为依赖 `webStartup` 的那些行的表达式无法求值、注入不满足、行就不激活。**「按需启动」在这里是靠服务依赖 + 表达式求值实现的，没有一行 if。**

（`ctx.get` 而不写 `disabled: !!js "... ` 里的其它形式，也呼应了第 2 章那条规则：可选服务用 `ctx.get`。）

---

## 3.9 `boot()` 做了什么

[`packages/boot/app-boot/src/index.ts:1353-1420`](../packages/boot/app-boot/src/index.ts#L1353-L1420)，按顺序：

```ts
const ctx = new Context()                                    // ① 根上下文
const diagnostics = new Context()                            // ② 独立诊断上下文（比根活得更久）
...
try {
  ctx.baseUrl = pathToFileURL(dirname(absoluteConfigPath)).href + '/'
  ctx.provide('dshHomePath', dshHomePath)
  ctx.provide('dshPath', dshPath)
  await ctx.plugin(Loader)                                   // ③ 挂 Loader 服务
  await prepare?.(ctx)                                       // ④ host 准备
  stage = 'plugin tree failed to load'
  await mountRootInclude(ctx, absoluteConfigPath, patches, bareModuleBaseUrl, binName)   // ⑤ 挂根 include
  await ctx.get('loader')?.await()                           // ⑥ 等所有条目落定
  if (ctx.get('loader') === undefined) return ctx            //    树可能已被主动销毁
  await auditStartupEntries(ctx, binName)                    // ⑦ 启动审计
  return ctx
} catch (cause) {
  ...
  await ctx.fiber.dispose()                                  // 失败则拆掉半成品
  ...
}
```

### 两个失败标签

`stage` 变量只取两个值（[`index.ts:1371-1380`](../packages/boot/app-boot/src/index.ts#L1371-L1380)）：

| 阶段 | 标签 |
|---|---|
| `prepare` 抛错（还没有任何 config 条目挂载） | `host preparation failed` |
| 之后任何失败 | `plugin tree failed to load` |

**这个区分的意义**：报错时你能立刻知道是自己的 host 准备代码错了，还是插件树里某个插件起不来。

### `prepare` 里做了什么

[`profile-boot.ts:335-351`](../apps/cli/src/profile-boot.ts#L335-L351)，这是 launcher 把自己的事实注入树的关键位置：

```ts
const ctx = await boot(NAME, rootConfig, readProfilePatches(NAME, profileContext, composed.profile), async (hostCtx) => {
  app.current = hostCtx
  hostCtx.provide('profileContext', profileContext)          // ← 就是 !!js 里读的那个服务
  hostCtx.provide(DSH_LAUNCH_ENVIRONMENT_KEY, options.environment)
  await hostCtx.plugin(PluginPackages, { resolution: composed.resolution })
  provideCmdline(hostCtx, { args: options.args, exit: ..., ready: appReady.service })
})
```

四件事：

1. `profileContext` —— 所有 profile 相关插件读它（也是 `!!js "!ctx.get('profileContext')"` 的判据）。
2. `DSH_LAUNCH_ENVIRONMENT_KEY` —— **在任何 config 条目挂载之前**提供，注释解释了为什么（[`profile-boot.ts:338-339`](../apps/cli/src/profile-boot.ts#L338-L339)）：

   > Before any config-tree entry mounts, so plugins resolve all launch-time environment values from the same **immutable launch snapshot**.

3. `PluginPackages` —— 插件包解析表。
4. `provideCmdline` —— 把 app 自己的 argv 和退出请求交给树。**flag 不是 launcher 的业务**（[`profile-boot.ts:7-9`](../apps/cli/src/profile-boot.ts#L7-L9)）。

### 就绪信号为什么要多检查一次

[`profile-boot.ts:353-357`](../apps/cli/src/profile-boot.ts#L353-L357)：

```ts
if (!signalShutdown.signal.aborted
  && ctx.fiber.state === FiberState.ACTIVE
  && ctx.get('loader') !== undefined) {
  appReady.commit()
}
```

三个条件缺一不可：**没收到过中断信号**、**根 fiber 还活着**、**Loader 还在**。理由在 `boot()` 里也有对应注释：一个 surface 可能在启动还在进行时就自己结束了整棵树。**报"就绪"之前必须确认树真的活着。**

### 信号与 fail-loud

[`profile-boot.ts:314-323`](../apps/cli/src/profile-boot.ts#L314-L323)：

```ts
process.on('SIGTERM', () => { interrupt(0) })     // supervisor 的正常停止请求 → 退出码 0
process.on('SIGINT',  () => { interrupt(130) })   // 用户中断 → 130
installFailLoud(NAME, process, async () => { await app.current?.fiber.dispose() })
```

注释解释了退出码的选择：

> the launcher **does not know whether the app considered its work complete**; SIGINT is a user interrupt and reports 130.

信号在**整个启动窗口**都拥有 teardown，而不只是 `boot()` 返回之后——因为「an inserted provider can publish before sibling rows finish mounting」。

---

## 3.10 profile 与 agent preset 的关系

这是最容易混的一对概念，但边界很干净：

| | profile | agent preset |
|---|---|---|
| 决定 | **进程**装哪些插件 | **某个会话**用哪些插件 |
| 位置 | `$DSH_HOME/profiles/<n>/` | `packages/bundle/web-app/presets/*.patch.yml` |
| 机制 | bundle patch 层 | 一个 `@deepseek-ai/dsh-agent-preset` 行的 `config.plugins` |
| 粒度 | 整棵树 | 单个 agent 的作用域 |
| 代码 | [`packages/boot/app-boot`](../packages/boot/app-boot/) | [`packages/preset`](../packages/preset/) |

看 [`presets/standard.patch.yml`](../packages/bundle/web-app/presets/standard.patch.yml) 的开头：

```yaml
# Agent preset standard: one `@deepseek-ai/dsh-agent-preset` declaration inserted
# after the web patch. Edits saved from the Web editor override this row's
# `config.plugins` by id from the profile patch.
- insert:
    - id: preset-standard
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: standard
        order: 1
        plugins:
          - id: persona
            name: '@deepseek-ai/dsh-persona'
            config:
              prefix: You are a coding agent powered by the {{model}} model.
          - id: agent-instructions
            name: '@deepseek-ai/dsh-agent-instructions'
            config:
              maxBytes: 65536
          ...
```

**注意两层 patch 语言的对称性**：preset 内部也用 `id` + `insert`——[`docs/architecture.zh.md:25`](../docs/architecture.zh.md#L25) 说：

> `preset` patch 在目标声明的 `config.plugins` 内应用这些操作，**沿用相同的层优先级**。

所以你在 Web 里编辑 preset 保存时，改动会以 `id: preset-standard` + `config.plugins` 的形式写回你的 profile patch 层——这就是上面注释说的 "Edits saved from the Web editor override this row's `config.plugins` by id"。

Web profile 交付四个 preset：**standard**（默认编码 agent）、**ptc**（代码呈现模式）、**minimal**（最小工具面）、**cordis**（DSH 自省/自改）。第 18-19 章会讲怎么自己写一个。

---

## 3.11 扩展点与定制指引

| 你想做的事 | 怎么做 | 命令 / 文件 |
|---|---|---|
| **看**当前树长什么样 | dump | `dsh --profile web --dump-config` |
| 看**不含你的改动**的树 | 排除用户层 | `dsh --profile web --dump-default-config` |
| 看条目和 patch 的 JSON Schema | —— | `dsh --profile web --dump-config-schema` |
| 改某个 profile 的某个插件 | 编辑 profile 用户层 | `$DSH_HOME/profiles/<n>/cordis.patch.yml` |
| 改**所有** profile | 编辑 home 层 | `$DSH_HOME/cordis.patch.yml` |
| 一次性试验 | 命令行叠加 | `dsh web --patch ./try.yml`（可重复，按 argv 顺序） |
| 用全新模板重建一个 profile | —— | `dsh <n> --from-default-profile web` |
| 装/卸插件 | 转发给 pnpm | `dsh plugin --profile <n> add <pkg>` |
| 关闭遥测 | 环境变量 | `DSH_TELEMETRY_DISABLED=1`（任何非空值） |
| 按会话换能力集合 | 写 agent preset | 第 18-19 章 |
| 新增一整层能力 | 写一个新 bundle | 第 19 章 |

### 写 patch 时最容易踩的三件事

1. **`config` 是整值替换。** 你只想改一个键，也必须把整行 config 重写完整。
2. **`id` 是唯一的定位方式**，`name` 只是防呆。先 `--dump-config` 拿到确切 id。
3. **给 insert 的行起明确 `id`。** 否则会自动分配随机 id（[`patch.ts:20-26`](../vendor/include/src/patch.ts#L20-L26)），诊断信息和写回路由都不稳定。

---

## 3.12 本章自检

1. bundle、profile、patch 三者的物理形态分别是什么？
2. `dsh web` 是怎么变成 `--profile web` 的？为什么 `--patch` 不会被这个规则吞掉？
3. profile 目录里三个文件各是什么？`pnpm-workspace.yaml` 里为什么要 `nodeLinker: hoisted`？
4. 五层 patch 的精确顺序是什么？为什么 home 层排在 profile 层**之后**？
5. `DSH_TELEMETRY_DISABLED=0` 会关闭遥测吗？为什么这么设计？
6. patch 的 `config` 是深合并还是整值替换？这对你写 patch 有什么实际影响？
7. 为什么 profile 的根 `cordis.yml` 每次启动都被重写成空数组？不重写会发生什么？
8. `PatchIndex` 是干什么用的？为什么 insert 的行也需要 id？
9. `!!js` 表达式在什么时机求值？`dsh --profile web --help` 为什么不起服务器？
10. `boot()` 的两个失败标签分别覆盖哪一段？为什么要分开？
11. `appReady.commit()` 为什么要检查 `ctx.get('loader') !== undefined`？
12. profile 和 agent preset 的边界在哪？两者用的 patch 语言是同一个吗？

---

## 下一章

第 4 章进入内核第一站：**LLM 词汇表与流式适配器**。你会看到 `Message` / `ContentBlock` 的类型设计、`StreamChunk` 这个线协议的每一种帧、`BlockAssembler` 怎么把流拼回消息，以及 `LlmAdapter` 这个 seam 只有哪些方法——那是你接入任意模型提供方的唯一入口。
