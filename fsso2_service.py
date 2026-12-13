"""
FSSO2: the member's second bank and the N20,000 security-deposit loan request. Storage lives in db.py, the rules in fsso2_bank.py.

Lead Profiling and Onboarding calls these (it is not built yet):
  assign_bank(tid)        at onboarding: gives the member their FSSO2 bank (round robin, same answer if asked twice)
  bank_notice(bank)       the message that tells the member to keep that bank name for FSSO2
  request_loan(tid, rate) the member asks for the N20,000 loan; returns (ok, what to tell the member)
  advance_loan(tid, st)   moves the loan along (approved, disbursed, deposit_placed, repaid ...), refusing impossible jumps
"""
import db
import fsso2_bank
import terms_text


async def assign_bank(tid: int) -> dict:
    got = await db.bank_get(tid)
    if got:
        return got
    slot = await db.next_counter("fsso2_bank")
    await db.bank_save(tid, fsso2_bank.assign_bank(slot), slot)
    return await db.bank_get(tid)          # if two taps raced, both get the one that was saved first


def bank_notice(bank: str) -> str:
    return (f"Your FSSO2 bank is {bank}. Please keep this bank name: your FSSO2 account number will be created with it later. "
            "This account is used only under the FSSO2 rules. The account you gave us earlier stays yours to use at will for every other FSSO.")


async def request_loan(tid: int, ngn_per_usd, denylisted: bool = False, deposit_paid: bool = False) -> tuple[bool, str]:
    bank = await db.bank_get(tid)
    sha = terms_text.load()["sha"]
    signed = bool(db.enabled() and sha and await db.terms_acceptance(tid, sha)) or not db.enabled()
    level = (await db.fraud_levels()).get(tid, "clear")
    ok, why = fsso2_bank.loan_eligibility({
        "terms_signed": signed, "denylisted": denylisted, "bank": bank and bank["bank"], "bank_notified": bool(bank and bank.get("notified_at")),
        "loans_taken": 1 if await db.loan_get(tid) else 0, "deposit_paid": deposit_paid, "fraud_level": level}, ngn_per_usd)
    if not ok:
        return False, why
    if not await db.loan_create(tid, fsso2_bank.LOAN_NGN, fsso2_bank.deposit_ngn(ngn_per_usd)):
        return False, "This loan is available once per member."
    return True, f"Your request for a loan of N{fsso2_bank.LOAN_NGN:,.0f} has been sent to {bank['bank']}. We will tell you as soon as they decide."


async def advance_loan(tid: int, new_state: str) -> bool:
    loan = await db.loan_get(tid)
    if not loan or not fsso2_bank.can_move(loan["state"], new_state):
        return False
    await db.loan_set_state(tid, new_state)
    if new_state in ("lapsed", "defaulted"):       # feeds the fraud ladder
        await db.log_event(tid, "bank_loan_misuse" if new_state == "lapsed" else "bank_loan_default", None)
    return True


if __name__ == "__main__":
    import asyncio

    async def demo():
        banks = [(await assign_bank(t))["bank"] for t in range(1, 7)]
        assert banks[:5] == list(fsso2_bank.BANKS) and banks[5] == fsso2_bank.BANKS[0]
        assert (await assign_bank(1))["bank"] == fsso2_bank.BANKS[0]                       # asked twice: same bank
        ok, msg = await request_loan(1, 1500); assert not ok and "not been assigned" in msg    # not notified yet
        await db.bank_notified(1)
        ok, msg = await request_loan(1, 1500); assert ok, msg
        ok, msg = await request_loan(1, 1500); assert not ok and "once" in msg
        assert not await advance_loan(1, "repaid") and await advance_loan(1, "approved") and await advance_loan(1, "disbursed")
        assert await advance_loan(1, "lapsed") and any(e[1] == "bank_loan_misuse" for e in db._backend.events)
        print("fsso2_service self-check passed")
    asyncio.run(demo())
