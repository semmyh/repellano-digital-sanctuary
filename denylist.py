"""
The admission denylist (version 2): a strict TWO-CLUE rule, kept by the GMD only.

A rule (a "watchlist profile") holds up to five kinds of clue, called datasets:
  name      first name AND surname together          telegram  a Telegram ID or a username (one dataset, ID first)
  phone     a phone number, kept as a fingerprint    bank      a bank code AND account number (NUBAN), kept as a fingerprint
  nin       a NIN, kept as a fingerprint
The GMD must give at least TWO datasets (a bank account with a resolved holder name counts as two: the bank and the name). During onboarding each
new person is scored against EACH profile separately: every matching dataset is one point, and two points on the SAME profile deny admission.
One coincidence, such as a common name, never blocks anyone. A person who is denied is told only "Admission Not Available".

Every add, invalidation, block and review is saved (nothing is edited or deleted). The GMD confirms each change with a 6-digit code sent to the GMD's
own Telegram chat (the second factor). A block can be reviewed: the GMD clears it (the person may start again) or upholds it.
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone

import db
import overrides
from providers import NotConnected

log = logging.getLogger("repellano.denylist")

THRESHOLD = 2
USERNAME = re.compile(r"^[a-z][a-z0-9_]{4,31}$")        # Telegram usernames are 5 to 32 characters
MIN_REASON_CHARS = 15
CODE_MINUTES, CODE_TRIES = 10, 5
DENIED_TEXT = "🚫 <b>Disqualified</b>\n\nAdmission Not Available: we are unable to admit you at this time."
LABEL = {"name": "name", "telegram": "Telegram", "phone": "phone number", "bank": "bank account", "nin": "NIN"}

# set by other modules
bot = None                  # bot.py: used to send the GMD's confirmation code
get_bank = lambda: None     # profiling.py: the bank provider (list_banks / resolve)
on_cleared = None           # bot.py: an async function(telegram_id) run when the GMD clears a blocked person


def page_url() -> str:
    explicit = os.getenv("DENYLIST_URL", "").strip()
    if explicit:
        return explicit
    base = os.getenv("PORTAL_URL", "").strip()
    return base[:-len("/portal")] + "/gmd/denylist" if base.endswith("/portal") else ""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key() -> bytes:
    return (os.getenv("DENYLIST_PEPPER") or os.getenv("BOT_TOKEN") or "rds").encode("utf-8")


def _fp(kind: str, value: str) -> str:
    """A keyed fingerprint (HMAC-SHA-256). The list never stores a NIN, phone number or account number itself."""
    return hmac.new(_key(), f"{kind}|{value}".encode("utf-8"), hashlib.sha256).hexdigest()


def nin_key(nin: str) -> str:
    return hmac.new(_key(), re.sub(r"\D", "", str(nin)).encode("utf-8"), hashlib.sha256).hexdigest()


def phone_key(e164: str) -> str:
    return _fp("phone", e164)


def bank_key(bank_code: str, account: str) -> str:
    code = re.sub(r"[^0-9A-Za-z]", "", str(bank_code))
    number = re.sub(r"\D", "", str(account))
    return _fp("bank", f"{code}|{number}")


# ---------------------------------------------------------------------------------------------
# Tidying clues so that '@Ada_Obi', 'ada_obi' and 'https://t.me/Ada_Obi' are the same, '0803...' and '234803...' are the same, and so on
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


def norm_phone(s) -> str | None:
    """+234... for any way of writing a Nigerian number; another country's number must start with + and its country code. None if not a number."""
    raw, digits = str(s or "").strip(), re.sub(r"\D", "", str(s or ""))
    if not digits:
        return None
    if raw.startswith("+"):
        e164 = "+" + digits
    elif digits.startswith("234") and len(digits) == 13:
        e164 = "+" + digits
    elif digits.startswith("0") and len(digits) == 11:
        e164 = "+234" + digits[1:]
    elif len(digits) == 10 and digits[0] in "789":
        e164 = "+234" + digits
    else:
        return None
    if e164.startswith("+234"):
        return e164 if re.fullmatch(r"\+234[789]\d{9}", e164) else None
    return e164 if re.fullmatch(r"\+\d{8,15}", e164) else None


