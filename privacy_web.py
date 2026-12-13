"""
The Privacy Policy page (/privacy).

How it works: download the Privacy Policy document as Markdown, save it as `privacy_policy.md` next to bot.py and redeploy.
The page shows that text in the same style as the other RDS pages. The Terms and Conditions reader links to it.
"""
import html
import logging
import re
from pathlib import Path

from aiohttp import web

log = logging.getLogger("repellano.privacy")
FILE = Path(__file__).with_name("privacy_policy.md")

_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#05201b"><title>Repellano Privacy Policy</title>
<style>
 body{margin:0;background:#05201b;color:#f3eee1;font:400 16.5px/1.65 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
 main{max-width:680px;margin:0 auto;padding:28px 22px 60px}
 h1{font:650 28px/1.2 Georgia,serif;margin:0 0 14px} h2{font:650 19px/1.3 Georgia,serif;color:#f5b94a;margin:30px 0 8px}
 p{margin:0 0 11px} b{font-weight:650} a{color:#f5b94a}
</style></head><body><main>%s</main></body></html>"""


def _inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    return re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", text)


def render(markdown: str) -> str:
    """A small, safe Markdown reader: headings, paragraphs (one per line), bold and italic. Everything else is shown as text."""
    out = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", line)
        if m:
            out.append(f"<h{'1' if len(m.group(1)) == 1 else '2'}>{_inline(m.group(2))}</h{'1' if len(m.group(1)) == 1 else '2'}>")
        elif re.match(r"^\*\*\d{1,2}\.\s.+\*\*$", line):              # a numbered section title in bold
            out.append(f"<h2>{_inline(line.strip('*'))}</h2>")
        else:
            out.append(f"<p>{_inline(line)}</p>")
    return _PAGE % "\n".join(out)


async def page(request: web.Request) -> web.Response:
    try:
        body = render(FILE.read_text(encoding="utf-8"))
    except OSError:
        log.error("privacy_policy.md not found next to bot.py")
        body = _PAGE % "<h1>Privacy Policy</h1><p>The Privacy Policy is being prepared. Please check again shortly.</p>"
    return web.Response(text=body, content_type="text/html", headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    h = render("# Title\n\nVersion 1.\n\n**1. Who we are**\n\n(a) An item with **bold** and *italic* and <script>alert(1)</script>.\n")
    assert "<h1>Title</h1>" in h and "<h2>1. Who we are</h2>" in h and "<b>bold</b>" in h and "<i>italic</i>" in h
    assert "<script>" not in h and "&lt;script&gt;" in h
    print("privacy_web self-check passed")
