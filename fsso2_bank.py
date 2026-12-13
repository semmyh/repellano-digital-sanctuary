"""
FSSO2 second bank account, its disbursement schedule, and the N20,000 deposit-loan request (pure logic, no I/O, easy to test).

Roles (never blurred):
  Korapay  - payment rails only: collects and pays out on instruction. No float, no interest, no discretion.
  Bank     - custodian: the funds sit in a designated account in RDS's name (or a trust/nominee account); the bank is the deposit-taker.
  RDS      - operator: sets the rules, instructs movements, reconciles, reports. RDS never holds the money.

Two accounts per member:
  Account 1  the one the member submitted: used at will, for every FSSO except FSSO2.
  Account 2  one of the five Korapay partner banks, assigned round-robin at onboarding: used ONLY under the FSSO2 rules.
             Only the BANK is known at onboarding. The NUBAN is provisioned by Korapay after FET is reached and settlement is complete.
"""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

BANKS = ("United Bank for Africa (UBA)", "Wema Bank", "Fidelity Bank", "Globus Bank", "First City Monument Bank (FCMB)")


def assign_bank(slot: int) -> str:
    """slot comes from an ATOMIC counter in the database (see db_snippet below), so two members onboarding at the
    same moment never receive the same slot."""
    return BANKS[slot % len(BANKS)]


# ---------------------------------------------------------------------------------------------
# FSSO2 payout schedule: after the first lodgment, 25% of the lodged fund (plus interest accrued since the last payout)
# is disbursed every 6 months for 2 years (4 payouts); the 14-day pause then ends the cycle.
# ---------------------------------------------------------------------------------------------
TRANCHES, TRANCHE_PCT, INTERVAL_MONTHS, PAUSE_DAYS = 4, Decimal("25"), 6, 14


