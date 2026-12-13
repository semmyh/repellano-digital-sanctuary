"""
The one-time code that confirms a member's email before they sign the Terms and Conditions (Part 4, step 5).

Switched on with OTP_REQUIRED=1 (and SMTP_* set). Codes are 6 digits, last 10 minutes, allow 5 wrong tries, and are never stored in the
clear: only a keyed hash. A new code can be asked for once a minute.
"""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

import db
import emailer

TTL_MINUTES, MAX_TRIES, RESEND_SECONDS = 10, 5, 60


def required() -> bool:
    return os.getenv("OTP_REQUIRED", "").strip() == "1"


def _hash(tid: int, email: str, code: str) -> str:
    key = (os.getenv("OTP_PEPPER") or os.getenv("BOT_TOKEN") or "rds").encode()
    return hmac.new(key, f"{tid}|{email.upper()}|{code}".encode(), hashlib.sha256).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def send(tid: int, email: str, mailer=emailer) -> tuple[bool, str]:
    email = email.strip().upper()
    row = await db.doc_get("otp", tid) or {}
    if row.get("sent_at") and _now() - datetime.fromisoformat(row["sent_at"]) < timedelta(seconds=RESEND_SECONDS):
        return False, "Please wait a minute before asking for another code."
    code = f"{secrets.randbelow(10 ** 6):06d}"
    try:
        await mailer.send(email, "Your Repellano verification code",
                          f"Your Repellano verification code is {code}. It works for {TTL_MINUTES} minutes. If you did not ask for it, ignore this email.")
    except Exception:
        return False, "We could not send the email right now. Please try again shortly."
    await db.doc_put("otp", tid, {"hash": _hash(tid, email, code), "email": email, "sent_at": _now().isoformat(),
                                  "expires": (_now() + timedelta(minutes=TTL_MINUTES)).isoformat(), "tries": 0, "verified": False})
    return True, "We have sent a 6-digit code to your email."


async def verify(tid: int, email: str, code: str) -> tuple[bool, str]:
    email = email.strip().upper()
    row = await db.doc_get("otp", tid)
    if not row or row.get("email") != email:
        return False, "Please ask for a code first."
    if datetime.fromisoformat(row["expires"]) < _now():
        return False, "That code has expired. Please ask for a new one."
    if row["tries"] >= MAX_TRIES:
        return False, "Too many wrong tries. Please ask for a new code."
    row["tries"] += 1
    ok = hmac.compare_digest(row["hash"], _hash(tid, email, (code or "").strip()))
    row["verified"] = ok
    await db.doc_put("otp", tid, row)
    return (True, "Email confirmed.") if ok else (False, "That code is not right.")


async def is_verified(tid: int, email: str) -> bool:
    row = await db.doc_get("otp", tid)
    return bool(row and row.get("verified") and row.get("email") == email.strip().upper())


if __name__ == "__main__":
    import asyncio

    class Mail:
        sent = []
        async def send(self, to, subject, body): self.sent.append((to, body))

    async def demo():
        m = Mail()
        ok, _ = await send(7, "ada@x.com", m); assert ok and len(m.sent) == 1
        assert not (await send(7, "ada@x.com", m))[0]                                    # too soon
        code = m.sent[0][1].split("code is ")[1][:6]
        assert not (await verify(7, "ADA@X.COM", "000000" if code != "000000" else "111111"))[0] and not await is_verified(7, "ada@x.com")
        assert (await verify(7, "ADA@X.COM", code))[0] and await is_verified(7, "ada@x.com") and not await is_verified(7, "other@x.com")
        print("otp self-check passed")
    asyncio.run(demo())
