"""
Phase 3: Terms and Conditions (T&C).

The customer reads and signs the Terms and Conditions (T&C) before anything else. The full text is
still to come, so for now this step shows a short placeholder. Customers do NOT see the general
rules: those are enforced by the system at the back end, and the few the customer must know are
written into the T&C.
"""
from aiogram import Bot
from aiogram.enums import ParseMode

TEXT = (
    "📄 <b>Phase 3: Terms and Conditions</b>\n\n"
    "You have completed the introduction. Your next step is to read and sign the "
    "Terms and Conditions.\n\n"
    "<i>The Terms and Conditions will appear here shortly.</i>"
)


async def start(bot: Bot, user_id: int, session: dict) -> None:
    msg = await bot.send_message(chat_id=user_id, text=TEXT, parse_mode=ParseMode.HTML)
    session["phase"] = "terms"
    session["to_wipe"] = [msg.message_id]  # so a later /start can wipe it
