#!/usr/bin/env python3
"""Build the site into _site/.

Needs Python 3.12 or newer and nothing else.

    python3 build.py                 build into _site/
    python3 build.py --serve         build, preview at http://localhost:8000, rebuild on save
    python3 build.py --base-url URL  override base_url from site.toml (the deploy workflow does this)
"""

import argparse
import datetime as dt
import html
import http.server
import math
import re
import shutil
import sys
import threading
import time
import tomllib
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "_site"


def esc(s):
    return html.escape(str(s), quote=True)


def slugify(s):
    s = re.sub(r"<[^>]+>", "", s).lower()
    s = re.sub(r"[^\w\s-]", "", s)
    return re.sub(r"[\s_]+", "-", s).strip("-")


# ---------------------------------------------------------------------------
# Markdown
# A small converter for the parts of Markdown people use in blog posts:
# headings, paragraphs, lists, links, images, emphasis, code, quotes, tables,
# rules, and raw HTML. It isn't a full CommonMark implementation.
# ---------------------------------------------------------------------------

LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+")
FENCE_RE = re.compile(r"^\s*(```|~~~)\s*([\w+-]*)")
HTML_BLOCK_RE = re.compile(r"^\s*<(/?)(div|figure|iframe|table|p|details|summary|section|video|audio|img|aside|blockquote|pre|ul|ol|dl|h[1-6]|hr|script|style|!--)\b", re.I)
TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