def datasets_of(rule: dict) -> list[str]:
    out = []
    if rule.get("first_name") and rule.get("surname"):
        out.append("name")
    if rule.get("telegram_id") or rule.get("username"):
        out.append("telegram")
    if rule.get("phone_hash"):
        out.append("phone")
    if rule.get("bank_hash"):
        out.append("bank")
    if rule.get("nin_hash"):
        out.append("nin")
    return out


def parse_form(form: dict) -> tuple[dict | None, str | None]:
    """Checks and tidies each clue the GMD typed. Returns (record without id, None) or (None, what to tell the GMD). It does not yet count the clues."""
    username = norm_username(form.get("username"))
    raw_id = str(form.get("telegram_id") or "").strip()
    first, surname = norm_name(form.get("first_name")), norm_name(form.get("surname"))
    raw_phone = str(form.get("phone") or "").strip()
    bank_code = re.sub(r"[^0-9A-Za-z]", "", str(form.get("bank_code") or ""))
    account = re.sub(r"\D", "", str(form.get("account_number") or ""))
    raw_nin = re.sub(r"\D", "", str(form.get("nin") or ""))
    note = (form.get("note") or "").strip()[:500]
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
    phone = None
    if raw_phone:
        phone = norm_phone(raw_phone)
        if not phone:
            return None, "That phone number is not valid. Use a Nigerian number such as 0803 123 4567, or +country code for another country."
    if bool(bank_code) != bool(account):
        return None, "Give both the bank and the account number, or leave both empty."
    if account and len(account) != 10:
        return None, "A bank account number (NUBAN) has 10 digits."
    return {"username": username or None, "telegram_id": telegram_id, "first_name": first or None, "surname": surname or None,
            "phone_hash": phone_key(phone) if phone else None, "phone_last4": phone[-4:] if phone else None,
            "bank_code": bank_code or None, "bank_hash": bank_key(bank_code, account) if account else None, "bank_last4": account[-4:] if account else None,
            "nin_hash": nin_key(raw_nin) if raw_nin else None, "nin_last4": raw_nin[-4:] if raw_nin else None, "note": note or None,
            "account_name": None}, None


def matches(rule: dict, cand: dict) -> list[str]:
    """Which DATASETS of this one profile fit the person. cand: telegram_id, username, names [], phone (E.164), nuban, bank_code, nin."""
    hit = []
    if rule.get("first_name") and rule.get("surname"):
        first, last = _tokens(rule["first_name"]), _tokens(rule["surname"])
        for name in cand.get("names") or []:
            toks = _tokens(name)
            if len(toks) >= 2 and first <= toks and last <= toks:          # the person's own name may also carry a middle name
                hit.append("name")
                break
    # Telegram is one dataset: the numeric ID is trusted first, and the username counts only when the ID does not already match
    if (rule.get("telegram_id") and cand.get("telegram_id") == rule["telegram_id"]) or \
            (rule.get("username") and norm_username(cand.get("username")) == rule["username"]):
        hit.append("telegram")
    phone = norm_phone(cand.get("phone"))                                  # any way of writing the number gives the same answer
    if rule.get("phone_hash") and phone and hmac.compare_digest(phone_key(phone), rule["phone_hash"]):
        hit.append("phone")
    if rule.get("bank_hash") and cand.get("nuban") and cand.get("bank_code") and hmac.compare_digest(bank_key(cand["bank_code"], cand["nuban"]), rule["bank_hash"]):
        hit.append("bank")
    if rule.get("nin_hash") and cand.get("nin") and hmac.compare_digest(nin_key(cand["nin"]), rule["nin_hash"]):
        hit.append("nin")
    return hit


async def rules() -> list[dict]:
    rows = [dict(v, id=k) for k, v in await db.doc_list("deny2")]
    return sorted(rows, key=lambda r: r.get("created_at") or "")


async def check(cand: dict) -> dict | None:
    """Scores the person against EACH active profile on its own; two points on the same profile deny. Records the block and returns it."""
    best = None
    for rule in await rules():
        if not rule.get("active"):
            continue
        if await db.doc_get("denyclear", f"{rule['id']}:{cand.get('telegram_id')}"):     # the GMD reviewed this person and cleared them
            continue
        hit = matches(rule, cand)
        if len(hit) >= THRESHOLD and (best is None or len(hit) > len(best["matched"])):
            best = {"rule_id": rule["id"], "matched": hit}
    if best:
        key = f"{cand['telegram_id']}:{best['rule_id']}"
        ev = await db.doc_get("denyblock", key) or {"telegram_id": cand["telegram_id"], "actor_id": best["rule_id"], "status": "open", "count": 0}
        ev.update(matched=best["matched"], at=_now().isoformat(), count=ev["count"] + 1, name=(cand.get("names") or [""])[-1], username=cand.get("username"))
        await db.doc_put("denyblock", key, ev)
    return best


