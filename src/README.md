# DeepSeek Harness 源码逐章解读

本目录是 `deepseek-harness` 代码库的逐章深读笔记。目标：读完 19 章后，你能从源码层面说清 DSH 的架构与原理，并独立完成定制化 agent 开发（写工具、写模型适配器、组装 agent preset、打 bundle、发插件）。

- 代码库：<https://github.com/deepseek-ai/deepseek-harness>
- 本地检出版本：`da0d9842537f4ce472691d53ad9467eaa5a0b0a8`（`master`，完整克隆含全部历史）
- 项目自述定位：`README.md` — “Everything is a plugin，由 Cordis 驱动”

## 课程结构（6 部分 19 章）

| 部分 | 章 | 主题 | 主要代码区域 |
|---|---|---|---|
| 一 · 导论 | [1](01-repo-map.md) | 仓库地图与工程体系 | 仓库根、`scripts/`、`tsconfig.*` |
| 二 · 框架底座 | [2](02-cordis.md) | Cordis 插件范式：Context / Service / Event / Effect | `vendor/` |
| | [3](03-assembly.md) | Profile / Bundle / Patch 组装与启动 | `apps/cli`、`packages/boot`、`packages/bundle` |
| 三 · 内核 | [4](04-llm.md) | LLM 词汇表、流式线协议与适配器 seam | `packages/llm` |
| | [5](05-session.md) | Session：仅追加事件日志与模型历史投影 | `packages/core/session*` |
| | [6](06-agent-loop.md) | Agent 与 AgentLoop：turn / step 生命周期 | `packages/core/agent`、`core/agent-loop` |
| | [7](07-tools.md) | Tool 系统：注册表、schema DSL、执行流水线 | `packages/core/tools` |
| | [8](08-system-prompt.md) | System Prompt 组装与上下文注入 | `packages/core/system-prompt`、`packages/context` |
| 四 · 能力 seam | [9](09-execution-world.md) | 执行世界与沙箱：fs / shell / subprocess / sandbox / approval | `packages/fs`、`shell`、`subprocess`、`sandbox`、`interaction` |
| | [10](10-delegation.md) | 委派与并行：subagent / workflow / agent-team / jobs | `packages/subagent`、`workflow`、`team`、`jobs` |
| | [11](11-integrations.md) | 外部集成：MCP / skill / web / lsp / attachment / office | `packages/mcp`、`skill`、`web`、`lsp`、`attachment`、`document` |
| | [12](12-remote-execution.md) | 持久终端与远程环境：terminal / ssh / environment / ptc-runtime | `packages/terminal`、`ssh`、`ptc-runtime` |
| 五 · 会话状态 | [13](13-persistence.md) | 持久化与投影：JSONL provider、generation、恢复、投影、检索 | `packages/session`、`session-query` |
| | [14](14-context-governance.md) | 上下文治理：compaction / token-meter / spill / session-title | `packages/compaction`、`llm/token-meter`、`spill` |
| | [15](15-goal-plan.md) | 目标与计划：goal / todo / plan / schedule / deliverables | `packages/goal`、`todo`、`plan`、`schedule`、`deliverables` |
| 六 · 前端与定制 | [16](16-web.md) | Web 服务端与客户端：路由、boot graph、slots、conversation | `packages/host`、`packages/client`、`packages/api` |
| | [17](17-surfaces.md) | 多形态交付：headless / SDK / ACP / Desktop / Typert | `packages/bundle`、`sdk`、`acp`、`typert`、`apps/desktop*` |
| | [18](18-customize-1.md) | 定制实战一：写工具、写适配器、写设置卡、写命令 | `docs/cookbook/` |
| | [19](19-customize-2.md) | 定制实战二：agent preset 隔离、bundle 打包、扩展与验证 | `packages/preset`、`bundle`、`extensions`、`scripts/` |

进度：`[ ]` 未开始 · `[~]` 进行中 · `[x]` 已交付

