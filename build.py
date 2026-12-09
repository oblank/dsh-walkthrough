#!/usr/bin/env python3
"""
把 src/*.md 构建成 GitBook 结构的文档站（用 HonKit，GitBook 的现役 fork）。

输出：docs/  →  直接由 GitHub Pages 发布。

做三件事：
1. 链接重写：`../<仓库路径>` 指向上游 GitHub 的固定 commit（含行号锚点），
   围栏代码块里的示例链接不动。
2. 生成 HonKit 输入：book.json / SUMMARY.md（决定侧边栏的嵌套目录）/ README.md / 章节。
3. 调 honkit build 产出 docs/，并补上 favicon 与 .nojekyll。

依赖：Node.js ≥ 18 与 honkit
    npm install          # 读 package.json 装 honkit
    python3 build.py
"""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys

# ── 上游坐标（源码锚点都指向这里） ───────────────────────────────────────────
UPSTREAM = "deepseek-ai/deepseek-harness"
COMMIT = "da0d9842537f4ce472691d53ad9467eaa5a0b0a8"
BLOB = f"https://github.com/{UPSTREAM}/blob/{COMMIT}"
TREE = f"https://github.com/{UPSTREAM}/tree/{COMMIT}"

TITLE = "DeepSeek Harness 源码逐章解读"
DESCRIPTION = (
    "19 章中文深读笔记，逐章拆解 DeepSeek Harness 的架构、原理与代码，"
    "含 file:line 源码锚点、数据流与定制指引。"
)

ROOT = pathlib.Path(__file__).parent
SRC = ROOT / "src"
BOOK = ROOT / "book"
OUT = ROOT / "docs"

# 课程结构：决定 SUMMARY.md 里的分组（GitBook 侧边栏的分区标题）
PARTS: list[tuple[str, list[str]]] = [
    ("一 · 导论", ["01-repo-map"]),
    ("二 · 框架底座", ["02-cordis", "03-assembly"]),
    ("三 · 内核", ["04-llm", "05-session", "06-agent-loop", "07-tools", "08-system-prompt"]),
    ("四 · 能力 seam", ["09-execution-world", "10-delegation", "11-integrations", "12-remote-execution"]),
    ("五 · 会话状态", ["13-persistence", "14-context-governance", "15-goal-plan"]),
    ("六 · 前端与定制", ["16-web", "17-surfaces", "18-customize-1", "19-customize-2"]),
]

# 只对作者本机成立的措辞，换成通用说法
SANITIZE: list[tuple[str, str]] = [
    (
        "**坑 2：代理。** 本机直连 GitHub 约 130 KB/s，走 Clash 代理（`127.0.0.1:7897`）可达 4.2 MB/s。"
        "**装依赖前先给 git 配代理**，否则 `pnpm install` 会非常痛苦：",
        "**坑 2：代理。** 如果你在中国大陆，直连 GitHub 可能只有一两百 KB/s（实测约 130 KB/s），"
        "而走本地代理能快约 30 倍。**装依赖前先给 git 配代理**，把地址换成你自己的：",
    ),
    (
        "⚠️ **网络要点（对后续拉取很重要）**：从本机直连 GitHub 只有约 **130 KB/s**，"
        "而走本机 Clash 代理（混合端口 `7897`）可达 **4.2 MB/s**，相差 30 倍。所有 git 命令都应带代理：",
        "⚠️ **网络要点**：如果你在中国大陆，直连 GitHub 可能很慢（实测约 **130 KB/s**），"
        "走本地代理能快约 30 倍（实测 **4.2 MB/s**）。所有 git 命令都应带代理，把地址换成你自己的：",
    ),
]

LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")


def rewrite_repo_link(target: str) -> str:
    """`../packages/a/b/src/x.ts#L12` → 上游 blob URL；目录 → tree URL。"""
    path, _, frag = target[3:].partition("#")
    path = path.rstrip("/")
    looks_like_dir = not path or "." not in path.rsplit("/", 1)[-1]
    url = f"{TREE}/{path}" if looks_like_dir else f"{BLOB}/{path}"
    return f"{url}#{frag}" if frag else url


def rewrite_link(m: re.Match[str]) -> str:
    label, target = m.group(1), m.group(2)
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return m.group(0)
    if target.startswith("../") and not target.startswith("../../"):
        return f"[{label}]({rewrite_repo_link(target)})"
    # 章内互链保持 .md：HonKit 自己会改写成 .html
    if target == "README.md":
        return f"[{label}](README.md)"
    return m.group(0)