def _money(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return d.replace(year=y, month=m, day=min(d.day, monthrange(y, m)[1]))


def schedule(first_lodgment: date) -> dict:
    dates = [add_months(first_lodgment, INTERVAL_MONTHS * (i + 1)) for i in range(TRANCHES)]
    return {"payout_dates": dates, "pause_ends": dates[-1] + timedelta(days=PAUSE_DAYS)}


def payout(lodged, interest_since_last, tranche_no: int) -> dict:
    """tranche_no is 1..4. The last payout takes whatever principal is left, so rounding never strands a kobo."""
    lodged = _money(lodged)
    if not 1 <= tranche_no <= TRANCHES:
        raise ValueError("tranche_no must be 1 to 4")
    each = _money(lodged * TRANCHE_PCT / 100)
    principal = lodged - each * (TRANCHES - 1) if tranche_no == TRANCHES else each
    interest = _money(interest_since_last)
    return {"principal": principal, "interest": interest, "total": principal + interest}


# ---------------------------------------------------------------------------------------------
# The N20,000 deposit loan: a member asks for a small loan from their assigned bank so they can pay their own
# security deposit ($10, in naira) for FSSO1. RDS only ORIGINATES the request and tracks it; the bank decides and lends.
# ---------------------------------------------------------------------------------------------
LOAN_NGN = Decimal("20000")
DEPOSIT_USD = Decimal("10")
USE_WINDOW_HOURS = 24          # after disbursement, the deposit must be placed within this time

# state -> the states it may move to
LOAN_FLOW = {
    "requested": {"approved", "declined"},
    "approved": {"disbursed", "failed"},
    "disbursed": {"deposit_placed", "lapsed"},       # lapsed: the money was not used for the deposit in time
    "deposit_placed": {"repaid", "defaulted"},       # defaulted: the deposit was forfeited, so no refund exists to repay from
    "lapsed": {"defaulted", "repaid"},
    "declined": set(), "failed": set(), "repaid": set(), "defaulted": set(),
}


def can_move(state: str, new_state: str) -> bool:
    return new_state in LOAN_FLOW.get(state, set())


def deposit_ngn(ngn_per_usd) -> Decimal:
    """The security deposit in naira, rounded UP to the next naira so the escrow is never short."""
    return (DEPOSIT_USD * Decimal(str(ngn_per_usd))).quantize(Decimal("1"), ROUND_CEILING)


def loan_eligibility(m: dict, ngn_per_usd) -> tuple[bool, str]:
    """m: {terms_signed, denylisted, fraud_level, bank, bank_notified, loans_taken, deposit_paid}. Returns (ok, what to tell the member)."""
    if not m.get("terms_signed"):
        return False, "Please sign the Terms and Conditions first."
    if m.get("denylisted"):
        return False, "Admission Not Available: we are unable to admit you at this time."     # never reveal why
    if not m.get("bank") or not m.get("bank_notified"):
        return False, "Your FSSO2 bank has not been assigned yet."
    if m.get("deposit_paid"):
        return False, "Your security deposit is already paid, so you do not need this loan."
    if m.get("loans_taken", 0) >= 1:
        return False, "This loan is available once per member."
    if m.get("fraud_level") in ("near_fraud", "actual_fraud"):
        return False, "We cannot process this request right now."                              # neutral wording; the review is internal
    if deposit_ngn(ngn_per_usd) > LOAN_NGN:
        return False, "The deposit is above the loan amount at today's rate. Please contact support."
    return True, "OK"


def settle_refund(refund_ngn, outstanding_ngn) -> dict:
    """When the security deposit is refunded (first WIN, or walking away after a LOSS), the bank loan is repaid FIRST
    from the refund; the member keeps the rest."""
    refund, owed = _money(refund_ngn), _money(outstanding_ngn)
    to_bank = min(refund, owed)
    return {"to_bank": to_bank, "to_member": refund - to_bank, "still_owed": owed - to_bank}


# Add these to fraud.SIGNALS (weights are starting values, like the others):
#   "bank_loan_misuse":   (3.0, False, "The N20,000 loan was not used to place the security deposit in time.")
#   "bank_loan_default":  (2.0, False, "The deposit loan was not repaid after the deposit was forfeited.")

DB_SNIPPET = """
-- atomic round robin: two members onboarding at once never get the same slot
CREATE TABLE IF NOT EXISTS counters (key text PRIMARY KEY, n bigint NOT NULL DEFAULT 0);
INSERT INTO counters (key, n) VALUES ('fsso2_bank', 0) ON CONFLICT DO NOTHING;
-- UPDATE counters SET n = n + 1 WHERE key = 'fsso2_bank' RETURNING n - 1;   -- the returned value is the slot
"""

if __name__ == "__main__":
    assert [assign_bank(i) for i in range(6)][0] == BANKS[0] and assign_bank(5) == BANKS[0] and assign_bank(4) == BANKS[4]
    s = schedule(date(2026, 8, 31))
    assert s["payout_dates"] == [date(2027, 2, 28), date(2027, 8, 31), date(2028, 2, 29), date(2028, 8, 31)]
    assert s["pause_ends"] == date(2028, 9, 14)
    ps = [payout("1000000.01", "100", i) for i in range(1, 5)]
    assert sum(p["principal"] for p in ps) == Decimal("1000000.01") and ps[0]["total"] == Decimal("250100.00")
    assert deposit_ngn(1500) == Decimal("15000") and deposit_ngn("1500.01") == Decimal("15001")
    ok = {"terms_signed": True, "bank": "Wema Bank", "bank_notified": True, "loans_taken": 0, "fraud_level": "clear"}
    assert loan_eligibility(ok, 1500)[0] and not loan_eligibility(dict(ok, loans_taken=1), 1500)[0]
    assert not loan_eligibility(dict(ok, denylisted=True), 1500)[0] and not loan_eligibility(ok, 2100)[0]
    assert not loan_eligibility(dict(ok, fraud_level="near_fraud"), 1500)[0] and not loan_eligibility(dict(ok, deposit_paid=True), 1500)[0]
    assert can_move("requested", "approved") and not can_move("requested", "repaid") and not can_move("repaid", "defaulted")
    r = settle_refund(15000, 20000); assert r == {"to_bank": Decimal("15000.00"), "to_member": Decimal("0.00"), "still_owed": Decimal("5000.00")}
    r = settle_refund(25000, 20000); assert r["to_member"] == Decimal("5000.00") and r["still_owed"] == Decimal("0.00")
    print("fsso2_bank self-check passed")
