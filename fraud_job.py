"""
The daily fraud scan: reads each member's recorded events (db.events), runs the ladder in fraud.py, and tells the right people.

  - Once a day, from 7 am Lagos time.
  - Only members whose level went UP are reported, so nobody is reported twice for the same thing.
  - near-fraud and actual fraud go to the GMD and the member's executive; a notice goes to the executive.
  - The database does not yet say which executive a member belongs to. Until `executive_of` is given, every report goes to the GMD
    (marked "no executive assigned yet"), so nothing is lost.
It only REPORTS. It never bans, fines or changes anything.
"""
import asyncio
import logging
from datetime import datetime, timedelta

import db
import fraud
import overrides
from rules_engine import LAGOS

log = logging.getLogger("repellano.fraudjob")
SCAN_HOUR = 7


async def run_scan(bot, now: datetime, executive_of=None) -> list[dict]:
    since = now - timedelta(days=fraud.WINDOW_DAYS)
    members: dict[int, list] = {}
    for tid, kind, at in await db.timed_events(tuple(fraud.SIGNALS), since):
        members.setdefault(tid, []).append({"kind": kind, "at": at})
    previous = await db.fraud_levels()
    import express
    reports = fraud.scan(members, previous, now, await express.express_ids())
    for tid in set(members) | set(previous):                       # remember every change, including a member who has cleared
        level = fraud.assess(members.get(tid, []), now)["level"]
        if level != previous.get(tid, "clear"):
            await db.fraud_set_level(tid, level)
    for rep in reports:
        tid = rep["telegram_id"]
        name = await db.first_name(tid) or f"member {tid}"
        text = fraud.report_text(rep, name) + f"\nTelegram ID: {tid}"
        to = set()
        exec_id = await executive_of(tid) if executive_of else None
        if "gmd" in rep["tell"]:
            to |= set(overrides.GMD_IDS)
        if "executive" in rep["tell"]:
            if exec_id:
                to.add(exec_id)
            else:
                to |= set(overrides.GMD_IDS)
                text += "\n(No executive is assigned to this member yet, so this report came to you.)"
        for chat_id in to:
            try:
                await bot.send_message(chat_id=chat_id, text=text, parse_mode=None)
            except Exception as e:
                log.info("Fraud report to %s not delivered: %s", chat_id, e)
    return reports


async def run(bot, executive_of=None) -> None:
    """Runs for as long as the bot runs; looks every 15 minutes and scans once a day."""
    log.info("Daily fraud scan is ON")
    while True:
        try:
            now = datetime.now(LAGOS)
            if now.hour >= SCAN_HOUR and await db.mark_job(f"fraud_scan:{now.date().isoformat()}"):
                found = await run_scan(bot, now, executive_of)
                log.info("Fraud scan done: %d report(s)", len(found))
        except Exception:
            log.exception("Fraud scan failed (it will be tried again tomorrow)")
        await asyncio.sleep(900)


if __name__ == "__main__":
    from datetime import timezone

    class FakeBot:
        def __init__(self): self.sent = []
        async def send_message(self, chat_id, text, parse_mode=None): self.sent.append((chat_id, text))

    async def demo():
        overrides.GMD_IDS = {99}
        bot = FakeBot()
        await db.log_event(1, "document_forged_confirmed", None)          # confirmed deceit: actual fraud
        await db.log_event(2, "missed_checkin", "w1")                     # 0.25: clear
        await db.log_event(3, "funding_reminder", None)                   # 1.0: a notice
        now = datetime.now(timezone.utc)                                  # taken after the events, as in real life
        got = await run_scan(bot, now)
        assert sorted(r["telegram_id"] for r in got) == [1, 3], got
        assert all(chat == 99 for chat, _ in bot.sent) and any("ACTUAL FRAUD" in t for _, t in bot.sent) and any("No executive" in t for _, t in bot.sent)
        bot2 = FakeBot()
        assert await run_scan(bot2, now) == [] and bot2.sent == []        # nobody is reported twice
        got = await run_scan(bot2, now, executive_of=None)
        assert got == []
        print("fraud_job self-check passed")
    asyncio.run(demo())
