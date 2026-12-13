"""Web side of the Mutual Service Level Agreements reader. Every call is checked against Telegram's signature."""
import hashlib
import logging
import os
from pathlib import Path

from aiohttp import web

import msla
import tgauth

log = logging.getLogger("repellano.msla.web")
_FALLBACK = ("<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'></head>"
             "<body style='font-family:sans-serif;text-align:center;padding:40px'><h2>Service Level Agreements</h2><p>The page is being prepared. Please try again shortly.</p></body></html>")


def _load_html() -> str:
    try:
        return Path(__file__).with_name("msla.html").read_text(encoding="utf-8")
    except Exception:
        log.error("msla.html not found; showing the fallback page.")
        return _FALLBACK


HTML = _load_html()
_ETAG = '"' + hashlib.sha1(HTML.encode("utf-8")).hexdigest()[:16] + '"'


def _json(data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


async def page(request: web.Request) -> web.Response:
    headers = {"ETag": _ETAG, "Cache-Control": "no-cache"}
    if request.headers.get("If-None-Match") == _ETAG:
        return web.Response(status=304, headers=headers)
    return web.Response(text=HTML, content_type="text/html", headers=headers)


async def _run(request: web.Request, call):
    user = tgauth.validate_init_data(request.headers.get("X-Telegram-Init-Data", ""), os.getenv("BOT_TOKEN", "").strip())
    if not user:
        return _json({"error": "unauthorized"}, 401)
    try:
        status, data = await call(user["id"])
    except Exception:
        log.exception("msla api failed")
        return _json({"error": "busy"}, 503)
    return _json(data, status)


async def api_state(request: web.Request) -> web.Response:
    return await _run(request, msla.api_state)


async def api_read(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: msla.api_read(uid, body))


async def api_accept(request: web.Request) -> web.Response:
    return await _run(request, msla.api_accept)
