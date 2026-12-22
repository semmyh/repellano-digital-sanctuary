"""
Phase 3: the Terms and Conditions (T&C) reader.

After the sixth portal section, the member gets a button that opens the T&C in a Telegram Mini App (terms.html):
  - the text is shown exactly as written, in blocks of 2 to 4 paragraphs, and each block unlocks only when the one before it has been read
  - the text of a block is sent by the server only to a verified member who has unlocked it
  - after the last block the member signs by typing their registered email in CAPITAL LETTERS (twice) and ticking the box
  - the signature is saved with evidence: Telegram ID, email, time, version, a fingerprint of the exact text, how each block was read,
    and the network address and device of the request
  - the member gets a receipt and a copy of the text in the chat, and moves straight on to Lead Profiling

The functions api_* hold the logic and return (status, data); terms_web.py turns them into web answers.
"""
import asyncio
import logging
import os
import re
from datetime import datetime, timezone
from io import BytesIO

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

import content
import db
import otp
import terms_text

log = logging.getLogger("repellano.terms")

# bot.py sets this to an async function(user_id, record) that runs once when a member has signed
on_signed = None

LIVE = os.getenv("TERMS_LIVE", "").strip() == "1"          # in live mode the reader refuses text that still has open notes
EMAIL = re.compile(r"^[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}$")

START_TEXT = (
    "📄 <b>Terms and Conditions</b>\n\n"
    "You have completed the introduction. Your next step is to read and sign the Terms and Conditions. "
    "Tap the button below. Please take your time: they are your agreement with Repellano."
)
PREPARING_TEXT = START_TEXT + "\n\n<i>(The reader is being prepared. Please try again shortly.)</i>"
PROFILING_TEXT = (
    "📋 <b>Lead Profiling and Onboarding</b>\n\n"
    "Thank you for signing. Tap the button below to open the onboarding wizard: six short gates, one at a time."
)


def terms_url() -> str:
    explicit = os.getenv("TERMS_URL", "").strip()
    if explicit:
        return explicit
    import portal
    base = portal.portal_url()
    return base[:-len("/portal")] + "/terms" if base.endswith("/portal") else ""


async def start(bot: Bot, user_id: int, session: dict) -> None:
    """Sends the 'open the Terms and Conditions' step and records it for the next clean sweep."""
    url = terms_url()
    if url.startswith("https://"):
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📄 Open Terms & Conditions", web_app=WebAppInfo(url=url))
        ]])
        text = START_TEXT
    else:
        log.error("TERMS_URL is not an https address (set PORTAL_URL or TERMS_URL); the button is not shown.")
        markup, text = None, PREPARING_TEXT
    msg = await bot.send_message(chat_id=user_id, text=text, reply_markup=markup, parse_mode=ParseMode.HTML)
    session["phase"] = "terms"
    session["to_wipe"] = [msg.message_id]
    try:
        await db.flow_set(user_id, "terms_step", msg.message_id)
    except Exception:
        log.exception("Could not save the Terms step message id")


# ---------------------------------------------------------------------------------------------
# The logic behind the reader (no web code in here, so it is easy to test)
# ---------------------------------------------------------------------------------------------
def _titles(block: list[dict]) -> list[str]:
    return [("(continued) " if g["continued"] else "") + terms_text.label(g) for g in terms_text.block_groups(block)]


def _range(block: list[dict]) -> str:
    groups = terms_text.block_groups(block)
    first, last = groups[0], groups[-1]
    name = lambda g: "Preamble" if g["no"] == 0 else str(g["no"])
    return f"Clause {name(first)}" if first["no"] == last["no"] and first["no"] else "Preamble" if first["no"] == last["no"] else f"{name(first)} to {name(last)}"


async def _gate(user_id: int) -> str | None:
    """None if the member may read the T&C; otherwise why not."""
    if not db.enabled():
        return None                                  # no database: testing only, nothing can be enforced
    anthem_done, completed = await db.member_state(user_id)
    if not anthem_done:
        return "anthem"
    if completed < content.TOTAL:
        return "portal"
    return None


def _data() -> dict | None:
    data = terms_text.load()
    if LIVE and not data["live_ready"]:
        log.error("TERMS_LIVE is on but the text is not final: %s", "; ".join(data["problems"]))
        return None
    return data if data["ready"] else None


