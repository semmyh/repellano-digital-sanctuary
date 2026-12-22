"""
Express Admission: the opposite of the denylist. An Executive (the GMD, an ED or a CEO) may admit a preferred person straight into the RDS,
without the full Lead Profiling, a limited number of times a year: the GMD 5, each ED 3, each CEO 2.

The path:
  1. The person has finished the Anthem and the Introduction to RNL, and has signed the Terms and Conditions.
  2. The Executive opens the Express Admission portal (/express in the chat), ticks the vouching ribbon at the bottom, and submits the person's full name,
     Telegram username and NIN. The Executive confirms it with a code sent to their own chat. The submission uses one slot.
  3. The person is alerted. They give back their NIN (a second clue: it must match what the Executive gave) and the ONE bank account they will use for
     every FSSO except FSSO2. The account holder's name must match the name the Executive gave.
  4. They are welcomed and sent on (the Mutual Service Level Agreements, then the FSSO hub).
The privilege carries consequences for the person, never for the Executive: a confirmed breach of character risks a LIFETIME BAN with no parole and no
second opportunity (fraud.py reports it that way). The denylist still applies, and Express Admission follows the same rule on when onboarding is open.
"""
import hmac
import logging
import uuid
from datetime import datetime, timezone

import db
import denylist
import executives
import overrides
import profiling
import providers as prov_mod
import rules_engine as rules
import vault
from rules_engine import LAGOS

log = logging.getLogger("repellano.express")

MAX_TRIES = 5
RIBBON = "I vouch that {name} is of good character (no crime, drugs, drunkenness, or prostitution)."
ACCEPT = ("I understand that Express Admission is a privilege: a confirmed breach of character risks a lifetime ban, "
          "with no parole and no second opportunity.")
ALERT_TEXT = ("🎉 An Executive has approved you for Express Admission into the RDS.\n\nTap the button below to finish. If you have not yet signed the Terms "
              "and Conditions, please do that first.\n\nExpress Admission is a privilege: a confirmed breach of character risks a lifetime ban, "
              "with no parole and no second opportunity.")
STEP_TEXT = ("📋 <b>Express Admission</b>\n\nAn Executive has approved you. Tap the button below to confirm your NIN and give the one bank account "
             "you will use for every FSSO except FSSO2.")
