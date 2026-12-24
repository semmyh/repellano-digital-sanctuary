"""
Hardening for the web side of the RDS (the Mini App pages and their API).

  1. Rate limits       per Telegram member and per address, stricter on the steps that cost money or guess secrets (NIN, selfie, codes).
  2. Browser headers   a Content-Security-Policy and the usual protective headers on every answer.
  3. Session lifetime  Telegram's signed data is accepted for 1 hour on the GMD pages, 4 hours on identity and money steps, and 24 hours elsewhere.
  4. Trusted address   the client address is read from the right end of X-Forwarded-For, where only our own proxy writes, never from the left, where a caller can write.
Everything is in memory and the service runs as one copy, so a restart simply clears the counters.
"""
import base64
import hashlib
import json
import logging
import os
import re
import time
from collections import deque
from importlib import metadata

from aiohttp import web

import tgauth

log = logging.getLogger("repellano.security")

# ---------------------------------------------------------------------------------------------
# Session lifetime
# ---------------------------------------------------------------------------------------------
GMD_SECONDS, SENSITIVE_SECONDS, DEFAULT_SECONDS = 3600, 4 * 3600, 24 * 3600
SENSITIVE_PREFIXES = ("/api/onboarding", "/api/terms/sign", "/api/terms/otp", "/api/msla/accept")


def max_age_for(path: str) -> int:
    if path.startswith(("/api/denylist", "/api/express")):
        return GMD_SECONDS
    if path.startswith(SENSITIVE_PREFIXES):
        return SENSITIVE_SECONDS
    return DEFAULT_SECONDS


def authenticate(request) -> tuple[dict | None, str]:
    """(Telegram user, "ok") or (None, "expired" | "unauthorized"). 'expired' means the signature is genuine but too old for this page."""
    token = os.getenv("BOT_TOKEN", "").strip()
    init = request.headers.get("X-Telegram-Init-Data", "")
    user = tgauth.validate_init_data(init, token, max_age_for(request.path))
    if user:
        return user, "ok"
    return None, ("expired" if tgauth.validate_init_data(init, token, 10 ** 9) else "unauthorized")


# ---------------------------------------------------------------------------------------------
# The trusted client address
# ---------------------------------------------------------------------------------------------
RECENT = deque(maxlen=5)


def client_ip(request) -> str:
    """TRUSTED_PROXY_HOPS (default 1) is how many proxies of ours stand in front of the bot. Each one appends the address it saw to the RIGHT of
    X-Forwarded-For, so the real client is that many places from the right. Anything a caller writes sits further left and is ignored."""
    try:
        hops = max(1, int(os.getenv("TRUSTED_PROXY_HOPS", "1") or 1))
    except ValueError:
        hops = 1
    chain = [x.strip() for x in request.headers.get("X-Forwarded-For", "").split(",") if x.strip()]
    ip = chain[-hops] if len(chain) >= hops else (request.remote or "")
    return ip[:100]


def recent_ips() -> list[tuple[str, str]]:
    return list(RECENT)


