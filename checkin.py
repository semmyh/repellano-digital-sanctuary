"""
Weekly check-in for the RDS Bubbling Community.

Telegram never tells a bot who has read a group, so members confirm they are active by tapping a button:
  - Every week (Sunday 12:01 am to Saturday 11:59 pm, Lagos time) the bot posts a check-in announcement
    with a button in the community. Tapping it is recorded.
  - Each Sunday from 10:00 am the bot sends a reminder to every member who missed the previous week.
    There is no penalty for a missed week, only a reminder for each week missed.
The jobs are marked in the database, so a restart never posts or reminds twice.
"""
import asyncio
import logging
from datetime import date, datetime, timedelta

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

import db
from rules_engine import LAGOS, checkin_week

log = logging.getLogger("repellano.checkin")

REMINDER_HOUR = 10   # Sunday, Lagos time

ANNOUNCE_TEXT = (
    "✅ <b>Weekly check-in</b>\n\n"
    "Tap the button below once this week (Sunday 12:01 am to Saturday 11:59 pm) to confirm that you are "
    "active in the RDS Bubbling Community."
)
REMINDER_TEXT = (
    "👋 You missed last week's check-in in the RDS Bubbling Community. Please tap the check-in button in "
    "this week's announcement. There is no penalty, this is only a reminder."
)


def keyboard(week_start: date) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Check in", callback_data=f"ci:{week_start.isoformat()}")
    ]])


def _key(kind: str, week_start: date) -> str:
    return f"checkin_{kind}:{week_start.isoformat()}"


async def run_once(bot: Bot, chat_id: int, now: datetime) -> list[str]:
    """Do whatever is due at `now` and return what was done."""
    did = []
    start, _ = checkin_week(now)
    week = start.date()

    # 1. This week's announcement (once per week, as soon as the week has started)
    if not await db.job_done(_key("announce", week)) and await db.mark_job(_key("announce", week)):
        await bot.send_message(chat_id=chat_id, text=ANNOUNCE_TEXT, reply_markup=keyboard(week),
                               parse_mode=ParseMode.HTML)
        did.append("announce")

    # 2. Reminders for LAST week, from Sunday 10:00, but only if last week's announcement really went out
    prev_week = week - timedelta(days=7)
    reminder_time = start.replace(hour=REMINDER_HOUR, minute=0)
    if (now.astimezone(LAGOS) >= reminder_time
            and await db.job_done(_key("announce", prev_week))
            and not await db.job_done(_key("remind", prev_week))
            and await db.mark_job(_key("remind", prev_week))):
        ids = await db.missing_checkin_ids(start - timedelta(days=7), prev_week)
        sent = 0
        for uid in ids:
            try:
                await bot.send_message(chat_id=uid, text=REMINDER_TEXT, parse_mode=None)
                sent += 1
            except Exception as e:      # the member may have blocked the bot; that is fine
                log.info("Reminder to %s not delivered: %s", uid, e)
            await asyncio.sleep(0.05)
        did.append(f"remind:{sent}")
    return did


async def handle_tap(user_id: int, week_text: str, now: datetime) -> tuple[bool, str]:
    """A member tapped the check-in button."""
    try:
        week = date.fromisoformat(week_text)
    except ValueError:
        return False, "That check-in is not valid."
    if week != checkin_week(now)[0].date():
        return False, "That week's check-in has closed. Please use this week's button."
    if not await db.is_member(user_id):
        return False, "Please start the RDS bot first, then tap the button again."
    if await db.record_checkin(user_id, week):
        return True, "✅ Check-in recorded for this week."
    return True, "✅ You have already checked in this week."


async def run(bot: Bot, chat_id: int) -> None:
    """Runs for as long as the bot runs; checks once a minute."""
    log.info("Weekly check-in is ON for chat %s", chat_id)
    while True:
        try:
            await run_once(bot, chat_id, datetime.now(LAGOS))
        except Exception:
            log.exception("Check-in job failed (will retry in a minute)")
        await asyncio.sleep(60)
