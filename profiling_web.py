"""Web side of Lead Profiling: the wizard page (onboarding.html) and its API. Every call is checked against Telegram's signature."""
import hashlib
import logging
import os
from pathlib import Path

from aiohttp import web

import profiling
import security
import tgauth

log = logging.getLogger("repellano.profiling.web")
_FALLBACK = ("<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'></head>"
             "<body style='font-family:sans-serif;text-align:center;padding:40px'><h2>Lead Profiling</h2><p>The page is being prepared. Please try again shortly.</p></body></html>")


def _load_html() -> str:
    try:
        return Path(__file__).with_name("onboarding.html").read_text(encoding="utf-8")
    except Exception:
        log.error("onboarding.html not found; showing the fallback page.")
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
        status, data = await call(user)
    except Exception:
        log.exception("onboarding api failed")
        return _json({"error": "busy"}, 503)
    return _json(data, status)


async def _body(request: web.Request) -> dict | None:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else None
    except Exception:
        return None


async def api_state(request):
    return await _run(request, profiling.api_state)


async def api_banks(request):
    return await _run(request, profiling.api_banks)


def _post(fn):
    async def handler(request: web.Request) -> web.Response:
        body = await _body(request)
        if body is None:
            return _json({"error": "bad request"}, 400)
        return await _run(request, lambda user: fn(user, body))
    return handler


import express

api_express = _post(express.api_activate)
api_gate1, api_gate2, api_gate3 = _post(profiling.api_gate1), _post(profiling.api_gate2), _post(profiling.api_gate3)


async def api_g_state(request):
    return await _run(request, lambda user: profiling.api_g_state(user, request.query.get("t", "")))


async def api_g_nin(request):
    body = await _body(request)
    if body is None:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda user: profiling.api_g_nin(user, str(body.get("t", "")), body.get("nin")))


async def api_g_attest(request):
    body = await _body(request)
    if body is None:
        return _json({"error": "bad request"}, 400)
    return await _run(request, lambda user: profiling.api_g_attest(user, str(body.get("t", "")), body.get("answer")))