- [x] 第 1 章 仓库地图与工程体系
- [x] 第 2 章 Cordis 插件范式：Context / Service / Event / Effect
- [x] 第 3 章 Profile / Bundle / Patch：组装与启动
- [x] 第 4 章 LLM 词汇表、流式线协议与适配器 seam
- [x] 第 5 章 Session：仅追加事件日志与模型历史投影
- [x] 第 6 章 Agent 与 AgentLoop：轮次与步骤生命周期
- [x] 第 7 章 Tool 系统：注册表、schema DSL 与执行流水线
- [x] 第 8 章 System Prompt 组装与上下文注入
- [x] 第 9 章 执行世界与沙箱：fs / shell / subprocess / sandbox / approval
- [x] 第 10 章 委派与并行：subagent / workflow / agent-team / jobs
- [x] 第 11 章 外部集成：MCP / skill / web / lsp / attachment / document
- [x] 第 12 章 持久终端与远程环境：terminal / ssh / environment / ptc-runtime
- [x] 第 13 章 持久化与投影：persistence / session-projection / session-query
- [x] 第 14 章 上下文治理：compaction / token-meter / spill / session-title
- [x] 第 15 章 目标与计划：goal / todo / plan / schedule / deliverables
- [x] 第 16 章 Web 服务端与客户端：host / api / client
- [x] 第 17 章 多形态交付：headless / SDK / ACP / Desktop / Typert
- [x] 第 18 章 定制实战一：加包、加工具、加适配器、加设置卡
- [x] 第 19 章 定制实战二：agent preset、自己的 bundle、以及验证

**19 章已全部交付。** 若你刚开始读，建议按顺序；若只想快速上手，先读第 1、2、3 章建立心智模型，再直接跳第 18、19 章动手，遇到具体机制时回查对应章节。

## 每章的固定结构

1. **本章目标** — 读完能做到什么
2. **背景与设计动机** — 为什么这样设计，替代方案被放弃了什么
3. **代码锚点** — 关键文件与行号，逐个拆开
4. **数据流** — 一个具体场景从入口走到出口
5. **扩展点** — 你想定制时该在哪里下手
6. **自检问题** — 用来验证是否真的掌握

## 阅读方式建议

DSH 自带质量极高的官方文档（`docs/` 1555 个文件，多数有 `.zh.md` 中文对照）。本笔记的策略是：**先给你官方文档没讲透的“为什么”和代码级“在哪”，再把你引到官方文档做权威定义**。每章都给出 `file:line` 锚点，你可以直接跳进源码核对。

## 本地环境现状

| 项 | 要求 | 本机 |
|---|---|---|
| Node.js | `^24.22.3 \|\| >=26.13.1` | **v20.10.0，不满足** |
| pnpm | `11.28.5`（经 corepack） | 未安装 |
| Git | ≥ 2.26 | 2.50.1 ✅ |

结论：能读代码，但**想真正构建/运行必须先升级 Node 与安装 pnpm**（命令见第 1 章 §1.8）。

## 本地检出说明

**已完成完整克隆**（含全部历史）：

- `HEAD` = `da0d984253`（`Merge pull request #9900 ... release-dsh-0.2.3-alpha.4`）
- 25,279 个受版本控制文件，435 个 `packages/<组>/<包>` 包，56 个组
- `.git` 493MB，工作树合计 733MB

⚠️ **网络要点（对后续拉取很重要）**：从本机直连 GitHub 只有约 **130 KB/s**，而走本机 Clash 代理（混合端口 `7897`）可达 **4.2 MB/s**，相差 30 倍。所有 git 命令都应带代理：

```sh
git -c http.proxy=socks5h://127.0.0.1:7897 fetch
# 或写进仓库配置，之后不必每次带：
git config http.proxy socks5h://127.0.0.1:7897
```

完整克隆在代理下约 2 分钟完成（858,072 个对象）。