class Markdown:
    def __init__(self, link):
        self.link = link  # maps a URL written in Markdown to the one on the page

    def __call__(self, text):
        return self.blocks(text.replace("\r\n", "\n").split("\n"))

    # --- blocks ------------------------------------------------------------
    def blocks(self, lines):
        out, i, n = [], 0, len(lines)
        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue

            m = FENCE_RE.match(line)
            if m:
                fence, lang, code = m.group(1), m.group(2), []
                i += 1
                while i < n and not lines[i].strip().startswith(fence):
                    code.append(lines[i])
                    i += 1
                i += 1
                cls = f' class="language-{esc(lang)}"' if lang else ""
                out.append(f"<pre><code{cls}>{esc(chr(10).join(code))}</code></pre>")
                continue

            m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
            if m:
                level, text = len(m.group(1)), self.inline(m.group(2))
                out.append(f'<h{level} id="{slugify(text)}">{text}</h{level}>')
                i += 1
                continue

            if re.match(r"^\s*([-*_])(\s*\1){2,}\s*$", line):
                out.append("<hr>")
                i += 1
                continue

            if HTML_BLOCK_RE.match(line):
                block = []
                while i < n and lines[i].strip():
                    block.append(lines[i])
                    i += 1
                out.append("\n".join(block))
                continue

            if line.lstrip().startswith(">"):
                quote = []
                while i < n and lines[i].lstrip().startswith(">"):
                    quote.append(re.sub(r"^\s*>\s?", "", lines[i]))
                    i += 1
                out.append(f"<blockquote>\n{self.blocks(quote)}\n</blockquote>")
                continue

            if "|" in line and i + 1 < n and TABLE_SEP_RE.match(lines[i + 1]):
                rows = [line]
                align = [self._align(c) for c in self._cells(lines[i + 1])]
                i += 2
                while i < n and "|" in lines[i] and lines[i].strip():
                    rows.append(lines[i])
                    i += 1
                out.append(self.table(rows, align))
                continue

            if LIST_RE.match(line):
                block = [line]
                i += 1
                while i < n:
                    nxt = lines[i]
                    if not nxt.strip():
                        # A blank line ends the list unless the list continues after it.
                        if i + 1 < n and (LIST_RE.match(lines[i + 1]) or lines[i + 1].startswith(("  ", "\t"))):
                            block.append(nxt)
                            i += 1
                            continue
                        break
                    if LIST_RE.match(nxt) or nxt.startswith(("  ", "\t")) or not self._starts_block(nxt):
                        block.append(nxt)
                        i += 1
                        continue
                    break
                out.append(self.list(block))
                continue

            para = []
            while i < n and lines[i].strip() and not (para and self._starts_block(lines[i])):
                para.append(lines[i].strip())
                i += 1
            out.append(self.paragraph(" ".join(para)))
        return "\n".join(out)

    def _starts_block(self, line):
        return bool(
            FENCE_RE.match(line) or re.match(r"^#{1,6}\s", line) or LIST_RE.match(line)
            or line.lstrip().startswith(">") or HTML_BLOCK_RE.match(line)
        )

    def paragraph(self, text):
        m = re.fullmatch(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)', text)
        if m:  # an image on its own line becomes a figure
            alt, src, title = m.groups()
            cap = f"<figcaption>{self.inline(title)}</figcaption>" if title else ""
            return f'<figure><img src="{esc(self.link(src))}" alt="{esc(alt)}" loading="lazy">{cap}</figure>'
        return f"<p>{self.inline(text)}</p>"

    def list(self, lines):
        first = LIST_RE.match(lines[0])
        base = len(first.group(1))
        tag = "ol" if first.group(2)[0].isdigit() else "ul"
        start = ""
        if tag == "ol" and int(first.group(2)[:-1]) != 1:
            start = f' start="{int(first.group(2)[:-1])}"'
        items = []
        for line in lines:
            m = LIST_RE.match(line)
            if m and len(m.group(1)) <= base + 1:
                items.append([line[m.end():]])
            elif items:
                items[-1].append(line[min(len(line) - len(line.lstrip()), base + 4):] if line.strip() else "")
        html_items = []
        for item in items:
            loose = "" in item[:-1]
            text, rest = [item[0]], []
            for j, l in enumerate(item[1:], 1):
                if LIST_RE.match(l) or not l.strip():
                    rest = item[j:]
                    break
                text.append(l.strip())
            body = self.inline(" ".join(text))
            if loose:
                body = f"<p>{body}</p>"
            if any(r.strip() for r in rest):
                body += "\n" + self.blocks(rest)
            html_items.append(f"<li>{body}</li>")
        return f"<{tag}{start}>\n" + "\n".join(html_items) + f"\n</{tag}>"

    def _cells(self, row):
        row = row.strip().strip("|")
        return [c.strip() for c in re.split(r"(?<!\\)\|", row)]

    def _align(self, cell):
        if cell.startswith(":") and cell.endswith(":"):
            return "center"
        if cell.endswith(":"):
            return "right"
        return ""

    def table(self, rows, align):
        def row(cells, tag):
            out = []
            for k, c in enumerate(cells):
                a = align[k] if k < len(align) else ""
                style = f' style="text-align:{a}"' if a else ""
                out.append(f"<{tag}{style}>{self.inline(c)}</{tag}>")
            return "<tr>" + "".join(out) + "</tr>"
        head = row(self._cells(rows[0]), "th")
        body = "\n".join(row(self._cells(r), "td") for r in rows[1:])
        return f"<table>\n<thead>{head}</thead>\n<tbody>\n{body}\n</tbody>\n</table>"

    # --- inline ------------------------------------------------------------
    def inline(self, s):
        stash = []

        def keep(h):
            stash.append(h)
            return f"\x00{len(stash) - 1}\x00"

        s = re.sub(r"(`+)(.+?)\1", lambda m: keep(f"<code>{esc(m.group(2).strip())}</code>"), s)
        s = re.sub(r"<(https?://[^>\s]+)>", lambda m: keep(f'<a href="{esc(m.group(1))}">{esc(m.group(1))}</a>'), s)
        s = re.sub(r"</?[a-zA-Z][^<>]*>|<!--.*?-->", lambda m: keep(m.group(0)), s)
        s = html.escape(s, quote=False)
        s = re.sub(r"&amp;(#?\w+;)", r"&\1", s)  # leave existing entities alone

        def img(m):
            alt, src, title = m.groups()
            t = f' title="{title}"' if title else ""
            return keep(f'<img src="{esc(self.link(html.unescape(src)))}" alt="{alt}"{t} loading="lazy">')

        def link(m):
            text, href, title = m.groups()
            t = f' title="{title}"' if title else ""
            return keep(f'<a href="{esc(self.link(html.unescape(href)))}"{t}>') + text + keep("</a>")

        s = re.sub(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)', img, s)
        s = re.sub(r'\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)', link, s)
        s = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", s)
        s = re.sub(r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)", r"<em>\1</em>", s)
        s = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<del>\1</del>", s)
        for _ in range(3):
            s = re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], s)
        return s


