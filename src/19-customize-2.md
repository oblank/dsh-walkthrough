# 第 19 章 定制实战二：agent preset、自己的 bundle、以及验证

> 权威来源：[`docs/user/develop/basic/publish.zh.md`](../docs/user/develop/basic/publish.zh.md) · [`packages/preset/`](../packages/preset/) · [`docs/cookbook/`](../docs/cookbook/) · [`scripts/`](../scripts/)
> 相关：[`agent-preset-registry`](../packages/preset/agent-preset-registry/README.md) · [`agent-preset`](../packages/preset/agent-preset/README.md) · [`packages/client/AGENTS.md`](../packages/client/AGENTS.md)（新插件包清单）

## 本章目标

最后一章。读完你能：

1. 说清 profile / bundle / preset **三者的层级关系**（它们用的是同一套 patch 语言）。
2. 写一个 preset，按 agent 定制工具集与提示词。
3. 写一个可分发、可安装的 bundle，并知道 `engines.dsh` 与 `allowBuilds` 的作用。
4. 知道改完之后**该跑哪些门禁**，以及那些门禁**具体在防什么**。
5. 用一句话概括 DSH 整套扩展模型。

---

## 19.1 三层，一套语言

回到第 3 章那张图，加上 preset：

```
profile          ← 进程装哪些插件（$DSH_HOME/profiles/<n>/）
  └─ bundle 层    ← 一个 npm 包提供的 patch 文件
       └─ preset  ← 某个会话用哪些插件（config.plugins）
```

**关键点：preset 用的就是同一套 patch 语言**（`id` + `insert` + `config`）。第 3 章引过的架构文档那句：

> `preset` patch 在目标声明的 `config.plugins` 内应用这些操作，**沿用相同的层优先级**。

