# DeepSeek Harness 源码逐章解读

19 章中文深读笔记，逐章拆解 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)（DSH）的架构、原理与代码。每章都带 `file:line` 源码锚点、数据流拆解、扩展点清单和自检问题。

**在线阅读：** <https://oblank.com/dsh-walkthrough/>（备用：<https://oblank.github.io/dsh-walkthrough/>）

手机上打开会折叠出汉堡菜单，点开就是全部 19 章的目录；顶部还有全文搜索。

## 这套笔记是什么

DSH 是一个"everything is a plugin"的 Cordis agent harness：**没有需要打补丁的特权内核**，产品每一部分（模型适配器、工具注册表、会话日志、agent loop 本身）都是可替换的插件。

仓库有 25,279 个受版本控制文件、435 个包、56 个分组，自带 1555 个文档文件。这套笔记的定位是**导读而不是替身**：

- 补上官方文档没有集中讲的「**为什么这样设计**」和「**在源码的哪一行**」；
- 每个主题都把你引到权威文件（`docs/` 下的官方参考、各包 README、`.agents/notes/` 决策记录）；
- 所有源码锚点都指向固定 commit [`da0d984253`](https://github.com/deepseek-ai/deepseek-harness/tree/da0d9842537f4ce472691d53ad9467eaa5a0b0a8)，不会因为上游改动而失效。

## 课程结构

| 部分 | 章 |
|---|---|
| 一 · 导论 | 1 仓库地图与工程体系 |
| 二 · 框架底座 | 2 Cordis 插件范式 · 3 Profile / Bundle / Patch 组装与启动 |
| 三 · 内核 | 4 LLM 词汇表与流式适配器 · 5 Session 事件日志 · 6 Agent 与 AgentLoop · 7 Tool 系统 · 8 System Prompt 组装 |
| 四 · 能力 seam | 9 执行世界与沙箱 · 10 委派与并行 · 11 外部集成 · 12 持久终端与远程环境 |
| 五 · 会话状态 | 13 持久化与投影 · 14 上下文治理 · 15 目标与计划 |
| 六 · 前端与定制 | 16 Web 服务端与客户端 · 17 多形态交付 · 18 定制实战一 · 19 定制实战二 |

建议路径：**先读 1、2、3 章建立心智模型**（Cordis 的 `ctx`/Service/effect 机制 + patch 五层叠加是全书枢纽），然后直接跳 18、19 章动手，遇到具体机制回查对应章节。

站点用 **GitBook 结构**（[HonKit](https://github.com/honkit/honkit) 构建，GitBook 的现役社区 fork）：左侧常驻嵌套章节目录，窄屏折叠为汉堡菜单，内置全文搜索、代码高亮与字号调节。

## 目录结构

```
src/          笔记源文件（Markdown，唯一需要编辑的地方）
book/         构建中间产物（由 build.py 生成，勿手改）
docs/         构建产物，GitHub Pages 直接发布这个目录（勿手改）
build.py      构建脚本
styles/       自定义样式（去署名链接、中文字体、表格滚动）
verify-layout.mjs  布局自检（Chrome DevTools 协议）
favicon.svg   站点图标
```

## 本地构建

需要 **Node.js ≥ 22** 与 Python 3。Node 22 是硬要求：HonKit 8 依赖 `require(ESM)`，在 Node 20 上会报 `ERR_REQUIRE_ESM`。

```sh
nvm use 24          # 或任意 >= 22
npm install         # 装 honkit
python3 build.py    # 生成 book/ 与 docs/
```

`build.py` 做四件事：

1. **重写链接**——把 `../<仓库路径>` 指向上游 GitHub 的固定 commit（`#L123` 行锚点由 GitHub 原生支持）；围栏代码块里的示例链接不会被误改。
2. **生成 `SUMMARY.md`**——这就是 GitBook 侧边栏的嵌套目录，分组见 `build.py` 顶部的 `PARTS`。
3. **包裹 `{% raw %}`**——笔记里有 `{{cwd}}` 这类讲插值语法本身的字面量，不包会被 Nunjucks 当模板解析而报错。
4. **调用 honkit build**，再补上 favicon 与 `.nojekyll`。

## 自检

```sh
python3 -m http.server 8199 --directory docs    # 起本地预览
node verify-layout.mjs http://127.0.0.1:8199    # 需要另一个终端跑着带 --remote-debugging-port=9222 的 Chrome
```

`verify-layout.mjs` 在 4 种视口（360 / 390 / 820 / 1400）× 4 个页面上检查：横向溢出、侧栏显隐、目录条数、表格可滚动数、搜索索引可用性。当前全绿。

## 授权与归属

笔记内容基于 DSH 源码与官方文档撰写，引用的代码片段与文档原文来自 [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness)（MIT License）。本笔记同样以 MIT 授权发布。
