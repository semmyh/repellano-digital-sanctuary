"""
The pre-launch gate.

Until you set LAUNCH_LIVE=1 on Render, only these people can use the bot and its pages:
  - the GMD (GMD_IDS), the admins (ADMIN_IDS), the named EDs (ED_APPROVER_IDS)
  - testers listed in TESTER_IDS, or added by the GMD with /addtester
Everyone else is told the RDS opens soon, and nothing else is shown. When you go live, set LAUNCH_LIVE=1: the gate opens for all.
"""
import logging
import os
import time

from aiogram import BaseMiddleware

import db

log = logging.getLogger("repellano.launch")

CLOSED_TEXT = ("🏛 <b>Repellano Digital Sanctuary</b>\n\n"
               "We are preparing to open our doors. Please check back soon.")
CLOSED_ALERT = "The Repellano Digital Sanctuary is not open yet. Please check back soon."
_cache = {"at": -1e9, "ids": set()}          # far in the past, so the first check always reads the list (time.monotonic() can be small just after a restart)


def is_live() -> bool:
    return os.getenv("LAUNCH_LIVE", "").strip() == "1"


def _env_ids(*names: str) -> set[int]:
    out = set()
    for name in names:
        out |= {int(x) for x in os.getenv(name, "").replace(" ", "").split(",") if x.lstrip("-").isdigit()}
    return out


def staff_ids() -> set[int]:
    """People who may always use the RDS, live or not."""
    return _env_ids("GMD_IDS", "ADMIN_IDS", "ED_APPROVER_IDS", "TESTER_IDS")


async def allowed(user_id: int) -> bool:
    if is_live() or user_id in staff_ids():
        return True
    if time.monotonic() - _cache["at"] > 20:                      # the GMD's /addtester list, checked at most every 20 seconds
        try:
            _cache["ids"] = await db.tester_ids()
            _cache["at"] = time.monotonic()
        except Exception:
            log.exception("Could not read the tester list")
            return False
    return user_id in _cache["ids"]


def forget_cache() -> None:
    _cache["at"] = -1e9


class LaunchGate(BaseMiddleware):
    """Stops everyone who is not allowed, in private chats only (the community group keeps working)."""

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None or is_live():
            return await handler(event, data)
        message = getattr(event, "message", None)
        callback = getattr(event, "callback_query", None)
        private = (message is not None and message.chat.type == "private") or \
                  (callback is not None and getattr(getattr(callback, "message", None), "chat", None) is not None
                   and callback.message.chat.type == "private")
        if not private or await allowed(user.id):
            return await handler(event, data)
        try:
            if message is not None:
                # their own Telegram ID is shown, so a tester can pass it to the GMD for /addtester (or the GMD can check GMD_IDS on Render)
                await message.answer(CLOSED_TEXT + f"\n\n<i>Your Telegram ID: <code>{user.id}</code></i>", parse_mode="HTML")
            elif callback is not None:
                await callback.answer(CLOSED_ALERT, show_alert=True)
        except Exception:
            log.info("Could not tell %s that the RDS is not open yet", user.id)
        return None
