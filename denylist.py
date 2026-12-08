"""
The admission denylist, kept by the GMD only.

The GMD fills a form with any of a person's identifiers: a Telegram username, a Telegram ID, a NIN (kept only as a keyed
fingerprint), or a first name and surname together. Once the rule is locked in it cannot be edited. The RDS acts on it at Lead Profiling and Onboarding until
the GMD invalidates it, with a reason. A person who matches ANY ONE identifier of an active rule is not admitted and is told only
"Admission Not Available", with no reason and no waiver. Every rule, invalidation and block is saved, and the GMD is told of each block.
"""
import hashlib
import hmac
import logging
import os
import re
import unicodedata
from datetime import timezone

import db
import overrides

log = logging.getLogger("repellano.denylist")

USERNAME = re.compile(r"^[a-z][a-z0-9_]{4,31}$")        # Telegram usernames are 5 to 32 characters
MIN_REASON_CHARS = 15
DENIED_TEXT = "🚫 <b>Disqualified</b>\n\nAdmission Not Available: we are unable to admit you at this time."


def page_url() -> str:
    import os
    explicit = os.getenv("DENYLIST_URL", "").strip()
    if explicit:
        return explicit
    import portal
    base = portal.portal_url()
    return base[:-len("/portal")] + "/gmd/denylist" if base.endswith("/portal") else ""


KIND_LABEL = {"telegram_id": "Telegram ID", "username": "username", "name": "name", "nin": "NIN"}