async def peek(cand: dict) -> bool:
    """True if this person WOULD be denied, without recording a block (used when an Executive proposes someone for Express Admission)."""
    for rule in await rules():
        if rule.get("active") and len(matches(rule, cand)) >= THRESHOLD:
            return True
    return False


async def check_member(bot_, user_id: int, extra_names=(), nin: str | None = None, phone: str | None = None,
                       nuban: str | None = None, bank_code: str | None = None) -> bool:
    """True if this person is denied admission. Uses Telegram's own details plus every clue given so far."""
    username, names = None, list(extra_names)
    try:
        chat = await bot_.get_chat(user_id)
        username = getattr(chat, "username", None)
        full = " ".join(p for p in (getattr(chat, "first_name", None), getattr(chat, "last_name", None)) if p)
        if full:
            names.append(full)
    except Exception as e:
        log.info("Could not read Telegram's details for %s: %s", user_id, e)
    found = await check({"telegram_id": user_id, "username": username, "names": names, "nin": nin, "phone": phone, "nuban": nuban, "bank_code": bank_code})
    if found is None:
        return False
    text = (f"🛡 Admission denylist: a person was stopped.\nTelegram ID {user_id}" + (f", @{username}" if username else "") + (f", {names[-1]}" if names else "")
            + f"\nProfile {found['rule_id'][:8]} matched on {len(found['matched'])} clues: {', '.join(LABEL[k] for k in found['matched'])}."
            + "\nIf this looks like a mistake, open the Denylist page and review it under 'Blocks to review'.")
    for gmd in sorted(overrides.GMD_IDS):
        try:
            await bot_.send_message(chat_id=gmd, text=text, parse_mode=None)
        except Exception as e:
            log.info("Could not tell the GMD %s: %s", gmd, e)
    return True


# ---------------------------------------------------------------------------------------------
# The GMD's page. Every call refuses anyone who is not the GMD, and each change needs the code sent to the GMD's own chat.
# ---------------------------------------------------------------------------------------------
def _not_gmd(uid: int):
    return None if overrides.is_gmd(uid) else (403, {"error": "This page is for the GMD only."})


def _mask(rule: dict) -> dict:
    def when(v):
        try:
            return datetime.fromisoformat(v).astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC") if v else None
        except ValueError:
            return v
    return {"id": rule["id"], "short": rule["id"][:8], "username": rule.get("username"), "telegram_id": rule.get("telegram_id"), "first_name": rule.get("first_name"),
            "surname": rule.get("surname"), "phone_last4": rule.get("phone_last4"), "bank_code": rule.get("bank_code"), "bank_last4": rule.get("bank_last4"),
            "nin_last4": rule.get("nin_last4"), "note": rule.get("note"), "active": rule.get("active"), "datasets": datasets_of(rule), "enriched": bool(rule.get("account_name")),
            "created_at": when(rule.get("created_at")), "invalidated_at": when(rule.get("invalidated_at")), "invalidation_reason": rule.get("invalidation_reason")}


def twofa_on() -> bool:
    return os.getenv("DENYLIST_2FA", "1").strip() != "0"


async def _deliver(uid: int, text: str) -> None:
    if bot is None:
        raise RuntimeError("the bot is not available to send the confirmation code")
    await bot.send_message(chat_id=uid, text=text, parse_mode=None)


