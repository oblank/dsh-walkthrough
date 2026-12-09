# 第 1 章 仓库地图与工程体系

> 对应代码：仓库根、[`packages/`](../packages/README.md)、[`apps/`](../apps/)、[`scripts/`](../scripts/)、[`tsconfig.base.json`](../tsconfig.base.json)、[`pnpm-workspace.yaml`](../pnpm-workspace.yaml)

## 本章目标

读完本章你能回答：

1. DSH 为什么需要 435 个包，而不是一个大仓库或十几个包？
2. 一个包放在 `packages/<组>/<包>` 的哪个组，是按什么规则决定的？
3. 为什么 TypeScript 工程被劈成 Host / Client 两个**互不相见的 program**？不劈会怎样？
4. 你改了一行源码后，到底该跑哪条命令？
5. `profile` / `bundle` / `patch` 这三个词分别指什么？
6. 从哪条链路开始读源码最省力？

---

## 1.1 定位：一个没有内核的 harness

[`README.md`](../README.md) 给出的自我描述是：

> It is built on an **everything-is-a-plugin** architecture and powered by [Cordis](https://github.com/cordiverse/cordis).

[`docs/architecture.zh.md:9-11`](../docs/architecture.zh.md#L9-L11) 把这句话的含义说透了：

> [Cordis](../docs/cordis-primer.zh.md) 是 dsh 底层的框架：插件向共享上下文贡献服务、类型化事件和可逆的副作用。产品的每一部分都是插件，包括模型适配器、工具注册表、会话日志，以及 agent loop（智能体循环）本身，因此每个都可以从配置替换。
>
> 不存在需要打补丁的特权内核：扩展 dsh 的方式是把插件挂载到其他插件旁边，而各项注册都是副作用，会在其插件卸载时撤销。

**这是理解整个代码库的钥匙。** 它直接解释了你后面会反复看到的三条惯例（都写在 [`AGENTS.md`](../AGENTS.md) 的 Conventions 里）：

| 你看代码时会发现 | 背后的规则 |
|---|---|
| 每个注册都走 `ctx.effect()` / `ctx.on()`，`register()` 返回 disposer | **Registrations are effects** —— 注册即可逆副作用，插件卸载时自动撤销 |
| 新功能倾向于新开一个包，而不是改 `agent-loop` | **Plugins, not loop changes** —— 改循环要同步改架构文档 |
| 抽象类/注册表 + 多个 provider + 消费者工具成组出现 | **Capability seam** —— 一个 seam 必须同时有 Definition / Provider / Consumer 三种角色 |

不掌握这一层，你会觉得 435 个包是过度设计；掌握之后，你会发现它们是同一模式的 435 次实例化。

---

## 1.2 实测规模与顶层地图

以下是本机检出版本 `da0d984253` 的实测数据（不是估计）：

| 指标 | 数值 |
|---|---|
| 受版本控制的文件 | 25,279 |
| 工作树体积 | 176.5 MB |
| `packages/` 下的包 | **435** 个，分 **56** 个组 |
| `src/` 下的 `.ts` | 3,480 个（28.4 MB） |
| `tests/` 下的文件 | **5,364 个（55.0 MB）** |
| 包 README | 561 个 |
| `docs/` 下 Markdown | 985 个 |
| `scripts/verify-*.ts` | **97** 个 |
| `scripts/gen-*.ts` | 29 个 |

两个数字值得停下来看一眼：

- **测试代码（55 MB）是源码（28.4 MB）的近两倍。** 这不是测试写得啰嗦，而是因为这个 harness 的行为契约极多：会话格式迁移、工具流水线、沙箱策略、HMR 撤销、跨进程 wire 协议，每一项都要有回归证据。
- **97 个 `verify-*` 门禁脚本。** 这是 DSH 最独特的地方：它把「约定」尽可能变成**机器可执行的检查**。见 §1.6。

顶层目录职责（来自 [`AGENTS.md`](../AGENTS.md#repository-layout) 的 Repository layout，配合实测补充）：

| 目录 | 职责 | 实测 |
|---|---|---|
| [`vendor/`](../vendor/README.md) | **Vendored Cordis** —— 从上游 Cordis 仓库 pin 下来的源码副本，被 rescope 成 `@deepseek-ai/*` 后随发行版一同发布 | 13 个包 |
| [`packages/`](../packages/README.md) | 主体：`@deepseek-ai/dsh-<name>` workspace 包 | 435 个包 / 56 组 |
| [`apps/`](../apps/) | 产品组装层：`cli`、`web`、`desktop`、`desktop-host`、`desktop-publisher`、`plugin-market-generator` | 6 个 |
| [`python/`](../python/README.md) | Python SDK 与运行时 wheel | — |
| [`native/`](../native/README.md) | `@deepseek-ai/node-addon-system`：Landlock/flock 等原生插件 | — |
| [`scripts/`](../scripts/) | 门禁与生成器 | 529 个文件 |
| [`docs/`](../docs/AGENTS.md) | 文档（1555 个文件，多数有 `.zh.md` 中文对照） | 985 个 md |
| [`snapshots/`](../snapshots/AGENTS.md) | 录制式会话回放测试的期望输出 | 15.2 MB |
| [`.agents/`](../.agents/) | Agent 工作流与 **Agent Notes**（决策记录） | 21.9 MB |
| [`benchmarks/`](../benchmarks/AGENTS.md) | 性能门禁 | — |
| [`website/`](../website/) | VitePress 文档站点投影 | — |

> 💡 **读代码时最容易被忽略、但价值最高的是 [`.agents/notes/`](../.agents/notes/README.md)。** 它是 DSH 的 ADR（架构决策记录）体系，记录了「为什么这样做、放弃了什么、需要怎样验证」。`implemented/` 下的笔记描述**已落地的现状**，`archived/` 下的已冻结、不可当作现行权威。当你看不懂某段代码为何如此时，先去这里搜关键词。

---

## 1.3 packages/ 的 56 个组：按能力族分组

### 命名规则

- npm 包名：`@deepseek-ai/dsh-<name>`
- 目录：`packages/<group>/<pkg>`（见 [`pnpm-workspace.yaml:4`](../pnpm-workspace.yaml#L4) 的 `packages/*/*`）
- **一个包只属于一个组**；新包加入已有组，新建组要同步更新组 README 和 [`packages/README.md`](../packages/README.md) 的总表

组内目录名在**全仓库范围内唯一**，这条约束换来一个很干净的结果：[`tsconfig.base.json:308-313`](../tsconfig.base.json#L308-L313) 用一条通配别名就能把 `@deepseek-ai/dsh-<name>` 解析到 `packages/*/<name>/src`，第一命中即胜出，且新增包无需改这个映射文件。

```jsonc
// tsconfig.base.json:307-313（节选，注释为原文）
"@deepseek-ai/dsh-client-*/client": ["./packages/client/*/src/client"],
// One wildcard maps every @deepseek-ai/dsh-<name> to its source. Package
// dir names are unique across groups, so first-on-disk-wins resolution is
// unambiguous; adding a package under an existing group needs no edit
// here.
```

> 注意最后半句：**聚合项目的 project references 仍然是显式列出的**，因为 TypeScript 的 project references 没有通配形式。所以你会看到 `tsconfig.host.json` 有 388 条引用、`tsconfig.client.json` 有 127 条——它们由脚本维护，不是手写。

### 分组不是按技术层，而是按能力族

这一点和大多数 monorepo 不同。DSH 的分组调色板是「领域」：`session`、`llm`、`shell`、`fs`、`subagent`…… 而 [`packages/README.md:29-86`](../packages/README.md#L29-L86) 是权威总表。摘几条能看出规律的：

| 组 | 职责（原文摘要） |
|---|---|
| [`core/`](../packages/core/README.md) | **产品 API 脊柱**：sessions、prompts、tools、agent services，以及具体的 loop |
| [`llm/`](../packages/llm/README.md) | LLM 能力族：抽象服务 + 各 provider 适配器 |
| [`session/`](../packages/session/README.md) | 持久会话数据面：persistence seam + 后端、projection seam、日志驱动的标题 |
| [`shell/`](../packages/shell/README.md) | **Bash 能力族：executor seam、本地实现、面向模型的工具** ← 一个组内同时含三种角色 |
| [`sandbox/`](../packages/sandbox/README.md) | 进程约束 seam；bwrap / Landlock / Seatbelt 后端 |
| [`preset/`](../packages/preset/README.md) | 按 Session 从 preset `cordis.yml` 组装 agent |
| [`bundle/`](../packages/bundle/README.md) | 可安装的 `dsh --profile` patch 层 |
| [`client/`](../packages/client/README.md) | Web GUI 浏览器半边：shell、wire、对象服务、slots、`ui-*` 插件 |

`shell/` 那一行是理解 seam 的最佳样本：**一个组里同时住着 Service Definition（`dsh-shell`）、Service Provider（`dsh-bash-local`）和 Consumer（`dsh-tool-bash`）**。而 [`docs/glossary.zh.md:9`](../docs/glossary.zh.md#L9) 明确说：

> 角色需要独立演进时通常位于不同包，但属于同一关注点时，一个包也可以承担多个角色……**seam 是完整能力，绝不是其中一个角色**。

### 各组规模（实测，按包数）

| 组 | 包数 | 组 | 包数 |
|---|---|---|---|
| `experimental` | 91 | `client` | 86 |
| `util` | 29 | `session` | 27 |
| `core` | 15 | `host` | 14 |
| `shell` | 13 | `api` / `connector` / `fs` / `llm` / `subagent` | 各 12 |
| `test-support` | 11 | `boot` / `context` | 各 10 |

`experimental` 有 91 个包不是巧合——它承载「已评估但未做出产品支持承诺」的能力，[`packages/experimental/README.md`](../packages/experimental/README.md) 定义了它的 status 与支持策略。**你读代码时可以先把 `experimental/` 和 `client/` 放到最后**：前者不是主干，后者是 UI。

---

## 1.4 双 TypeScript 聚合：为什么必须有 Host / Client 两套

这是 DSH 工程体系里最反直觉、也最容易踩坑的设计。原文见 [`docs/development.md:55-91`](../docs/development.md#L55-L91)。

### 问题

Host（Node 侧）和 Client（浏览器侧）都要在自己的代码里对 Cordis 的 `Context` 接口做**声明合并**（declaration merging），但合并的 service 不一样：

```ts
// Host 侧看到的
declare module '@deepseek-ai/cordis' {
  interface Context { sessions: SessionService; loader: LoaderService /* ... */ }
}
// Client 侧看到的（同名的 key，不同的类型）
declare module '@deepseek-ai/cordis' {
  interface Context { sessions: ClientSessionModel; loader: ClientLoader /* ... */ }
}
```

`tsconfig.host.json` 与 `tsconfig.client.json` 的头部注释把结论写得很直白：

> the two sides merge cordis Context under the same keys, **one program cannot see both**.

这个冲突**只存在于一个 `ts.Program` 内部**——模块解析永远触发不了它。所以：两个聚合是两个独立的 program，而共享的 `paths` façade 可以横跨两侧。

### 由此推出的三条纪律

1. [`tsconfig.base.json`](../tsconfig.base.json) **永远不能加 `include` / `files`**（文件里第 2-4 行的注释就是警告这件事）。加了之后会泄漏进每一个 extends 它的包项目，把 façade 的 match-all 作用域收窄。
2. 脚本要构建全仓库 `ts.Program` 时，**必须显式种子 `tsconfig.host.json` 或 `tsconfig.client.json`，绝不能从根 solution 出发**——那会把两个聚合压平成一个 program，`Context` 合并直接冲突。
3. 新包**只注册进一个聚合**。既需要 Node loader entry 又需要 browser entry，**不构成拆分理由**（普通 Client 插件在 Client 构建阶段会产出两个运行时产物）。

真正拆成 Host/Client 双 leaf config 的只有 7 个包（`api/remotes`、`api/gateway`、`api/session-controller`、`api/workspace-controller`、`client/connection`、`session-query/session-log-export`、`experimental/liveshare-protocol`），且 [`constraints`](../scripts/check-workspace-constraints.ts) 门禁会自动从「两个 leaf config 同时存在」发现拆分包，所以新增拆分无需改门禁。

### 文件角色

| 文件 | 角色 | 是否成 program |
|---|---|---|
| [`tsconfig.json`](../tsconfig.json) | Solution 根：`extends` base、`files: []`、引用两个聚合。也是 tsx 跑 `scripts/` 的解析配置 | 否 |
| [`tsconfig.host.json`](../tsconfig.host.json) | Host 聚合（388 条引用） | **是** |
| [`tsconfig.client.json`](../tsconfig.client.json) | Client 聚合（127 条引用） | **是** |
| [`tsconfig.base.json`](../tsconfig.base.json) | 共享 compilerOptions + 源码 `paths` 映射；也是 vitest 指向的解析 façade | 否 |
| [`tsconfig.base.client.json`](../tsconfig.base.client.json) | 浏览器设置（`jsx`、DOM libs、`types: []`） | 否 |

---

## 1.5 三个编译器与构建流水线

### 编译器可选

同一套代码可以用三个 TypeScript 编译器编译（[`docs/development.md:69-81`](../docs/development.md#L69-L81)）：

- `typescript6` —— `typescript` 依赖里的 JS 编译器，**默认**
- `typescript7` —— 官方原生编译器，冷启动 `typecheck`/`build` 快 4-5 倍
- `tsrs` —— [tsrs](https://github.com/oxc-project/tsrs)，TypeScript 7 的 Rust 移植，更快、内存约一半

选择规则按顺序适用第一条：`DSH_TYPESCRIPT_COMPILER` 显式指定 → `DSH_EXPERIMENTAL_TYPESCRIPT_COMPILER=1` 时 CI 选 `typescript7`、其他机器选 `tsrs` → 否则 `typescript6`。

**关键约束**：编译器只能通过 [`scripts/typescript-compiler.ts`](../scripts/typescript-compiler.ts) 这个入口启动，命令行写作 `tsc-compat`。裸 `tsc` 会被 [`verify-typescript-compiler`](../scripts/verify-typescript-compiler.ts) 拒绝——因为裸 `tsc` 用哪个 TypeScript 主版本取决于是哪个包的脚本在跑它。

### source plane vs artifact plane

这是 DSH 的一条硬规则（[`AGENTS.md`](../AGENTS.md#conventions)）：

> **Source plane vs artifact plane, never mixed.** 静态门禁和测试通过 tsconfig `paths` 把 workspace import 解析到 `src`，并且在干净树上通过；消费构建产物 `lib/` 的门禁必须显式声明这个依赖。

所以 [tsconfig.base.json 的 `paths`](../tsconfig.base.json#L30) 全部指向 `./packages/*/*/src`，而不是 `lib/`。**你按 F12 跳转永远跳到源码。**

### `build:artifacts` 的 8 步顺序

来自 [`docs/development.md:93-104`](../docs/development.md#L93-L104)：

```sh
pnpm run build:native-system                              # 1. 原生 addon
pnpm exec tsx scripts/generate-typert.ts                  # 2. Typert 类型图生成
tsc -b <tsconfig.host.json references>                    # 3. Host 包编译 → lib/types
tsdown --env.DSH_BUILD_FACE host                          # 4. Host 运行时打包
pnpm --filter @deepseek-ai/dsh-desktop run bundle         # 5. Desktop 打包
tsc -b <tsconfig.client.json references>                  # 6. Client 包编译
tsdown --env.DSH_BUILD_FACE client                        # 7. Client 运行时打包
pnpm run build:web                                        # 8. Web 前端
```

第 6 步必须等第 3-5 步完成，因为**两侧都在重写共享的 `lib/types` 文件**。

### 该跑哪条命令（决策表）

| 你的情况 | 命令 |
|---|---|
| 改包源码、需要可运行的产物 | `pnpm run build:artifacts` |
| 要对 tests / scripts / benchmarks 做类型检查 | 先 `build:artifacts`，再 `build:check` |
| 宣布 TypeScript 工作完成 | `build:artifacts` 之后跑 `build:check`，或直接 `build` |
| 完整验证（等同必需 CI 构建通道） | `pnpm run build` |
| 只做类型检查，不要 Web/Desktop 产物 | `pnpm run typecheck` |
| lint 或文档代码块检查 | `pnpm run lint` / `pnpm run doc-typecheck` |

注意 `build:check` 的语义很微妙（[`docs/development.md:106`](../docs/development.md#L106)）：**project mode 检查的是已落盘的 package 声明，它既不会发现也不会重建缺失/过期的 `build:artifacts` 输出**——缺少产物会直接表现为编译错误，而不是自动构建。

---

## 1.6 97 个 `verify-*`：把约定变成机器可检查的红线

`scripts/` 有 529 个文件，其中 **97 个 `verify-*.ts`、29 个 `gen-*.ts`**。它们成对出现：

```
gen-config-catalog.ts   ──生成──▶  docs/config-catalog.md
verify-config-catalog.ts ──检查──▶  重新生成一遍，和已提交的文件比对，不一致就失败
```

[`package.json`](../package.json#L146-L241) 里这种配对一眼望不到头。它们覆盖的检查类型包括：

| 类别 | 例子 |
|---|---|
| 生成物新鲜度 | `verify-config-catalog`、`verify-tool-catalog`、`verify-module-graph`、`verify-persistence-catalog`、`verify-cordis-api` |
| 类型等价 | `verify-type-equiv` —— 子系统文档里粘贴的类型声明必须与源码逐字一致 |
| 结构约束 | `verify-package-paths`、`verify-cordis-root`、`verify-plugin-entry-exports`、`verify-application-entrypoints` |
| 代码风格红线 | `verify-no-unknown-casts`、`verify-no-nested-ternary`、`verify-empty-catch`、`verify-concrete-terms` |
| 供应链/依赖 | `verify-package-dependencies`、`verify-runtime-closure`、`verify-npm-install-layout`、`verify-dsh-package-licenses` |
| 文档 | `verify-md-wrap`（一段一行）、`verify-md-links`、`verify-doc-budgets`（字数上限）、`verify-export-jsdoc` |

### 门禁调度器

所有这些通过 [`scripts/run-gates.ts`](../scripts/run-gates.ts)（**1,930 行**）编排成一个依赖图。名字形如 `check:ci:static`、`check:ci:coverage`、`check:ci:artifacts`。它的并发受 `DSH_GATE_CONCURRENCY` 约束（默认 12；`doc-sync`/`hygiene`/`check:all` 最多 8），失败默认只跳过依赖它的步骤、让独立的错误一次性全部报出来（`DSH_GATE_FAIL_FAST=1` 才提前停）。

**对你的意义**：写自定义插件时，如果你复用 DSH 的包模板，会直接继承这套检查。第 18-19 章会具体讲哪些门禁管你的事。

---

## 1.7 测试体系速览

[`package.json`](../package.json) 里有多套 vitest 配置，各有明确分工：

| 配置 | 命令 | 用途 |
|---|---|---|
| [`vitest.config.ts`](../vitest.config.ts) | `pnpm run test` | 单元测试 |
| — | `pnpm run test:coverage` | **CI 覆盖率门禁**：`packages/*/*/src` 每文件 100% |
| [`vitest.e2e.config.ts`](../vitest.e2e.config.ts) | `pnpm run test:e2e` | 真实 API 测试，无 `DEEPSEEK_API_KEY` 自动跳过 |
| [`vitest.expected.config.ts`](../vitest.expected.config.ts) | `pnpm run test:expected` | owner 本地的进程期望 |
| [`vitest.snapshot.config.ts`](../vitest.snapshot.config.ts) | `pnpm run test:snapshot` | **无密钥的录制会话回放**，走真实 profile |
| [`vitest.web.config.ts`](../vitest.web.config.ts) | `pnpm run test:web` | Web 构建产物快照 |
| [`vitest.bench.config.ts`](../vitest.bench.config.ts) | `pnpm run test:bench` | 性能门禁 |

两个反直觉点：

- **`test:coverage` 才是 CI 覆盖率门禁，不是 `test`**（[`docs/testing.md`](../docs/testing.md) 给出理由）。
- **快照测试是无密钥的**：录制一次会话（需要 key），之后回放校验，CI 不需要 key。

---

## 1.8 运行形态：profile / bundle / patch

这是 DSH 最核心的组装概念，第 3 章会逐行拆 [`apps/cli`](../apps/cli/src/bin.ts) 和 [`packages/boot`](../packages/boot/)。这里先建立正确的心智模型。

**运行中的 `dsh` 是一棵插件树，由启动时按序叠加的各层组合而成。**（[`docs/architecture.zh.md:15`](../docs/architecture.zh.md#L15)）

| 概念 | 定义 | 位置 |
|---|---|---|
| **profile** | 存放在 Harness home 里的**具名组装**。它列出自己叠放的组合包，存放树外插件，并保存用户自己的 `cordis.patch.yml` | `$DSH_HOME/profiles/<name>` |
| **bundle** | **Cordis 配置项 + 挂载代码的分发格式**，因此它插入的内容始终可被其上各层 patch | [`packages/bundle/`](../packages/bundle/) |
| **patch** | 按 `id` 定位某个条目并替换其整个 config，或插入新条目 | `cordis.patch.yml` |

随发行版交付的 profile 模板是 `web`、`headless`、`sdk`、`sdk-minimal`、`acp`。对应的 bundle 就是 [`packages/bundle/`](../packages/bundle/) 下那 6 个目录：

```
packages/bundle/
  base/          # web/headless/sdk/acp 共享的第一层：模型适配器、工具、持久化、
                 # 沙箱与审批策略、设置、凭据、遥测
  web-app/       # 增加浏览器应用
  headless/      # 增加不带服务器的一次性运行器
  sdk-app/       # 增加 SDK JSON-RPC 服务器
  sdk-minimal/   # 例外：完整的显式 SDK 配置树，不应用 dsh-base
  acp-app/       # 仅用于自动化的 ACP 服务器
```

bundle 通过自己 `package.json` 的 `dsh` 字段声明身份。实测 [`packages/bundle/base/package.json`](../packages/bundle/base/package.json)：

```json
{ "dsh": { "bundle": { "patch": "./cordis.patch.yml" } } }
```

**分层顺序**（[`docs/architecture.zh.md:25`](../docs/architecture.zh.md#L25)）：
profile 中有序的组合包 → 它的 `cordis.patch.yml` → home patch → 最后的 `--patch` overlay。

想看你机器上实际启动的配置树，有一条非常实用的命令：

```sh
dsh --profile web --dump-config
```

**它打印出的任何条目，都可以由你自己的 patch 替换。** 这是定制化开发最重要的一把钥匙，第 3 章和第 19 章都会回到它。

---

## 1.9 本地跑起来

### 前置条件（本机现状对照）

| 项 | 要求 | 本机 | 结论 |
|---|---|---|---|
| Node.js | `^24.22.3 \|\| >=26.13.1` | **v20.10.0** | ❌ 必须升级 |
| pnpm | `11.28.5`（经 Corepack） | 未安装 | ❌ 需 `corepack enable` |
| Git | ≥ 2.26 | 2.50.1 | ✅ |
| Node TS type stripping | 必须启用 | — | 不能设 `--no-experimental-strip-types` |

引擎要求写在 [`package.json:8-10`](../package.json#L8-L10)。**Node 20 连 `pnpm install` 都过不去**，所以现在只能读代码、不能构建。

### 从源码运行

```sh
pnpm install          # 严格符号链接 linker；依赖构建脚本必须显式加入 pnpm-workspace.yaml 的 allowBuilds 白名单
pnpm run typecheck    # 新克隆后先跑一次；成功即 setup 完成
pnpm run build
pnpm dsh web          # 或 pnpm run dev:web（改客户端源码自动重建）
```

### 两个容易踩的坑

**坑 1：[`pnpm-workspace.yaml`](../pnpm-workspace.yaml#L32-L68) 的 `allowBuilds` 白名单。** pnpm 10+ 默认拒绝任何带 install/build 脚本的依赖，未列出的脚本是**硬安装错误**。文件里逐条注明了为何放行（esbuild 需原生二进制、lefthook 装 git 钩子、node-pty 是 PTY 边界……）或为何拒绝（`msgpackr-extract` 只用便携 codec）。

**坑 2：代理。** 本机直连 GitHub 约 130 KB/s，走 Clash 代理（`127.0.0.1:7897`）可达 4.2 MB/s。**装依赖前先给 git 配代理**，否则 `pnpm install` 会非常痛苦：

```sh
git config --global http.proxy socks5h://127.0.0.1:7897
```

### 环境变量

真实 DeepSeek 适配器和需要 key 的 demo 从环境或仓库根 `.env` 读取（[`docs/development.md:141-150`](../docs/development.md#L141-L150)）：

```sh
DEEPSEEK_API_KEY=sk-...
DEEPSEEK_BASE_URL=https://...   # 可选，默认公共 API
```

`DEEPSEEK_BASE_URL` 有个陷阱：`pnpm dsh` 从仓库根启动时按项目 `.env` 处理，**可能读不到这个变量**，需 export 或写进 `$DSH_HOME/.env`。

---

## 1.10 本章自检

不看笔记回答，答不上来就回去补对应小节：

1. 为什么 DSH 说「不存在需要打补丁的特权内核」？这对你写扩展意味着什么？
2. `packages/shell/` 里同时有 seam 的三种角色，它们各是哪个包？
3. 为什么 `tsconfig.host.json` 和 `tsconfig.client.json` 不能合并成一个 program？合并后会报什么错？
4. `tsconfig.base.json` 为什么禁止加 `include`？加了会破坏什么？
5. `build:check` 能不能发现 `build:artifacts` 没跑过？为什么？
6. `verify-config-catalog` 和 `gen-config-catalog` 是什么关系？为什么需要这种配对？
7. profile、bundle、patch 三者分别是什么？`dsh --profile web --dump-config` 有什么用？
8. 本机现在为什么跑不起来 DSH？要装什么？

---

## 下一章

第 2 章进入 Cordis —— DSH 称之为「框架」的那一层。你会看到 `ctx` 到底是什么、service 如何注册与撤销、waterfall 事件的 `next()` 语义为何是一条硬性纪律，以及 `vendor/cordis` 里那 13 个包分别负责什么。

> 如果你不想等，可以现在就并行读官方入门：[`docs/cordis-primer.zh.md`](../docs/cordis-primer.zh.md) 和 [`docs/cordis-tutorial/`](../docs/cordis-tutorial/index.md)（7 篇，从第一个插件到接入 harness）。