def nin_key(nin: str) -> str:
    """A keyed fingerprint of a NIN. The denylist never stores the NIN itself, only this fingerprint (and the last 4 digits for display)."""
    key = (os.getenv("DENYLIST_PEPPER") or os.getenv("BOT_TOKEN") or "rds").encode("utf-8")
    return hmac.new(key, re.sub(r"\D", "", str(nin)).encode("utf-8"), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------------------------
# Tidying identifiers so that '@Ada_Obi', 'ada_obi' and 'https://t.me/Ada_Obi' are the same, and 'ÀDA  obi' equals 'Ada Obi'
# ---------------------------------------------------------------------------------------------
def norm_username(s) -> str:
    s = (s or "").strip()
    s = re.sub(r"^(?:https?://)?(?:t\.me/|telegram\.me/)", "", s, flags=re.I)
    return s.lstrip("@").strip().lower()


def norm_name(s) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _tokens(s) -> set[str]:
    return set(norm_name(s).split())


def validate_new(form: dict) -> tuple[dict | None, str | None]:
    """Returns (clean rule, None) or (None, what to tell the GMD)."""
    username = norm_username(form.get("username"))
    raw_id = str(form.get("telegram_id") or "").strip()
    first, surname = norm_name(form.get("first_name")), norm_name(form.get("surname"))
    raw_nin = re.sub(r"\D", "", str(form.get("nin") or ""))
    note = (form.get("note") or "").strip()[:500]
    if not (username or raw_id or first or surname or raw_nin):
        return None, "Fill in at least one identifier: a Telegram username, a Telegram ID, a NIN, or a first name and surname."
    if raw_nin and len(raw_nin) != 11:
        return None, "A NIN has 11 digits."
    if username and not USERNAME.match(username):
        return None, "A Telegram username has 5 to 32 letters, numbers or underscores, and starts with a letter."
    telegram_id = None
    if raw_id:
        if not raw_id.isdigit() or not 5 <= len(raw_id) <= 15 or int(raw_id) <= 0:
            return None, "A Telegram ID is a number of 5 to 15 digits."
        telegram_id = int(raw_id)
    if bool(first) != bool(surname):
        return None, "Give both the first name and the surname, or leave both empty."
    return {"username": username or None, "telegram_id": telegram_id, "first_name": first or None, "surname": surname or None,
            "nin_hash": nin_key(raw_nin) if raw_nin else None, "nin_last4": raw_nin[-4:] if raw_nin else None, "note": note or None}, None


def matches(rule: dict, candidate: dict) -> list[str]:
    """Which identifiers of the rule fit this person. One is enough to be stopped.
    candidate: {"telegram_id": int, "username": str|None, "names": [full names as Telegram, the member or the NIN gave them]}"""
    hit = []
    if rule.get("telegram_id") and candidate.get("telegram_id") == rule["telegram_id"]:
        hit.append("telegram_id")
    if rule.get("username") and norm_username(candidate.get("username")) == rule["username"]:
        hit.append("username")
    if rule.get("nin_hash") and candidate.get("nin") and hmac.compare_digest(nin_key(candidate["nin"]), rule["nin_hash"]):
        hit.append("nin")
    if rule.get("first_name") and rule.get("surname"):
        first, last = _tokens(rule["first_name"]), _tokens(rule["surname"])
        for name in candidate.get("names") or []:
            toks = _tokens(name)
            if len(toks) >= 2 and first <= toks and last <= toks:      # a NIN name may also carry a middle name
                hit.append("name")
                break
    return hit


async def check(candidate: dict) -> dict | None:
    """Looks the person up against every ACTIVE rule. Returns {"rule_id", "matched"} for the first rule that fits, and records the block."""
    for rule in await db.deny_rules():
        if not rule["active"]:
            continue
        hit = matches(rule, candidate)
        if hit:
            await db.deny_hit(rule["id"], candidate["telegram_id"], ",".join(hit))
            return {"rule_id": rule["id"], "matched": hit}
    return None


async def check_member(bot, user_id: int, extra_names=(), nin: str | None = None) -> bool:
    """True if this person is on the denylist. Telegram's own details (ID, username, name) are used, plus any official name given."""
    username, names = None, list(extra_names)
    try:
        chat = await bot.get_chat(user_id)
        username = getattr(chat, "username", None)
        full = " ".join(p for p in (getattr(chat, "first_name", None), getattr(chat, "last_name", None)) if p)
        if full:
            names.append(full)
    except Exception as e:
        log.info("Could not read Telegram's details for %s: %s", user_id, e)
    found = await check({"telegram_id": user_id, "username": username, "names": names, "nin": nin})
    if found is None:
        return False
    text = (f"🛡 Admission denylist: a person was stopped at Lead Profiling.\nTelegram ID {user_id}"
            + (f", @{username}" if username else "") + (f", {names[-1]}" if names else "")
            + f"\nRule {found['rule_id']} matched on: {', '.join(KIND_LABEL[k] for k in found['matched'])}.")
    for gmd in sorted(overrides.GMD_IDS):
        try:
            await bot.send_message(chat_id=gmd, text=text, parse_mode=None)
        except Exception as e:
            log.info("Could not tell the GMD %s: %s", gmd, e)
    return True


# ---------------------------------------------------------------------------------------------
# The GMD's form (all three calls refuse anyone who is not the GMD)
# ---------------------------------------------------------------------------------------------
def _view(rule: dict, hits: dict) -> dict:
    def when(v):
        return v.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC") if hasattr(v, "astimezone") and v else None
    return {"id": rule["id"], "username": rule.get("username"), "telegram_id": rule.get("telegram_id"), "first_name": rule.get("first_name"),
            "surname": rule.get("surname"), "nin_last4": rule.get("nin_last4"), "note": rule.get("note"), "active": rule["active"], "created_at": when(rule.get("created_at")),
            "invalidated_at": when(rule.get("invalidated_at")), "invalidation_reason": rule.get("invalidation_reason"),
            "stopped": hits.get(rule["id"], 0)}


async def api_list(user_id: int) -> tuple[int, dict]:
    if not overrides.is_gmd(user_id):
        return 403, {"error": "This page is for the GMD only."}
    hits = await db.deny_hit_counts()
    return 200, {"rules": [_view(r, hits) for r in await db.deny_rules()]}


async def api_add(user_id: int, body: dict) -> tuple[int, dict]:
    if not overrides.is_gmd(user_id):
        return 403, {"error": "This page is for the GMD only."}
    clean, problem = validate_new(body)
    if problem:
        return 400, {"error": problem}
    for r in await db.deny_rules():
        if r["active"] and all(r.get(k) == clean[k] for k in ("username", "telegram_id", "first_name", "surname", "nin_hash")):
            return 409, {"error": f"Rule {r['id']} already covers exactly this."}
    rule_id = await db.deny_add(dict(clean, created_by=user_id))
    log.info("Denylist rule %s locked in by the GMD %s", rule_id, user_id)
    return 200, {"id": rule_id}


async def api_invalidate(user_id: int, body: dict) -> tuple[int, dict]:
    if not overrides.is_gmd(user_id):
        return 403, {"error": "This page is for the GMD only."}
    try:
        rule_id = int(body.get("id"))
    except (TypeError, ValueError):
        return 400, {"error": "bad request"}
    reason = (body.get("reason") or "").strip()
    if len(reason) < MIN_REASON_CHARS:
        return 400, {"error": f"Please give a reason of at least {MIN_REASON_CHARS} characters."}
    if not await db.deny_invalidate(rule_id, user_id, reason[:500]):
        return 409, {"error": "That rule is not active."}
    log.info("Denylist rule %s invalidated by the GMD %s", rule_id, user_id)
    return 200, {"ok": True}


if __name__ == "__main__":
    assert norm_username("@Ada_Obi") == "ada_obi" and norm_username("https://t.me/Ada_Obi") == "ada_obi" and norm_name("  ÀDA   Öbi ") == "ada obi"
    ok, err = validate_new({"username": "@Ada_Obi", "telegram_id": "12345678", "first_name": "Ada", "surname": "Obi"}); assert err is None and ok["telegram_id"] == 12345678
    assert validate_new({})[1] and validate_new({"username": "ab"})[1] and validate_new({"telegram_id": "12a"})[1] and validate_new({"first_name": "Ada"})[1]
    r = {"username": "ada_obi", "telegram_id": 555555, "first_name": "ada", "surname": "obi"}
    assert matches(r, {"telegram_id": 555555}) == ["telegram_id"] and matches(r, {"telegram_id": 1, "username": "ADA_OBI"}) == ["username"]
    assert matches(r, {"telegram_id": 1, "names": ["Ada Chinwe Obi"]}) == ["name"] and matches(r, {"telegram_id": 1, "names": ["Ada Eze"]}) == []
    assert matches(r, {"telegram_id": 1, "names": ["Obi"]}) == [] and matches({"username": "x" * 5}, {"telegram_id": 1, "username": None}) == []
    assert matches(r, {"telegram_id": 555555, "username": "ada_obi", "names": ["Ada Obi"]}) == ["telegram_id", "username", "name"]
    ok, err = validate_new({"nin": "123-4567-8901"}); assert err is None and ok["nin_last4"] == "8901" and "12345678901" not in str(ok) and len(ok["nin_hash"]) == 64
    assert validate_new({"nin": "1234"})[1] == "A NIN has 11 digits."
    rn = {"nin_hash": nin_key("12345678901")}
    assert matches(rn, {"telegram_id": 1, "nin": "12345678901"}) == ["nin"] and matches(rn, {"telegram_id": 1, "nin": "12345678902"}) == [] and matches(rn, {"telegram_id": 1}) == []
    print("denylist self-check passed")