async def api_state(user_id: int) -> tuple[int, dict]:
    gate = await _gate(user_id)
    if gate:
        return 200, {"gate": gate}
    data = _data()
    if data is None:
        return 200, {"ready": False}
    blocks = data["blocks"]
    read = await db.terms_state(user_id) if db.enabled() else len(blocks)
    accepted = bool(db.enabled() and await db.terms_acceptance(user_id, data["sha"]))
    return 200, {
        "ready": True, "testing": not data["live_ready"] or not LIVE, "version": data["version"], "fingerprint": data["sha"][:12],
        "otp_required": otp.required(), "total": len(blocks), "blocks_read": min(read, len(blocks)), "accepted": accepted,
        "toc": [{"n": i, "range": _range(b), "titles": _titles(b)} for i, b in enumerate(blocks)],
    }


async def api_block(user_id: int, n: int) -> tuple[int, dict]:
    gate = await _gate(user_id)
    if gate:
        return 403, {"gate": gate}
    data = _data()
    if data is None:
        return 503, {"ready": False}
    blocks = data["blocks"]
    read = await db.terms_state(user_id) if db.enabled() else len(blocks)
    if not 0 <= n < len(blocks) or n > read:         # a block opens only once the one before it is read
        return 403, {"locked": True}
    if db.enabled():
        await db.terms_log_view(user_id, n, "opened")
    return 200, {"n": n, "total": len(blocks), "range": _range(blocks[n]), "last": n == len(blocks) - 1,
                 "clauses": terms_text.block_groups(blocks[n])}


async def api_read(user_id: int, body: dict) -> tuple[int, dict]:
    """The member says they finished reading block n. The page only sends this after they scrolled to the end."""
    gate = await _gate(user_id)
    if gate:
        return 403, {"gate": gate}
    data = _data()
    if data is None:
        return 503, {"ready": False}
    try:
        n = int(body.get("block"))
        seconds = max(0, min(int(body.get("seconds", 0)), 7200))
    except (TypeError, ValueError):
        return 400, {"error": "bad request"}
    blocks = data["blocks"]
    if not 0 <= n < len(blocks):
        return 400, {"error": "bad request"}
    if not body.get("scrolled"):
        return 400, {"error": "Please read to the end of the block first."}
    if not db.enabled():
        return 200, {"blocks_read": len(blocks), "ready_to_sign": True}
    read = await db.terms_state(user_id)
    if n > read:
        return 409, {"error": "That block is still locked."}
    await db.terms_log_view(user_id, n, "read", seconds, True)
    if n == read:
        read = await db.terms_advance(user_id, n)
    return 200, {"blocks_read": read, "ready_to_sign": read >= len(blocks)}


def check_signature(email: str, confirm: str, agree) -> str | None:
    """None if the signature is in order, otherwise what to tell the member."""
    email, confirm = (email or "").strip(), (confirm or "").strip()
    if not agree:
        return "Please tick the box to confirm that you have read and accept the Terms and Conditions."
    if not EMAIL.match(email.upper()):
        return "Please enter a valid email address."
    if email != email.upper():
        return "Please type your email in CAPITAL LETTERS."
    if email != confirm.upper():
        return "The two emails do not match."
    return None


async def api_sign(user_id: int, body: dict, ip: str = "", user_agent: str = "") -> tuple[int, dict]:
    gate = await _gate(user_id)
    if gate:
        return 403, {"gate": gate}
    data = _data()
    if data is None:
        return 503, {"ready": False}
    blocks = data["blocks"]
    problem = check_signature(body.get("email"), body.get("confirm"), body.get("agree"))
    if problem:
        return 400, {"error": problem}
    email = body["email"].strip()
    if otp.required() and not await otp.is_verified(user_id, email):
        return 400, {"error": "Please confirm your email with the code we send you."}
    if not db.enabled():
        return 200, {"accepted": True, "testing": True, "version": data["version"], "fingerprint": data["sha"][:12]}
    if await db.terms_state(user_id) < len(blocks):
        return 409, {"error": "Please read every block first."}
    views = await db.terms_views(user_id)
    evidence = [{"block": v["block_no"], "kind": v["kind"], "seconds": v.get("seconds"), "scrolled_to_end": v.get("scrolled_to_end"),
                 "at": v["at"].isoformat() if hasattr(v["at"], "isoformat") else str(v["at"])} for v in views]
    first_time = await db.terms_accept(user_id, email, data["version"], data["sha"], evidence, ip[:200], user_agent[:300])
    if not first_time:
        return 200, {"accepted": True, "already": True, "version": data["version"], "fingerprint": data["sha"][:12]}
    record = {"telegram_id": user_id, "email": email, "version": data["version"], "sha": data["sha"],
              "at": datetime.now(timezone.utc), "clauses": data["clauses"]}
    if on_signed is not None:
        asyncio.create_task(_run_on_signed(user_id, record))
    return 200, {"accepted": True, "version": data["version"], "fingerprint": data["sha"][:12]}


