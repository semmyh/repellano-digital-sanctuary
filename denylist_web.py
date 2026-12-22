"""Web side of the GMD's admission denylist page. Every call is checked against Telegram's signature, and then against the GMD list."""
import hashlib
import logging
import os
from pathlib import Path

from aiohttp import web

import denylist
import security
import tgauth

log = logging.getLogger("repellano.denylist.web")
_FALLBACK = "<!DOCTYPE html><html><body style='font-family:sans-serif;text-align:center;padding:40px'><h2>Admission denylist</h2><p>The page is being prepared.</p></body></html>"


def _load_html() -> str:
    try:
        return Path(__file__).with_name("denylist.html").read_text(encoding="utf-8")
    except Exception:
        log.error("denylist.html not found; showing the fallback page.")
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
    user, why = security.authenticate(request)
    if not user:
        return _json({"error": why}, 401)
    try:
        status, data = await call(user["id"])
    except Exception:
        log.exception("denylist api failed")
        return _json({"error": "busy"}, 503)
    return _json(data, status)


async def api_banks(request: web.Request) -> web.Response:
    return await _run(request, denylist.api_banks)


async def api_review(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: denylist.api_review(uid, body))


async def api_list(request: web.Request) -> web.Response:
    return await _run(request, denylist.api_list)


async def api_add(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: denylist.api_add(uid, body))


async def api_invalidate(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: denylist.api_invalidate(uid, body))