async def _need_code(uid: int, action: str, body: dict, force: bool = False) -> tuple[int, dict] | None:
    """None when the GMD has confirmed this action with a valid code; otherwise sends a code (or says what is wrong).
    force=True asks for the code even when DENYLIST_2FA=0 (used for destructive commands)."""
    if not force and not twofa_on():
        return None
    code = str(body.get("code") or "").strip()
    if not code:
        fresh = f"{secrets.randbelow(10 ** 6):06d}"
        await db.doc_put("gmdcode", uid, {"hash": _fp("gmdcode", f"{uid}|{action}|{fresh}"), "action": action, "tries": 0,
                                          "expires": (_now() + timedelta(minutes=CODE_MINUTES)).isoformat()})
        await _deliver(uid, f"RDS denylist confirmation code: {fresh}\nIt confirms: {action}. It works for {CODE_MINUTES} minutes. If you did not ask for it, ignore it.")
        return 202, {"need_code": True, "message": "We sent a 6-digit code to you in the Telegram chat. Enter it to confirm."}
    row = await db.doc_get("gmdcode", uid)
    if not row or row["action"] != action or datetime.fromisoformat(row["expires"]) < _now() or row["tries"] >= CODE_TRIES:
        return 400, {"error": "That code is no longer valid. Please start again to get a new one."}
    row["tries"] += 1
    good = hmac.compare_digest(row["hash"], _fp("gmdcode", f"{uid}|{action}|{code}"))
    if good:
        row["expires"] = "2000-01-01T00:00:00+00:00"                 # one use only
    await db.doc_put("gmdcode", uid, row)
    return None if good else (400, {"error": "That code is not right.", "need_code": True})


async def api_list(uid: int) -> tuple[int, dict]:
    if (r := _not_gmd(uid)):
        return r
    blocks = sorted([dict(v, key=k) for k, v in await db.doc_list("denyblock")], key=lambda e: e.get("at") or "", reverse=True)[:100]
    counts = {}
    for e in blocks:
        counts[e["actor_id"]] = counts.get(e["actor_id"], 0) + 1
    out = []
    for r in await rules():
        m = _mask(r)
        m["stopped"] = counts.get(r["id"], 0)
        out.append(m)
    return 200, {"rules": out, "blocks": [{"key": e["key"], "telegram_id": e["telegram_id"], "profile": e["actor_id"][:8], "matched": [LABEL[k] for k in e.get("matched", [])],
                                           "at": e.get("at"), "count": e.get("count", 1), "status": e.get("status", "open"), "name": e.get("name"),
                                           "review_reason": e.get("review_reason")} for e in blocks],
                 "twofa": twofa_on(), "threshold": THRESHOLD}


async def api_banks(uid: int) -> tuple[int, dict]:
    if (r := _not_gmd(uid)):
        return r
    try:
        return 200, {"banks": await get_bank().list_banks()}
    except (NotConnected, AttributeError):
        return 200, {"banks": []}


async def api_add(uid: int, body: dict) -> tuple[int, dict]:
    if (r := _not_gmd(uid)):
        return r
    clean, problem = parse_form(body)
    if problem:
        return 400, {"error": problem}
    enriched = None
    if clean["bank_hash"] and not (clean["first_name"] and clean["surname"]):            # a bank account brings its holder's name with it
        try:
            found = await get_bank().resolve(clean["bank_code"], body.get("account_number"))
        except (NotConnected, AttributeError):
            found = None
        if found is not None and not found["valid"]:
            return 400, {"error": "That bank account could not be found. Please check the bank and the account number."}
        toks = norm_name(found["account_name"]).split() if found else []
        if len(toks) >= 2:
            clean.update(first_name=toks[0], surname=toks[-1], account_name=found["account_name"])
            enriched = found["account_name"]
    count = len(datasets_of(clean))
    if count < THRESHOLD:
        return 400, {"error": f"A rule needs at least {THRESHOLD} separate clues, and this one has {count}. Add another: a name (first name and surname), a phone number, "
                              "a Telegram ID or username, a bank account, or a NIN."}
    for r_ in await rules():
        if r_.get("active") and all(r_.get(k) == clean[k] for k in ("username", "telegram_id", "first_name", "surname", "phone_hash", "bank_hash", "nin_hash")):
            return 409, {"error": f"Profile {r_['id'][:8]} already covers exactly this."}
    if (r := await _need_code(uid, "add a denylist profile", body)):
        return r
    actor = str(uuid.uuid4())
    await db.doc_put("deny2", actor, dict(clean, active=True, created_at=_now().isoformat(), created_by=uid, invalidated_at=None, invalidation_reason=None))
    log.info("Denylist profile %s added by the GMD %s (%d clues)", actor[:8], uid, count)
    return 200, {"id": actor, "datasets": count, "enriched_name": enriched}


