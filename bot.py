import os
import re
import time
import math
import asyncio
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    Message, CallbackQuery, ErrorEvent, InlineKeyboardMarkup, InlineKeyboardButton
)
from aiohttp import web
from datetime import datetime, timedelta, timezone

import checkin
import db
import rops
import portal
import terms
import terms_text
import terms_web
import denylist
import denylist_web
import overrides
import executives
import launch
import express
import express_web
import fraud_job
import msla
import msla_web
import privacy_web
import profiling
import profiling_web
import readiness
import security
import telegram_age
import version
from rules_engine import LAGOS

# --- LOGGING SETUP ---
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("repellano")

# --- ENVIRONMENT CONFIGURATIONS ---
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@RDSTracks")
# The RDS Bubbling Community group (numeric chat id, set on Render as COMMUNITY_CHAT_ID). The bot must be a member.
COMMUNITY_CHAT_ID = os.getenv("COMMUNITY_CHAT_ID", "").strip()
COMMUNITY_INVITE_LINK = os.getenv("COMMUNITY_INVITE_LINK", "").strip()   # the link members are sent if they are not in the community
# Telegram IDs allowed to use /resetme for testing (comma separated, set on Render as ADMIN_IDS)
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()}

CONFIGS = {
    "en": {"msg_id": 6, "duration": 250, "title": "English"},    # 240s song + 10s
    "pidgin": {"msg_id": 15, "duration": 244, "title": "Pidgin"},  # 234s song + 10s
}

# --- TEXT BLOCKS (MarkdownV2 unless stated) ---
GREETING = (
    r"Welcome, Dear *{name}*\!" "\n\n"
    r"To begin, take the first step\. Choose your language version "
    r"below to enjoy the Sanctuary's Anthem\."
)

EN_LYRICS = (
    "<b>📜 Repellano Anthem (English Lyrics)</b>\n\n"
    "<b>[Intro]</b>\nWelcome to the Sanctuary.\nWhere the chaotic markets find their perfect peace.\nThis is SemLeno's Repellano Digital Sanctuary.\n\n"
    "<b>[Verse 1]</b>\nThe global markets spin in a wild, endless race\nComplex forex trading moving at a blinding pace\nBut inside the Sanctuary, the vision is crystal clear\nWe strip away the chaos, we break down the fear\nTurning heavy burdens into a simple tool for all.\n\n"
    "<b>[Chorus]</b>\nSimple. Automated. Universal.\nThirty-five FSSOs, the tech reversal!\nUniversal empowerment, no matter where you start\nRepellano lifting up, up, up, up, every single heart!\nEvery single heart!\nEvery single heart\n\n"
    "<b>[Verse 2]</b>\nAn ecosystem built to redefine the grand design\nWhere mathematics meets the market, aligning line by line\nA seamless architecture, steady, smooth, and deep\nWorking in the silence while the world is fast asleep.\n\n"
    "<b>[Verse 3]</b>\nThirty-five FSSOs standing structured and strong\nFinancial Support Service Offerings where they belong\nAutomated utilities that never tire or fade\nTo help all those struggling with their finances\n\n"
    "<b>[Chorus]</b>\nSimple. Automated. Universal.\nThirty-five FSSOs, the tech reversal!\nUniversal empowerment, no matter where you start\nRepellano lifting up, up, up, up, every single heart!\nEvery single heart!\nEvery single heart!\n\n"
    "<b>[Outro]</b>\nThe Digital Sanctuary.\nWe build, we automate, we rise.\n[Fade Out] [End]"
)

PIDGIN_LYRICS = (
    "<b>📜 Repellano Anthem (Pidgin Lyrics)</b>\n\n"
    "<b>[Intro]</b>\nWelcome to the Sanctuary.\nWhere jaga jaga forex markets find their perfect peace.\nThis na Semleno Repellano Digital Sanctuary.\n\n"
    "<b>[Verse 1]</b>\nThe world market dey spin anyhow, e no dey stop\nForex trading sharp well-well, things just dey pop\nBut inside this Sanctuary, the vision clear pass glass\nWe dey commot the confusion, make the fear join pass\nWe dey change heavy load to simple tool for everybody.\n\n"
    "<b>[Chorus]</b>\nE simple. E dey run on own. E dey for everyone.\nThirty-five FSSOs, the tech don change the run!\nPower dey for everybody, no matter where you start from\nRepellano oh, oh, oh every single heart!\nEvery single heart\nEvery single heart\nEvery single heart\n\n"
    "<b>[Verse 2]</b>\nThe whole setup dey here to change how things suppose to be\nWhere math and market jam, things arrange properly\nThe system solid well-well, e smooth and e deep\nE dey work sharp-sharp inside silence when the world dey sleep.\n\n"
    "<b>[Verse 3]</b>\nThirty-five FSSOs stand gidigba, everything set well\nFinancial Support Service Offerings, na him we call FSSOs\nAutomated tools wey no dey tire or lose face\nTo support everybody wey dey struggle hard to find small money\n\n"
    "<b>[Chorus]</b>\nSimple. Automated. Universal.\nThirty-five FSSOs, the tech reversal!\nFinancial power for you, no matter where you start\nRepellano oh, oh, oh every single heart!\nEvery single heart\nEvery single heart\n\n"
    "<b>[Outro]</b>\nThe Digital Sanctuary.\nWe don build, we don automate, we wan rise.\n[Fade Out][End]"
)

