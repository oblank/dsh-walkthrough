#!/usr/bin/env python3
"""
把 src/*.md 构建成一个可直接放到 GitHub Pages 的静态站点（docs/）。

做四件事：
1. 链接重写：`../<repo 路径>` 指向上游 GitHub 的固定 commit；
   章内 `.md` 互链改成 `.html`。
2. Markdown → HTML（表格、围栏代码块、标题 id 锚点）。
3. 手机端适配：单列窄版、表格/代码可横向滚动、深浅色自适应、上一章/下一章导航、章内目录。
4. 去掉只对作者本机有意义的措辞。

只依赖 python-markdown：pip install markdown
"""

from __future__ import annotations

import html
import pathlib
import re
import shutil
import sys

import markdown

# ── 上游坐标（源码锚点都指向这里） ───────────────────────────────────────────
UPSTREAM = "deepseek-ai/deepseek-harness"
COMMIT = "da0d9842537f4ce472691d53ad9467eaa5a0b0a8"
BLOB = f"https://github.com/{UPSTREAM}/blob/{COMMIT}"
TREE = f"https://github.com/{UPSTREAM}/tree/{COMMIT}"

ROOT = pathlib.Path(__file__).parent
SRC = ROOT / "src"
OUT = ROOT / "docs"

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

# 仓库内常见路径前缀，用来区分「文件」和「目录」链接
LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")


def is_repo_link(target: str) -> bool:
    return target.startswith("../") and not target.startswith("../../")


def rewrite_repo_link(target: str) -> str:
    """`../packages/a/b/src/x.ts#L12` → 上游 blob URL；目录 → tree URL。"""
    path, _, frag = target[3:].partition("#")
    path = path.rstrip("/")
    looks_like_dir = not path or "." not in path.rsplit("/", 1)[-1]
    url = f"{TREE}/{path}" if looks_like_dir else f"{BLOB}/{path}"
    return f"{url}#{frag}" if frag else url


def rewrite_chapter_link(target: str) -> str:
    """`01-repo-map.md#x` → `01-repo-map.html#x`；`README.md` → `index.html`。"""
    path, _, frag = target.partition("#")
    if path == "README.md":
        path = "index.html"
    elif path.endswith(".md"):
        path = path[:-3] + ".html"
    return f"{path}#{frag}" if frag else path


def rewrite_links(text: str) -> str:
    """按行处理，跳过围栏代码块（里面的示例链接不能动）。"""
    lines = text.split("\n")
    in_fence = False
    out: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            out.append(line)
            continue
        if not in_fence:
            def sub(m: re.Match[str]) -> str:
                label, target = m.group(1), m.group(2)
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    return m.group(0)
                if is_repo_link(target):
                    return f"[{label}]({rewrite_repo_link(target)})"
                return f"[{label}]({rewrite_chapter_link(target)})"

            line = LINK_RE.sub(sub, line)
        out.append(line)
    return "\n".join(out)


def sanitize(text: str) -> str:
    for old, new in SANITIZE:
        text = text.replace(old, new)
    return text


CHAPTER_RE = re.compile(r"^(\d{2}-[\w-]+)\.md$")


def chapter_order() -> list[tuple[str, str]]:
    """[(slug, 标题), ...]，按文件名排序；index 在最前。"""
    items: list[tuple[str, str]] = []
    readme = SRC / "README.md"
    items.append(("index", first_h1(readme.read_text(encoding="utf-8"))))
    for path in sorted(SRC.glob("*.md")):
        if path.name == "README.md":
            continue
        m = CHAPTER_RE.match(path.name)
        if not m:
            continue
        items.append((m.group(1), first_h1(path.read_text(encoding="utf-8"))))
    return items


def first_h1(text: str) -> str:
    for line in text.split("\n"):
        if line.startswith("# "):
            return line[2:].strip()
    return "（无标题）"


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{title}</title>
<link rel="icon" href="favicon.svg" type="image/svg+xml">
<meta name="description" content="DeepSeek Harness 源码逐章解读：19 章中文深读笔记，含 file:line 源码锚点、数据流与定制指引。">
<meta name="theme-color" content="#0969da">
<link rel="stylesheet" href="style.css">
</head>
<body>
<header class="topbar">
  <a class="home" href="index.html">目录</a>
  <span class="crumb">{title}</span>
</header>
<main>
{nav_prev}
<article>
{body}
</article>
{toc}
{nav_next}
</main>
<footer>
  <p>DeepSeek Harness 源码逐章解读 · 源码锚点指向
     <a href="{blob}"><code>{short_commit}</code></a>。
     上游项目 <a href="https://github.com/{upstream}">deepseek-ai/deepseek-harness</a>（MIT）。</p>
