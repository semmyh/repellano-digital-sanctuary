"""
The executives (Part 3 and Part 13): GMD, ED1 to ED11 and CEO1 to CEO50.

The names are placeholders until the GMD links a real person to each one with  /setexec CODE TELEGRAM_ID [Name]  (see bot.py).
  - A lead picks a referring executive at Gate 2; NONE means the round robin.
  - Round robin: among ACTIVE executives (those linked to a Telegram ID, the GMD included) the one who was assigned a lead longest
    ago gets the next one; one never assigned counts as oldest; ties go to the earlier name in the list.
  - A lead's owner decides the income split (rules_engine.split_income) and who hears about the member's fraud level (fraud_job).
"""
from datetime import datetime, timezone

import db
import overrides
from rules_engine import REFERRING_EXECS


def role_of(code: str) -> str:
    return "gmd" if code == "GMD" else "ed" if code.startswith("ED") else "ceo"


async def all_execs() -> dict:
    stored = dict(await db.doc_list("exec"))
    out = {}
    for code in REFERRING_EXECS:
        row = stored.get(code) or {}
        tid = row.get("telegram_id")
        if code == "GMD" and not tid and overrides.GMD_IDS:
            tid = min(overrides.GMD_IDS)
        out[code] = {"code": code, "role": role_of(code), "telegram_id": tid, "name": row.get("name") or code, "last_assigned": row.get("last_assigned")}
    return out


async def register(code: str, telegram_id: int | None, name: str | None = None) -> tuple[bool, str]:
    code = (code or "").upper()
    if code not in REFERRING_EXECS:
        return False, "Unknown executive code. Use GMD, ED1 to ED11 or CEO1 to CEO50."
    row = await db.doc_get("exec", code) or {}
    row.update(telegram_id=telegram_id, name=(name or row.get("name") or code))
    await db.doc_put("exec", code, row)
    return True, f"{code} is now {'linked to ' + str(telegram_id) if telegram_id else 'unlinked'}."


def pick_round_robin(execs: dict) -> str:
    active = [c for c in REFERRING_EXECS if execs[c]["telegram_id"]]
    if not active:
        return "GMD"                                   # nobody is linked yet: the GMD keeps the lead
    def key(code):
        when = execs[code]["last_assigned"]
        return (when is not None, when or "", REFERRING_EXECS.index(code))
    return min(active, key=key)


async def assign_lead(tid: int, choice: str) -> str:
    """choice: 'NONE' or an executive code. Records the owner and the time, and returns the code."""
    execs = await all_execs()
    choice = (choice or "NONE").upper()
    if choice == "NONE":
        code = pick_round_robin(execs)
    elif choice in execs:
        code = choice
    else:
        raise ValueError("unknown executive")
    row = await db.doc_get("exec", code) or {}
    row["last_assigned"] = datetime.now(timezone.utc).isoformat()
    await db.doc_put("exec", code, row)
    await db.doc_put("owner", tid, {"code": code, "at": row["last_assigned"]})
    return code


async def owner_of(tid: int) -> str | None:
    row = await db.doc_get("owner", tid)
    return row["code"] if row else None


async def lead_owner_role(tid: int) -> str | None:
    """'ed', 'ceo' or 'gmd': the key rules_engine.split_income needs."""
    code = await owner_of(tid)
    return role_of(code) if code else None


async def executive_of(tid: int) -> int | None:
    """The Telegram ID of the executive a member belongs to (None if unknown or not linked yet). fraud_job uses this."""
    code = await owner_of(tid)
    return (await all_execs())[code]["telegram_id"] if code else None


def notice_text(name: str, guarantor_name: str) -> str:
    return (f"New Verified High-Trust Lead. Name: {name}. Guarantor: {guarantor_name} (age 25 or over). "
            "Status: Attestation signed (YES). This lead is now in your queue.")


if __name__ == "__main__":
    import asyncio

    async def demo():
        overrides.GMD_IDS = {99}
        assert (await all_execs())["GMD"]["telegram_id"] == 99 and len(await all_execs()) == 62
        assert not (await register("ed99", 5))[0] and (await register("ed2", 202, "Ada"))[0] and (await register("CEO1", 301))[0]
        got = [await assign_lead(t, "none") for t in range(1, 6)]
        assert got == ["GMD", "ED2", "CEO1", "GMD", "ED2"], got          # round robin over the three linked executives only
        assert await assign_lead(10, "CEO7") == "CEO7" and await owner_of(10) == "CEO7" and await lead_owner_role(10) == "ceo"
        assert await executive_of(10) is None and await executive_of(2) == 202 and await executive_of(1) == 99
        print("executives self-check passed")
    asyncio.run(demo())