def plain(html_text):
    # Block-level tags become spaces; inline tags (code, em, a) just disappear.
    text = re.sub(r"</?(p|h[1-6]|li|ul|ol|pre|blockquote|figure|figcaption|table|tr|td|th|div|br)\b[^>]*>", " ", html_text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def truncate(text, n):
    if len(text) <= n:
        return text
    return text[:n].rsplit(" ", 1)[0].rstrip(",.;:") + " …"


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------

def front_matter(text):
    """Split a file into (metadata, body). Handles the simple YAML posts use."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    meta, key = {}, None
    for line in text[3:end].strip().split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^\s+-\s+(.*)$", line)
        if m and key:
            meta.setdefault(key, [])
            if not isinstance(meta[key], list):
                meta[key] = []
            meta[key].append(m.group(1).strip().strip("\"'"))
            continue
        if line.startswith((" ", "\t")):
            continue  # nested settings we don't use
        k, _, v = line.partition(":")
        key, v = k.strip(), v.strip()
        if v.startswith("[") and v.endswith("]"):
            meta[key] = [x.strip().strip("\"'") for x in v[1:-1].split(",") if x.strip()]
        elif v.lower() in ("true", "false"):
            meta[key] = v.lower() == "true"
        elif v:
            meta[key] = v.strip("\"'")
    return meta, text[end + 4:].lstrip("\n")


def parse_date(value, fallback=None):
    if isinstance(value, (dt.date, dt.datetime)):
        return value if isinstance(value, dt.date) else value.date()
    for s in (value, fallback):
        if s:
            m = re.match(r"(\d{4}-\d{2}-\d{2})", str(s))
            if m:
                return dt.date.fromisoformat(m.group(1))
    return dt.date.today()


class Site:
    def __init__(self, base_url=None):
        with open(ROOT / "site.toml", "rb") as fh:
            self.cfg = tomllib.load(fh)
        base = (base_url or self.cfg.get("base_url") or "/").strip()
        if not base.endswith("/"):
            base += "/"
        self.base_url = base
        self.base_path = urlparse(base).path or "/"
        self.md = Markdown(self.link)

    # URLs -----------------------------------------------------------------
    def url(self, path=""):
        """A path on this site, e.g. url('post/') -> /repo/post/ on GitHub Pages."""
        if re.match(r"^[a-z][a-z0-9+.-]*:|^//|^#", path):
            return path
        return self.base_path + path.lstrip("/")

    def abs_url(self, path=""):
        if re.match(r"^[a-z][a-z0-9+.-]*:", path):
            return path
        origin = urlparse(self.base_url)
        return f"{origin.scheme}://{origin.netloc}{self.url(path)}" if origin.netloc else self.url(path)

    def link(self, href):
        # Root-relative links in Markdown ("/projects/") get the base path added.
        if href.startswith("/") and not href.startswith("//"):
            return self.url(href)
        return href

    # Content --------------------------------------------------------------
    def load(self):
        today = dt.date.today()
        future = self.cfg.get("build_future", True)
        self.posts = []
        for path in sorted((ROOT / "posts").glob("*")):
            if path.is_dir():
                src = path / "index.md"
                if not src.exists():
                    continue
                slug, bundle = path.name, path
            elif path.suffix == ".md":
                src, slug, bundle = path, path.stem, None
            else:
                continue
            meta, body = front_matter(src.read_text(encoding="utf-8"))
            if meta.get("draft"):
                continue
            date = parse_date(meta.get("date"), slug)
            if date > today and not future:
                continue
            content = self.md(body)
            words = len(plain(content).split())
            summary = meta.get("summary") or plain(self.md(body.split("\n\n", 1)[0])) or plain(content)
            self.posts.append(dict(
                title=meta.get("title", slug), slug=meta.get("slug", slug), date=date,
                tags=meta.get("tags", []) or [], content=content, summary=summary,
                minutes=max(1, math.ceil(words / 213)), math=meta.get("math", False),
                cover=meta.get("cover"), bundle=bundle,
                has_code="<pre><code" in content,
            ))
        self.posts.sort(key=lambda p: (p["date"], p["slug"]), reverse=True)

        self.pages = []
        for src in sorted((ROOT / "pages").glob("*.md")):
            meta, body = front_matter(src.read_text(encoding="utf-8"))
            if meta.get("draft"):
                continue
            self.pages.append(dict(title=meta.get("title", src.stem.title()), slug=src.stem,
                                   lede=meta.get("lede"), content=self.md(body)))

        self.tags = {}
        for p in self.posts:
            for t in p["tags"]:
                self.tags.setdefault(t, []).append(p)

    # Layout ---------------------------------------------------------------
    def head(self, title, desc, path, image=None, kind="website", extra=""):
        c = self.cfg
        image = image or c.get("share_image")
        tags = [
            '<meta charset="utf-8">',
            f"<title>{esc(title)}</title>",
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f'<meta name="author" content="{esc(c.get("author", c["title"]))}">',
            f'<meta name="description" content="{esc(desc)}">',
            '<meta name="color-scheme" content="light">',
            '<meta name="theme-color" content="#fbfaf7">',
            f'<link rel="canonical" href="{esc(self.abs_url(path))}">',
            f'<link rel="alternate" type="application/rss+xml" href="{esc(self.abs_url("index.xml"))}" title="{esc(c["title"])}">',
            f'<meta property="og:type" content="{kind}">',
            f'<meta property="og:site_name" content="{esc(c["title"])}">',
            f'<meta property="og:title" content="{esc(title)}">',
            f'<meta property="og:description" content="{esc(desc)}">',
            f'<meta property="og:url" content="{esc(self.abs_url(path))}">',
        ]
        if image:
            tags.append(f'<meta property="og:image" content="{esc(self.abs_url(image))}">')
            tags.append('<meta name="twitter:card" content="summary_large_image">')
        if c.get("google_site_verification"):
            tags.append(f'<meta name="google-site-verification" content="{esc(c["google_site_verification"])}">')
        if c.get("favicon"):
            tags.append(f'<link rel="icon" href="{esc(self.url(c["favicon"]))}">')
        tags += [
            '<script>try{var t=localStorage.getItem("theme");if(t)document.documentElement.dataset.theme=t}catch(e){}</script>',
            '<link rel="preconnect" href="https://fonts.googleapis.com">',
            '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>',
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Merriweather:ital,wght@0,400;0,700;1,400&amp;family=Nunito+Sans:ital,wght@0,400;0,600;0,700;1,400&amp;family=JetBrains+Mono:wght@400;500&amp;display=swap">',
            f'<link rel="stylesheet" href="{self.url("css/main.css")}">',
        ]
        return "\n  ".join(tags) + extra

    def header(self, section):
        items = []
        for m in self.cfg.get("menu", []):
            active = m.get("section") == section if section else False
            cur = ' aria-current="page"' if active else ""
            items.append(f'<li><a href="{esc(self.url(m["url"]))}"{cur}>{esc(m["name"])}</a></li>')
        home_cur = ' aria-current="page"' if section == "home" else ""
        return f"""<header class="site-header">
  <div class="wrap header-inner">
    <a class="brand" href="{self.url()}"{home_cur}>{esc(self.cfg.get("brand", self.cfg["title"]))}</a>
    <nav class="site-nav" aria-label="Main">
      <ul>
        {chr(10).join("        " + x for x in items).strip()}
      </ul>
    </nav>
    <button class="theme-toggle" type="button" aria-label="Toggle dark mode" title="Toggle dark mode">
      <svg class="icon-moon" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
      <svg class="icon-sun" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4.5"/><path d="M12 1.5v2.5M12 20v2.5M4.22 4.22l1.77 1.77M18.01 18.01l1.77 1.77M1.5 12H4M20 12h2.5M4.22 19.78l1.77-1.77M18.01 5.99l1.77-1.77"/></svg>
    </button>
  </div>
</header>"""

    def footer(self, post=None):
        c = self.cfg
        year = dt.date.today().year
        start = c.get("copyright_start")
        years = f"{start}–{year}" if start and int(start) < year else str(year)
        links = [f'<li><a href="{esc(s["url"])}"{" rel=\"me noopener\"" if s["url"].startswith("http") else ""}>{esc(s["name"])}</a></li>'
                 for s in c.get("social", [])]
        links.append(f'<li><a href="{self.url("index.xml")}">RSS</a></li>')
        scripts = []
        if post and post["has_code"]:
            scripts.append('<script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js"></script>\n<script>hljs.highlightAll();</script>')
        if post and post["math"]:
            scripts.append("<script>window.MathJax = { tex: { inlineMath: [['$', '$'], ['\\\\(', '\\\\)']] } };</script>\n"
                           '<script async src="https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-chtml.js"></script>')
        scripts.append(f'<script src="{self.url("js/site.js")}" defer></script>')
        if c.get("cloudflare_token"):
            scripts.append(f'<script defer src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon=\'{{"token": "{esc(c["cloudflare_token"])}"}}\'></script>')
        return f"""<footer class="site-footer">
  <div class="wrap footer-inner">
    <p>© {years} {esc(c.get("author", c["title"]))}</p>
    <ul class="footer-links">
      {chr(10).join("      " + x for x in links).strip()}
    </ul>
  </div>
</footer>
{chr(10).join(scripts)}"""

    def page(self, path, title, body, desc=None, section=None, post=None, kind="website", image=None, body_class=""):
        c = self.cfg
        full_title = c["title"] if title is None else f"{title} · {c['title']}"
        cls = f' class="{body_class}"' if body_class else ""
        doc = f"""<!DOCTYPE html>
<html lang="{esc(c.get("language", "en"))}">
<head>
  {self.head(full_title, desc or c.get("description", ""), path, image, kind)}
</head>
<body{cls}>
  <a class="skip-link" href="#content">Skip to content</a>
  {self.header(section)}
  <main id="content">
{body}
  </main>
  {self.footer(post)}
</body>
</html>
"""
        target = OUT / path / "index.html" if not path.endswith(".html") else OUT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(doc, encoding="utf-8")
        self.sitemap.append(path)

    # Pieces ---------------------------------------------------------------
    def post_item(self, p):
        return f"""<li class="post-item">
  <a class="post-link" href="{self.url(f'post/{p["slug"]}/')}">
    <time datetime="{p["date"].isoformat()}">{f'{p["date"]:%b} {p["date"].day}, {p["date"].year}'}</time>
    <span class="post-item-title">{esc(p["title"])}</span>
    <span class="post-item-summary">{esc(truncate(p["summary"], 180))}</span>
  </a>
</li>"""

    def project_cards(self, limit=None):
        cards = []
        for pr in self.cfg.get("projects", [])[:limit]:
            links = pr.get("links", [])
            main = self.url(links[0]["url"]) if links else "#"
            tags = "".join(f"<li>{esc(t)}</li>" for t in pr.get("tags", []))
            ls = "".join(f'<a href="{esc(self.url(l["url"]))}">{esc(l["label"])}</a>' for l in links)
            cards.append(f"""<li class="project-card">
    <p class="project-kind">{esc(pr.get("kind", ""))}</p>
    <h3><a href="{esc(main)}">{esc(pr["name"])}</a></h3>
    <p class="project-summary">{esc(pr.get("summary", ""))}</p>
    <ul class="project-tags">{tags}</ul>
    <p class="project-links">{ls}</p>
  </li>""")
        return '<ul class="project-grid">\n  ' + "\n  ".join(cards) + "\n</ul>"

    # Pages ----------------------------------------------------------------
    def build_home(self):
        c = self.cfg
        avatar = f'<img class="hero-avatar" src="{esc(self.url(c["avatar"]))}" alt="" width="88" height="88">' if c.get("avatar") else ""
        focus = "".join(f"<li>{esc(f)}</li>" for f in c.get("focus", []))
        buttons = "\n    ".join(
            f'<a class="button{" button-primary" if b.get("primary") else ""}" href="{esc(self.url(b["url"]))}">{esc(b["label"])}</a>'
            for b in c.get("buttons", []))
        posts = "".join(self.post_item(p) for p in self.posts[: c.get("posts_on_home", 4)])
        body = f"""<section class="wrap hero">
  {avatar}
  <h1 class="hero-title">{esc(c["title"])}</h1>
  <p class="hero-role">{esc(c.get("role", ""))}</p>
  <div class="hero-intro">{self.md(c.get("intro", ""))}</div>
  <ul class="focus-list" aria-label="Focus areas">{focus}</ul>
  <p class="hero-actions">
    {buttons}
  </p>
</section>

<section class="wrap block">
  <header class="section-head">
    <h2>Projects</h2>
    <a href="{self.url("projects/")}">All projects →</a>
  </header>
  {self.project_cards(c.get("projects_on_home", 4))}
</section>

<section class="wrap block">
  <header class="section-head">
    <h2>Writing</h2>
    <a href="{self.url("post/")}">All posts →</a>
  </header>
  <ul class="post-list">
    {posts}
  </ul>
</section>"""
        self.page("", None, body, section="home")

    def build_writing(self):
        size = self.cfg.get("pager_size", 10)
        chunks = [self.posts[i:i + size] for i in range(0, len(self.posts), size)] or [[]]
        lede = self.cfg.get("writing_lede", "")
        for n, chunk in enumerate(chunks, 1):
            path = "post/" if n == 1 else f"post/page/{n}/"
            items = "\n".join(self.post_item(p) for p in chunk) or "<li>Nothing here yet.</li>"
            pager = ""
            if len(chunks) > 1:
                prev = f'<a href="{self.url("post/" if n == 2 else f"post/page/{n - 1}/")}">← Newer</a>' if n > 1 else ""
                nxt = f'<a class="pager-next" href="{self.url(f"post/page/{n + 1}/")}">Older →</a>' if n < len(chunks) else ""
                pager = f'<nav class="pager" aria-label="Pagination">{prev}{nxt}</nav>'
            body = f"""<div class="wrap block">
  <header class="page-head">
    <h1>Writing</h1>
    {f'<p class="page-lede">{esc(lede)}</p>' if lede else ""}
  </header>
  <ul class="post-list">
{items}
  </ul>
  {pager}
</div>"""
            self.page(path, "Writing", body, section="writing")

    def build_posts(self):
        for i, p in enumerate(self.posts):
            newer = self.posts[i - 1] if i > 0 else None
            older = self.posts[i + 1] if i + 1 < len(self.posts) else None
            tags = "".join(f'<li><a href="{self.url(f"tags/{slugify(t)}/")}">{esc(t)}</a></li>' for t in p["tags"])
            nav = ""
            if newer:
                nav += f'<a class="post-nav-prev" href="{self.url(f"post/{newer["slug"]}/")}"><span>Newer</span>{esc(newer["title"])}</a>'
            if older:
                nav += f'<a class="post-nav-next" href="{self.url(f"post/{older["slug"]}/")}"><span>Older</span>{esc(older["title"])}</a>'
            body = f"""<article class="wrap narrow">
  <header class="page-head">
    <p class="eyebrow"><a href="{self.url("post/")}">Writing</a></p>
    <h1>{esc(p["title"])}</h1>
    <p class="post-meta">
      <time datetime="{p["date"].isoformat()}">{f'{p["date"]:%B} {p["date"].day}, {p["date"].year}'}</time>
      <span aria-hidden="true">·</span> {p["minutes"]} min read
    </p>
  </header>

  <div class="prose">
{p["content"]}
  </div>

  <footer class="post-footer">
    {f'<ul class="tag-list" aria-label="Tags">{tags}</ul>' if tags else ""}
    <nav class="post-nav" aria-label="More posts">{nav}</nav>
  </footer>
</article>"""
            path = f"post/{p['slug']}/"
            image = f"{path}{p['cover']}" if p["cover"] and not p["cover"].startswith(("/", "http")) else p["cover"]
            self.page(path, p["title"], body, desc=truncate(p["summary"], 300), section="writing", post=p, kind="article", image=image)
            if p["bundle"]:  # copy images and other files that sit next to the post
                for f in p["bundle"].rglob("*"):
                    if f.is_file() and f.name != "index.md":
                        dest = OUT / path / f.relative_to(p["bundle"])
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, dest)

    def build_tags(self):
        if not self.tags:
            return
        items = "".join(
            f'<li><a href="{self.url(f"tags/{slugify(t)}/")}">{esc(t)} <span>{len(ps)}</span></a></li>'
            for t, ps in sorted(self.tags.items(), key=lambda kv: kv[0].lower()))
        self.page("tags/", "Tags", f"""<div class="wrap block">
  <header class="page-head"><h1>Tags</h1></header>
  <ul class="tag-list tag-list-large">{items}</ul>
</div>""", section="writing")
        for t, ps in self.tags.items():
            items = "\n".join(self.post_item(p) for p in ps)
            self.page(f"tags/{slugify(t)}/", t, f"""<div class="wrap block">
  <header class="page-head">
    <p class="eyebrow"><a href="{self.url("tags/")}">Tags</a></p>
    <h1>{esc(t)}</h1>
  </header>
  <ul class="post-list">
{items}
  </ul>
</div>""", section="writing")

    def build_projects(self):
        pp = self.cfg.get("projects_page", {})
        lede = f'<p class="page-lede">{esc(pp["lede"])}</p>' if pp.get("lede") else ""
        note = f'<div class="prose projects-note">{self.md(pp["note"])}</div>' if pp.get("note") else ""
        self.page("projects/", "Projects", f"""<div class="wrap block">
  <header class="page-head">
    <h1>Projects</h1>
    {lede}
  </header>
  {self.project_cards()}
  {note}
</div>""", section="projects")

    def build_pages(self):
        for pg in self.pages:
            lede = f'<p class="page-lede">{esc(pg["lede"])}</p>' if pg["lede"] else ""
            self.page(f'{pg["slug"]}/', pg["title"], f"""<article class="wrap narrow">
  <header class="page-head">
    <h1>{esc(pg["title"])}</h1>
    {lede}
  </header>
  <div class="prose">
{pg["content"]}
  </div>
</article>""", desc=truncate(plain(pg["content"]), 300), section=pg["slug"])

    def build_404(self):
        self.page("404.html", "Page not found", f"""<div class="wrap narrow not-found">
  <p class="eyebrow">404</p>
  <h1>That page doesn't exist.</h1>
  <p>It may have moved, or the link may be out of date.</p>
  <p><a class="button button-primary" href="{self.url()}">Go to the home page</a></p>
</div>""")
        self.sitemap.remove("404.html")

    def build_feeds(self):
        c = self.cfg
        items = []
        for p in self.posts[:20]:
            when = dt.datetime.combine(p["date"], dt.time(12), dt.timezone.utc)
            link = self.abs_url(f"post/{p['slug']}/")
            items.append(f"""    <item>
      <title>{esc(p["title"])}</title>
      <link>{link}</link>
      <pubDate>{format_datetime(when)}</pubDate>
      <guid>{link}</guid>
      <description>{esc(p["content"])}</description>
    </item>""")
        last = format_datetime(dt.datetime.combine(self.posts[0]["date"], dt.time(12), dt.timezone.utc)) if self.posts else ""
        (OUT / "index.xml").write_text(f"""<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{esc(c["title"])}</title>
    <link>{self.abs_url()}</link>
    <description>Recent writing from {esc(c["title"])}</description>
    <language>{esc(c.get("language", "en"))}</language>
    <lastBuildDate>{last}</lastBuildDate>
    <atom:link href="{self.abs_url("index.xml")}" rel="self" type="application/rss+xml" />
{chr(10).join(items)}
  </channel>
</rss>
""", encoding="utf-8")
        urls = "\n".join(f"  <url><loc>{esc(self.abs_url(p))}</loc></url>" for p in self.sitemap)
        (OUT / "sitemap.xml").write_text(f"""<?xml version="1.0" encoding="utf-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{urls}
</urlset>
""", encoding="utf-8")
        (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {self.abs_url('sitemap.xml')}\n", encoding="utf-8")

    def build(self):
        if OUT.exists():
            shutil.rmtree(OUT)
        shutil.copytree(ROOT / "static", OUT)
        (OUT / ".nojekyll").touch()
        self.sitemap = []
        self.load()
        self.build_home()
        self.build_writing()
        self.build_posts()
        self.build_tags()
        self.build_projects()
        self.build_pages()
        self.build_404()
        self.build_feeds()
        return len(self.posts), len(self.pages)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def build(base_url=None):
    t0 = time.time()
    posts, pages = Site(base_url).build()
    print(f"Built {posts} posts and {pages} pages into {OUT.name}/ in {time.time() - t0:.2f}s")


def watched_mtime():
    paths = [ROOT / "site.toml", ROOT / "build.py"]
    for folder in ("posts", "pages", "static"):
        paths += list((ROOT / folder).rglob("*"))
    return max((p.stat().st_mtime for p in paths if p.exists()), default=0)


def serve(port):
    base = f"http://localhost:{port}/"
    build(base)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(OUT), **kw)

        def send_error(self, code, message=None, explain=None):
            page = OUT / "404.html"
            if code == 404 and page.exists():
                body = page.read_bytes()
                self.send_response(404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                super().send_error(code, message, explain)

        def log_message(self, *args):
            pass

    def watch():
        last = watched_mtime()
        while True:
            time.sleep(0.5)
            now = watched_mtime()
            if now != last:
                last = now
                try:
                    build(base)
                except Exception as err:  # keep serving if a post has a typo
                    print(f"Build failed: {err}", file=sys.stderr)

    threading.Thread(target=watch, daemon=True).start()
    print(f"Serving at {base} (Ctrl+C to stop). Edits rebuild the site; refresh to see them.")
    with http.server.ThreadingHTTPServer(("", port), Handler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Build the site into _site/.")
    ap.add_argument("--serve", action="store_true", help="preview locally and rebuild on changes")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--base-url", help="full URL the site will live at, e.g. https://you.github.io/repo/")
    args = ap.parse_args()
    if sys.version_info < (3, 12):
        sys.exit("build.py needs Python 3.12 or newer.")
    serve(args.port) if args.serve else build(args.base_url)