async def api_invalidate(uid: int, body: dict) -> tuple[int, dict]:
    if (r := _not_gmd(uid)):
        return r
    rule_id = str(body.get("id") or "")
    reason = (body.get("reason") or "").strip()
    if len(reason) < MIN_REASON_CHARS:
        return 400, {"error": f"Please give a reason of at least {MIN_REASON_CHARS} characters."}
    row = await db.doc_get("deny2", rule_id)
    if not row or not row.get("active"):
        return 409, {"error": "That profile is not active."}
    if (r := await _need_code(uid, "invalidate a denylist profile", body)):
        return r
    row.update(active=False, invalidated_at=_now().isoformat(), invalidated_by=uid, invalidation_reason=reason[:500])
    await db.doc_put("deny2", rule_id, row)
    log.info("Denylist profile %s invalidated by the GMD %s", rule_id[:8], uid)
    return 200, {"ok": True}


async def api_review(uid: int, body: dict) -> tuple[int, dict]:
    """The internal review of a block (for example a name collision): the GMD clears the person (they may start again) or upholds the block."""
    if (r := _not_gmd(uid)):
        return r
    key, decision = str(body.get("key") or ""), str(body.get("decision") or "")
    reason = (body.get("reason") or "").strip()
    ev = await db.doc_get("denyblock", key)
    if not ev or decision not in ("clear", "uphold"):
        return 400, {"error": "bad request"}
    if len(reason) < MIN_REASON_CHARS:
        return 400, {"error": f"Please give a reason of at least {MIN_REASON_CHARS} characters."}
    if (r := await _need_code(uid, f"{decision} a blocked person", body)):
        return r
    ev.update(status="cleared" if decision == "clear" else "upheld", review_reason=reason[:500], reviewed_at=_now().isoformat(), reviewed_by=uid)
    await db.doc_put("denyblock", key, ev)
    if decision == "clear":
        await db.doc_put("denyclear", f"{ev['actor_id']}:{ev['telegram_id']}", {"at": ev["reviewed_at"], "by": uid, "reason": reason[:500]})
        if on_cleared is not None:
            await on_cleared(ev["telegram_id"])
    log.info("Denylist block %s %s by the GMD %s", key, ev["status"], uid)
    return 200, {"ok": True, "status": ev["status"]}