async def api_otp_send(user_id: int, body: dict) -> tuple[int, dict]:
    gate = await _gate(user_id)
    if gate:
        return 403, {"gate": gate}
    problem = check_signature(body.get("email"), body.get("confirm"), True)
    if problem:
        return 400, {"error": problem}
    ok, message = await otp.send(user_id, body["email"].strip())
    return (200, {"message": message}) if ok else (400, {"error": message})


async def api_otp_verify(user_id: int, body: dict) -> tuple[int, dict]:
    gate = await _gate(user_id)
    if gate:
        return 403, {"gate": gate}
    ok, message = await otp.verify(user_id, str(body.get("email") or ""), str(body.get("code") or ""))
    return (200, {"message": message}) if ok else (400, {"error": message})


async def _run_on_signed(user_id: int, record: dict) -> None:
    try:
        await on_signed(user_id, record)
    except Exception:
        log.exception("on_signed failed for %s", user_id)


# ---------------------------------------------------------------------------------------------
# After the signature: the receipt, a copy of the text, and the next step
# ---------------------------------------------------------------------------------------------
def receipt_text(record: dict) -> str:
    when = record["at"].astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    return (
        "✅ <b>Terms and Conditions accepted</b>\n\n"
        f"Signed with: {record['email']}\n"
        f"Time: {when}\n"
        f"Version: {record['version']}\n"
        f"Fingerprint of the text you read: <code>{record['sha'][:16]}</code>\n\n"
        "A copy of the text you accepted is attached. Please keep it."
    )


def build_copy(record: dict) -> str:
    """The text the member accepted, followed by the signature record."""
    when = record["at"].astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    return (
        "REPELLANO DIGITAL SANCTUARY: TERMS AND CONDITIONS\n"
        f"Version: {record['version']}\n\n"
        + terms_text.full_text(record["clauses"])
        + "\n\n----------------------------------------\n"
        "ACCEPTANCE RECORD\n"
        f"Digital signature (email): {record['email']}\n"
        f"Accepted: {when}\n"
        f"Telegram ID: {record['telegram_id']}\n"
        f"Fingerprint (SHA-256) of the text: {record['sha']}\n"
    )


async def finish(bot: Bot, user_id: int, session: dict, record: dict) -> None:
    """Sends the receipt and the copy, removes the 'open the T&C' message, and starts the next step."""
    from aiogram.types import BufferedInputFile
    old_ids = [i for i in session.get("to_wipe", []) if i]
    try:
        old_ids += [i for i in (await db.flow_ids(user_id)).values() if i not in old_ids]
        await db.flow_clear(user_id)
    except Exception:
        log.exception("Could not read the saved step messages")
    session["to_wipe"] = []
    await bot.send_message(chat_id=user_id, text=receipt_text(record), parse_mode=ParseMode.HTML)
    try:
        data = build_copy(record).encode("utf-8")
        name = f"RDS_Terms_and_Conditions_{record['at'].strftime('%Y-%m-%d')}.txt"
        await bot.send_document(chat_id=user_id, document=BufferedInputFile(data, filename=name))
    except Exception:
        log.exception("Could not send the copy of the Terms to %s", user_id)
    for mid in old_ids:
        try:
            await bot.delete_message(chat_id=user_id, message_id=mid)
        except Exception:
            pass
    import denylist
    if await denylist.check_member(bot, user_id):             # the GMD's admission denylist
        msg = await bot.send_message(chat_id=user_id, text=denylist.DENIED_TEXT, parse_mode=ParseMode.HTML)
        session["phase"] = "denied"
        session["to_wipe"] = [msg.message_id]
        return
    await profiling_step(bot, user_id, session)


async def profiling_step(bot: Bot, user_id: int, session: dict) -> None:
    """Sends the 'open the onboarding wizard' step and remembers it for the next clean sweep."""
    import profiling
    import express
    url, markup, text = profiling.onboarding_url(), None, (express.STEP_TEXT if await express.has_grant(bot, user_id) else PROFILING_TEXT)
    if url.startswith("https://"):
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📋 Open Onboarding", web_app=WebAppInfo(url=url))]])
    else:
        log.error("ONBOARDING_URL is not an https address (set PORTAL_URL or ONBOARDING_URL); the button is not shown.")
        text += "\n\n<i>(The wizard is being prepared. Please try again shortly.)</i>"
    msg = await bot.send_message(chat_id=user_id, text=text, reply_markup=markup, parse_mode=ParseMode.HTML)
    session["phase"] = "profiling"
    session["to_wipe"] = [msg.message_id]
    try:
        await db.flow_set(user_id, "profiling_step", msg.message_id)
    except Exception:
        log.exception("Could not save the onboarding step message id")
