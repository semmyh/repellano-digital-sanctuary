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
MEMBERSHIP_SCAN_HOUR = 6   # every day from 6am, Lagos time
IN_COMMUNITY = ("member", "administrator", "creator", "restricted")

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


async def membership_scan(bot: Bot, chat_id: int, ids: list) -> dict:
    """Checks that every Telegram ID in the RDS is also in the RDS Bubbling Community. Telegram can answer this for one
    person at a time (the bot must be an administrator of the group for the answer to be reliable)."""
    result = {"in": [], "out": [], "unknown": []}
    for uid in ids:
        try:
            member = await bot.get_chat_member(chat_id=chat_id, user_id=uid)
            (result["in"] if member.status in IN_COMMUNITY else result["out"]).append(uid)
        except Exception as e:
            log.info("Could not check %s in the community: %s", uid, e)
            result["unknown"].append(uid)
        await asyncio.sleep(0.05)
    return result


async def run_membership_scan(bot: Bot, chat_id: int, now: datetime, admin_ids=(), invite_link: str = "") -> dict | None:
    """Once a day: find RDS members who are not in the community, remind each of them, and tell the admins."""
    local = now.astimezone(LAGOS)
    if local.hour < MEMBERSHIP_SCAN_HOUR or not await db.mark_job(f"community_scan:{local.date().isoformat()}"):
        return None
    ids = await db.member_ids()
    found = await membership_scan(bot, chat_id, ids)
    ask = "Please join the RDS Bubbling Community, which every RDS member must be part of."
    if invite_link:
        ask += f"\n{invite_link}"
    for uid in found["out"]:
        if await db.mark_job(f"nic:{uid}:{local.strftime('%G-%V')}"):         # at most one signal per member per week
            await db.log_event(uid, "not_in_community", local.date().isoformat())
        try:
            await bot.send_message(chat_id=uid, text=ask, parse_mode=None)
        except Exception as e:
            log.info("Community reminder to %s not delivered: %s", uid, e)
        await asyncio.sleep(0.05)
    if admin_ids:
        summary = (f"Community check: {len(found['in'])} of {len(ids)} RDS members are in the RDS Bubbling Community, "
                   f"{len(found['out'])} are not, and {len(found['unknown'])} could not be checked.")
        for admin in admin_ids:
            try:
                await bot.send_message(chat_id=admin, text=summary, parse_mode=None)
            except Exception:
                pass
    return found


async def run_once(bot: Bot, chat_id: int, now: datetime, admin_ids=(), invite_link: str = "") -> list[str]:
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
            await db.log_event(uid, "missed_checkin", prev_week.isoformat())      # counted (lightly) by the fraud scan
            try:
                await bot.send_message(chat_id=uid, text=REMINDER_TEXT, parse_mode=None)
                sent += 1
            except Exception as e:      # the member may have blocked the bot; that is fine
                log.info("Reminder to %s not delivered: %s", uid, e)
            await asyncio.sleep(0.05)
        did.append(f"remind:{sent}")

    # 3. The daily check that every RDS member is also in the community
    found = await run_membership_scan(bot, chat_id, now, admin_ids, invite_link)
    if found is not None:
        did.append(f"community:{len(found['out'])}")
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


async def run(bot: Bot, chat_id: int, admin_ids=(), invite_link: str = "") -> None:
    """Runs for as long as the bot runs; checks once a minute."""
    log.info("Weekly check-in is ON for chat %s", chat_id)
    while True:
        try:
            await run_once(bot, chat_id, datetime.now(LAGOS), admin_ids, invite_link)
        except Exception:
            log.exception("Check-in job failed (will retry in a minute)")
        await asyncio.sleep(60)
