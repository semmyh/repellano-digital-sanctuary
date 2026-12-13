"""
Lead Profiling and Onboarding (Part 13): the wizard behind the Mini App, gate by gate. No web code in here, so it is easy to test.

  Gate 1  Telegram account age (180 days) and a face photo
  Gate 2  name, email (must be the email that signed the T&C), date of birth, NIN, referring executive
  Gate 3  the guarantor: the member gives a username, the guarantor opens a secure link and enters their NIN
  Gate 4  the guarantor's character attestation (YES or NO, 24 hours, a reminder every 2 hours)
  Gate 5  the automatic decision; an approved lead is assigned to an executive, who is told
  Gate 6  records: collateral mapping, encrypted vault, hash, audit receipts, the link is revoked

The api_* functions return (status, data). Every outside check goes through providers.py; when one is not connected the wizard says
"not available yet" and nobody is disqualified for a check that could not run.
"""
import asyncio
import base64
import hashlib
import logging
import os
import secrets
from datetime import date, datetime, timedelta, timezone

import db
import denylist
import executives
import providers as prov_mod
import rules_engine as rules
import terms_text
import vault

log = logging.getLogger("repellano.profiling")

# set by bot.py
bot = None
bot_username = ""
providers = prov_mod.load()

MIN_AGE_MEMBER, MIN_AGE_GUARANTOR, MIN_TELEGRAM_DAYS = rules.MIN_AGE, rules.GUARANTOR_MIN_AGE, rules.GUARANTOR_MIN_TELEGRAM_DAYS
ATTEST_HOURS = rules.GUARANTOR_RESPONSE_HOURS
MAX_PHOTO_BYTES = 3_000_000
REASONS = dict(rules.DISQUALIFICATION_REASONS)
REASONS[10] = "Age: You must be at least 20 years old."                       # not in the blueprint's list of nine: to be confirmed
REASONS[11] = "Guarantor Response: Your guarantor did not respond within 24 hours."   # not in the blueprint's list of nine: to be confirmed
RETRY_GUARANTOR = {"g_young_account", "g_under_25", "g_nin", "g_limit", "g_category", "g_declined_link", "mismatch1"}
GUARANTOR_FAIL_TEXT = {
    "g_young_account": "Guarantor Security: your guarantor's Telegram account is too new.",
    "g_under_25": "Guarantor Age: official records show your guarantor is under 25 years old.",
    "g_nin": "Your guarantor's NIN could not be verified.",
    "g_limit": "Limit Reached: your guarantor cannot give another guarantee.",
    "g_category": "Your guarantor is not in an approved guarantor category.",
    "mismatch1": "Data Mismatch: your guarantor's details did not match what you entered. You may resubmit once.",
}
FAILURE_NOTE = "Guarantor verification failed (error: age or details mismatch). Please tap here to provide an alternative guarantor."
SUCCESS_NOTE = "Guarantor verification successful. Your application has progressed to the final stage."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def onboarding_url() -> str:
    explicit = os.getenv("ONBOARDING_URL", "").strip()
    if explicit:
        return explicit
    base = os.getenv("PORTAL_URL", "").strip() or (os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/") + "/portal" if os.getenv("RENDER_EXTERNAL_URL", "").strip() else "")
    return base[:-len("/portal")] + "/onboarding" if base.endswith("/portal") else ""


async def tier_of(uid: int) -> str:
    """The guarantor's tier for the Limit Checker. Tiers are not stored yet, so every RDS member counts as 'paid' and everyone else as
    a relative who is not a member. Replace this when tiers are recorded."""
    return "paid" if await db.is_member(uid) else "non_member"


# ---------------------------------------------------------------------------------------------
# storage and messages
# ---------------------------------------------------------------------------------------------
def _fresh() -> dict:
    return {"status": "active", "gate": 1, "reason": None, "until": None, "mismatch": 0, "notifs": [], "opened_at": None, "g_token": None}


async def _load(uid: int) -> dict:
    p = await db.doc_get("profile", uid)
    if p and p["status"] == "disqualified" and p.get("until") and datetime.fromisoformat(p["until"]) <= _now():
        p = None                                                      # the 180 days are over: start again
    return p or _fresh()


async def _save(uid: int, p: dict) -> None:
    await db.doc_put("profile", uid, p)


async def _send(uid: int, text: str, button: bool = True) -> None:
    if bot is None:
        return
    markup = None
    url = onboarding_url()
    if button and url.startswith("https://"):
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📋 Open", web_app=WebAppInfo(url=url))]])
    try:
        await bot.send_message(chat_id=uid, text=text, reply_markup=markup, parse_mode=None)
    except Exception as e:
        log.info("Could not message %s: %s", uid, e)


async def _notify(uid: int, p: dict, text: str) -> None:
    """Every result goes out at once, and again at 15 and 30 minutes unless the member opens the wizard in between."""
    now = _now()
    await _send(uid, text)
    for minutes in rules.NOTIFICATION_OFFSETS_MINUTES[1:]:
        p["notifs"].append({"at": (now + timedelta(minutes=minutes)).isoformat(), "base": now.isoformat(), "text": text})


async def _receipt(uid: int, gate: int, provider_ref: str, result: str, rule: str) -> None:
    now = _now().isoformat()
    await db.doc_put("receipt", f"{uid}:{gate}:{now}", {"telegram_id": uid, "gate": gate, "provider_reference": provider_ref,
                                                       "at": now, "result": result, "rule": rule})


async def _gate(uid: int) -> str | None:
    if not db.enabled():
        return None
    anthem_done, completed = await db.member_state(uid)
    if not anthem_done:
        return "anthem"
    if completed < 6:
        return "portal"
    sha = terms_text.load()["sha"]
    if sha and not await db.terms_acceptance(uid, sha):
        return "terms"
    return None


async def _disqualify(uid: int, p: dict, reason_no: int, event: str | None = None) -> tuple[int, dict]:
    until = rules.disqualified_until(reason_no, _now())
    p.update(status="disqualified", reason=reason_no, until=until.isoformat() if until else None)
    if event:
        await db.log_event(uid, event, str(reason_no))
    await _receipt(uid, p.get("gate", 0), "", f"disqualified:{reason_no}", REASONS[reason_no])
    await _notify(uid, p, "🚫 Disqualified\n\n" + rules.disqualification_notice(REASONS[reason_no]))
    await _save(uid, p)
    return 200, _view(p)


def _view(p: dict, extra: dict | None = None) -> dict:
    v = {"status": p["status"], "gate": p["gate"], "name": p.get("name"), "until": p.get("until"),
         "reason": rules.disqualification_notice(REASONS[p["reason"]]) if p["status"] == "disqualified" else None,
         "fail": GUARANTOR_FAIL_TEXT.get(p.get("fail") or "", None), "guarantor": p.get("g_username"),
         "executives": ["NONE"] + rules.REFERRING_EXECS}
    v.update(extra or {})
    return v


async def _guard(user: dict) -> tuple[int, dict] | None:
    gate = await _gate(user["id"])
    return (403, {"gate": gate}) if gate else None


def _pending(e: Exception) -> tuple[int, dict]:
    return 503, {"pending": f"{e} is not available yet. Please try again later."}


# ---------------------------------------------------------------------------------------------
# the member's side
# ---------------------------------------------------------------------------------------------
async def api_state(user: dict) -> tuple[int, dict]:
    if (g := await _guard(user)):
        return g
    uid = user["id"]
    p = await _load(uid)
    p["opened_at"] = _now().isoformat()                 # opening the wizard cancels the repeat notifications
    await _save(uid, p)
    return 200, _view(p)


async def api_gate1(user: dict, body: dict) -> tuple[int, dict]:
    if (g := await _guard(user)):
        return g
    uid = user["id"]
    p = await _load(uid)
    if p["status"] != "active" or p["gate"] != 1:
        return 409, _view(p)
    if not vault.available():
        return 503, {"pending": "Secure storage is not set up yet. Please try again later."}
    if bot is not None and await denylist.check_member(bot, uid):          # the denylist, before Gate 1
        return await _disqualify(uid, p, 9, "denylist_block")
    try:
        raw = base64.b64decode(str(body.get("photo") or ""), validate=False)
        if len(raw) > MAX_PHOTO_BYTES:
            return 400, {"error": "That photo is too large. Please take it again."}
        days = await providers.account_age.days(uid)
        if days is None:
            return 503, {"pending": "The account-age check is not available yet. Please try again later."}
        if days < MIN_TELEGRAM_DAYS:
            await _receipt(uid, 1, "", "account_too_new", f"Telegram account age {days} days < {MIN_TELEGRAM_DAYS}")
            return await _disqualify(uid, p, 1)
        face = await providers.vision.check_face(raw)
    except prov_mod.NotConnected as e:
        return _pending(e)
    if not face["valid"]:
        await _receipt(uid, 1, "", "no_valid_face", "a clear human face is required")
        return await _disqualify(uid, p, 2)
    p.update(gate=2, photo_vault=vault.seal(face["token"]))
    await _receipt(uid, 1, face["token"][:8], "passed", "account age and face photo")
    await _save(uid, p)
    return 200, _view(p)


def _parse_dob(text) -> date | None:
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        return None


async def api_gate2(user: dict, body: dict) -> tuple[int, dict]:
    if (g := await _guard(user)):
        return g
    uid = user["id"]
    p = await _load(uid)
    if p["status"] != "active" or p["gate"] != 2:
        return 409, _view(p)
    name = " ".join(str(body.get("full_name") or "").split())
    email = str(body.get("email") or "").strip().upper()
    nin = "".join(c for c in str(body.get("nin") or "") if c.isdigit())
    dob = _parse_dob(body.get("dob"))
    choice = str(body.get("executive") or "NONE").strip().upper()
    if len(name.split()) < 2:
        return 400, {"error": "Please give your full name (first name and surname)."}
    if dob is None:
        return 400, {"error": "Please give your date of birth."}
    if len(nin) != 11:
        return 400, {"error": "A NIN has 11 digits."}
    if choice != "NONE" and choice not in rules.REFERRING_EXECS:
        return 400, {"error": "Please choose a referring executive from the list."}
    signed = await db.terms_acceptance(uid, terms_text.load()["sha"]) if db.enabled() else None
    if signed and email != str(signed["email"]).strip().upper():
        return 400, {"error": "Your email must be the email you used to sign the Terms and Conditions."}
    if not db.enabled() and "@" not in email:
        return 400, {"error": "Please give a valid email address."}
    if rules.age_on(dob, date.today()) < MIN_AGE_MEMBER:
        return await _disqualify(uid, p, 10)
    try:
        nin_result = await providers.identity.lookup_nin(nin)
    except prov_mod.NotConnected as e:
        return _pending(e)
    if not nin_result["valid"]:
        await _receipt(uid, 2, nin_result.get("reference", ""), "nin_invalid", "NIMC could not verify the NIN")
        return await _disqualify(uid, p, 4)
    if nin_result["dob"] != dob:
        await _receipt(uid, 2, nin_result["reference"], "dob_mismatch", "date of birth differs from official records")
        return await _disqualify(uid, p, 3, "identity_mismatch_confirmed")
    if bot is not None and await denylist.check_member(bot, uid, extra_names=[name, nin_result["full_name"]], nin=nin):
        return await _disqualify(uid, p, 9, "denylist_block")       # the denylist again, now that the official name and NIN are known
    if not vault.available():
        return 503, {"pending": "Secure storage is not set up yet. Please try again later."}
    fp = denylist.nin_key(nin)
    other = await db.doc_get("ninfp", fp)
    if other and other["telegram_id"] != uid:                          # the same person on two profiles: a fraud signal, not a block
        await db.log_event(uid, "multiple_accounts_suspected", str(other["telegram_id"]))
        await db.log_event(other["telegram_id"], "multiple_accounts_suspected", str(uid))
    await db.doc_put("ninfp", fp, {"telegram_id": uid})
    p.update(gate=3, name=name, email=email, dob=dob.isoformat(), nin_last4=nin[-4:], nin_vault=vault.seal(nin),
             official_name=nin_result["full_name"], exec_choice=choice)
    await _receipt(uid, 2, nin_result["reference"], "passed", f"NIN verified; age rule {MIN_AGE_MEMBER}+ applied")
    await _save(uid, p)
    return 200, _view(p)


async def api_gate3(user: dict, body: dict) -> tuple[int, dict]:
    """The member names the guarantor and gets a secure link to send them."""
    if (g := await _guard(user)):
        return g
    uid = user["id"]
    p = await _load(uid)
    if p["gate"] != 3 or p["status"] not in ("active", "guarantor_failed"):
        return 409, _view(p)
    username = denylist.norm_username(body.get("guarantor_username"))
    g_name = " ".join(str(body.get("guarantor_name") or "").split())
    category = str(body.get("category") or "")
    if not denylist.USERNAME.match(username):
        return 400, {"error": "A Telegram username has 5 to 32 letters, numbers or underscores, and starts with a letter."}
    if len(g_name.split()) < 2:
        return 400, {"error": "Please give your guarantor's full name."}
    if category not in rules.GUARANTOR_CATEGORIES:
        return 400, {"error": "Please say how your guarantor is related to you, or choose RDS member."}
    if username == denylist.norm_username(user.get("username")):
        return 400, {"error": "You cannot be your own guarantor."}
    if p.get("g_token"):
        old = await db.doc_get("glink", p["g_token"])
        if old and old["status"] not in ("closed", "approved"):
            old["status"] = "replaced"
            await db.doc_put("glink", p["g_token"], old)
    token = secrets.token_urlsafe(12)
    await db.doc_put("glink", token, {"member_id": uid, "member_name": p["name"], "g_username": username, "g_name": g_name, "category": category,
                                      "status": "sent", "g_id": None, "created": _now().isoformat()})
    p.update(status="awaiting_guarantor", g_token=token, g_username=username, g_name=g_name, fail=None)
    await _save(uid, p)
    return 200, _view(p, {"link": f"https://t.me/{bot_username}?start=g_{token}" if bot_username else ""})


# ---------------------------------------------------------------------------------------------
# the guarantor's side
# ---------------------------------------------------------------------------------------------
async def guarantor_start(message, token: str) -> None:
    """bot.py calls this for /start g_<token>: the guarantor gets a button that opens the guarantor page."""
    link = await db.doc_get("glink", token)
    if not link or link["status"] in ("closed", "replaced", "expired", "rejected", "declined"):
        await message.answer("This guarantor link is not valid any more.", parse_mode=None)
        return
    url = onboarding_url()
    if not url.startswith("https://"):
        await message.answer("The guarantor page is being prepared. Please try again shortly.", parse_mode=None)
        return
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🤝 Open guarantor page", web_app=WebAppInfo(url=f"{url}?g={token}"))]])
    await message.answer(f"{link['member_name']} has named you as their guarantor for Repellano Digital Sanctuary. Tap below to continue.",
                         reply_markup=markup, parse_mode=None)


async def _link_for(user: dict, token: str) -> tuple[dict | None, tuple[int, dict] | None]:
    link = await db.doc_get("glink", str(token or ""))
    if not link or link["status"] in ("closed", "replaced", "expired", "rejected", "declined"):
        return None, (404, {"error": "This guarantor link is not valid any more."})
    if link["member_id"] == user["id"]:
        return None, (403, {"error": "You cannot guarantee yourself."})
    if link.get("g_id") and link["g_id"] != user["id"]:
        return None, (403, {"error": "This link was already opened by someone else."})
    return link, None


def _hours_left(link: dict) -> int:
    if not link.get("deadline"):
        return ATTEST_HOURS
    return max(0, int((datetime.fromisoformat(link["deadline"]) - _now()).total_seconds() // 3600))


async def api_g_state(user: dict, token: str) -> tuple[int, dict]:
    link, err = await _link_for(user, token)
    if err:
        return err
    link.update(g_id=user["id"], g_tg_username=denylist.norm_username(user.get("username")))
    await db.doc_put("glink", token, link)
    return 200, {"member_name": link["member_name"], "status": link["status"], "hours_left": _hours_left(link)}


async def _guarantor_failed(link: dict, token: str, fail: str, event: str | None = None) -> None:
    """The guarantor check failed in a way that lets the member name another guarantor."""
    link["status"] = "rejected"
    await db.doc_put("glink", token, link)
    uid = link["member_id"]
    p = await _load(uid)
    p.update(status="guarantor_failed", fail=fail)
    await _receipt(uid, 3, "", f"guarantor_failed:{fail}", GUARANTOR_FAIL_TEXT.get(fail, fail))
    if event:
        await db.log_event(uid, event, fail)
    await _notify(uid, p, FAILURE_NOTE)
    await _save(uid, p)


async def _guarantor_mismatch(link: dict, token: str) -> None:
    uid = link["member_id"]
    p = await _load(uid)
    counter, action = rules.resubmission_next(p["mismatch"])
    p["mismatch"] = counter
    if action == "resubmit":                                          # first mismatch: both may resubmit once
        await db.log_event(uid, "details_mismatch_first", None)
        await db.log_event(uid, "guarantor_details_mismatch", None)
        await _save(uid, p)
        await _guarantor_failed(link, token, "mismatch1")
        if link.get("g_id"):
            await _send(link["g_id"], "The details did not match what your friend entered. They may resubmit once, and you may open the new link.", button=False)
        return
    link["status"] = "rejected"                                       # second mismatch: a hard reject for both
    await db.doc_put("glink", token, link)
    await _disqualify(uid, p, 8, "second_mismatch_hard_reject")
    if link.get("g_id"):
        await _send(link["g_id"], "Guarantor verification failed (final attempt). Thank you for your time.", button=False)


async def api_g_nin(user: dict, token: str, nin_raw: str) -> tuple[int, dict]:
    link, err = await _link_for(user, token)
    if err:
        return err
    if link["status"] != "sent":
        return 409, {"error": "This step is already done."}
    uid = user["id"]
    nin = "".join(c for c in str(nin_raw or "") if c.isdigit())
    if len(nin) != 11:
        return 400, {"error": "A NIN has 11 digits."}
    if not vault.available():
        return 503, {"pending": "Secure storage is not set up yet. Please try again later."}
    link.update(g_id=uid, g_tg_username=denylist.norm_username(user.get("username")))
    try:
        days = await providers.account_age.days(uid)
        if days is None:
            return 503, {"pending": "The account-age check is not available yet. Please try again later."}
        if days < MIN_TELEGRAM_DAYS:
            await _guarantor_failed(link, token, "g_young_account")
            return 200, {"result": "failed"}
        given = sum(1 for _, l in await db.doc_list("glink") if l.get("approved") and l.get("g_id") == uid)
        if rules.guarantee_limit_reached(await tier_of(uid), given):
            await _guarantor_failed(link, token, "g_limit")
            return 409, {"error": "Limit Reached: you cannot give another guarantee.", "result": "failed"}
        found = await providers.identity.lookup_nin(nin)
    except prov_mod.NotConnected as e:
        return _pending(e)
    if not found["valid"]:
        await _guarantor_failed(link, token, "g_nin")
        return 200, {"result": "failed"}
    age = rules.age_on(found["dob"], date.today())
    if age < MIN_AGE_GUARANTOR:
        await _receipt(uid, 3, found["reference"], "guarantor_under_25", f"age rule {MIN_AGE_GUARANTOR}+ applied")
        await _guarantor_failed(link, token, "g_under_25")
        return 200, {"result": "failed"}
    ok, _ = rules.guarantor_eligible(link["category"], age, days)
    if not ok:
        await _guarantor_failed(link, token, "g_category")
        return 200, {"result": "failed"}
    is_member = await db.is_member(uid)
    mismatch = (link["g_tg_username"] != link["g_username"] or not rules.names_match(link["g_name"], found["full_name"])
                or (link["category"] == "rds_member" and not is_member))
    if mismatch:
        await _receipt(uid, 3, found["reference"], "details_mismatch", "username or name differs from what the member gave")
        await _guarantor_mismatch(link, token)
        return 200, {"result": "mismatch"}
    link.update(status="awaiting_attestation", sent_at=_now().isoformat(), deadline=(_now() + timedelta(hours=ATTEST_HOURS)).isoformat(),
                reminders_sent=0, g_nin_vault=vault.seal(nin), g_nin_last4=nin[-4:], g_official_name=found["full_name"])
    await db.doc_put("glink", token, link)
    await _receipt(uid, 3, found["reference"], "passed", f"guarantor NIN verified; age rule {MIN_AGE_GUARANTOR}+ applied")
    await _send(uid, rules.attestation_message(link["member_name"], ATTEST_HOURS), button=True)
    return 200, {"result": "attest", "hours_left": ATTEST_HOURS, "text": ATTEST_TEXT.format(name=link["member_name"])}


ATTEST_TEXT = ("I attest that {name} is of good character (no crime, drugs, drunkenness, or prostitution). I accept the risk of a Collateral Ban "
               "from Repellano Digital Sanctuary if this client is found dishonest. Your remaining guarantee limit falls by one, a collateral consequence "
               "follows your tier if the member commits fraud or breaches the FSSO agreement, and you have 24 hours to answer.")


async def api_g_attest(user: dict, token: str, answer: str) -> tuple[int, dict]:
    link, err = await _link_for(user, token)
    if err:
        return err
    if link["status"] != "awaiting_attestation" or link.get("g_id") != user["id"]:
        return 409, {"error": "There is nothing to answer here."}
    if datetime.fromisoformat(link["deadline"]) <= _now():
        await tick(bot, _now())
        return 409, {"error": "The 24 hours have passed."}
    answer = str(answer or "").strip().upper()
    if answer not in ("YES", "NO"):
        return 400, {"error": "Please answer YES or NO."}
    uid = link["member_id"]
    p = await _load(uid)
    if answer == "NO":
        link["status"] = "declined"
        await db.doc_put("glink", token, link)
        await _receipt(user["id"], 4, "", "attestation_no", "negative character attestation")
        await _disqualify(uid, p, 7, "negative_attestation")
        return 200, {"result": "declined"}
    await _approve(uid, p, link, token)
    return 200, {"result": "attested"}


async def _approve(uid: int, p: dict, link: dict, token: str) -> None:
    """Gate 5 (the decision) and Gate 6 (records)."""
    now = _now().isoformat()
    code = await executives.assign_lead(uid, p.get("exec_choice") or "NONE")
    link.update(status="closed", approved=True)
    await db.doc_put("glink", token, link)                                    # the token is revoked: nobody can use it again
    digest = hashlib.sha256(f"{uid}|{link['g_id']}|{now}".encode()).hexdigest()
    await db.doc_put("collateral", uid, {"member_id": uid, "guarantor_id": link["g_id"], "guarantor_status": "VERIFIED", "at": now, "hash": digest})
    p.update(status="approved", gate=6, reason=None, fail=None)
    await _receipt(uid, 5, "", "approved", f"all gates passed; assigned to {code}")
    await db.log_event(uid, "profile_approved", code)
    ex = (await executives.all_execs())[code]
    notice = executives.notice_text(p["name"], link["g_official_name"])
    targets = {ex["telegram_id"]} if ex["telegram_id"] else set()
    if not targets:
        import overrides
        targets = set(overrides.GMD_IDS)
        notice += f"\n(Assigned to {code}, who is not linked to a Telegram ID yet, so this came to you.)"
    for t in targets:
        await _send(t, notice, button=False)
    await _notify(uid, p, SUCCESS_NOTE + "\n\nYour application is approved. Your next step, the Mutual Service Level Agreements, will appear here shortly.")
    await _save(uid, p)
    await _send(link["g_id"], "Thank you. Your attestation has been recorded.", button=False)
    if bot is not None:
        import msla
        await msla.start(bot, uid)                                         # the next step: the Mutual Service Level Agreements


# ---------------------------------------------------------------------------------------------
# the clock: repeat notifications, guarantor reminders and the 24-hour deadline
# ---------------------------------------------------------------------------------------------
async def tick(_bot, now: datetime) -> None:
    for token, link in await db.doc_list("glink"):
        if link["status"] != "awaiting_attestation":
            continue
        uid = link["member_id"]
        if datetime.fromisoformat(link["deadline"]) <= now:
            link["status"] = "expired"
            await db.doc_put("glink", token, link)
            p = await _load(uid)
            await _disqualify(uid, p, 11)
            await _send(link["g_id"], "The 24 hours have passed, so the request has closed.", button=False)
            continue
        due = [(w, tone) for w, tone in rules.guarantor_reminders(datetime.fromisoformat(link["sent_at"])) if w <= now]
        while link["reminders_sent"] < len(due):
            _, tone = due[link["reminders_sent"]]
            link["reminders_sent"] += 1
            await _send(link["g_id"], f"[{tone.upper()}] " + rules.attestation_message(link["member_name"], _hours_left(link)))
        await db.doc_put("glink", token, link)
    for key, p in await db.doc_list("profile"):
        keep, changed = [], False
        for n in p.get("notifs", []):
            if datetime.fromisoformat(n["at"]) > now:
                keep.append(n)
                continue
            changed = True
            opened = p.get("opened_at")
            if not (opened and datetime.fromisoformat(opened) >= datetime.fromisoformat(n["base"])):     # opened since: cancelled
                await _send(int(key), n["text"])
        if changed:
            p["notifs"] = keep
            await _save(int(key), p)


async def run(_bot) -> None:
    log.info("Lead Profiling clock is ON")
    while True:
        try:
            await tick(_bot, _now())
        except Exception:
            log.exception("Profiling clock failed (will retry in a minute)")
        await asyncio.sleep(60)


if __name__ == "__main__":
    from types import SimpleNamespace

    os.environ["PROFILING_TEST_MODE"] = "1"

    class FakeBot:
        def __init__(self): self.sent = []
        async def send_message(self, chat_id, text, reply_markup=None, parse_mode=None): self.sent.append((chat_id, text))
        async def get_chat(self, uid): return SimpleNamespace(username=None, first_name="X", last_name=None)

    async def demo():
        import overrides
        overrides.GMD_IDS = {99}
        t = prov_mod.TestProviders()
        t.TEST_NINS = {"11111111111": ("ADA OBI", date(1990, 1, 1)), "22222222222": ("CHUKA EZE", date(1980, 5, 5)),
                       "33333333333": ("YOUNG GUY", date(date.today().year - 21, 1, 1)), "44444444444": ("BOLA ADE", date(1991, 2, 2)),
                       "55555555555": ("CARA DIKE", date(1992, 3, 3)), "66666666666": ("DEJI FOLA", date(1993, 4, 4)),
                       "77777777777": ("EMEKA ONU", date(1994, 5, 5)), "88888888888": ("FOLA SAM", date(1995, 6, 6))}
        t.ACCOUNT_DAYS = {7: 100}
        globals()["providers"] = prov_mod.Providers(t, t, t)
        fb = FakeBot()
        globals()["bot"], globals()["bot_username"] = fb, "rdsbot"
        await executives.register("ED2", 202)
        photo = base64.b64encode(b"x" * 50).decode()

        async def to_gate3(uid, nin, name, dob, execu="NONE"):
            u = {"id": uid, "username": f"member{uid}x"}
            assert (await api_gate1(u, {"photo": photo}))[1]["gate"] == 2
            st, v = await api_gate2(u, {"full_name": name, "email": f"m{uid}@x.com", "nin": nin, "dob": dob, "executive": execu}); assert v["gate"] == 3, v
            return u

        async def invite(u, g_user, g_name, cat="parent"):
            st, v = await api_gate3(u, {"guarantor_username": g_user, "guarantor_name": g_name, "category": cat}); assert st == 200, v
            return v["link"].split("start=g_")[1]

        # --- A: the happy path, assigned to ED2
        a = await to_gate3(1, "11111111111", "Ada Obi", "1990-01-01", "ED2")
        tok = await invite(a, "chuka_eze", "Chuka Eze")
        g = {"id": 2, "username": "Chuka_Eze"}
        assert (await api_g_state(g, tok))[0] == 200
        st, r = await api_g_nin(g, tok, "22222222222"); assert r["result"] == "attest", r
        assert (await api_g_attest(g, tok, "YES"))[1]["result"] == "attested"
        _, v = await api_state(a); assert v["status"] == "approved" and await executives.owner_of(1) == "ED2"
        assert any(c == 202 and "New Verified High-Trust Lead" in x for c, x in fb.sent) and (await db.doc_get("collateral", 1))["guarantor_id"] == 2
        assert (await api_g_state({"id": 77}, tok))[0] == 404                                              # the link is revoked

        # --- B: two mismatches: one more chance, then a hard reject (reason 8)
        b = await to_gate3(3, "44444444444", "Bola Ade", "1991-02-02")
        tok = await invite(b, "bad_guy", "Chuka Eze")
        await api_g_state({"id": 12, "username": "someone_else"}, tok)
        assert (await api_g_nin({"id": 12, "username": "someone_else"}, tok, "22222222222"))[1]["result"] == "mismatch"
        assert (await api_state(b))[1]["status"] == "guarantor_failed"
        tok = await invite(b, "bad_guy", "Chuka Eze")
        await api_g_state({"id": 12, "username": "someone_else"}, tok)
        await api_g_nin({"id": 12, "username": "someone_else"}, tok, "22222222222")
        v = (await api_state(b))[1]; assert v["status"] == "disqualified" and "Final Attempt" in v["reason"]
        kinds = [e[1] for e in db._backend.events if e[0] == 3]
        assert "details_mismatch_first" in kinds and "second_mismatch_hard_reject" in kinds

        # --- C: a guarantor under 25 may be replaced
        c = await to_gate3(4, "55555555555", "Cara Dike", "1992-03-03")
        tok = await invite(c, "young_guy", "Young Guy")
        await api_g_state({"id": 14, "username": "young_guy"}, tok)
        await api_g_nin({"id": 14, "username": "young_guy"}, tok, "33333333333")
        v = (await api_state(c))[1]; assert v["status"] == "guarantor_failed" and "under 25" in v["fail"]

        # --- D: NO is a 180-day disqualification
        d = await to_gate3(5, "66666666666", "Deji Fola", "1993-04-04")
        tok = await invite(d, "chuka_eze", "Chuka Eze")
        g2 = {"id": 15, "username": "chuka_eze"}
        await api_g_state(g2, tok); await api_g_nin(g2, tok, "22222222222")
        await api_g_attest(g2, tok, "NO")
        v = (await api_state(d))[1]; assert v["status"] == "disqualified" and v["until"] and "Negative" in v["reason"]

        # --- E: no answer in 24 hours disqualifies, and a reminder goes out every 2 hours
        e = await to_gate3(6, "77777777777", "Emeka Onu", "1994-05-05")
        tok = await invite(e, "chuka_eze", "Chuka Eze")
        g3 = {"id": 16, "username": "chuka_eze"}
        await api_g_state(g3, tok); await api_g_nin(g3, tok, "22222222222")
        before = len(fb.sent)
        await tick(fb, _now() + timedelta(hours=5)); assert len(fb.sent) - before == 2
        await tick(fb, _now() + timedelta(hours=25))
        assert (await api_state(e))[1]["status"] == "disqualified"

        # --- F: wrong date of birth (reason 3, actual-fraud signal), young account (reason 1), bad NIN (reason 4)
        u = {"id": 8, "username": "fx"}; await api_gate1(u, {"photo": photo})
        await api_gate2(u, {"full_name": "Fola Sam", "email": "f@x.com", "nin": "88888888888", "dob": "1990-01-01", "executive": "NONE"})
        assert (await api_state(u))[1]["status"] == "disqualified" and any(x[1] == "identity_mismatch_confirmed" for x in db._backend.events)
        u7 = {"id": 7, "username": "young7"}; st, v = await api_gate1(u7, {"photo": photo}); assert v["status"] == "disqualified" and "180 days" in v["reason"]
        u9 = {"id": 9, "username": "bn"}; await api_gate1(u9, {"photo": photo})
        await api_gate2(u9, {"full_name": "Bad Nin", "email": "b@x.com", "nin": "12340000", "dob": "1990-01-01"})            # 8 digits: refused politely
        st, v = await api_gate2(u9, {"full_name": "Bad Nin", "email": "b@x.com", "nin": "12345670000", "dob": "1990-01-01"})
        assert v["status"] == "disqualified" and "NIN Invalid" in v["reason"]

        # --- G: the repeat notices at 15 and 30 minutes stop once the member opens the wizard
        sent = len(fb.sent)
        await tick(fb, _now() + timedelta(minutes=16)); await tick(fb, _now() + timedelta(minutes=31))
        sent_ids = [c for c, _ in fb.sent[sent:]]
        assert 9 in sent_ids and 8 not in sent_ids          # 8 opened the wizard after its notice, so its repeats were cancelled
        await api_state(u9)                                                                                                    # opened: nothing more for 9
        n9 = len([1 for c, _ in fb.sent if c == 9])
        await tick(fb, _now() + timedelta(minutes=45)); assert len([1 for c, _ in fb.sent if c == 9]) == n9
        print("profiling self-check passed")
    asyncio.run(demo())