# The two instruction lines now live on the buttons, so the message body stays short.
INSTRUCTIONS = (
    r"💡 *Optional Tip:* If you wish to replay the Anthem anytime, tap the ➦ arrow beside the track "
    r"playback button on top of the lyrics, then choose *Saved Messages*\." "\n\n"
    r"👇 *Follow the two steps below*"
)

PHASE2_TEXT = r"🏛 *Phase 2: Brief Introduction to Repellano Nigeria Limited \(RNL\)*"

# --- STATE ---
# phase: greeting -> loading -> listening -> complete -> confirming -> done
USER_SESSIONS: dict[int, dict] = {}

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN_V2))
dp = Dispatcher()
dp.update.outer_middleware(launch.LaunchGate())          # until LAUNCH_LIVE=1, only staff and testers get in (private chats only)

_MD2_SPECIAL = re.compile(r"([_*\[\]()~`>#+\-=|{}.!\\])")


def md2_escape(text: str) -> str:
    """Escape user-supplied text (e.g. first names) for MarkdownV2."""
    return _MD2_SPECIAL.sub(r"\\\1", text)


# --- HIGH-PRECISION SECURE TIMING ---
def secs_left(session: dict) -> int:
    end = session.get("end_time", 0.0)
    if not end:
        return 0
    return max(0, math.ceil(end - time.monotonic()))


# --- KEYBOARDS ---
def lang_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎧 English Version", callback_data="lang:en")],
        [InlineKeyboardButton(text="🎧 Pidgin Version", callback_data="lang:pidgin")],
    ])


def listening_keyboard(duration: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"1️⃣ First, click the Play button ▶️ above to listen fully · {duration}s",
            callback_data="noop")],
        [InlineKeyboardButton(
            text="🔒 Then, return to click here and Unlock Sanctuary",
            callback_data="unlock")],
    ])


def complete_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎧 Track Playback Complete", callback_data="noop")],
        [InlineKeyboardButton(text="✅ Confirm Listening Fully", callback_data="confirm")],
    ])


# --- HELPERS ---
def new_session() -> dict:
    return {
        "phase": "greeting",
        "lang": None,
        "to_wipe": [],
        "end_time": 0.0,
        "control_msg": None,
        "task": None,
    }


async def delete_messages_safe(chat_id: int, ids: list[int]) -> None:
    """Delete message ids from one user's chat only. Never raises."""
    ids = sorted(set(ids))
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=chunk)
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.delete_messages(chat_id=chat_id, message_ids=chunk)
            except Exception as e2:
                log.warning("Bulk delete retry failed for %s: %s", chat_id, e2)
        except Exception:
            # Fallback: delete one by one (older aiogram / odd message states)
            for mid in chunk:
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=mid)
                except Exception:
                    pass


async def wipe_chat(user_id: int, session: dict) -> None:
    """Cancel any pending timer and wipe every tracked message for this user."""
    task = session.get("task")
    if task and not task.done() and task is not asyncio.current_task():
        task.cancel()
    session["task"] = None
    ids = session["to_wipe"]
    session["to_wipe"] = []
    if ids:
        await delete_messages_safe(user_id, ids)


# --- TOTAL CLEAN SWEEP ---
# The bot used to delete only the message ids it remembered. A restart, a glitch or a poor
# network could make it forget some, and those were left behind. The sweep below also deletes
# by ID RANGE, so anything in this member's chat inside the range goes, remembered or not.
# Telegram simply skips ids that do not exist, so this is safe to run over a wide range.
SWEEP_LOOKBACK = 500  # how many ids below this run's first message to check for leftovers


async def sweep_range(chat_id: int, low: int, high: int) -> None:
    """Delete every message id from low to high in ONE member's chat. Never raises."""
    low = max(1, low)
    if high < low or not hasattr(bot, "delete_messages"):
        return
    ids = list(range(low, high + 1))
    chunks = [ids[i:i + 100] for i in range(0, len(ids), 100)]
    for chunk in reversed(chunks):  # newest first
        for _ in range(2):
            try:
                await bot.delete_messages(chat_id=chat_id, message_ids=chunk)
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
            except Exception as e:
                log.warning("Range delete failed for %s (%s-%s): %s", chat_id, chunk[0], chunk[-1], e)
                break
        await asyncio.sleep(0.05)


