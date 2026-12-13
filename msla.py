"""
Part 14: the Mutual Service Level Agreements (MSLA) reader, shown after Lead Profiling is approved.

Works like the Corporate Portal: a welcome screen ("Enter Hub"), a table of contents, three sections that unlock one at a time (the text
is sent by the server only to a member who has unlocked it), and a final button, "I Accept & Complete Onboarding Check", that gives the
member permanent access to the FSSO hub. Progress is checked on every load, and a locked section redirects to the furthest unlocked stage.

The api_* functions return (status, data); msla_web.py turns them into web answers.
"""
import asyncio
import logging
import os
from datetime import datetime, timezone

import db
import msla_content as content

log = logging.getLogger("repellano.msla")
bot = None                       # set by bot.py

START_TEXT = ("🤝 <b>Mutual Service Level Agreements</b>\n\n"
              "Your profile is approved. Next, please read what we promise you and what we expect from you. Tap the button below to begin.")
DONE_TEXT = ("✅ <b>Onboarding check complete</b>\n\n"
             "You now have permanent access to the FSSO hub. The hub will appear here shortly.")


def msla_url() -> str:
    explicit = os.getenv("MSLA_URL", "").strip()
    if explicit:
        return explicit
    base = os.getenv("PORTAL_URL", "").strip() or (os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/") + "/portal" if os.getenv("RENDER_EXTERNAL_URL", "").strip() else "")
    return base[:-len("/portal")] + "/msla" if base.endswith("/portal") else ""


async def start(_bot, uid: int) -> None:
    """Sends the 'open the Mutual Service Level Agreements' step (profiling.py calls this on approval)."""
    url, markup, text = msla_url(), None, START_TEXT
    if url.startswith("https://"):
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🤝 Open the Agreements", web_app=WebAppInfo(url=url))]])
    else:
        log.error("MSLA_URL is not an https address (set PORTAL_URL or MSLA_URL); the button is not shown.")
        text += "\n\n<i>(The agreements are being prepared. Please try again shortly.)</i>"
    try:
        await _bot.send_message(chat_id=uid, text=text, reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        log.info("Could not send the MSLA step to %s: %s", uid, e)


async def _gate(uid: int) -> str | None:
    if not db.enabled():
        return None                                           # no database: testing only
    prof = await db.doc_get("profile", uid)
    return None if prof and prof.get("status") == "approved" else "profiling"


async def _row(uid: int) -> dict:
    return await db.doc_get("msla", uid) or {"completed": 0, "accepted": False}


def _unlocked(completed: int) -> dict:
    top = min(completed, content.TOTAL - 1)
    return {str(i): {"title": content.SECTIONS[i]["title"], "html": content.SECTIONS[i]["html"]} for i in range(top + 1)}


async def has_hub_access(uid: int) -> bool:
    row = await db.doc_get("hub", uid)
    return bool(row and row.get("access"))


async def api_state(uid: int) -> tuple[int, dict]:
    gate = await _gate(uid)
    if gate:
        return 200, {"gate": gate}
    row = await _row(uid)
    return 200, {"completed": row["completed"], "accepted": row["accepted"], "total": content.TOTAL,
                 "titles": [s["title"] for s in content.SECTIONS], "sections": _unlocked(row["completed"])}


async def api_read(uid: int, body: dict) -> tuple[int, dict]:
    """The member finished section n and tapped 'Return to Table of Contents': the next section unlocks."""
    gate = await _gate(uid)
    if gate:
        return 403, {"gate": gate}
    try:
        n = int(body.get("section"))
    except (TypeError, ValueError):
        return 400, {"error": "bad request"}
    if not 0 <= n < content.TOTAL:
        return 400, {"error": "bad request"}
    row = await _row(uid)
    if n > row["completed"]:                                  # a locked section: send them to their furthest stage
        return 409, {"error": "locked", "completed": row["completed"], "sections": _unlocked(row["completed"])}
    if not row["accepted"]:
        row["completed"] = min(max(row["completed"], n + 1), content.TOTAL - 1)       # the last section ends with the accept button, not this one
        await db.doc_put("msla", uid, row)
    return 200, {"completed": row["completed"], "sections": _unlocked(row["completed"])}


async def api_accept(uid: int) -> tuple[int, dict]:
    gate = await _gate(uid)
    if gate:
        return 403, {"gate": gate}
    row = await _row(uid)
    if row["completed"] < content.TOTAL - 1:
        return 409, {"error": "Please read every section first.", "completed": row["completed"]}
    if row["accepted"]:
        return 200, {"accepted": True, "already": True}
    now = datetime.now(timezone.utc).isoformat()
    row.update(completed=content.TOTAL, accepted=True, accepted_at=now)
    await db.doc_put("msla", uid, row)
    await db.doc_put("hub", uid, {"access": True, "at": now})
    await db.log_event(uid, "msla_accepted", None)
    if bot is not None:
        asyncio.create_task(_finish(uid))
    return 200, {"accepted": True}


async def _finish(uid: int) -> None:
    try:
        await bot.send_message(chat_id=uid, text=DONE_TEXT, parse_mode="HTML")
    except Exception as e:
        log.info("Could not send the MSLA receipt to %s: %s", uid, e)


if __name__ == "__main__":
    async def demo():
        await db.doc_put("profile", 1, {"status": "approved"})
        s, v = await api_state(1); assert v["completed"] == 0 and list(v["sections"]) == ["0"] and v["total"] == 3
        assert (await api_read(1, {"section": 2}))[0] == 409                                  # locked
        s, v = await api_read(1, {"section": 0}); assert v["completed"] == 1 and sorted(v["sections"]) == ["0", "1"]
        assert (await api_accept(1))[0] == 409                                                # section 3 not reached yet
        s, v = await api_read(1, {"section": 1}); assert v["completed"] == 2 and "2" in v["sections"] and "Our advice to you" in v["sections"]["2"]["html"]
        s, v = await api_read(1, {"section": 2}); assert v["completed"] == 2                  # the last one finishes with the accept button
        assert (await api_accept(1))[1]["accepted"] and await has_hub_access(1)
        assert (await api_accept(1))[1].get("already") and (await api_state(1))[1]["completed"] == 3
        assert any(e[1] == "msla_accepted" for e in db._backend.events)
        print("msla self-check passed")
    asyncio.run(demo())
