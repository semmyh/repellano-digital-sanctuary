"""Web side of the Terms and Conditions reader: the page and its small API. Every call is checked against Telegram's signature."""
import hashlib
import logging
import os
from pathlib import Path

from aiohttp import web

import terms
import tgauth

log = logging.getLogger("repellano.terms.web")

_FALLBACK = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'></head>"
    "<body style='font-family:sans-serif;text-align:center;padding:40px'><h2>Terms and Conditions</h2>"
    "<p>The reader is being prepared. Please try again shortly.</p></body></html>"
)


def _load_html() -> str:
    try:
        return Path(__file__).with_name("terms.html").read_text(encoding="utf-8")
    except Exception:
        log.error("terms.html not found next to terms_web.py; showing the fallback page.")
        return _FALLBACK


HTML = _load_html()
_ETAG = '"' + hashlib.sha1(HTML.encode("utf-8")).hexdigest()[:16] + '"'


def _json(data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def _member(request: web.Request):
    return tgauth.validate_init_data(request.headers.get("X-Telegram-Init-Data", ""), os.getenv("BOT_TOKEN", "").strip())


async def page(request: web.Request) -> web.Response:
    headers = {"ETag": _ETAG, "Cache-Control": "no-cache"}
    if request.headers.get("If-None-Match") == _ETAG:
        return web.Response(status=304, headers=headers)
    resp = web.Response(text=HTML, content_type="text/html", headers=headers)
    try:
        resp.enable_compression()
    except Exception:
        pass
    return resp


async def _run(request: web.Request, call):
    user = _member(request)
    if not user:
        return _json({"error": "unauthorized"}, 401)
    try:
        status, data = await call(user["id"])
    except Exception:
        log.exception("terms api failed")
        return _json({"error": "busy"}, 503)
    return _json(data, status)


async def api_state(request: web.Request) -> web.Response:
    return await _run(request, terms.api_state)


async def api_block(request: web.Request) -> web.Response:
    try:
        n = int(request.match_info["n"])
    except ValueError:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: terms.api_block(uid, n))


async def api_read(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: terms.api_read(uid, body))


async def api_sign(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    ip = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or (request.remote or "")
    ua = request.headers.get("User-Agent", "")
    return await _run(request, lambda uid: terms.api_sign(uid, body, ip, ua))


async def api_otp_send(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: terms.api_otp_send(uid, body))


async def api_otp_verify(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda uid: terms.api_otp_verify(uid, body))