</footer>
</body>
</html>
"""


def build_toc(body: str) -> str:
    """从渲染后的 H2 生成章内目录（移动端很长，需要）。"""
    heads = re.findall(r'<h2 id="([^"]+)">(.*?)</h2>', body)
    if len(heads) < 3:
        return ""
    items = []
    for hid, raw in heads:
        label = re.sub(r"<[^>]+>", "", raw).strip()
        items.append(f'<li><a href="#{hid}">{html.escape(label)}</a></li>')
    return (
        '<nav class="toc"><details open><summary>本章目录</summary><ol>'
        + "".join(items)
        + "</ol></details></nav>"
    )


def nav_html(order: list[tuple[str, str]], index: int, direction: int) -> str:
    j = index + direction
    if not 0 <= j < len(order):
        return ""
    slug, title = order[j]
    arrow = "← 上一章" if direction < 0 else "下一章 →"
    cls = "nav nav-prev" if direction < 0 else "nav nav-next"
    short = title if len(title) <= 34 else title[:33] + "…"
    return f'<div class="{cls}"><a href="{slug}.html"><span>{arrow}</span>{html.escape(short)}</a></div>'


def github_slugify(value: str, separator: str) -> str:
    """GitHub 风格的标题锚点：保留 Unicode 字母（含中文），去掉标点。

    python-markdown 默认的 slugify 会剥掉全部非 ASCII 字符，
    于是 `19.2 写自己的 bundle` 变成 `192-bundle`——既和源码里
    手写的锚点不一致，也和 GitHub 自己的渲染结果不一致。
    """
    value = re.sub(r"[^\w\- ]", "", value).strip().lower()
    return re.sub(r"[\s]+", separator, value)


def main() -> int:
    order = chapter_order()
    slug_to_index = {slug: i for i, (slug, _) in enumerate(order)}

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "toc", "sane_lists", "attr_list"],
        extension_configs={
            "toc": {"permalink": False, "toc_depth": "2-3", "slugify": github_slugify}
        },
    )

    written: list[str] = []
    for slug, title in order:
        src = SRC / ("README.md" if slug == "index" else f"{slug}.md")
        text = rewrite_links(sanitize(src.read_text(encoding="utf-8")))

        md.reset()
        body = md.convert(text)
        idx = slug_to_index[slug]

        page = PAGE.format(
            title=html.escape(title),
            body=body,
            toc=build_toc(body),
            nav_prev=nav_html(order, idx, -1),
            nav_next=nav_html(order, idx, +1),
            blob=f"{BLOB}",
            tree=TREE,
            short_commit=COMMIT[:10],
            upstream=UPSTREAM,
        )
        (OUT / f"{slug}.html").write_text(page, encoding="utf-8")
        written.append(f"{slug}.html")

    # GitHub Pages 默认走 Jekyll，_.nojekyll_ 让它原样发布
    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    (OUT / "style.css").write_text(STYLE, encoding="utf-8")
    shutil.copyfile(ROOT / "favicon.svg", OUT / "favicon.svg")

    print(f"生成 {len(written)} 个页面 → {OUT}")
    for name in written:
        print("  ", name)
    return 0


STYLE = """
:root {
  --fg: #1f2328; --bg: #ffffff; --muted: #59636e; --line: #d1d9e0;
  --code-bg: #f6f8fa; --accent: #0969da; --maxw: 760px;
}
@media (prefers-color-scheme: dark) {
  :root {
    --fg: #e6edf3; --bg: #0d1117; --muted: #9198a1; --line: #30363d;
    --code-bg: #161b22; --accent: #4493f8;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 16px/1.75 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
        "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  word-wrap: break-word;
}
main, footer { max-width: var(--maxw); margin: 0 auto; padding: 0 18px; }
.topbar {
  position: sticky; top: 0; z-index: 10;
  display: flex; gap: 10px; align-items: baseline;
  max-width: var(--maxw); margin: 0 auto; padding: 10px 18px;
  background: color-mix(in srgb, var(--bg) 88%, transparent);
  backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--line);
  font-size: 14px;
}
.topbar .home { color: var(--accent); text-decoration: none; font-weight: 600; white-space: nowrap; }
.topbar .crumb { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
article { padding: 8px 0 24px; }
h1, h2, h3, h4, h5 { line-height: 1.35; margin: 1.6em 0 .6em; }
h1 { font-size: 1.65em; margin-top: .8em; padding-bottom: .3em; border-bottom: 1px solid var(--line); }
h2 { font-size: 1.3em;  padding-bottom: .25em; border-bottom: 1px solid var(--line); }
h3 { font-size: 1.1em; }
h4, h5 { font-size: 1em; }
a { color: var(--accent); }
code {
  background: var(--code-bg); padding: .15em .35em; border-radius: 4px;
  font: .87em/1.5 ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
}
pre {
  background: var(--code-bg); border: 1px solid var(--line); border-radius: 8px;
  padding: 12px 14px; overflow-x: auto; -webkit-overflow-scrolling: touch;
}
pre code { background: none; padding: 0; font-size: .85em; }
blockquote {
  margin: 1em 0; padding: .2em 0 .2em 14px;
  border-left: 3px solid var(--line); color: var(--muted);
}
/* 表格是横向滚动的容器，手机上不会撑破页面 */
table { display: block; width: max-content; max-width: 100%; overflow-x: auto;
        border-collapse: collapse; margin: 1em 0; font-size: .92em; }
th, td { border: 1px solid var(--line); padding: 6px 10px; text-align: left; vertical-align: top; }
th { background: var(--code-bg); white-space: nowrap; }
img { max-width: 100%; height: auto; }
hr { border: 0; border-top: 1px solid var(--line); margin: 2em 0; }
ul, ol { padding-left: 1.4em; }
li { margin: .25em 0; }
.toc {
  margin: 0 0 8px; padding: 10px 14px; border: 1px solid var(--line);
  border-radius: 8px; background: var(--code-bg); font-size: .92em;
}
.toc summary { cursor: pointer; font-weight: 600; }
.toc ol { margin: .6em 0 0; padding-left: 1.3em; }
.toc a { text-decoration: none; }
.nav { margin: 18px 0; }
.nav a {
  display: flex; gap: 10px; align-items: baseline;
  padding: 12px 14px; border: 1px solid var(--line); border-radius: 8px;
  text-decoration: none; color: var(--fg);
}
.nav a span { color: var(--muted); font-size: .85em; white-space: nowrap; }
.nav-next a { justify-content: flex-end; text-align: right; }
footer { padding: 24px 18px 40px; color: var(--muted); font-size: .85em;
         border-top: 1px solid var(--line); }
footer p { margin: 0; }
"""

if __name__ == "__main__":
    sys.exit(main())