WELCOME_TEXT = ("🎉 Welcome to the Repellano Digital Sanctuary!\n\nYou have been granted Express Admission. Your next step is to read the Mutual Service "
                "Level Agreements below, and then proceed to FSSO1.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _year() -> int:
    return datetime.now(LAGOS).year


def express_url() -> str:
    import os
    explicit = os.getenv("EXPRESS_URL", "").strip()
    if explicit:
        return explicit
    base = os.getenv("PORTAL_URL", "").strip()
    return base[:-len("/portal")] + "/express" if base.endswith("/portal") else ""


async def remember(uid: int, username: str | None) -> None:
    """Keeps 'username -> Telegram ID' for every member who shows up, so an Executive's submission can reach the person."""
    if username:
        await db.doc_put("tguser", denylist.norm_username(username), {"tid": uid, "at": _now().isoformat()})


async def exec_of(uid: int) -> tuple[str, str] | None:
    """(code, role) when this Telegram ID belongs to an Executive: the GMD, or an ED or CEO who has been linked with /setexec."""
    if overrides.is_gmd(uid):
        return "GMD", "gmd"
    for code, e in (await executives.all_execs()).items():
        if e["telegram_id"] == uid:
            return code, e["role"]
    return None


async def _grants() -> list[dict]:
    return [dict(g, id=k) for k, g in await db.doc_list("express")]


async def _used(code: str) -> int:
    row = await db.doc_get("expressslot", f"{code}:{_year()}")
    return row["used"] if row else 0


async def _bump(code: str, delta: int) -> None:
    key = f"{code}:{_year()}"
    row = await db.doc_get("expressslot", key) or {"used": 0}
    row["used"] = max(0, row["used"] + delta)
    await db.doc_put("expressslot", key, row)


async def express_ids() -> set[int]:
    """Telegram IDs of everyone admitted by Express Admission (the fraud scan treats their breaches more strictly)."""
    return {g["member_id"] for g in await _grants() if g.get("status") == "activated" and g.get("member_id")}


async def is_express(uid: int) -> bool:
    return uid in await express_ids()


def _mask(g: dict) -> dict:
    return {"id": g["id"], "full_name": g["full_name"], "username": g["username"], "nin_last4": g["nin_last4"], "status": g["status"],
            "created_at": g["created_at"], "alerted": bool(g.get("alerted"))}


# ---------------------------------------------------------------------------------------------
# The Executive's side
# ---------------------------------------------------------------------------------------------
async def api_state(user: dict) -> tuple[int, dict]:
    who = await exec_of(user["id"])
    if not who:
        return 403, {"error": "This page is for the Executives only."}
    code, role = who
    total, used = rules.EXPRESS_SLOTS_PER_YEAR[role], await _used(code)
    mine = sorted([g for g in await _grants() if g["exec_code"] == code], key=lambda g: g["created_at"], reverse=True)
    return 200, {"code": code, "role": role, "year": _year(), "total": total, "used": used, "left": max(0, total - used), "ribbon": RIBBON,
                 "open": rules.onboarding_open(_now()), "grants": [_mask(g) for g in mine]}


async def _eligible(tid: int) -> bool:
    if not db.enabled():
        return True
    done, completed = await db.member_state(tid)
    return bool(done and completed >= 6)


async def alert_if_ready(grant: dict) -> None:
    """Tells the person at once, if we know who they are and they have finished the Anthem and the Introduction."""
    row = await db.doc_get("tguser", grant["username"])
    if not row or grant.get("alerted") or not await _eligible(row["tid"]):
        return
    await profiling._send(row["tid"], ALERT_TEXT)
    grant["alerted"] = True
    await db.doc_put("express", grant["id"], {k: v for k, v in grant.items() if k != "id"})


async def api_submit(user: dict, body: dict) -> tuple[int, dict]:
    who = await exec_of(user["id"])
    if not who:
        return 403, {"error": "This page is for the Executives only."}
    code, role = who
    if not rules.onboarding_open(_now()):
        return 409, {"error": "Express Admission is not open at the moment."}
    if body.get("vouch") is not True:
        return 400, {"error": "Please tick the ribbon at the bottom of the page first."}
    name = " ".join(str(body.get("full_name") or "").split())
    username = denylist.norm_username(body.get("username"))
    nin = "".join(c for c in str(body.get("nin") or "") if c.isdigit())
    if len(name.split()) < 2:
        return 400, {"error": "Please give the person's full name (first name and surname)."}
    if not denylist.USERNAME.match(username):
        return 400, {"error": "A Telegram username has 5 to 32 letters, numbers or underscores, and starts with a letter."}
    if len(nin) != 11:
        return 400, {"error": "A NIN has 11 digits."}
    if await _used(code) >= rules.EXPRESS_SLOTS_PER_YEAR[role]:
        return 409, {"error": f"You have used all {rules.EXPRESS_SLOTS_PER_YEAR[role]} of your express slots for {_year()}."}
    fp = denylist.nin_key(nin)
    for g in await _grants():
        if g["status"] in ("open", "activated", "locked") and (g["username"] == username or g["nin_hash"] == fp):
            return 409, {"error": "There is already an express approval for that person."}
    row = await db.doc_get("tguser", username)
    if row:
        prof = await db.doc_get("profile", row["tid"])
        if prof and prof.get("status") == "approved":
            return 409, {"error": "That person is already admitted to the RDS."}
    if await denylist.peek({"telegram_id": row["tid"] if row else None, "username": username, "names": [name], "nin": nin}):
        return 409, {"error": "We cannot approve this person."}                    # never says why
    if (r := await denylist._need_code(user["id"], "grant an express admission", body)):
        return r
    gid = str(uuid.uuid4())
    grant = {"exec_code": code, "exec_id": user["id"], "full_name": name, "username": username, "nin_hash": fp, "nin_last4": nin[-4:], "status": "open",
             "created_at": _now().isoformat(), "year": _year(), "tries": 0, "vouch": RIBBON.format(name=name), "id": gid}
    await db.doc_put("express", gid, {k: v for k, v in grant.items() if k != "id"})
    await _bump(code, +1)
    log.info("Express approval %s submitted by %s", gid[:8], code)
    await alert_if_ready(grant)
    return 200, {"id": gid, "left": max(0, rules.EXPRESS_SLOTS_PER_YEAR[role] - await _used(code))}


async def api_cancel(user: dict, body: dict) -> tuple[int, dict]:
    """An Executive withdraws an approval the person has not used yet; the slot comes back. The GMD may withdraw any."""
    who = await exec_of(user["id"])
    if not who:
        return 403, {"error": "This page is for the Executives only."}
    gid = str(body.get("id") or "")
    g = await db.doc_get("express", gid)
    if not g or g["status"] not in ("open", "locked") or (g["exec_code"] != who[0] and who[1] != "gmd"):
        return 409, {"error": "That approval cannot be withdrawn."}
    g.update(status="cancelled", cancelled_at=_now().isoformat(), cancelled_by=user["id"])
    await db.doc_put("express", gid, g)
    if g.get("year") == _year():
        await _bump(g["exec_code"], -1)
    return 200, {"ok": True}


# ---------------------------------------------------------------------------------------------
# The person's side
# ---------------------------------------------------------------------------------------------
async def grant_for(user: dict) -> dict | None:
    username = denylist.norm_username(user.get("username"))
    if not username:
        return None
    for g in await _grants():
        if g["status"] in ("open", "locked") and g["username"] == username:
            return g
    return None


async def has_grant(bot_, uid: int) -> bool:
    try:
        username = getattr(await bot_.get_chat(uid), "username", None)
    except Exception:
        return False
    return bool(await grant_for({"username": username}))


async def member_view(user: dict) -> dict | None:
    """What the onboarding wizard shows instead of Gate 1 when an Executive has approved this person."""
    g = await grant_for(user)
    if not g or g["status"] != "open":
        return None
    prof = await db.doc_get("profile", user["id"])
    if prof and (prof.get("status") == "approved" or (prof.get("status") == "disqualified" and prof.get("reason") == 9)):
        return None                                                            # already in, or on the denylist
    return {"status": "express", "gate": 0, "first_name": g["full_name"].split()[0], "accept_text": ACCEPT}


async def _miss(g: dict, why: str) -> tuple[int, dict]:
    g["tries"] = g.get("tries", 0) + 1
    if g["tries"] >= MAX_TRIES:
        g["status"] = "locked"
    await db.doc_put("express", g["id"], {k: v for k, v in g.items() if k != "id"})
    return 400, {"error": why + (" This approval is now locked: please ask your Executive to submit it again." if g["status"] == "locked" else "")}


async def api_activate(user: dict, body: dict) -> tuple[int, dict]:
    uid = user["id"]
    if (gate := await profiling._guard(user)):
        return gate
    if not rules.onboarding_open(_now()):
        return 409, {"error": "Admission is not open at the moment. Please try again later."}
    g = await grant_for(user)
    if not g:
        return 404, {"error": "There is no express approval for you."}
    if g["status"] == "locked":
        return 423, {"error": "This approval is locked. Please ask your Executive to submit it again."}
    if not body.get("accept"):
        return 400, {"error": "Please tick the box to accept the condition of Express Admission."}
    nin = "".join(c for c in str(body.get("nin") or "") if c.isdigit())
    bank_code = "".join(c for c in str(body.get("bank_code") or "") if c.isalnum())
    account = "".join(c for c in str(body.get("account_number") or "") if c.isdigit())
    if len(nin) != 11:
        return 400, {"error": "A NIN has 11 digits."}
    if not bank_code or len(account) != 10:
        return 400, {"error": "Please choose your bank and give your 10-digit account number."}
    if not vault.available():
        return 503, {"pending": "Secure storage is not set up yet. Please try again later."}
    if not hmac.compare_digest(denylist.nin_key(nin), g["nin_hash"]):                 # the second clue: the person confirms what the Executive gave
        return await _miss(g, "That NIN does not match what your Executive submitted.")
    try:
        holder = await profiling.providers.bank.resolve(bank_code, account)
    except prov_mod.NotConnected as e:
        return profiling._pending(e)
    if not holder["valid"]:
        return 400, {"error": "We could not find that bank account. Please check the bank and the account number."}
    if not rules.names_match(g["full_name"], holder["account_name"]):
        return await _miss(g, "The name on the bank account must match your name. Please give an account in your own name.")
    p = await profiling._load(uid)
    if profiling.bot is not None and await denylist.check_member(profiling.bot, uid, extra_names=[g["full_name"], holder["account_name"]], nin=nin,
                                                                 nuban=account, bank_code=bank_code):
        return await profiling._disqualify(uid, p, 9, "denylist_block")
    code = g["exec_code"]
    await executives.assign_lead(uid, code)                                            # the sponsor owns the lead
    now = _now().isoformat()
    p.update(status="approved", gate=6, reason=None, fail=None, express=True, express_by=code, name=g["full_name"], nin_last4=nin[-4:], nin_vault=vault.seal(nin),
             bank_code=bank_code, bank_vault=vault.seal(account), bank_last4=account[-4:], account_name=holder["account_name"], exec_choice=code, approved_at=now)
    g.update(status="activated", member_id=uid, activated_at=now)
    await db.doc_put("express", g["id"], {k: v for k, v in g.items() if k != "id"})
    await profiling._receipt(uid, 5, "", "express_admission", f"granted by {code}; the bank account holder matches the name given")
    await db.log_event(uid, "express_admission", code)
    await profiling._notify(uid, p, WELCOME_TEXT)
    await profiling._save(uid, p)
    ex = (await executives.all_execs())[code]
    for t in ({ex["telegram_id"]} if ex["telegram_id"] else set(overrides.GMD_IDS)):
        await profiling._send(t, f"Express Admission complete: {g['full_name']} has been admitted under your approval.", button=False)
    if profiling.bot is not None:
        import msla
        await msla.start(profiling.bot, uid)
    return 200, profiling._view(p)


if __name__ == "__main__":
    import asyncio
    import os
    os.environ["PROFILING_TEST_MODE"] = "1"
    from datetime import date

    class FakeBot:
        def __init__(self): self.sent = []
        async def send_message(self, chat_id, text, reply_markup=None, parse_mode=None): self.sent.append((chat_id, text))
        async def get_chat(self, uid): return type("C", (), {"username": "wale_okon", "first_name": "W", "last_name": None})()

    async def demo():
        overrides.GMD_IDS = {99}
        os.environ["DENYLIST_2FA"] = "0"
        t = prov_mod.TestProviders(); t.TEST_ACCOUNTS = {"0123456701": "WALE OKON", "0123456702": "SOMEONE ELSE"}
        profiling.providers = prov_mod.Providers(t, t, t, t)
        fb = FakeBot(); profiling.bot = fb; denylist.bot = fb
        await executives.register("ED1", 201, "Ed One"); await executives.register("CEO1", 301, "Ceo One"); await executives.register("ED2", 202, "Ed Two")
        exec_ed, exec_ceo, gmd, nobody, exec_ed2 = {"id": 201}, {"id": 301}, {"id": 99}, {"id": 555}, {"id": 202}
        assert (await api_state(nobody))[0] == 403 and (await api_state(gmd))[1]["total"] == 5 and (await api_state(exec_ed))[1]["total"] == 3 and (await api_state(exec_ceo))[1]["total"] == 2
        good = {"vouch": True, "full_name": "Wale Okon", "username": "@Wale_Okon", "nin": "11122233344"}
        assert (await api_submit(nobody, good))[0] == 403                                          # only Executives
        s, d = await api_submit(exec_ed, dict(good, vouch=False)); assert s == 400 and "ribbon" in d["error"]        # the ribbon must be ticked
        assert (await api_submit(exec_ed, dict(good, full_name="Wale")))[0] == 400 and (await api_submit(exec_ed, dict(good, nin="123")))[0] == 400
        # the person finishes the Anthem and the Introduction first: nobody to alert yet; the ID is learned when they show up
        s, d = await api_submit(exec_ed, good); assert s == 200 and d["left"] == 2 and not fb.sent
        assert (await api_submit(exec_ceo, dict(good, full_name="Wale Okon", username="other_user1")))[0] == 409                # the same NIN again
        assert (await api_submit(exec_ceo, dict(good, nin="99988877766")))[0] == 409                                           # the same username again
        # the person appears: their view is the express wizard, not Gate 1
        wale = {"id": 700, "username": "Wale_Okon"}; await remember(700, "Wale_Okon")
        v = await member_view(wale); assert v and v["status"] == "express" and v["first_name"] == "Wale" and "lifetime ban" in v["accept_text"]
        assert await member_view({"id": 701, "username": "someone_else"}) is None
        # wrong NIN, wrong account name: refused, counted; the right ones go through
        act = {"accept": True, "nin": "11122233344", "bank_code": "044", "account_number": "0123456701"}
        assert (await api_activate(wale, dict(act, accept=False)))[0] == 400
        s, d = await api_activate(wale, dict(act, nin="00000000000")); assert s == 400 and "NIN does not match" in d["error"]
        s, d = await api_activate(wale, dict(act, account_number="0123456702")); assert s == 400 and "must match your name" in d["error"]
        s, d = await api_activate(wale, act); assert s == 200 and d["status"] == "approved", d
        prof = await db.doc_get("profile", 700); assert prof["express"] and prof["express_by"] == "ED1" and "11122233344" not in str(prof) and "0123456701" not in str(prof)
        assert await executives.owner_of(700) == "ED1" and await is_express(700) and await grant_for(wale) is None
        assert any(c == 201 and "Express Admission complete" in x for c, x in fb.sent) and any(c == 700 and "Welcome" in x for c, x in fb.sent)
        assert (await db.doc_get("msla", 700)) is None and any(c == 700 and "Mutual Service" in x for c, x in fb.sent)           # on to the agreements
        assert (await api_activate(wale, act))[0] == 404                                                                            # one use only
        # slots: an ED has 3, a CEO has 2, and a cancelled approval gives its slot back
        for i in range(2): assert (await api_submit(exec_ed, dict(good, full_name=f"Person Number{i}", username=f"person_num{i}x", nin=f"2000000000{i}")))[0] == 200
        s, d = await api_submit(exec_ed, dict(good, full_name="Extra Person", username="extra_person", nin="30000000000")); assert s == 409 and "all 3" in d["error"]
        gid = [g for g in await _grants() if g["username"] == "person_num0x"][0]["id"]
        assert (await api_cancel(exec_ceo, {"id": gid}))[0] == 409                                                                  # not their approval
        assert (await api_cancel(exec_ed, {"id": gid}))[0] == 200 and (await api_state(exec_ed))[1]["left"] == 1
        assert (await api_submit(exec_ed, dict(good, full_name="Extra Person", username="extra_person", nin="30000000000")))[0] == 200
        for i in range(2): assert (await api_submit(exec_ceo, dict(good, full_name=f"Ceo Pick{i}", username=f"ceo_pick{i}xx", nin=f"4000000000{i}")))[0] == 200
        assert (await api_submit(exec_ceo, dict(good, full_name="Ceo Pick9", username="ceo_pick9xx", nin="40000000009")))[0] == 409
        for i in range(5): assert (await api_submit(gmd, dict(good, full_name=f"Gmd Pick{i}", username=f"gmd_pick{i}xx", nin=f"5000000000{i}")))[0] == 200
        assert (await api_submit(gmd, dict(good, full_name="Gmd Pick9", username="gmd_pick9xx", nin="50000000009")))[0] == 409
        # a person already on the denylist is never approved
        rec, _ = denylist.parse_form({"first_name": "Bad", "surname": "Actor", "username": "bad_actor1", "nin": "77777777777"})
        await db.doc_put("deny2", "d1", dict(rec, active=True, created_at="2026-01-01T00:00:00+00:00", created_by=99))
        s, d = await api_submit(exec_ed2, dict(good, full_name="Bad Actor", username="bad_actor1", nin="60000000001")); assert s == 409 and d["error"] == "We cannot approve this person."
        # five wrong answers lock an approval; the Executive then submits it again
        assert (await api_submit(exec_ed2, dict(good, full_name="Lock Me", username="lock_me_up", nin="12121212121")))[0] == 200
        lm = {"id": 710, "username": "Lock_Me_Up"}
        for i in range(5): s, d = await api_activate(lm, {"accept": True, "nin": "00000000000", "bank_code": "044", "account_number": "0123456701"})
        assert s == 400 and "locked" in d["error"]
        assert (await api_activate(lm, {"accept": True, "nin": "12121212121", "bank_code": "044", "account_number": "0123456701"}))[0] == 423        # even the right answers are refused now
        # onboarding closed: nothing is admitted
        orig = rules.onboarding_open; rules.onboarding_open = lambda now: False
        assert (await api_submit(exec_ed2, dict(good, full_name="Late Comer", username="late_comer1", nin="80000000001")))[0] == 409; rules.onboarding_open = orig
        # the fraud scan treats an Express member's confirmed breach as a lifetime ban
        import fraud, fraud_job
        await db.log_event(700, "document_forged_confirmed", None)
        now = datetime.now(timezone.utc); reps = await fraud_job.run_scan(fb, now)
        assert any(r["telegram_id"] == 700 and r["express"] and "lifetime ban" in r["action"] for r in reps)
        print("express self-check passed")
    asyncio.run(demo())