def rewrite_links(text: str) -> str:
    """按行处理，跳过围栏代码块（里面的示例链接不能动）。"""
    out: list[str] = []
    in_fence = False
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            out.append(line)
            continue
        out.append(line if in_fence else LINK_RE.sub(rewrite_link, line))
    return "\n".join(out)


def sanitize(text: str) -> str:
    for old, new in SANITIZE:
        text = text.replace(old, new)
    return text



def raw_block(text: str) -> str:
    """HonKit 会用 Nunjucks 处理 Markdown；笔记里的 `{{variable}}` 是讲插值语法本身，
    必须包在 {% raw %} 里，否则模板引擎把它们当成标签解析。"""
    return "{% raw %}\n" + text + "\n{% endraw %}\n"


def first_h1(text: str) -> str:
    for line in text.split("\n"):
        if line.startswith("# "):
            return line[2:].strip()
    return "（无标题）"



def node_major(path: str) -> int:
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=20).stdout
        m = re.match(r"v(\d+)", out.strip())
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def find_node() -> tuple[str, int]:
    """HonKit 8 依赖 require(ESM)，需要 Node >= 22。优先用 PATH，再找 nvm。"""
    candidates = [shutil.which("node") or "node"]
    nvm = pathlib.Path.home() / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        candidates += [str(p / "bin" / "node") for p in sorted(nvm.iterdir())]
    best = max(((c, node_major(c)) for c in candidates), key=lambda t: t[1], default=("node", 0))
    return best


def main() -> int:
    if not SRC.is_dir():
        print(f"缺少源目录：{SRC}", file=sys.stderr)
        return 1

    if BOOK.exists():
        shutil.rmtree(BOOK)
    BOOK.mkdir(parents=True)

    # 1) 章节：先改写链接再落到 book/
    titles: dict[str, str] = {}
    for path in sorted(SRC.glob("*.md")):
        if path.name == "README.md":
            continue
        text = rewrite_links(sanitize(path.read_text(encoding="utf-8")))
        (BOOK / path.name).write_text(raw_block(text), encoding="utf-8")
        titles[path.stem] = first_h1(text)

    # 2) 首页
    (BOOK / "README.md").write_text(
        raw_block(rewrite_links(sanitize((SRC / "README.md").read_text(encoding="utf-8")))),
        encoding="utf-8",
    )

    # 3) SUMMARY.md —— 这就是 GitBook 侧边栏的嵌套目录
    lines = ["# Summary", "", "* [前言](README.md)", ""]
    for part, slugs in PARTS:
        lines.append(f"## {part}")
        lines.append("")
        for slug in slugs:
            lines.append(f"* [{titles.get(slug, slug)}]({slug}.md)")
        lines.append("")
    (BOOK / "SUMMARY.md").write_text("\n".join(lines), encoding="utf-8")

    # 3.5) 自定义样式
    styles_src = ROOT / "styles"
    if styles_src.is_dir():
        shutil.copytree(styles_src, BOOK / "styles")

    # 4) book.json
    (BOOK / "book.json").write_text(
        json.dumps(
            {
                "title": TITLE,
                "description": DESCRIPTION,
                "author": "oBlank",
                "language": "zh-hans",
                # 去掉用不上的社交分享与开发态热重载；search 保留
                "plugins": ["-sharing", "-livereload"],
                # 自定义样式表：去署名链接、中文字体、表格横向滚动
                "styles": {"website": "styles/website.css"},
                "pluginsConfig": {"fontsettings": {"theme": "white", "family": "sans", "size": 2}},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 5) 构建
    honkit = ROOT / "node_modules" / "honkit" / "bin" / "honkit.js"
    if not honkit.exists():
        print("找不到 honkit，请先运行：npm install", file=sys.stderr)
        return 1
    node, major = find_node()
    if major < 22:
        print(f"HonKit 8 需要 Node >= 22（当前找到 {node} 是 v{major}）；"
              "请安装较新的 Node，例如 nvm install 24", file=sys.stderr)
        return 1
    print(f"honkit build → docs/   (node v{major}: {node})")
    if OUT.exists():
        shutil.rmtree(OUT)
    proc = subprocess.run(
        [node, str(honkit), "build", str(BOOK), str(OUT)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.returncode != 0:
        print(proc.stderr.strip(), file=sys.stderr)
        return proc.returncode

    # 6) 收尾
    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    shutil.copyfile(ROOT / "favicon.svg", OUT / "favicon.svg")

    pages = sorted(OUT.glob("*.html"))
    print(f"\n生成 {len(pages)} 个页面 → {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