if __name__ == "__main__":
    import asyncio
    os.environ["DENYLIST_PEPPER"] = "test-pepper"
    assert norm_username("@Ada_Obi") == "ada_obi" and norm_username("https://t.me/Ada_Obi") == "ada_obi" and norm_name("  ÀDA   Öbi ") == "ada obi"
    for raw in ("0803 123 4567", "2348031234567", "+234 803 123 4567", "8031234567"):
        assert norm_phone(raw) == "+2348031234567", raw
    assert norm_phone("+14155550123") == "+14155550123" and norm_phone("12345") is None and norm_phone("0123456789") is None and norm_phone("") is None

    class FakeBot:
        def __init__(self): self.sent = []
        async def send_message(self, chat_id, text, parse_mode=None): self.sent.append((chat_id, text))
    class Bank:
        accounts = {"9876543210": "OKAFOR EMEKA CHINEDU"}
        async def list_banks(self): return [{"name": "Access", "code": "044"}]
        async def resolve(self, code, account):
            n = re.sub(r"\D", "", str(account)); return {"valid": n in self.accounts, "account_name": self.accounts.get(n, "")}
    fb = FakeBot(); bank = Bank()
    bot, get_bank = fb, (lambda: bank)
    overrides.GMD_IDS = {99}
    cleared = []
    async def hook(tid): cleared.append(tid)
    on_cleared = hook

    async def confirm(fn, uid, body):
        """First call asks for the code, the second sends it back."""
        s, d = await fn(uid, body); assert s == 202 and d["need_code"], (s, d)
        code = re.search(r"code: (\d{6})", fb.sent[-1][1]).group(1)
        return await fn(uid, dict(body, code=code))

    async def demo():
        assert (await api_list(5))[0] == 403 and (await api_add(5, {}))[0] == 403
        s, d = await api_add(99, {"first_name": "Emeka"});                   assert s == 400 and "Both" in d["error"] or "both" in d["error"]
        s, d = await api_add(99, {"first_name": "Emeka", "surname": "Okafor"});   assert s == 400 and "at least 2" in d["error"] and "has 1" in d["error"]        # one clue is refused
        s, d = await api_add(99, {"phone": "12"});                          assert s == 400 and "not valid" in d["error"]
        s, d = await api_add(99, {"bank_code": "044", "account_number": "1111111111"}); assert s == 400 and "could not be found" in d["error"]
        # the spec's example: profile 104 = name + Telegram + another bank account + another phone
        s, d = await confirm(api_add, 99, {"first_name": "Okafor", "surname": "Emeka", "username": "@Emeka_FX", "phone": "08020002222", "bank_code": "044", "account_number": "9876543210"})
        assert s == 200 and d["datasets"] == 4, d
        rid = d["id"]
        base = {"telegram_id": 7001, "username": None, "names": [], "phone": None, "nuban": None, "bank_code": None, "nin": None}
        r = await check(dict(base, username="emeka_fx", names=["Emeka Okafor"], nuban="0123456789", bank_code="058", phone="+2348090001111"))
        assert r and r["matched"] == ["name", "telegram"], r                          # 2 points: deny
        assert await check(dict(base, telegram_id=7002, names=["Emeka Okafor"])) is None                       # a common name alone: no block
        assert await check(dict(base, telegram_id=7003, username="emeka_fx")) is None                          # a username alone: no block
        r = await check(dict(base, telegram_id=7004, nuban="9876543210", bank_code="044", names=["Okafor Emeka Chinedu"]))
        assert r and sorted(r["matched"]) == ["bank", "name"], r                      # the banned account and its holder's name: two separate points
        assert sorted((await check(dict(base, telegram_id=7005, phone="2348020002222", username="EMEKA_FX")))["matched"]) == ["phone", "telegram"]
        # one clue from profile A and one from profile B never add up
        s, d2 = await confirm(api_add, 99, {"first_name": "Bola", "surname": "Ade", "telegram_id": "555555"}); assert s == 200
        assert await check(dict(base, telegram_id=555555, names=["Emeka Okafor"])) is None
        r = await check(dict(base, telegram_id=555555, names=["Ade Bola Tunde"])); assert r and r["matched"] == ["name", "telegram"]
        # the Telegram ID and username on one profile are ONE dataset
        s, d3 = await confirm(api_add, 99, {"telegram_id": "888888", "username": "ghost_acct", "nin": "12345678901"}); assert s == 200 and d3["datasets"] == 2
        assert await check(dict(base, telegram_id=888888, username="ghost_acct")) is None
        assert (await check(dict(base, telegram_id=888888, nin="12345678901")))["matched"] == ["telegram", "nin"]
        # a bank account alone is enough when its holder's name is found (enrichment makes two clues)
        s, d4 = await confirm(api_add, 99, {"bank_code": "044", "account_number": "9876543210", "note": "x"}); assert s == 409 or s == 200
        # 2FA: a wrong code is refused; a code works once
        s, d = await api_add(99, {"phone": "08031234567", "username": "someone_x"}); assert s == 202
        s, d = await api_add(99, {"phone": "08031234567", "username": "someone_x", "code": "000000"}); assert s == 400 and d["need_code"]
        # review: the block is cleared, the person is let through, and the hook runs
        s, lst = await api_list(99); ev = [b for b in lst["blocks"] if b["telegram_id"] == 7001][0]; assert ev["status"] == "open" and ev["matched"] == ["name", "Telegram"]
        s, d = await api_review(99, {"key": ev["key"], "decision": "clear", "reason": "short"}); assert s == 400
        s, d = await confirm(api_review, 99, {"key": ev["key"], "decision": "clear", "reason": "Different person: verified by the support desk"}); assert s == 200 and cleared == [7001]
        assert await check(dict(base, username="emeka_fx", names=["Emeka Okafor"])) is None
        # invalidate: the profile stops acting
        s, d = await confirm(api_invalidate, 99, {"id": rid, "reason": "Entered by mistake, confirmed"}); assert s == 200
        assert await check(dict(base, telegram_id=7010, username="emeka_fx", names=["Emeka Okafor"])) is None
        assert (await api_invalidate(99, {"id": rid, "reason": "again and again again"}))[0] == 409
        # nothing stored in the clear
        raw = str(await db.doc_list("deny2"))
        for secret in ("9876543210", "08020002222", "2348020002222", "12345678901"): assert secret not in raw
        assert "emeka" in raw and "okafor" in raw                                       # names are kept to show the GMD
        # check_member end to end
        class TgBot(FakeBot):
            async def get_chat(self, uid): return type("C", (), {"username": "Ghost_Acct", "first_name": "G", "last_name": None})()
        tb = TgBot()
        assert await check_member(tb, 888888, nin="12345678901") is True and tb.sent and "Profile" in tb.sent[0][1]
        assert await check_member(tb, 888889) is False
        print("denylist self-check passed")
    asyncio.run(demo())