async def total_sweep(user_id: int, session: dict) -> None:
    """Immaculate clean sweep for one member: remembered messages plus every leftover."""
    task = session.get("task")
    if task and not task.done() and task is not asyncio.current_task():
        task.cancel()
    session["task"] = None
    tracked = [i for i in session["to_wipe"] if i]
    session["to_wipe"] = []

    # A tiny marker message tells us the newest message id in this chat right now.
    high = max(tracked or [0])
    marker_id = None
    try:
        marker = await bot.send_message(chat_id=user_id, text="🧹", parse_mode=None)
        marker_id = marker.message_id
        high = max(high, marker_id)
    except Exception as e:
        log.warning("Sweep marker failed for %s: %s", user_id, e)

    run_low = min(tracked) if tracked else max(1, high - 50)
    await sweep_range(user_id, run_low - SWEEP_LOOKBACK, high)
    # Belt and braces: also delete the remembered ids directly (works on any aiogram version)
    await delete_messages_safe(user_id, tracked + ([marker_id] if marker_id else []))

    async def second_pass() -> None:
        await asyncio.sleep(3)  # catches anything that arrived late or failed the first time
        await sweep_range(user_id, run_low, high)  # never above the marker: the next step's message is newer

    asyncio.create_task(second_pass())
    log.info("Total sweep done for user %s (ids %s-%s)", user_id, run_low - SWEEP_LOOKBACK, high)


async def show_complete(user_id: int, session: dict) -> None:
    """Morph the control buttons into the 'playback complete' state (single API call)."""
    if session.get("phase") not in ("listening", "complete"):
        return
    session["phase"] = "complete"
    msg_id = session.get("control_msg")
    if not msg_id:
        return
    for attempt in range(2):
        try:
            await bot.edit_message_reply_markup(
                chat_id=user_id, message_id=msg_id, reply_markup=complete_keyboard()
            )
            log.info("Buttons morphed for user %s", user_id)
            return
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except TelegramBadRequest as e:
            # "message is not modified" or message already deleted: nothing more to do
            log.info("Keyboard edit skipped for %s: %s", user_id, e)
            return
        except Exception as e:
            log.warning("Keyboard edit failed for %s (attempt %s): %s", user_id, attempt + 1, e)
            await asyncio.sleep(2)


async def complete_after(user_id: int, session: dict) -> None:
    """One sleeping task per user: no polling, no repeated edits, one API call when done."""
    try:
        while True:
            remaining = session["end_time"] - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(remaining + 0.05)
        if USER_SESSIONS.get(user_id) is not session:
            return
        await show_complete(user_id, session)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("complete_after crashed for %s", user_id)


# --- STEP 1: /start ---
async def wipe_old_quietly(user_id: int, old: dict | None, greeting_id: int) -> None:
    """Clean up the previous run in the background so it can never block the greeting.
    Even with no memory of an old run (e.g. after a restart), leftovers below the new
    greeting are swept away so every restart starts on a clean screen."""
    try:
        if old:
            await wipe_chat(user_id, old)
        await sweep_range(user_id, greeting_id - SWEEP_LOOKBACK, greeting_id - 1)
    except Exception:
        log.exception("Background wipe failed for %s", user_id)


async def begin_flow(user_id: int, name: str, trigger_msg_id: int | None) -> None:
    """Start (or fully restart) the onboarding loop for one user."""
    old = USER_SESSIONS.get(user_id)
    session = new_session()
    USER_SESSIONS[user_id] = session
    if trigger_msg_id:
        session["to_wipe"].append(trigger_msg_id)

    # Greeting goes out FIRST, before any cleanup, so it always appears
    greeting = await bot.send_message(
        chat_id=user_id,
        text=GREETING.format(name=md2_escape(name)),
        reply_markup=lang_keyboard(),
    )
    session["to_wipe"].append(greeting.message_id)

    asyncio.create_task(wipe_old_quietly(user_id, old, greeting.message_id))
    asyncio.create_task(db.safe(db.upsert_member(user_id, name)))


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    user_id = message.from_user.id
    log.info("/start received from %s", user_id)
    try:
        await express.remember(user_id, message.from_user.username)       # so an Executive's approval can reach this person
    except Exception:
        log.exception("Could not remember the username")
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    if payload.startswith("g_"):                          # a guarantor opening the secure link their friend sent
        await profiling.guarantor_start(message, payload[2:])
        return
    await begin_flow(user_id, message.from_user.first_name or "Leno", message.message_id)


@dp.message(Command("myid"))
async def cmd_myid(message: Message) -> None:
    await message.answer(f"Your Telegram ID: {message.from_user.id}", parse_mode=None)


@dp.message(Command("readiness"))
async def cmd_readiness(message: Message) -> None:
    """GMD only: a plain go-live checklist. It changes nothing."""
    if not overrides.is_gmd(message.from_user.id):
        return
    await message.answer(await readiness.text(), parse_mode=None)