# ---------------------------------------------------------------------------------------------
# Rate limits
# ---------------------------------------------------------------------------------------------
class Limiter:
    MAX_KEYS = 50_000

    def __init__(self):
        self.h: dict[str, deque] = {}
        self.n = 0

    def allow(self, key: str, limit: int, window: float, now: float | None = None) -> tuple[bool, float]:
        now = time.monotonic() if now is None else now
        dq = self.h.get(key)
        if dq is None:
            if len(self.h) >= self.MAX_KEYS:
                self._prune(now, force=True)
            dq = self.h[key] = deque()
        while dq and now - dq[0] >= window:
            dq.popleft()
        if len(dq) >= limit:
            return False, window - (now - dq[0])
        dq.append(now)
        self.n += 1
        if self.n % 2000 == 0:
            self._prune(now)
        return True, 0.0

    def _prune(self, now: float, force: bool = False) -> None:
        for k in [k for k, dq in self.h.items() if not dq or now - dq[-1] > 3600]:
            del self.h[k]
        if force and len(self.h) >= self.MAX_KEYS:
            for k in list(self.h)[: self.MAX_KEYS // 2]:
                del self.h[k]


LIMITER = Limiter()
IP_API, UNAUTH, USER_API, PAGE_IP = (240, 60), (20, 60), (120, 60), (120, 60)        # (requests, seconds)
RULES = [   # (path starts with, method, requests, seconds): per member. Stricter where a call costs money or lets someone guess a secret.
    ("/api/onboarding/gate2", "POST", 6, 600),        # a NIN + selfie lookup is paid for by Korapay each time
    ("/api/onboarding/gate1", "POST", 10, 600),
    ("/api/onboarding/gate3", "POST", 10, 600),
    ("/api/onboarding/g/nin", "POST", 6, 600),
    ("/api/onboarding/g/attest", "POST", 10, 600),
    ("/api/terms/otp/send", "POST", 5, 3600),
    ("/api/terms/otp/verify", "POST", 10, 600),
    ("/api/terms/sign", "POST", 10, 600),
    ("/api/msla/accept", "POST", 10, 600),
    ("/api/denylist/", "POST", 20, 600),
    ("/api/express/submit", "POST", 10, 600),
    ("/api/onboarding/express", "POST", 8, 600),      # guessing a NIN or an account name is limited              # every change here also needs the GMD's code
]
_logged: dict[str, float] = {}


def _limited(wait: float, key: str, path: str):
    now = time.monotonic()
    if now - _logged.get(key, 0) > 60:                # one log line a minute per key, so an attack cannot flood the logs
        _logged[key] = now
        if len(_logged) > 5000:
            _logged.clear()
        log.warning("Rate limit hit: %s on %s", key.split(":", 1)[0] + ":" + key.split(":")[1][:20], path)
    secs = int(wait) + 1
    return web.json_response({"error": f"Too many requests. Please wait {secs} seconds and try again.", "retry_after": secs}, status=429,
                             headers={"Retry-After": str(secs), "Cache-Control": "no-store"})


def _uid(request) -> int | None:
    user = tgauth.validate_init_data(request.headers.get("X-Telegram-Init-Data", ""), os.getenv("BOT_TOKEN", "").strip(), 10 ** 9)
    return user["id"] if user else None


def _check_limits(request, ip: str):
    path, method = request.path, request.method
    if path in ("/", "/health"):                       # the uptime monitor pings these
        return None
    if path.startswith("/api/") or path == "/csp-report":
        ok, wait = LIMITER.allow(f"ip:{ip}", *IP_API)
        if not ok:
            return _limited(wait, f"ip:{ip}", path)
        uid = _uid(request)
        if uid is None:
            ok, wait = LIMITER.allow(f"anon:{ip}", *UNAUTH)
            return None if ok else _limited(wait, f"anon:{ip}", path)
        ok, wait = LIMITER.allow(f"u:{uid}:all", *USER_API)
        if not ok:
            return _limited(wait, f"u:{uid}", path)
        for prefix, m, limit, window in RULES:
            if path.startswith(prefix) and method == m:
                ok, wait = LIMITER.allow(f"u:{uid}:{prefix}", limit, window)
                if not ok:
                    return _limited(wait, f"u:{uid}", path)
        return None
    ok, wait = LIMITER.allow(f"page:{ip}", *PAGE_IP)
    return None if ok else _limited(wait, f"page:{ip}", path)


# ---------------------------------------------------------------------------------------------
# Browser security headers
# ---------------------------------------------------------------------------------------------
def csp_mode() -> str:
    return "enforce" if os.getenv("CSP_MODE", "report-only").strip().lower() == "enforce" else "report-only"


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


_csp_cache: dict[str, str] = {}


def csp_for(html: str) -> str:
    """A Content-Security-Policy built for one page: the page's own inline scripts are allowed by their hash, so injected script is not."""
    key = hashlib.sha1(html.encode("utf-8")).hexdigest()
    if key in _csp_cache:
        return _csp_cache[key]
    scripts = [s for s in re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I) if s.strip()]
    handlers = re.findall(r"\son[a-z]+=\"([^\"]*)\"", html)
    src = ["'self'", "https://telegram.org"] + sorted({_hash(s) for s in scripts})
    if handlers:                                       # e.g. the font stylesheet's onload; allowed by hash, not in general
        src += ["'unsafe-hashes'"] + sorted({_hash(h) for h in handlers})
    csp = "; ".join([
        "default-src 'none'", "script-src " + " ".join(src), "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src https://fonts.gstatic.com", "img-src 'self' data: blob:", "connect-src 'self'",
        "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org", "base-uri 'none'", "form-action 'none'", "object-src 'none'",
        "report-uri /csp-report"])
    if len(_csp_cache) > 50:
        _csp_cache.clear()
    _csp_cache[key] = csp
    return csp


def apply_headers(request, resp) -> None:
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("Permissions-Policy", "geolocation=(), microphone=(), payment=(), usb=(), camera=(self)")
    if request.headers.get("X-Forwarded-Proto", "https") == "https":
        h.setdefault("Strict-Transport-Security", "max-age=15552000")
    try:
        if getattr(resp, "content_type", "") == "text/html" and getattr(resp, "text", None):
            h["Content-Security-Policy" if csp_mode() == "enforce" else "Content-Security-Policy-Report-Only"] = csp_for(resp.text)
    except Exception:
        log.exception("Could not build the Content-Security-Policy")


async def _closed(request):
    """Before launch the web API is shut to everyone except staff and testers (the pages hold nothing without it)."""
    if not request.path.startswith("/api/"):
        return None
    import launch
    if launch.is_live():
        return None
    uid = _uid(request)
    if uid is None or await launch.allowed(uid):
        return None
    return web.json_response({"error": "closed", "message": launch.CLOSED_ALERT}, status=403, headers={"Cache-Control": "no-store"})


@web.middleware
async def middleware(request, handler):
    ip = client_ip(request)
    if request.path.startswith("/api/"):
        RECENT.append((ip, request.headers.get("X-Forwarded-For", "")[:120]))
    resp = _check_limits(request, ip)
    if resp is None:
        resp = await _closed(request)
    if resp is None:
        try:
            resp = await handler(request)
        except web.HTTPException as e:
            resp = e
    apply_headers(request, resp)
    return resp


async def csp_report(request):
    """Browsers post a note here when a page does something the policy does not allow. It is logged so it can be fixed before the policy is enforced."""
    try:
        data = json.loads((await request.content.read(8192)).decode("utf-8", "ignore"))
    except Exception:
        data = {}
    if isinstance(data, list) and data:
        data = (data[0] or {}).get("body", {})
    r = data.get("csp-report", data) if isinstance(data, dict) else {}
    log.warning("CSP violation: %s blocked %s on %s", str(r.get("violated-directive") or r.get("effectiveDirective"))[:60],
                str(r.get("blocked-uri") or r.get("blockedURL"))[:100], str(r.get("document-uri") or r.get("documentURL"))[:100])
    return web.Response(status=204)


def package_versions() -> str:
    out = []
    for name in ("aiogram", "aiohttp", "asyncpg", "cryptography"):
        try:
            out.append(f"{name} {metadata.version(name)}")
        except metadata.PackageNotFoundError:
            out.append(f"{name} (not installed)")
    return ", ".join(out)
