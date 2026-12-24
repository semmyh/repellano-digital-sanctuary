import stubs, asyncio, os, types
os.environ["BOT_TOKEN"] = "x"; os.environ["GMD_IDS"] = "900"; os.environ["ADMIN_IDS"] = "901"; os.environ["TESTER_IDS"] = "902"
os.environ.pop("LAUNCH_LIVE", None)
import db, launch
db._backend.enabled = True

class Msg:
    def __init__(self, ctype="private"): self.chat = types.SimpleNamespace(type=ctype); self.said = []
    async def answer(self, text, **k): self.said.append(text)
class CB:
    def __init__(self, ctype="private"): self.message = Msg(ctype); self.alerts = []
    async def answer(self, text=None, show_alert=False): self.alerts.append(text)
async def run(uid, event_kind, ctype="private"):
    called = []
    async def handler(event, data): called.append(1); return "handled"
    gate = launch.LaunchGate()
    msg = Msg(ctype) if event_kind == "message" else None
    cb = CB(ctype) if event_kind == "callback" else None
    ev = types.SimpleNamespace(message=msg, callback_query=cb)
    await gate(handler, ev, {"event_from_user": types.SimpleNamespace(id=uid)})
    return bool(called), (msg.said if msg else cb.alerts)

async def main():
    print("BEFORE LAUNCH")
    for who, uid in [("GMD", 900), ("admin", 901), ("env tester", 902), ("an exec", 555), ("a stranger", 777)]:
        passed, said = await run(uid, "message"); print(f"  {who:11} message  -> {'let in' if passed else 'told: ' + said[0][-55:].strip()}")
    passed, said = await run(555, "callback"); print("  an exec     button   ->", "let in" if passed else "alert: " + said[0][:48])
    passed, _ = await run(555, "message", "supergroup"); print("  group message from an exec (community) ->", "let in" if passed else "blocked")
    print("  GMD adds exec 555 as a tester:"); await db.tester_add(555, 900); launch.forget_cache()
    print("   exec 555 now ->", "let in" if (await run(555, "message"))[0] else "blocked", "| stranger 777 still ->", "let in" if (await run(777, "message"))[0] else "blocked")
    await db.tester_remove(555); launch.forget_cache(); print("   removed again ->", "let in" if (await run(555, "message"))[0] else "blocked")
    print("   web pages: exec 555 allowed?", await launch.allowed(555), "| GMD allowed?", await launch.allowed(900))
    os.environ["LAUNCH_LIVE"] = "1"
    print("AFTER LAUNCH (LAUNCH_LIVE=1): stranger 777 ->", "let in" if (await run(777, "message"))[0] else "blocked", "| web:", await launch.allowed(777))
    os.environ.pop("LAUNCH_LIVE")

    print("CLEAN SLATE")
    for tid in (900, 555, 556):
        await db.upsert_member(tid, f"m{tid}"); await db.record_anthem_complete(tid, "en"); await db.advance_progress(tid, 0)
        await db.flow_set(tid, "welcome", 5); await db.ledger_add(tid, "gift_credit", 150); await db.terms_advance(tid, 0)
    print("   before : members", sorted(await db.member_ids()), "| ledger for 555:", len(await db.ledger_entries(555)), "| terms progress 555:", await db.terms_state(555))
    await db.erase_member(555)
    print("   erase 555 -> members", sorted(await db.member_ids()), "| ledger:", len(await db.ledger_entries(555)), "| terms:", await db.terms_state(555), "| flow:", await db.flow_ids(555), "| 556 untouched:", len(await db.ledger_entries(556)))
    await db.wipe_members()
    print("   wipe all  -> members", await db.member_ids(), "| 556 ledger:", len(await db.ledger_entries(556)), "| 556 flow:", await db.flow_ids(556))
    await db.upsert_member(556, "again"); print("   556 sends /start again ->", await db.member_state(556), "(a brand-new member: portal not started)")
asyncio.run(main())
