"""Minimal CHANGELOG.md → HTML for the public /changelog page.

Escape-first: every line is HTML-escaped before the small subset of Markdown
the changelog uses is applied (`##`/`###` headings, `-` lists, `**bold**`,
`[text](url)` links). Links only keep http(s)/mailto/relative targets;
anything else renders as plain text. No external dependency — the changelog
is repo-maintained, but escaping keeps the page safe regardless.
"""

from __future__ import annotations

import html
import re

_LINK_RE = re.compile(r"\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))*)\)")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")


def _safe_url(url: str) -> str | None:
    u = html.unescape(url).strip()
    if u.startswith(("https://", "http://", "/")) or u.startswith("mailto:"):
        return html.escape(u, quote=True)
    return None


def _inline(text: str) -> str:
    out = html.escape(text, quote=True)

    def _link(m: re.Match) -> str:
        safe = _safe_url(m.group(2))
        if safe is None:
            return m.group(1)
        return f'<a href="{safe}">{m.group(1)}</a>'

    out = _LINK_RE.sub(_link, out)
    return _BOLD_RE.sub(r"<strong>\1</strong>", out)


def render_changelog_html(md: str) -> str:
    lines = md.splitlines()
    # The template supplies its own <h1>; drop the markdown document title.
    if lines and lines[0].lstrip().startswith("# "):
        lines = lines[1:]
    out: list[str] = []
    in_list = False
    for raw in lines:
        line = raw.strip()
        if line.startswith("- "):
            if not in_list:
                out.append('<ul class="changelog-list">')
                in_list = True
            out.append(f"<li>{_inline(line[2:])}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if not line:
            continue
        m = _HEADING_RE.match(line)
        if m:
            level = min(len(m.group(1)), 4)
            cls = ' class="changelog-version"' if level == 2 else ""
            out.append(f"<h{level}{cls}>{_inline(m.group(2))}</h{level}>")
            continue
        out.append(f"<p>{_inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)