@dp.message(Command("anchor"))
async def cmd_anchor(message: Message) -> None:
    """GMD only: /anchor 7890123456 2026-12-01  teaches the account-age check that Telegram ID was created on that date.
    Create a brand-new Telegram account, read its ID, and add it with today's date, now and then, to keep the table current."""
    if not overrides.is_gmd(message.from_user.id):
        return
    parts = (message.text or "").split()
    try:
        ok, text = await telegram_age.add_anchor(int(parts[1]), __import__("datetime").date.fromisoformat(parts[2]))
    except (IndexError, ValueError):
        ok, text = False, "Usage: /anchor TELEGRAM_ID YYYY-MM-DD   for example  /anchor 7890123456 2026-12-01"
    if ok:
        getattr(profiling.providers.account_age, "reset_cache", lambda: None)()
    await message.answer(text, parse_mode=None)


@dp.message(Command("anchors"))
async def cmd_anchors(message: Message) -> None:
    if not overrides.is_gmd(message.from_user.id):
        return
    age = profiling.providers.account_age
    if hasattr(age, "status"):
        await message.answer((await age.status())[1], parse_mode=None)
    else:
        await message.answer("The account-age check is not the ID-based one.", parse_mode=None)


@dp.message(Command("express"))
async def cmd_express(message: Message) -> None:
    """Executives only (the GMD, and any ED or CEO linked with /setexec): opens the Express Admission portal."""
    if not await express.exec_of(message.from_user.id):
        return
    url = express.express_url()
    if not url.startswith("https://"):
        await message.answer("The Express Admission portal is being prepared. Please try again shortly.", parse_mode=None)
        return
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
    await message.answer("Tap the button to open the Express Admission portal.", parse_mode=None,
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⚡ Open Express Admission", web_app=WebAppInfo(url=url))]]))


def _id_arg(message: Message) -> int | None:
    parts = (message.text or "").split()
    return int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None


@dp.message(Command("addtester"))
async def cmd_addtester(message: Message) -> None:
    """GMD only: /addtester 123456789 lets that Telegram ID use the RDS before launch."""
    if not overrides.is_gmd(message.from_user.id):
        return
    tid = _id_arg(message)
    if tid is None:
        await message.answer("Usage: /addtester TELEGRAM_ID", parse_mode=None)
        return
    await db.tester_add(tid, message.from_user.id)
    launch.forget_cache()
    await message.answer(f"{tid} can now use the RDS before launch.", parse_mode=None)


@dp.message(Command("removetester"))
async def cmd_removetester(message: Message) -> None:
    if not overrides.is_gmd(message.from_user.id):
        return
    tid = _id_arg(message)
    if tid is None:
        await message.answer("Usage: /removetester TELEGRAM_ID", parse_mode=None)
        return
    await db.tester_remove(tid)
    launch.forget_cache()
    await message.answer(f"{tid} is no longer a tester.", parse_mode=None)


@dp.message(Command("testers"))
async def cmd_testers(message: Message) -> None:
    if not overrides.is_gmd(message.from_user.id):
        return
    testers = sorted(await db.tester_ids())
    state = "OPEN to everyone (LAUNCH_LIVE=1)" if launch.is_live() else "CLOSED: only staff and testers can use the RDS"
    await message.answer(f"Pre-launch gate: {state}.\nStaff always allowed: {len(launch.staff_ids())}.\nTesters added with /addtester: {len(testers)}"
                         + ("\n" + ", ".join(str(t) for t in testers) if testers else ""), parse_mode=None)


@dp.message(Command("erase"))
async def cmd_erase(message: Message) -> None:
    """GMD only, BEFORE launch only: /erase 123456789 removes one test member and everything saved about them."""
    if not overrides.is_gmd(message.from_user.id):
        return
    if launch.is_live():
        await message.answer("The RDS is live, so member data cannot be erased with this command. Erasure requests after launch follow the legal process.", parse_mode=None)
        return
    tid = _id_arg(message)
    if tid is None:
        await message.answer("Usage: /erase TELEGRAM_ID", parse_mode=None)
        return
    await db.erase_member(tid)
    USER_SESSIONS.pop(tid, None)
    await message.answer(f"Everything saved about {tid} has been erased. Executives, denylist profiles, anchors and testers are untouched.", parse_mode=None)


@dp.message(Command("wipeall"))
async def cmd_wipeall(message: Message) -> None:
    """GMD only, BEFORE launch only: the clean slate. Needs a code sent to the GMD's chat: /wipeall, then /wipeall 123456."""
    uid = message.from_user.id
    if not overrides.is_gmd(uid):
        return
    if launch.is_live():
        await message.answer("The RDS is live, so all member data can no longer be wiped.", parse_mode=None)
        return
    parts = (message.text or "").split()
    code = parts[1] if len(parts) > 1 else ""
    need = await denylist._need_code(uid, "wipe ALL member data", {"code": code}, force=True)
    if need is not None:
        status, data = need
        await message.answer(("I sent you a 6-digit code. This deletes EVERY member and all their data. Settings (executives, denylist profiles, anchors, testers) are kept. "
                              "To go ahead, send /wipeall followed by the code.") if status == 202 else data.get("error", "That did not work."), parse_mode=None)
        return
    await db.wipe_members()
    USER_SESSIONS.clear()
    launch.forget_cache()
    await message.answer("Done. Every member and all member data have been wiped. Settings are kept. The next /start is a brand-new member.", parse_mode=None)


@dp.message(Command("setexec"))
async def cmd_setexec(message: Message) -> None:
    """GMD only: /setexec ED2 123456789 Ada Obi  links an executive code to a person. /setexec ED2 0 unlinks it."""
    if not overrides.is_gmd(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) < 3 or not parts[2].isdigit():
        await message.answer("Usage: /setexec CODE TELEGRAM_ID [Name]   for example  /setexec ED2 123456789 Ada Obi   (use 0 to unlink)", parse_mode=None)
        return
    ok, text = await executives.register(parts[1], int(parts[2]) or None, parts[3] if len(parts) > 3 else None)
    await message.answer(text, parse_mode=None)


@dp.message(Command("execs"))
async def cmd_execs(message: Message) -> None:
    if not overrides.is_gmd(message.from_user.id):
        return
    ex = await executives.all_execs()
    linked = [e for e in ex.values() if e["telegram_id"]]
    lines = [f"{e['code']}: {e['name']} ({e['telegram_id']})" for e in linked]
    await message.answer(f"{len(linked)} of {len(ex)} executives are linked.\n" + "\n".join(lines), parse_mode=None)


@dp.message(Command("gmd"))
async def cmd_gmd(message: Message) -> None:
    """The GMD's entry point. Nobody else gets any answer."""
    if not overrides.is_gmd(message.from_user.id):
        return
    url = denylist.page_url()
    if not url.startswith("https://"):
        await message.answer("The GMD screen is not ready yet: PORTAL_URL is not set.", parse_mode=None)
        return
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🛡 Admission Denylist", web_app=WebAppInfo(url=url))]])
    await message.answer("GMD tools", reply_markup=markup, parse_mode=None)


@dp.message(Command("upgraded"))
async def cmd_upgraded(message: Message) -> None:
    """The all-clear for ROPS: the founder says the server upgrade is done (optionally with the new memory in MB)."""
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split()
    new_limit = float(parts[1]) if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit() else None
    await message.answer(rops.STATE.confirm(new_limit), parse_mode=None)


@dp.message(Command("resetme"))
async def cmd_resetme(message: Message) -> None:
    """Testing helper: wipes the tester's saved progress and restarts the whole flow."""
    user_id = message.from_user.id
    if user_id not in ADMIN_IDS:
        return
    await db.safe(db.reset_member(user_id))
    await begin_flow(user_id, message.from_user.first_name or "Leno", message.message_id)


# --- STEP 2: LOAD SONG & LYRICS ---
@dp.callback_query(F.data.startswith("lang:"))
async def on_lang(cb: CallbackQuery) -> None:
    lang = cb.data.split(":", 1)[1]
    user_id = cb.from_user.id
    cfg = CONFIGS.get(lang)
    session = USER_SESSIONS.get(user_id)

    if cfg is None:
        await safe_answer(cb)
        return

    # Self-heal: if the bot was restarted, the old greeting buttons still work
    if session is None:
        session = new_session()
        USER_SESSIONS[user_id] = session
        if cb.message:
            session["to_wipe"].append(cb.message.message_id)

    # Ignore double taps / taps while already loading or listening
    if session["phase"] != "greeting":
        await safe_answer(cb)
        return
    session["phase"] = "loading"
    await safe_answer(cb)

    session["lang"] = lang

    # 1. Audio track
    try:
        audio_msg = await bot.copy_message(
            chat_id=user_id, from_chat_id=CHANNEL_ID, message_id=cfg["msg_id"]
        )
        session["to_wipe"].append(audio_msg.message_id)
    except Exception as e:
        log.error("Audio copy failed: %s", e)
        err = await bot.send_message(
            chat_id=user_id,
            text="⚠️ Could not load track audio. Please try again.",
            parse_mode=None,
        )
        session["to_wipe"].append(err.message_id)
        session["phase"] = "greeting"
        return

    # Reference clock starts the moment the track is in the user's chat
    session["end_time"] = time.monotonic() + cfg["duration"]

    # 2. Lyrics
    lyrics_text = EN_LYRICS if lang == "en" else PIDGIN_LYRICS
    lyrics_msg = await bot.send_message(chat_id=user_id, text=lyrics_text, parse_mode=ParseMode.HTML)
    session["to_wipe"].append(lyrics_msg.message_id)

    # 3. Control message (instructions live on the buttons, duration on the first one)
    control = await bot.send_message(
        chat_id=user_id, text=INSTRUCTIONS, reply_markup=listening_keyboard(cfg["duration"])
    )
    session["to_wipe"].append(control.message_id)
    session["control_msg"] = control.message_id
    session["phase"] = "listening"

    # User restarted mid-load: clean up what we just sent
    if USER_SESSIONS.get(user_id) is not session:
        await wipe_chat(user_id, session)
        return

    asyncio.create_task(db.safe(db.save_run(
        user_id, lang, datetime.now(timezone.utc) + timedelta(seconds=cfg["duration"]), control.message_id)))

    # One lightweight sleeping task per user (a single edit when the song ends)
    session["task"] = asyncio.create_task(complete_after(user_id, session))
    log.info("Timer started for user %s: %ss (%s)", user_id, cfg["duration"], lang)


@dp.callback_query(F.data == "noop")
async def on_noop(cb: CallbackQuery) -> None:
    await safe_answer(cb)


async def safe_answer(cb: CallbackQuery, *args, **kwargs) -> None:
    """Answer a button tap. If Telegram refuses (for example the tap is too old after the bot woke up from
    sleep), carry on anyway: a failed answer must never stop the work that follows, such as the clean sweep."""
    try:
        await cb.answer(*args, **kwargs)
    except Exception as e:
        log.info("Button answer skipped: %s", e)


async def recover_session(user_id: int, cb: CallbackQuery) -> dict | None:
    """After a restart or a sleep the bot forgets its in-memory sessions. Rebuild the listening session from the
    countdown that was saved in the database, so the buttons keep working."""
    try:
        run = await db.get_run(user_id)
    except Exception:
        log.exception("Could not read the saved Anthem run for %s", user_id)
        return None
    if not run:
        return None
    remaining = max(0.0, (run["ends_at"] - datetime.now(timezone.utc)).total_seconds())
    tapped = cb.message.message_id if cb.message else None
    session = new_session()
    session.update(phase="listening", lang=run.get("lang"), end_time=time.monotonic() + remaining,
                   control_msg=run.get("control_msg") or tapped)
    session["to_wipe"] = [i for i in dict.fromkeys([run.get("control_msg"), tapped]) if i]
    USER_SESSIONS[user_id] = session
    log.info("Recovered the Anthem session for user %s (%.0fs left)", user_id, remaining)
    return session


# --- STEP 3: ON-DEMAND ANTI-CHEAT GATEKEEPER ---
@dp.callback_query(F.data == "unlock")
async def on_unlock(cb: CallbackQuery) -> None:
    user_id = cb.from_user.id
    session = USER_SESSIONS.get(user_id) or await recover_session(user_id, cb)

    if not session or session.get("phase") not in ("listening", "complete"):
        await safe_answer(cb, "Session expired. Please execute /start to begin.", show_alert=True)
        return

    remaining = secs_left(session)
    if remaining > 0:
        await safe_answer(cb, 
            f"🔒 Please listen fully to unlock the Sanctuary.\n"
            f"⏳ ({remaining} seconds remaining).",
            show_alert=True,
        )
    else:
        # Time is up but the timer task hasn't morphed the buttons yet: do it now
        await safe_answer(cb)
        await show_complete(user_id, session)


# --- STEP 4: THE IMMACULATE CLEAN SWEEP ---
@dp.callback_query(F.data == "confirm")
async def on_confirm(cb: CallbackQuery) -> None:
    user_id = cb.from_user.id
    session = USER_SESSIONS.get(user_id)
    if session is None:
        session = await recover_session(user_id, cb)
    if session is None:
        # No record at all (for example the database is off and the bot restarted). The Confirm button only
        # exists once the countdown has finished, so accept it and still do the clean sweep.
        session = new_session()
        session.update(phase="complete", lang=None, end_time=0.0,
                       control_msg=cb.message.message_id if cb.message else None,
                       to_wipe=[cb.message.message_id] if cb.message else [])
        USER_SESSIONS[user_id] = session
        log.info("Confirm from user %s with no saved session: accepted", user_id)

    if session.get("phase") in ("confirming", "portal_wait", "portal", "terms", "done"):
        await safe_answer(cb)          # a double tap or a late tap: nothing more to do
        return
    if session.get("phase") not in ("listening", "complete"):
        await safe_answer(cb, "Session expired. Please execute /start to begin.", show_alert=True)
        return

    # Server-side check: never trust the button alone
    remaining = secs_left(session)
    if remaining > 0:
        await safe_answer(cb, 
            f"🔒 Please listen fully to unlock the Sanctuary.\n"
            f"⏳ ({remaining} seconds remaining).",
            show_alert=True,
        )
        return

    session["phase"] = "confirming"  # blocks double taps
    await safe_answer(cb)
    asyncio.create_task(db.safe(db.record_anthem_complete(user_id, session.get("lang"))))

    # Wipe audio, lyrics, control message, greeting and the user's /start (this user only)
    await total_sweep(user_id, session)

    # Fresh slate: print Phase 2
    await portal.handoff(bot, user_id, session, lambda: USER_SESSIONS.get(user_id) is session)


# --- FALLBACKS ---
@dp.message()
async def any_other_message(message: Message) -> None:
    """If a user with no active session writes anything, start the flow for them."""
    user_id = message.from_user.id
    session = USER_SESSIONS.get(user_id)
    if session is None or session.get("phase") == "done":
        log.info("Message from %s with no active session: starting flow", user_id)
        await begin_flow(user_id, message.from_user.first_name or "Leno", message.message_id)


@dp.error()
async def on_error(event: ErrorEvent) -> bool:
    log.error("Unhandled error: %s", event.exception, exc_info=event.exception)
    return True


# --- WEEKLY CHECK-IN BUTTON (RDS Bubbling Community) ---
@dp.callback_query(F.data.startswith("ci:"))
async def on_checkin(cb: CallbackQuery) -> None:
    _, message = await checkin.handle_tap(cb.from_user.id, cb.data[3:], datetime.now(LAGOS))
    await safe_answer(cb, message, show_alert=True)


# --- PORTAL FINISHED: move the member on in the chat ---
_terms_locks: dict[int, asyncio.Lock] = {}


STALE_NOTE = "✅ Introduction to RNL completed."


async def retire_stale(chat_id: int, ids: list[int]) -> int:
    """Telegram will not let a bot delete a message older than 48 hours. For any remembered message that survived the sweep, remove its
    button and replace its text with a plain note, so it can no longer be tapped. A message that was already deleted is simply skipped."""
    done = 0
    for mid in sorted(set(i for i in ids if i)):
        try:
            await bot.edit_message_text(chat_id=chat_id, message_id=mid, text=STALE_NOTE, reply_markup=None, parse_mode=None)
            done += 1
        except Exception:
            pass                                          # already deleted (the normal case), or not editable
    return done


async def next_step(user_id: int, session: dict) -> str:
    """Sends whichever step this member is really at: Terms, Onboarding, the Agreements, or an all-clear. Returns its name."""
    data = terms_text.load()
    signed = bool(db.enabled() and data["sha"] and await db.terms_acceptance(user_id, data["sha"]))
    if not signed:
        await terms.start(bot, user_id, session)
        return "terms"
    prof = await db.doc_get("profile", user_id)
    if prof and prof.get("status") == "approved":
        if (await db.doc_get("msla", user_id) or {}).get("accepted"):
            msg = await bot.send_message(chat_id=user_id, text="✅ You have completed onboarding. The FSSO hub will appear here shortly.", parse_mode=None)
            session["to_wipe"] = [msg.message_id]
            return "all_done"
        await msla.start(bot, user_id)
        return "msla"
    await terms.profiling_step(bot, user_id, session)
    return "onboarding"


async def ensure_terms_step(user_id: int) -> None:
    """Runs only when the member taps 'Continue in the chat'.
    1) The Welcome message is swept away FIRST (the full clean sweep, then a plain note on any message Telegram refuses to delete).
    2) The step the member is really at replaces it: the Terms button for a member who has not signed yet.
    A per-member lock makes a double tap harmless, and a failure restores the Welcome so the member is never stranded."""
    lock = _terms_locks.setdefault(user_id, asyncio.Lock())
    if lock.locked():
        log.info("Continue tapped by %s while a hand-off is already running; ignored", user_id)
        return
    async with lock:
        log.info("Continue tapped by %s: hand-off started", user_id)
        session = USER_SESSIONS.get(user_id)
        if session is None:                              # the bot was restarted since the Anthem
            session = new_session()
            USER_SESSIONS[user_id] = session
        remembered = [i for i in session.get("to_wipe", []) if i]
        try:
            remembered += [i for i in (await db.flow_ids(user_id)).values() if i and i not in remembered]
            await db.flow_clear(user_id)
        except Exception:
            log.exception("Could not read the saved step messages for %s", user_id)
        session["to_wipe"] = list(remembered)
        try:
            await total_sweep(user_id, session)              # 1. the Welcome is swept FIRST
        except Exception:
            log.exception("Clean sweep failed for %s", user_id)
        retired = await retire_stale(user_id, remembered)
        log.info("Sweep done for %s: %d remembered message(s), %d too old to delete and neutralised", user_id, len(remembered), retired)
        try:
            step = await next_step(user_id, session)         # 2. then the right next step replaces it
        except Exception:
            log.exception("Next step failed for %s; restoring the Welcome so the member is not stranded", user_id)
            await portal.handoff(bot, user_id, session, lambda: True)
            return
        log.info("Hand-off for %s finished: sent the %s step", user_id, step)


portal.on_complete = None            # the next step is sent only when the member taps 'Continue in the chat'
portal.on_continue = ensure_terms_step


async def terms_signed(user_id: int, record: dict) -> None:
    """Runs once when a member signs the Terms and Conditions: receipt, copy, and the move to Lead Profiling."""
    session = USER_SESSIONS.get(user_id)
    if session is None:
        session = new_session()
        USER_SESSIONS[user_id] = session
    await terms.finish(bot, user_id, session, record)
    log.info("Terms signed by user %s (version %s)", user_id, record["version"])


terms.on_signed = terms_signed


# --- WEB FRAMEWORK STATUS PORTS ---
async def health_handler(request):
    return web.Response(text=f"Server Online. Version {version.VERSION}")


async def start_web_server():
    app = web.Application(client_max_size=4 * 1024 ** 2, middlewares=[security.middleware])      # room for the selfie; limits and headers on everything
    app.router.add_get("/", health_handler)
    app.router.add_get("/portal", portal.portal_page)
    app.router.add_get("/api/progress", portal.api_get_progress)
    app.router.add_post("/api/progress/read", portal.api_mark_read)
    app.router.add_post("/api/progress/continue", portal.api_continue)
    app.router.add_get("/terms", terms_web.page)
    app.router.add_get("/api/terms/state", terms_web.api_state)
    app.router.add_get("/api/terms/block/{n}", terms_web.api_block)
    app.router.add_post("/api/terms/read", terms_web.api_read)
    app.router.add_post("/api/terms/sign", terms_web.api_sign)
    app.router.add_post("/api/terms/otp/send", terms_web.api_otp_send)
    app.router.add_post("/api/terms/otp/verify", terms_web.api_otp_verify)
    app.router.add_post("/csp-report", security.csp_report)
    app.router.add_get("/express", express_web.page)
    app.router.add_get("/api/express/state", express_web.api_state)
    app.router.add_post("/api/express/submit", express_web.api_submit)
    app.router.add_post("/api/express/cancel", express_web.api_cancel)
    app.router.add_post("/api/onboarding/express", profiling_web.api_express)
    app.router.add_get("/msla", msla_web.page)
    app.router.add_get("/api/msla/state", msla_web.api_state)
    app.router.add_post("/api/msla/read", msla_web.api_read)
    app.router.add_post("/api/msla/accept", msla_web.api_accept)
    app.router.add_get("/onboarding", profiling_web.page)
    app.router.add_get("/api/onboarding/state", profiling_web.api_state)
    app.router.add_post("/api/onboarding/gate1", profiling_web.api_gate1)
    app.router.add_post("/api/onboarding/gate2", profiling_web.api_gate2)
    app.router.add_post("/api/onboarding/gate3", profiling_web.api_gate3)
    app.router.add_get("/api/onboarding/g/state", profiling_web.api_g_state)
    app.router.add_post("/api/onboarding/g/nin", profiling_web.api_g_nin)
    app.router.add_post("/api/onboarding/g/attest", profiling_web.api_g_attest)
    app.router.add_get("/privacy", privacy_web.page)
    app.router.add_get("/gmd/denylist", denylist_web.page)
    app.router.add_get("/api/denylist", denylist_web.api_list)
    app.router.add_post("/api/denylist/add", denylist_web.api_add)
    app.router.add_post("/api/denylist/invalidate", denylist_web.api_invalidate)
    app.router.add_post("/api/denylist/review", denylist_web.api_review)
    app.router.add_get("/api/denylist/banks", denylist_web.api_banks)
    app.router.add_get("/api/onboarding/banks", profiling_web.api_banks)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    log.info(f"Web server running on port {port}")


async def start_bot_polling():
    log.info("Launching bot polling engine... (version %s)", version.VERSION)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


async def main():
    try:
        await db.init()
    except db.DatabaseUnavailable as e:
        log.critical("STOPPING: %s", e)
        raise SystemExit(1)                              # Render shows the deploy as failed and keeps the previous version running
    log.info("RDS version %s", version.VERSION)
    log.info("Pre-launch gate: %s", "OPEN (LAUNCH_LIVE=1)" if launch.is_live() else "CLOSED: only staff and testers can use the RDS")
    if not os.getenv("DENYLIST_PEPPER", "").strip():
        log.warning("DENYLIST_PEPPER is not set: saved NIN fingerprints will stop matching if BOT_TOKEN ever changes. Set it once on Render and never change it.")
    profiling.bot = bot
    denylist.bot = bot                                   # sends the GMD's confirmation codes
    denylist.on_cleared = profiling.restart_after_review
    msla.bot = bot
    try:
        profiling.bot_username = (await bot.get_me()).username or ""
    except Exception:
        log.exception("Could not read the bot's username (guarantor links need it)")
    if not os.getenv("VAULT_KEY", "").strip():
        log.warning("VAULT_KEY is not set: Lead Profiling cannot store NINs or photo tokens until it is.")
    jobs = [start_web_server(), start_bot_polling()]
    if db.enabled():
        jobs.append(fraud_job.run(bot, executives.executive_of))
        jobs.append(profiling.run(bot))
    else:
        log.info("No database: the daily fraud scan is switched off.")
    if COMMUNITY_CHAT_ID.lstrip("-").isdigit():
        jobs.append(checkin.run(bot, int(COMMUNITY_CHAT_ID), ADMIN_IDS, COMMUNITY_INVITE_LINK))
    else:
        log.info("COMMUNITY_CHAT_ID not set: the weekly check-in is switched off.")
    if ADMIN_IDS:
        jobs.append(rops.run(bot, ADMIN_IDS, lambda: len(USER_SESSIONS)))
    await asyncio.gather(*jobs)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