[`agent-preset/README.md:12`](../packages/preset/agent-preset/README.md#L12) 一句话说清了它的本质：

> **Define an Agent's child plugins in ordinary Cordis YAML.** Declare several presets and let sessions select one. **Definitions load eagerly, and edits affect subsequently created Agents.**

「**在普通的 Cordis YAML 里定义 agent 的子插件**」—— 没有新的 DSL，没有新的加载器。

### 最小形态

```yaml
- id: agent-preset-registry
  name: '@deepseek-ai/dsh-agent-preset-registry'
  config:
    default: standard
- id: preset-standard
  name: '@deepseek-ai/dsh-agent-preset'
  config:
    id: standard
    plugins: []
```

【[`agent-preset-registry/README.md:30-40`](../packages/preset/agent-preset-registry/README.md#L30-L40)】

| 字段 | 含义 |
|---|---|
| `config.id` | **preset 身份**（被会话保存的就是这个） |
| `plugins` | **子插件条目列表** |
| `name` / `description` / `order` | 展示元信息 |

而声明行自己的 `id` 有另一个用途【[`agent-preset/README.md:30`](../packages/preset/agent-preset/README.md#L30)】：

> The declaration row's `id` addresses **Loader edits**; `config.id` is **the preset identity saved by sessions**. Child entry IDs may be omitted and assigned by Loader.

**两个 id 各管一件事**：外层（`id: preset-standard`）是**给 patch 定位用的**；内层（`config.id: standard`）是**会话保存的身份**。

### 一个真实的 preset

[`packages/bundle/web-app/presets/standard.patch.yml`](../packages/bundle/web-app/presets/standard.patch.yml) 的开头：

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
          - id: tool-bash
            name: '@deepseek-ai/dsh-tool-bash'
            disabled: !!js process.platform === 'win32'
          - id: tool-fs
            name: '@deepseek-ai/dsh-tool-fs'
```

**注意内层也有 `id` 和 `disabled`** —— 完全一样的能力。

而注释里那句点出了**编辑是怎么回写的**：

> **Edits saved from the Web editor override this row's `config.plugins` by id from the profile patch.**

**你在 Web 的 preset 编辑器里改的东西，会作为一条 `id: preset-standard` + `config.plugins` 的 patch 写进你的 profile patch 层。** 所以：**UI 编辑和手写 patch 是同一个机制的两种入口**。

### 隔离：必须共享一个 `cordis:group` realm

这是 preset 机制里最重要的约束【[`agent-preset-registry/README.md:58`](../packages/preset/agent-preset-registry/README.md#L58)】：

> **A preset service provider and its consumers must share one `cordis:group` isolation realm.** **Entry-local isolation does not propagate through the Agent registration scope**: ordinary Context lookup outside the group, including `agent.ctx`, **still selects the Host realm**. `agentPresets.serviceFor()` explicitly inspects the retained composition; it **does not change ordinary service lookup**.

**"条目级隔离不会穿过 Agent 注册作用域传播"** —— 所以如果你想让 preset 里的插件用一份**不同于 Host** 的服务实现，**必须把它们放进同一个 `cordis:group` realm 里**，光靠 preset 自己的隔离是不够的。

第 3 章讲过 `cordis:group` 为什么是个 builtin（[`app-boot/src/index.ts:782-787`](../packages/boot/app-boot/src/index.ts#L782-L787)）：

> `cordis:group` alongside it: **a group row is how a composition gives one `isolate` realm to a provider and its consumers together**, and **an agent preset living outside this workspace cannot resolve `@deepseek-ai/cordis-plugin-group` by name**.

**"预设在工作区之外时无法按名字解析 group 插件"** —— 所以它是内建的。

### 修订与激活审计

两道保护：

**① 修订保留**【[`agent-preset-registry/README.md:56`](../packages/preset/agent-preset-registry/README.md#L56)】：

> Each declaration eagerly creates a registry-owned scope and an in-memory Loader tree. **Updating or removing a declaration retires its previous revision. Agents, children and temporary historical reads retain references; releasing the final reference disposes the retired tree.**

**改一个 preset 不会立刻销毁旧版本** —— 正在用它的 agent 继续用，引用归零才销毁。这和第 2 章 Cordis 的 fiber 生命周期是同一套逻辑，只是提升到了"preset 修订"这一层。

**② 激活审计**【[`:60`](../packages/preset/agent-preset-registry/README.md#L60)】：

> Activation auditing checks **imports, missing services and globally leaked services**. Import failures, activation failures and leaks **reject the mount**. A row waiting for a Host service **stays mounted**, and **every read and binding re-audits it after the Host Loader tree settles, so startup order does not decide the outcome**. Failure **prevents new bindings to that definition**.

三类问题会被拒绝：**import 失败、激活失败、全局泄漏的服务**。

而"**等待 Host 服务的行保持挂载**，每次读取和绑定都会在 Host Loader 树稳定后重新审计" —— **所以启动顺序不决定结果**。这和第 3 章那个 `lead`-style 的 no 顺序依赖是同一个取向。

### 一个明确的边界

[`agent-preset-registry/README.md:48`](../packages/preset/agent-preset-registry/README.md#L48)：

> **The registry writes no declarations.** The `read` Remote renders one declaration's child list back as entry-list YAML (`!!js` conditions included) **so a client can show what a preset composes**; **nothing accepts YAML back**. **A new preset or an override of a shipped one is a bundle patch**: an `insert` of a `@deepseek-ai/dsh-agent-preset` row, or a patch keyed by that row's id, **installed into the profile with `plugin_manager`**.

**注册表只读不写 YAML。** 它能**渲染出** YAML 给客户端展示（连 `!!js` 条件都在），但**不接受 YAML 回来**。要新增或覆盖 preset，走的是 bundle patch + `plugin_manager` 安装。

**"能看不能吃"** —— 读出来的表示是给人看的，不是回写格式。

---

## 19.2 写自己的 bundle

[`publish.zh.md`](../docs/user/develop/basic/publish.zh.md) 是完整的实操教程。本节抓要点。

### 两个概念，两种 manifest

【[`publish.zh.md:12`](../docs/user/develop/basic/publish.zh.md#L12)】：

| 概念 | manifest | 回答 |
|---|---|---|
| **组合包（bundle）** | `dsh.bundle` | **"这个包贡献什么？"** —— 一个 patch 文件 |
| **profile** | `dsh.profile` | **"这套配置由哪些组合包按什么顺序组成？"** |

> **组合包是你编写并分发的东西；profile 是用户用 `dsh --profile <name>` 启动的东西。没有东西同时是两者。**

### 一个 bundle 的三个文件

```
hello-plugin/
├── package.json       # declares dsh.bundle
├── cordis.patch.yml   # the layer applied when a profile lists this bundle
└── index.js           # plugin modules the patch rows reference
```

```json
{
  "name": "dsh-hello-plugin",
  "version": "0.1.0",
  "type": "module",
  "main": "index.js",
  "files": ["index.js", "cordis.patch.yml"],
  "dsh": { "bundle": { "patch": "./cordis.patch.yml" } }
}
```

```yaml
- insert:
    - id: hello
      name: dsh-hello-plugin     # ← 按包名引用，不是相对路径
```

【[`:34-62`](../docs/user/develop/basic/publish.zh.md#L34-L62)】

**`patch` 也接受有序文件列表**（`["./base.patch.yml", "./web.patch.yml"]`），按顺序作为**同一层**应用，**每个文件里的相对插件路径相对于该文件解析**。

### 没有 `dsh.bundle` 的包也能装

【[`:64`](../docs/user/develop/basic/publish.zh.md#L64)】：

> 没有 `dsh.bundle` 声明的包**仍然可以安装，但只作为普通依赖**：`dsh plugin` 会**打印警告**，且**不激活任何层**。**如果一个库供插件包 import，而不是供用户启用，就使用这种包格式。**

**"库"和"层"是两种包**，而且区分方式很自然：有没有 `dsh.bundle`。警告而不是报错，是因为"装一个纯库"是合法需求。

### 版本兼容声明

【[`:66`](../docs/user/develop/basic/publish.zh.md#L66)】：

> 使用 `engines.dsh` SemVer 范围声明组合包支持的 DSH 版本，例如 `"engines": { "dsh": ">=0.2.0 <0.3.0" }`。**安装和 profile 启动会拒绝当前运行的 DSH 不满足该范围的组合包**；没有 `engines.dsh` 时，改为检查其 `@deepseek-ai/dsh*` peer 依赖范围。

**这条直接对应第 3 章 `loadProfileDirectory` 里那个 `evaluatePluginCompatibility`**（[`profile.ts:801-802`](../packages/boot/app-boot/src/profile.ts#L801-L802)）——不兼容的 bundle 会被**跳过并报告原因**而不是静默加载。

### 两条给组合包作者的推论

【[`:131-134`](../docs/user/develop/basic/publish.zh.md#L131-L134)】：

> 后应用的层按行胜出，且 **patch 会替换目标行的整个 `config` 值，而不是深度合并各键**。这给组合包作者带来两个推论：
>
> - 你的 patch 可以按 `id` 覆盖前面各层的行——就像 `dsh-web-app` 覆盖 `dsh-base` 的行那样——**但必须重述该行需要的每一个键，而不是只写改动的那个**。
> - **用户可以在自己 profile 的 `cordis.patch.yml` 中覆盖你的行，无需改动你的包**，所以**优先给出用户大概率会保留的配置默认值，其余交给 schema 承担**。

第二条是一条**设计建议**：既然用户总能覆盖你，那就把"大概率被保留的"设为默认值，把"用户肯定会改的"留给 schema 要求显式填写。

### 让 bundle 持有自己的命令行

【[`:138-159`](../docs/user/develop/basic/publish.zh.md#L138-L159)】：

```yaml
- id: hello-startup
  name: 'dsh-hello-plugin/startup'
```

该插件 `inject = ['cmdlineArgs']`，用 [`@deepseek-ai/dsh-cmdline`](../packages/boot/cmdline/) 的 `parseCmdline` 解析，然后提供自己的服务。受这些参数配置的行再注入它：

```yaml
- id: my-app
  name: '@example/my-app'
  inject: [myAppStartup]
  config:
    port: !!js ctx.myAppStartup.port ?? 8080
```

**"添加应用专属 flag 无需修改启动器"** —— 这正是第 3 章讲的 `provideCmdline` 的设计目的（"App flags are not the launcher's business"）。

而 `--help` 的行为在最后一句：

> 遇到 `--help` 时，**提供方不会发布该服务，所以这些行不会激活**。Loader 只挂载一次组合，等待每一行的普通注入，再基于其已注入的上下文求值该行的 `!!js` 配置。

第 3 章讲过 `dsh --profile web --help` **不起服务器**——这里是同一个机制在自定义 bundle 上的复现。

### 从 GitHub 安装：构建脚本这道坎

【[`:161-186`](../docs/user/develop/basic/publish.zh.md#L161-L186)】这一段非常重要，因为它涉及**安装时执行代码**：

> 但 git 安装拉取的是**源码，不是构建产物**：**没有任何环节运行你的 `build` 脚本**，因此 TypeScript 包到手时没有 `lib/` 输出，加载会失败。必须两边各做一件事：
>
> - **作者**提供一个 `prepare` 脚本（pnpm 在 git 安装后运行），且**必须自包含**：不能假设仅开发环境才有的上下文，例如旁边有一份 monorepo checkout。
> - **用户**为构建授权。**pnpm ≥10 在得到显式允许之前拒绝运行 git 依赖的 `prepare` 脚本**，所以第一次 `add` 会失败；`dsh` 会指出修法——把 pnpm 打印的确切包键复制进该 profile 的 `pnpm-workspace.yaml`：
>
>   ```yaml
>   allowBuilds:
>     dsh-hello-plugin: true
>   ```

而那条安全提醒值得逐字引用：

> 请把这项授权视为**允许该包的代码在安装时于你的机器上执行**，且**不在 agent 运行的任何沙箱之内**。只对源码可信的包授权，并**锁定 commit**（`github:you/hello-plugin#<sha>`），让后续推送无法悄悄改变实际运行的内容。

**"不在任何沙箱之内"** —— 这条把风险说破了：沙箱约束的是 agent 跑的命令，**不包括你在终端里授权的安装脚本**。

不想让用户做这个授权，就分发构建产物：**发布到 npm**（`pnpm publish` 时构建好 `lib/`）或**交付 tarball**（`pnpm pack`）。

---

## 19.3 哪些门禁管你的事

第 1 章说过 `scripts/` 有 **97 个 `verify-*.ts`**。它们不是均匀分布的——**加一个插件包真正会碰到的是一小部分**。按"你会怎么触发它"分四组：

### 第一组：改完立刻要跑的（快）

| 命令 | 检查什么 |
|---|---|
| `pnpm run constraints` | `package.json` 不变式（version 一致、peer 镜像、`files` 覆盖）、workspace 布局 |
| `pnpm run typecheck` | 类型检查 |
| `pnpm run lint` | lint |
| `pnpm run test:gui` | **GUI 改动的内循环**（第 16 章：*"run it as freely as a typecheck"*） |

### 第二组：注册/结构相关的

| 命令 | 防什么 |
|---|---|
| `pnpm run verify-package-meta` | locale 元信息字段、资源 exports、发布文件覆盖 |
| `pnpm run verify-package-dependencies` | **依赖区段规则**（Host 值导入要有分类；Client 导入只能进 devDependencies） |
| `pnpm run verify-cordis-config` | `cordis.yml` 里的**裸插件名必须出现在解析清单的 `dependencies`** 里 |
| `pnpm run verify-plugin-entry-exports` | **插件导出形式**（service 默认导出 vs 函数插件命名导出，第 2 章那条事故规则） |
| `pnpm run verify-client-packages` | Client 加载与模块请求（`external` 是否多余、供应商是否缺失、同步环） |
| `pnpm run verify-client-domain-graph` | UI 包的域分层（`contract/` 是唯一共享 API，域目录不互相 import） |

**其中 `verify-plugin-entry-exports` 和 `verify-cordis-config` 是加包时最容易忘的**：前者管导出形式，后者管"你写的行名能不能被解析到"。

### 第三组：文档相关的（`doc-sync`）

`pnpm run doc-sync` 是**生成物新鲜度**的聚合。加包会碰到的：

| 生成器 | 生成什么 |
|---|---|
| `gen-plugin-packages` | 插件包清单（[`agent-preset/README.md`](../packages/preset/agent-preset/README.md#L12) 提到 `doc-sync` 会检查它新鲜） |
| `verify-tool-catalog` | 工具目录（**加工具必碰**） |
| `verify-config-catalog` | 配置目录（**加 `Config` 字段必碰**） |
| `verify-type-equiv` | 子系统文档里粘贴的类型声明必须与源码逐字一致 |
| `verify-package-readme-model-experience` | README 的 Model Experience 章节结构 |
| `verify-package-readme-limitations` | README 的 Known Limitations 章节（或有白名单条目） |
| `pnpm run check:i18n` | locale JSON 元信息与 UI 字典完整性 |

**一条最实用的**：`verify-tool-catalog` 有个**完整性看门**（[`gen-tool-catalog.ts`](../scripts/gen-tool-catalog.ts)）：

> A completeness guard **globs `packages/*/tool-*`** and **fails if any package is missing from the generator's boot manifest**, so **a new tool cannot be silently undocumented**.

**"新工具不可能悄悄没文档"** —— 不是靠人记得，是靠 glob 兜底。

而 `verify-config-catalog` 有一层更深的交叉检查（同一个文件）：

> 生成器还会将**运行时 schemastery schema 与粘贴的声明进行交叉核对**——每个经 schema 验证的键（包括嵌套键）都必须能在声明的配置类型中找到——**因此粘贴内容无法隐藏加载器接受的字段**。

**"粘贴内容无法隐藏加载器接受的字段"** —— 这句话说明这个门禁防的不是"格式对不对"，而是**"文档是否完整到没有暗箱"**。

### 第四组：提交前挑最小的

【[`AGENTS.md`](../AGENTS.md)】：

> Before pushing, follow [dsh-pre-push-checks](../.agents/skills/dsh-pre-push-checks/SKILL.md); **report only commands run**.

而且明确说了**不要反射性地跑全量**：

> **Never default to the full suite** or repeat a passing check for commit or push. **CI owns exhaustive coverage and the platform matrix**; rehearse all locally only **by explicit request, for CI diagnosis, or for an irreducibly repository-wide change.**

### 两条特别值得记的门禁纪律

**① `test:coverage` 才是覆盖率门禁，不是 `test`**

【[`AGENTS.md`](../AGENTS.md)】：

> `test:coverage`, not `test`, is the CI coverage gate.

而且覆盖率要求很硬（第 16 章）：**Client 源码包在逐文件 100% 的门禁里**，真正不可达的防御分支要带**带理由**的 `/* v8 ignore -- <reason> */`，**不允许裸 ignore**。

**② 改循环/会话生命周期要同步两个 SDK**

【[`AGENTS.md`](../AGENTS.md)】：

> **Both SDKs project the loop.** Agent-loop, session-lifecycle, and `SessionEventMap` changes **update the TypeScript and Python SDK expected outputs in the same PR**; **`pnpm run test` covers neither**.

---

## 19.4 一句话概括整套扩展模型

把 19 章串起来，DSH 的扩展模型可以压成三句话：

**① 一切贡献都是 effect，所以一切都能撤销。**

```ts
ctx.tools.register(...)          // 返回 disposer
ctx.systemPrompt.section(...)    // 返回 disposer
ctx.llm.registerAdapter(...)     // 返回 handle
ctx.on('event', ...)             // 随 fiber 撤销
```

**你不需要为热重载写任何代码**（第 18 章那条：*"每个注册都是一个 ctx.effect → HMR 直接生效"*）。

**② 一切行为都在文档化扩展点上，所以循环不用改。**

第 18 章那张"功能 → 机制"映射表的开头就是这句宣言：**"没有任何一行修改循环本身。"** 而 [`AGENTS.md`](../AGENTS.md#conventions) 把它写成了硬规则：

> **Plugins, not loop changes**: new behavior goes on documented extension points; **changing `agent-loop` requires updating docs/architecture.md**.

**③ 一切约定尽可能由机器检查，所以约定不会腐化。**

97 个 `verify-*` 覆盖了：类型等价、导出形式、依赖区段、目录新鲜度、文档章节结构、i18n 完整性、甚至"新工具不可能没文档"。

---

## 19.5 从零到发布：一条完整路径

假设你要做一个"团队内部代码规范检查"的能力：

| 步骤 | 做什么 | 参考章节 |
|---|---|---|
| 1 | 判断这是工具、seam、还是 preset 组合 | 7 / 2 / 19 |
| 2 | 查"功能 → 机制"映射表确认该用哪个扩展点 | [18.1](18-customize-1.md) |
| 3 | 建包，跑 `constraints` / `typecheck` / `lint` | [18.2](18-customize-1.md) |
| 4 | 写工具 + 卡片展示 | [18.3](18-customize-1.md) |
| 5 | 写 `cordis.patch.yml` 声明自己的行 | [19.2](#192-写自己的-bundle) |
| 6 | 声明 `engines.dsh` | [19.2](#192-写自己的-bundle) |
| 7 | 本地验证：`--patch` 叠加 → `--dump-config` → 启动 | [3.11](03-assembly.md) |
| 8 | 打包安装：`dsh plugin --profile demo add ./my-plugin` | [19.2](#192-写自己的-bundle) |
| 9 | 想按会话定制：写一个 preset 行 | [19.1](#191-三层一套语言) |
| 10 | 跑 `doc-sync`、`test:coverage`、必要时 `test:web` | [19.3](#193-哪些门禁管你的事) |

**第 7 步那个顺序值得单独强调**（[`publish.zh.md:111-116`](../docs/user/develop/basic/publish.zh.md#L111-L116)）：

```sh
dsh --profile demo --dump-config   # 先只看合成结果，不启动
dsh --profile demo                 # 再启动
```

**先 dump 再启动** —— 因为 `--dump-config` 会告出"你的层有没有被加载、顺序对不对"，而启动只能告诉你"成了或没成"。

---

## 19.6 最后一组自检

1. profile / bundle / preset 三者的层级关系？它们用的 patch 语言一样吗？
2. 为什么 preset 要用 `cordis:group` realm 而不是条目级隔离？
3. preset 的"两个 id"各管什么？
4. Web 的 preset 编辑器保存时，改动写到哪一层？
5. 为什么"注册表只读不写 YAML"？它读出来的是什么？
6. 改一个 preset，正在用它的 agent 会立刻受影响吗？靠什么机制？
7. "等待 Host 服务的行保持挂载 + 反复审计"解决了什么问题？
8. bundle 和 profile 的 manifest 各回答什么问题？能不能同时是两者？
9. 没有 `dsh.bundle` 的包安装后会怎样？这种包什么时候该用？
10. `engines.dsh` 的作用？没有它时退化成检查什么？
11. 写 bundle 时"必须重述整行 config"这条推论是什么造成的？
12. 为什么"优先给出用户大概率会保留的配置默认值"？
13. git 安装为什么不跑 `build`？作者和用户各要做什么？
14. 为什么说 `allowBuilds` 授权"不在任何沙箱之内"？
15. 不想让用户授权，有哪两种分发方式？
16. `verify-tool-catalog` 的完整性看门是怎么防"新工具没文档"的？
17. `verify-config-catalog` 的交叉检查防的是什么？
18. 为什么本地不该反射性跑全量测试？
19. 用三句话概括 DSH 的扩展模型。
20. 为什么应该"先 `--dump-config` 再启动"？

---

## 全部 19 章回顾

| 部分 | 章 | 一句话 |
|---|---|---|
| 一 · 导论 | [1](01-repo-map.md) | 435 个包、双 TypeScript 聚合、97 个门禁 |
| 二 · 框架底座 | [2](02-cordis.md) | Context 是 Proxy；Service 注册即 effect；waterfall 必须 `next()` |
| | [3](03-assembly.md) | 五层 patch 叠出插件树；`config` 整值替换；根配置永远是空数组 |
| 三 · 内核 | [4](04-llm.md) | 词汇表 provider 中立；适配器只管 wire；7 种流帧 |
| | [5](05-session.md) | 仅追加日志 + Surface 投影；模型历史 ≠ 人类 transcript |
| | [6](06-agent-loop.md) | turn/step 状态机；取消不留半成品；数据决定结束 |
| | [7](07-tools.md) | 十个阶段的流水线；守卫单调；value/content/meta 三分 |
| | [8](08-system-prompt.md) | sections 进系统提示词、contexts 进对话流；插值失败即报错 |
| 四 · 能力 seam | [9](09-execution-world.md) | 一个执行世界；resolve→spec；fail-closed 沙箱 |
| | [10](10-delegation.md) | 一个服务多个 provider；数据 vs handle；不排队避免自锁 |
| | [11](11-integrations.md) | MCP/skill/web/lsp/attachment 各自的不确定处理 |
| | [12](12-remote-execution.md) | SSH 搬走三个 provider；PTC 把调用变成程序 |
| 五 · 会话状态 | [13](13-persistence.md) | 版本化文件名；相邻迁移只前进；投影的引用纪律 |
| | [14](14-context-governance.md) | 日志括号就是锁；重放测量；有界 + 如实报告 |
| | [15](15-goal-plan.md) | goal 是状态；activation 不持久；取消永不自动重启 |
| 六 · 前端与定制 | [16](16-web.md) | boot graph；lazy-CJS；上下行信任不对称；三层红线 |
| | [17](17-surfaces.md) | 一个内核五个载体；Typert 共享类型不共享实现 |
| | [18](18-customize-1.md) | 功能→机制映射；工具七条约定；适配器两条报错路径 |
| | [19](19-customize-2.md) | 三层一套语言；bundle 分发；97 个门禁各管什么 |

**如果只记一句话**：

> DSH 没有内核，只有一棵插件树；树上的每个贡献都是可撤销的副作用，每个行为都挂在文档化的扩展点上，每条约定都尽量交给机器检查。

这就是"Everything is a plugin"的完整含义，也是你定制它的全部依据。
