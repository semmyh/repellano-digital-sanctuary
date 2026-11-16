"""
RDS General Rules & Limitations: backend rules engine.

Pure functions only (no Telegram, no database), so every rule can be tested in
isolation and called from any handler before a member reaches the next phase.

Rules that are still open in the blueprint (penalties for Paid/VIP members,
renewal-fee payment, business-day holidays) are deliberately NOT implemented.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

LAGOS = ZoneInfo("Africa/Lagos")

# --- CONSTANTS FROM THE RULES ---
MIN_AGE = 20
TOTAL_FSSOS = 35
COMPULSORY = (1, 2)                       # taken in order, never together, once each
SUBSEQUENT_CAPITAL_RATIO = Decimal("0.5")  # 50% of accumulated WON profit shares
RENEWAL_REST_DAYS = 14
FREE_FSSO1_DELETION_DAYS = 30


@dataclass(frozen=True)
class Tier:
    name: str
    max_simultaneous: int          # FSSOs ACTIVATED at the same time
    max_guarantees: int
    can_be_banished: bool
    fine_range_ngn: tuple[int, int] | None  # None = no fine defined / not applicable
    application_fee_ngn: int = 0


MAX_DISTINCT_UNLESS_UPGRADED = 3   # more than 3 different FSSOs needs VIP, Resident or Citizen
MAX_TRADE_CYCLES = 3               # [OPEN] what happens after 3 LOSSes; is the FSSO1 loan loop also capped?

TIERS: dict[str, Tier] = {
    "lead": Tier("Registered Lead", 1, 0, False, None),                       # FSSO1 only, 30 days free
    "paid": Tier("Paid Client / Lead", 3, 4, True, None),                     # no fine stated
    "vip": Tier("VIP", 4, 6, False, None, 250_000),                           # serious breach: back to Paid, no refund
    "resident": Tier("Repellano Resident", 5, 8, False, (2_000_000, 3_000_000), 1_000_000),
    "citizen": Tier("Repellano Citizen", 6, 10, False, (3_500_000, 5_000_000), 3_000_000),
}


# --- FSSO1 ONE-HOUR FUNDING RULE ---
FSSO1_FUNDING_DEADLINE_HOURS = 1     # after RNL sends the $10 loan, the member must fund the account within an hour
FSSO1_RESTRICTION_MONTHS = 6         # otherwise: restricted from the RDS, and the $10 deposit goes to RNL

FSSO1_FUNDING_WARNING = (
    "Before you place your $10 security deposit, please note: once RNL sends you the $10 loan, "
    "you must fund your trading account within one hour. If you do not, you will be restricted "
    "from the RDS for 6 months and your $10 security deposit will go to RNL as repayment of the "
    "$10 loan. You then keep the $10 loan in return for your deposit."
)
FSSO1_TIMEOUT_NOTICE = (
    "You did not fund your trading account within one hour of receiving the $10 loan. As explained "
    "before you placed your deposit, you are restricted from the RDS for the next 6 months, and your "
    "$10 security deposit goes to RNL as repayment of the loan. Please keep the $10 loan as a return "
    "of your security deposit."
)


def funding_deadline(loan_sent_at: datetime) -> datetime:
    return loan_sent_at + timedelta(hours=FSSO1_FUNDING_DEADLINE_HOURS)


def funding_timed_out(loan_sent_at: datetime, funded_at: datetime | None, now: datetime) -> bool:
    """The hour is strictly 60 minutes from the moment the loan is sent. True if the member funded
    after that, or has not funded and the 60 minutes have passed (funding at exactly 60:00 is on time)."""
    deadline = funding_deadline(loan_sent_at)
    return (funded_at > deadline) if funded_at is not None else (now > deadline)


def is_funded(fsso_no: int, linked_account_balance_usd) -> bool:
    """A funded account is one that has reached the minimum set for that FSSO in the FSSO matrix.
    The test matters whenever a new FSSO is chosen or renewed."""
    minimum = FSSO_SCHEDULE[fsso_no].slave_min_usd
    return minimum is not None and _money(linked_account_balance_usd) >= _money(minimum)


def trading_may_commence(master_balance_usd, linked_account_balance_usd) -> bool:
    """Trading starts on the member's linked account ONLY when the linked Master account's balance
    is equal to or lower than the linked account's balance."""
    return _money(master_balance_usd) <= _money(linked_account_balance_usd)


def add_months(start: datetime, months: int) -> datetime:
    """`months` calendar months after `start` (the day is trimmed to fit shorter months)."""
    month_index = start.month - 1 + months
    year, month = start.year + month_index // 12, month_index % 12 + 1
    last_day = (date(year + (month // 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return start.replace(year=year, month=month, day=min(start.day, last_day))


def restriction_end(start: datetime) -> datetime:
    """The 6-month restriction ends six calendar months after `start`."""
    return add_months(start, FSSO1_RESTRICTION_MONTHS)


# --- PROFIT-SHARE REMITTANCE RULE ---
REMITTANCE_DEADLINE_HOURS = 1        # remit RNL's profit share within 1 hour of RNL's request (fiat transfer only)
REMITTANCE_GRACE_HOURS = 1           # after a waiver by the member's CEO (first) and ED (final): one more hour


def remittance_consequence(tier_key: str) -> str:
    """What a late profit-share remittance leads to, by tier (VIPs, Residents and Citizens cannot be banned)."""
    return {
        "paid": "lifetime_ban",
        "vip": "strip_to_paid",
        "resident": "restrict_and_fine",
        "citizen": "restrict_and_fine",
    }[tier_key]


def upgrade_allowed(target_tier: str, lifetime_loan_gift_usd, ngn_per_usd) -> bool:
    """A member may apply for VIP, Resident or Citizen status ONLY once their total lifetime loan/gift has
    reached at least 200% of that status's application fee (the Naira fee converted at Korapay's rate)."""
    fee_ngn = TIERS[target_tier].application_fee_ngn
    if not fee_ngn:
        return False
    fee_usd = Decimal(fee_ngn) / Decimal(str(ngn_per_usd))
    return Decimal(str(lifetime_loan_gift_usd)) >= fee_usd * 2


def remittance_status(requested_at: datetime, paid_at: datetime | None, now: datetime,
                      waived_at: datetime | None = None) -> str:
    """on_time | pending | late_ban_due | pending_after_waiver | paid_after_waiver | permanent_ban_due.
    Late: lifetime ban from the RDS, unless the member's CEO and ED waive it for good reason; after a
    waiver the member has one more hour, failing which the ban is permanent."""
    deadline = requested_at + timedelta(hours=REMITTANCE_DEADLINE_HOURS)
    if paid_at is not None and paid_at <= deadline:
        return "on_time"
    if waived_at is None:
        return "pending" if (paid_at is None and now <= deadline) else "late_ban_due"
    grace_end = waived_at + timedelta(hours=REMITTANCE_GRACE_HOURS)
    if paid_at is not None and paid_at <= grace_end:
        return "paid_after_waiver"
    return "pending_after_waiver" if now <= grace_end else "permanent_ban_due"


# --- FEES, DEPOSIT AND SCHEDULE (from FSSO_Matrix.xlsx) ---
STARTER_LOAN_USD = 10          # FSSO1 only; given again after every LOSS until a WIN
SECURITY_DEPOSIT_USD = 10      # FSSO1 only; paid once, held in escrow, returned on the first WIN


@dataclass(frozen=True)
class FssoInfo:
    name: str
    category: str
    admin_fee_ngn: int               # built into the FET, paid at settlement
    renewal_fee_ngn: int | None      # None = not renewable
    duration_days: int | None        # None = lifetime (activated only once)
    master_min_usd: int | None       # RNL's Master account minimum (the daily sweep resets to it)
    slave_min_usd: int | None        # member's linked account minimum; the RDS insists on it
    equity_target_usd: int | None    # Final Equity Target (None for lifetime-ownership FSSOs)
    rnl_share_usd: int | None
    member_share_usd: int | None
    exits_rds: bool                  # the member resigns from the RDS after delivery (FSSO33 to FSSO35)
    lifetime_ownership: bool         # the sheet reads "Lifetime Ownership status" instead of balances
    age_limit: int                   # minimum age to run this FSSO
    age_waivable: bool               # the member's line CEO and ED may waive the age requirement
    proof_required: bool             # official document or strong proof required
    proof_document: str | None       # which document
    deliverable: str | None = None   # what a special-class FSSO delivers (FSSO33 and FSSO34)
    must_renew: bool = False         # FSSO2 is the only FSSO that MUST be renewed after its duration and the 2-week pause

    @property
    def is_lifetime(self) -> bool:
        return self.duration_days is None

    @property
    def fet_remainder_usd(self) -> int | None:
        """Target minus both shares. The target is built so the member's linked-account minimum comes
        back to them; the remainder covers that recovered minimum, the fees (paid in arrears) and the
        Net Balance, which goes to the member."""
        if None in (self.equity_target_usd, self.rnl_share_usd, self.member_share_usd):
            return None
        return self.equity_target_usd - self.rnl_share_usd - self.member_share_usd


FSSO_SCHEDULE: dict[int, FssoInfo] = {
    1: FssoInfo('Starter Trader Fund', 'Core Financial Foundation', 50000, None, None, 10, 10, 375, 150, 150, False, False, 20, False, False, None),
    2: FssoInfo('Rainy Day Fund', 'Core Financial Foundation', 50000, None, 730, 50, 50, 1600, 750, 750, False, False, 20, False, False, None, None, True),
    3: FssoInfo('My Daily Meal', 'Living Essentials', 50000, 30000, 90, 50, 50, 1150, 500, 500, False, False, 20, False, False, None),
    4: FssoInfo('My Annual Rent', 'Living Essentials', 50000, 30000, 365, 50, 50, 1600, 750, 750, False, False, 25, False, False, None),
    5: FssoInfo('My Annual Clothing', 'Living Essentials', 50000, 30000, 365, 50, 50, 1150, 500, 500, False, False, 20, False, False, None),
    6: FssoInfo('My Health Insurance', 'Living Essentials', 50000, 30000, 365, 50, 50, 1600, 750, 750, False, False, 20, False, False, None),
    7: FssoInfo('My New Phone', 'Lifestyle, Bills & Comfort', 50000, 30000, 1460, 50, 50, 900, 375, 375, False, False, 20, False, False, None),
    8: FssoInfo('My Monthly Bills', 'Lifestyle, Bills & Comfort', 50000, 30000, 90, 50, 50, 900, 375, 250, False, False, 20, False, False, None),
    9: FssoInfo('My Weekend Pepper soup', 'Lifestyle, Bills & Comfort', 50000, 30000, 90, 50, 50, 900, 375, 250, False, False, 20, False, False, None),
    10: FssoInfo('My Vacation Fund', 'Lifestyle, Bills & Comfort', 50000, 30000, 365, 50, 50, 1600, 750, 750, False, False, 23, False, False, None),
    11: FssoInfo('My Cancer Medics Fund', 'Intensive Medicare', 50000, 30000, 90, 50, 100, 2200, 1000, 1000, False, False, 23, True, True, 'Medical'),
    12: FssoInfo('My Dialysis Fund', 'Intensive Medicare', 50000, 30000, 60, 50, 100, 3200, 1500, 1500, False, False, 20, True, True, 'Medical'),
    13: FssoInfo('My Surgery Fund', 'Intensive Medicare', 50000, 30000, 365, 50, 100, 2200, 1000, 1000, False, False, 23, True, True, 'Medical'),
    14: FssoInfo('My IVF Fund', 'Intensive Medicare', 50000, 30000, 730, 50, 100, 3200, 1500, 1500, False, False, 23, True, True, 'Medical'),
    15: FssoInfo('My Point-of-Sale Biz', 'Micro Businesses & Hustles', 50000, 30000, 1095, 50, 50, 1600, 750, 750, False, False, 20, False, False, None),
    16: FssoInfo('My Mini Importation Biz', 'Micro Businesses & Hustles', 50000, 30000, 1095, 50, 100, 3200, 1500, 1500, False, False, 20, False, False, None),
    17: FssoInfo('I Work with My Hands', 'Micro Businesses & Hustles', 50000, 30000, 1095, 50, 100, 2200, 1000, 1000, False, False, 20, False, False, None),
    18: FssoInfo('My Starter Farm Biz', 'Micro Businesses & Hustles', 50000, 30000, 1095, 50, 100, 3200, 1500, 1500, False, False, 20, False, False, None),
    19: FssoInfo('My Ice Block Biz', 'Micro Businesses & Hustles', 50000, 30000, 1095, 50, 100, 2200, 1000, 1000, False, False, 20, False, True, 'Invoice from Approved Vendor'),
    20: FssoInfo('My Party Rentals Biz', 'Micro Businesses & Hustles', 50000, 30000, 1095, 50, 100, 2200, 1000, 1000, False, False, 25, False, False, None),
    21: FssoInfo('Buy & Sell Biz (Market Trader)', 'Micro Businesses & Hustles', 50000, 30000, 1095, 50, 100, 2200, 1000, 1000, False, False, 20, False, False, None),
    22: FssoInfo('My Tractor Rider Biz', 'Micro Businesses & Hustles', 500000, 200000, 1095, 50, 1500, 12200, 5000, 5000, False, False, 28, False, False, None),
    23: FssoInfo('My School Fees', 'Life Milestones', 50000, 30000, 365, 50, 100, 2200, 1000, 1000, False, False, 20, False, True, 'Admission Letter'),
    24: FssoInfo('Our Wedding Expenses', 'Life Milestones', 50000, None, None, 50, 100, 3200, 1500, 1500, False, False, 23, False, True, 'Marriage Certificate'),
    25: FssoInfo('Our New Baby Fund', 'Life Milestones', 50000, 30000, 730, 50, 100, 2200, 1000, 1000, False, False, 23, False, True, 'Birth Certificate'),
    26: FssoInfo('My Pension Booster', 'Life Milestones', 50000, None, None, 50, 1000, 10200, 4500, 4500, False, False, 30, False, True, 'Pension Certificate'),
    27: FssoInfo('My Japa Dream', 'Life Milestones', 50000, 30000, 1095, 50, 100, 2200, 1000, 1000, False, False, 20, False, False, None),
    28: FssoInfo('My Plot of Land', 'Land Assets & Infrastructure', 250000, None, None, 50, 500, 5750, 2500, 2500, False, False, 20, False, True, 'Land Purchase Proof'),
    29: FssoInfo('Secure My Land', 'Land Assets & Infrastructure', 250000, None, None, 50, 500, 5750, 2500, 2500, False, False, 20, False, True, 'Land Purchase Proof'),
    30: FssoInfo('Build My Shelter', 'Land Assets & Infrastructure', 250000, None, None, 50, 1000, 11500, 5000, 5000, False, False, 20, False, True, 'Land Purchase Proof'),
    31: FssoInfo('My Solar Power Fund', 'Land Assets & Infrastructure', 250000, 30000, 1460, 50, 500, 5750, 2500, 2500, False, False, 20, False, True, 'Invoice from Approved Vendor'),
    32: FssoInfo('Home Furnishing', 'Land Assets & Infrastructure', 250000, 30000, 1460, 50, 500, 5750, 2500, 2500, False, False, 20, False, False, None),
    33: FssoInfo('My Prop Funded Dream', 'Last Destination', 5000000, None, None, None, None, None, None, None, True, True, 30, False, False, None, '$50K Lifetime Prop Firm Account setup with own trading team'),
    34: FssoInfo('My FX Trader Bot', 'Last Destination', 5500000, None, None, None, None, None, None, None, True, True, 30, False, False, None, 'Automated Lifetime trading system with $1k trading balance & monthly ROI of 100%'),
    35: FssoInfo('On My Own (OMO) Level', 'Last Destination', 2000000, None, None, 50, 4500, 57000, 25000, 25000, True, False, 20, False, False, None),
}


def is_lifetime(fsso_no: int) -> bool:
    return FSSO_SCHEDULE[fsso_no].is_lifetime


# --- CALENDAR RULES (all dates are Lagos calendar dates) ---
def today_lagos() -> date:
    return datetime.now(LAGOS).date()


def is_business_day(d: date, holidays: frozenset[date] = frozenset()) -> bool:
    """Monday to Friday, excluding any supplied public holidays [OPEN: confirm]."""
    return d.weekday() < 5 and d not in holidays


def first_business_day_on_or_after(d: date, holidays: frozenset[date] = frozenset()) -> date:
    while not is_business_day(d, holidays):
        d += timedelta(days=1)
    return d


def last_day_of_month(d: date) -> date:
    year = d.year + (d.month // 12)
    month = d.month % 12 + 1
    return date(year, month, 1) - timedelta(days=1)


def is_funding_window(d: date) -> bool:
    """A NEW FSSO may only be funded during the last 7 days of a month.
    [OPEN: does the weekend-only restriction still apply inside that window?]"""
    return d >= last_day_of_month(d) - timedelta(days=6)


def first_cycle_start(funding_date: date, holidays: frozenset[date] = frozenset()) -> date:
    """First cycle of a new FSSO (activation): first working day of the month
    AFTER the funding month. Applies to all FSSOs."""
    if not is_funding_window(funding_date):
        raise ValueError("New FSSOs can only be funded in the last 7 days of a month.")
    year = funding_date.year + (funding_date.month // 12)
    month = funding_date.month % 12 + 1
    return first_business_day_on_or_after(date(year, month, 1), holidays)


def next_cycle_start(after: date, holidays: frozenset[date] = frozenset()) -> date:
    """For an already activated FSSO (e.g. after a LOSS): funding for the new cycle
    opens immediately; trading begins on the first trading day of NEXT week,
    even if that week falls in a new month."""
    monday_next_week = after + timedelta(days=7 - after.weekday())
    return first_business_day_on_or_after(monday_next_week, holidays)


def renewal_available_from(duration_end: date) -> date:
    """The locked duration starts only after the Final Equity Target is reached and
    every payout is made, and never extends. Renewal is possible only after the
    duration ends plus the 2-week (14-day) compulsory pause.
    Lifetime-duration FSSOs can be activated only once (no renewal)."""
    return duration_end + timedelta(days=RENEWAL_REST_DAYS)


def free_fsso1_deletion_date(registered_on: date) -> date:
    """Unpaid free FSSO1 accounts are deleted 30 days after registration."""
    return registered_on + timedelta(days=FREE_FSSO1_DELETION_DAYS)


# --- MONEY RULES ---
def _money(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def subsequent_capital_cap(total_gifted_profit, deployed_elsewhere=0) -> Decimal:
    """After FSSO1: capital for a new FSSO <= 50% of what is LEFT of the member's lifetime loan/gift,
    i.e. the lifetime total minus the amounts already deployed in FSSOs that are activated.
    Example: lifetime $500 -> first FSSO up to $250, second up to 50% of the remaining $250 ($125),
    third up to 50% of the remaining $125 ($62.50), and so on. Same rule for every tier."""
    remaining = Decimal(str(total_gifted_profit)) - Decimal(str(deployed_elsewhere))
    return _money(max(remaining, Decimal("0")) * SUBSEQUENT_CAPITAL_RATIO)


def check_funding_amount(amount, fsso_min_balance, lifetime_profit_share_total, deployed_elsewhere=0) -> tuple[bool, str]:
    """
    Funding for a NEW FSSO after FSSO1. The linked account is funded from the gifted loan.
      - Ceiling: up to 50% of the member's LIFETIME profit-share total.
      - The RDS always insists on the FSSO's designated minimum balance.
    The ceiling applies to what is left after FSSOs already funded (see subsequent_capital_cap).
    """
    amount, minimum = _money(amount), _money(fsso_min_balance)
    cap = subsequent_capital_cap(lifetime_profit_share_total, deployed_elsewhere)
    if minimum > cap:
        return False, f"This FSSO needs at least {minimum}, above your current limit of {cap}."
    if amount < minimum:
        return False, f"The designated minimum for this FSSO is {minimum}."
    if amount > cap:
        return False, f"You may use up to {cap} (50% of your lifetime profit shares)."
    return True, "OK"


def loss_recovery_cap(lifetime_profit_share_total) -> Decimal:
    """Trade cycle 2 after a LOSS may use up to ANOTHER 50% of the lifetime total
    (e.g. a further $200 on $400). The RDS still asks only for the stipulated minimum."""
    return subsequent_capital_cap(lifetime_profit_share_total)


def cycle_allowed(fsso_no: int, cycle_no: int) -> bool:
    """The RDS offers at most 3 trade cycles (FSSO1's loan loop repeats until a WIN)."""
    return fsso_no == 1 or cycle_no <= MAX_TRADE_CYCLES


def lifetime_summary(won_amounts: list) -> dict:
    """Count of ALL trades WON across every FSSO, the lifetime cumulative cash gift
    received (sum of WON profit shares), and the 50% investment ceiling."""
    total = sum((Decimal(str(a)) for a in won_amounts), Decimal("0"))
    return {
        "won_count": len(won_amounts),
        "lifetime_gift": _money(total),
        "investment_ceiling": subsequent_capital_cap(total),
    }


def new_fsso_report_text(summary: dict) -> str:
    """Brief report shown when a client launches a new FSSO."""
    return (
        "📊 Your lifetime summary\n"
        f"Trades won so far: {summary['won_count']}\n"
        f"Lifetime cumulative cash gift received: ${summary['lifetime_gift']}\n\n"
        "Reminder: you cannot invest more than 50% of that sum "
        f"(${summary['investment_ceiling']}) in your new FSSO."
    )


def fees_in_usd(fsso_no: int, ngn_per_usd, include_renewal: bool = False) -> Decimal:
    """The Naira fees converted to dollars at Korapay's exchange rate (Naira per $1)."""
    info = FSSO_SCHEDULE[fsso_no]
    naira = info.admin_fee_ngn + (info.renewal_fee_ngn or 0 if include_renewal else 0)
    return _money(Decimal(naira) / Decimal(str(ngn_per_usd)))


def net_balance_usd(fsso_no: int, ngn_per_usd, include_renewal: bool = False) -> Decimal | None:
    """Net Balance = equity target - RNL share - member share - the linked-account minimum that is
    returned to the member - fees (converted at Korapay's rate, taken at settlement).
    It goes to the member."""
    info = FSSO_SCHEDULE[fsso_no]
    remainder = info.fet_remainder_usd
    if remainder is None or info.slave_min_usd is None:
        return None
    return _money(Decimal(remainder) - Decimal(info.slave_min_usd) - fees_in_usd(fsso_no, ngn_per_usd, include_renewal))


def requires_exit_acknowledgement(fsso_no: int) -> bool:
    """FSSO33 to FSSO35 override lifetime access: the member must be warned and must confirm first."""
    return FSSO_SCHEDULE[fsso_no].exits_rds


def eligible_fssos(lifetime_profit_share_total, deployed_elsewhere=0) -> list[int]:
    """FSSOs whose designated minimum fits inside the 50% ceiling (FSSO1 is funded by the
    starter loan, so it is not part of this test)."""
    cap = subsequent_capital_cap(lifetime_profit_share_total, deployed_elsewhere)
    return [n for n, info in sorted(FSSO_SCHEDULE.items())
            if n != 1 and info.slave_min_usd is not None and _money(info.slave_min_usd) <= cap]


def check_funding_for_fsso(fsso_no: int, amount, lifetime_profit_share_total, deployed_elsewhere=0) -> tuple[bool, str]:
    """Same as check_funding_amount, using the designated minimum from the FSSO sheet."""
    minimum = FSSO_SCHEDULE[fsso_no].slave_min_usd
    if minimum is None:
        return False, "No funding minimum is set for this FSSO."
    return check_funding_amount(amount, minimum, lifetime_profit_share_total, deployed_elsewhere)


def net_gift_report(won_amounts: list, loss_amounts: list) -> dict:
    """Count and sum of WON and LOSS cycles plus the NET cumulative figure,
    pushed to the member whenever they launch a new FSSO."""
    won = sum((Decimal(str(a)) for a in won_amounts), Decimal("0"))
    loss = sum((Decimal(str(a)) for a in loss_amounts), Decimal("0"))
    return {
        "won_count": len(won_amounts), "won_total": _money(won),
        "loss_count": len(loss_amounts), "loss_total": _money(loss),
        "net": _money(won - loss),
    }


def fine_in_range(tier_key: str, amount_ngn: int) -> bool:
    rng = TIERS[tier_key].fine_range_ngn
    return bool(rng) and rng[0] <= amount_ngn <= rng[1]


# --- ACCESS GATEKEEPING ---
def check_fsso_access(fsso_no: int, tier_key: str, completed: set[int], active: set[int]) -> tuple[bool, str]:
    """
    Decide whether a member may start FSSO `fsso_no` right now.
      completed: FSSOs the member has finished
      active:    FSSOs currently ACTIVATED (trading commenced and not yet settled);
                 an FSSO in its locked duration does NOT count
    Returns (allowed, reason).
    """
    if not 1 <= fsso_no <= TOTAL_FSSOS:
        return False, "That FSSO does not exist."
    if tier_key == "lead" and fsso_no != 1:
        return False, "Registered leads can only use FSSO1. Upgrade to Paid first."
    if fsso_no in active:
        return False, "This FSSO is already activated; duplicate cycles are not allowed."
    if fsso_no == 1 and 1 in completed:
        return False, "FSSO1 is for life and can only be taken once."
    # FSSO2 lasts 2 years and MUST be renewed after its duration and the 2-week pause, so taking it again is a renewal.

    if fsso_no == 1:
        if active:
            return False, "FSSO1 and FSSO2 must run one after the other, never together."
        return True, "OK"

    if fsso_no == 2:
        if 1 not in completed:
            return False, "Complete FSSO1 before FSSO2."
        if active:
            return False, "FSSO1 and FSSO2 must run one after the other, never together."
        return True, "OK"

    # FSSO3 to FSSO35
    if 2 not in completed:
        return False, "Complete FSSO2 before unlocking the other FSSOs."
    tier = TIERS[tier_key]
    if len(active) >= tier.max_simultaneous:
        return False, f"Your tier ({tier.name}) allows {tier.max_simultaneous} FSSOs activated at a time."
    return True, "OK"


# --- AGE LIMITS, DISQUALIFICATION NOTICES, WAIVERS, FSSO LAUNCH CONSENT ---
NO_WAIVER_SUFFIX = "There is no waiver privilege for this."
WAIVER_SUFFIX = "There is a waiver privilege for this. Apply for a waiver and state your reason."
WAIVER_DIGEST_HOUR = 9               # pending waiver requests go to each line CEO daily from 9am (Lagos)
WAIVER_GMD_DIGEST_HOUR = 11          # the ED's approvals reach the GMD, as one schedule, by 11am for the final decision
CONSENT_THINK_HOURS = 24
CONSENT_DISQUALIFY_MONTHS = 6

# Rules a member may ask to have waived. [OPEN: which Lead Profiling disqualification reasons belong here]
WAIVER_AVAILABLE = {"age_requirement_intensive_medicare", "fsso1_funding_timeout", "remittance_timeout"}


def disqualification_notice(reason: str, rule_key: str | None = None) -> str:
    """The reason, followed by whether a waiver privilege exists for this rule."""
    return f"{reason}\n\n{WAIVER_SUFFIX if rule_key in WAIVER_AVAILABLE else NO_WAIVER_SUFFIX}"


def age_requirement_met(fsso_no: int, age: int, waiver_granted: bool = False) -> tuple[bool, str]:
    """Each FSSO sets its own age limit (20 to 30). For the Intensive Medicare FSSOs the member's line
    CEO and ED may waive the higher limit. The general minimum of 20 is never waived here."""
    info = FSSO_SCHEDULE[fsso_no]
    if age < MIN_AGE:
        return False, disqualification_notice(f"You must be at least {MIN_AGE} years old.")
    if age >= info.age_limit:
        return True, "OK"
    if info.age_waivable and waiver_granted:
        return True, "OK (age requirement waived)"
    key = "age_requirement_intensive_medicare" if info.age_waivable else None
    return False, disqualification_notice(f"This FSSO needs a minimum age of {info.age_limit}.", key)


def consent_next(state: dict | None, answer: bool | None, now: datetime) -> tuple[str, dict | None, str]:
    """
    The confirmation a member gives each time they launch a new FSSO: the lifetime loan/gift they will draw
    the minimum balance from is Repellano's money in their hands, and any loss is Repellano's, not theirs.
      state:  None | {"status": "waiting", "declined_at": dt} | {"status": "disqualified", "until": dt}
      answer: True (Yes), False (No), None (just asking where things stand)
    Returns (action, new_state, message). Actions: ask, proceed, wait, too_early, disqualified, blocked.
    No: 24 hours to think, then ask again. No again: disqualified for 6 months, after which the loop starts over.
    """
    if state and state.get("status") == "disqualified":
        if now < state["until"]:
            return "blocked", state, f"You can try again after {state['until']:%d %b %Y}."
        state = None
    if state is None:
        if answer is True:
            return "proceed", None, "Thank you. You may proceed."
        if answer is False:
            ready = now + timedelta(hours=CONSENT_THINK_HOURS)
            return "wait", {"status": "waiting", "declined_at": now}, (
                f"You cannot continue without this confirmation. Please think about it carefully "
                f"and come back after {ready:%d %b %Y, %H:%M}.")
        return "ask", None, "Please answer Yes or No."
    ready = state["declined_at"] + timedelta(hours=CONSENT_THINK_HOURS)
    if now < ready:
        return "too_early", state, f"Please take your time. You can answer again after {ready:%d %b %Y, %H:%M}."
    if answer is True:
        return "proceed", None, "Thank you. You may proceed."
    if answer is False:
        until = add_months(now, CONSENT_DISQUALIFY_MONTHS)
        return "disqualified", {"status": "disqualified", "until": until}, (
            f"You are disqualified for {CONSENT_DISQUALIFY_MONTHS} months. You can try again after {until:%d %b %Y}.")
    return "ask", state, "Please answer Yes or No."


def next_digest_time(now: datetime) -> datetime:
    """The next 9:00 (Lagos time) at which each line CEO receives their pending waiver requests."""
    now = now.astimezone(LAGOS)
    today_nine = now.replace(hour=WAIVER_DIGEST_HOUR, minute=0, second=0, microsecond=0)
    return today_nine if now < today_nine else today_nine + timedelta(days=1)


def waiver_new(member_id: int, rule_key: str, reason: str, ceo_id: int, ed_id: int, now: datetime,
               gmd_id: int | None = None) -> dict:
    """A waiver request, saved by the backend as soon as the member applies. It starts with the line CEO, then goes
    to the line ED, and the GMD gives the final decision."""
    return {"member_id": member_id, "rule_key": rule_key, "reason": reason.strip(), "ceo_id": ceo_id,
            "ed_id": ed_id, "gmd_id": gmd_id, "status": "pending_ceo", "created_at": now, "history": []}


def waiver_decide(w: dict, level: str, approve: bool, decider_id: int, now: datetime, note: str = "") -> tuple[bool, str, dict]:
    """Three levels. The line CEO decides first (9am schedule). Approved requests go together to the line ED
    (10am schedule). The ED's approvals go together to the GMD (11am schedule), who gives the FINAL decision.
    A decline at any level ends the request. `notify_member` is set whenever the member must be told:
    on any decline, and on final approval by the GMD."""
    w = dict(w)
    chain = {
        "ceo": ("pending_ceo", "ceo_id", "pending_ed", "declined_by_ceo", "Only the member's line CEO can give the first decision."),
        "ed": ("pending_ed", "ed_id", "pending_gmd", "declined_by_ed", "Only the member's line ED can give the second decision."),
        "gmd": ("pending_gmd", "gmd_id", "approved", "declined_by_gmd", "Only the GMD can give the final decision."),
    }
    if level not in chain:
        return False, "Unknown level.", w
    waiting, who, on_yes, on_no, wrong_person = chain[level]
    if w["status"] != waiting:
        return False, f"This request is not waiting for the {level.upper()}.", w
    if w.get(who) is not None and decider_id != w[who]:
        return False, wrong_person, w
    if level == "gmd" and w.get("gmd_id") is None:
        return False, "No GMD is on record for this request.", w
    w["status"] = on_yes if approve else on_no
    w["history"] = list(w["history"]) + [{"level": level, "approve": approve, "by": decider_id, "at": now, "note": note}]
    w["notify_member"] = w["status"] in ("declined_by_ceo", "declined_by_ed", "declined_by_gmd", "approved")
    return True, "Recorded.", w


def waiver_notice(w: dict) -> str | None:
    """What the member is told, or None while the request is still moving through the line."""
    return {
        "declined_by_ceo": "Your waiver request was declined at the first level.",
        "declined_by_ed": "Your waiver request was declined at the second level.",
        "declined_by_gmd": "Your waiver request was declined at the final level.",
        "approved": "Your waiver request has been approved at the final level.",
    }.get(w["status"])


def pending_for_ceo(waivers: list[dict], ceo_id: int) -> list[dict]:
    """The list presented to a line CEO each day from 9am: the requests waiting for their first decision."""
    return sorted((w for w in waivers if w["status"] == "pending_ceo" and w["ceo_id"] == ceo_id),
                  key=lambda w: w["created_at"])


# --- FSSO25 (OUR NEW BABY FUND) ---
NEW_BABY_FUND = 25
NEW_BABY_MIN_AGE = 23
NEW_BABY_MAX_BIRTHS = 2
NEW_BABY_MIN_GAP_YEARS = 2


def new_baby_fund_check(sex: str, age: int, previous_births: list[date], new_birth: date) -> tuple[bool, str]:
    """FSSO25 is only for women of 23 and above, for at most 2 births, with at least 2 years between the births
    (dates come from the birth certificates)."""
    if sex.upper() not in ("F", "FEMALE"):
        return False, "This FSSO is for women only."
    if age < NEW_BABY_MIN_AGE:
        return False, f"This FSSO needs a minimum age of {NEW_BABY_MIN_AGE}."
    if len(previous_births) >= NEW_BABY_MAX_BIRTHS:
        return False, f"This FSSO is limited to {NEW_BABY_MAX_BIRTHS} births."
    if previous_births:
        last = max(previous_births)
        earliest = date(last.year + NEW_BABY_MIN_GAP_YEARS, last.month, min(last.day, 28))
        if new_birth < earliest:
            return False, f"There must be at least {NEW_BABY_MIN_GAP_YEARS} years between the births."
    return True, "OK"


# --- SPECIAL CLASS (FSSO33 to FSSO35), GUARANTORS, REFERRING EXECS, WEEKLY CHECK-IN, ED SCHEDULE ---
SPECIAL_CLASS = (33, 34, 35)         # a qualifying member may take only ONE of the three
SPECIAL_DELIVERY_DAYS = 7            # the special-requests team delivers within 7 days of payment
WAIVER_ED_DIGEST_HOUR = 10           # CEO-approved requests reach the line ED together at 10am (one hour after the CEO's 9am)

GUARANTOR_MIN_AGE = 25               # approved guarantors are 25 or older (the client must be 20 or older)
GUARANTOR_MIN_TELEGRAM_DAYS = 180    # and everyone, guarantor and client, has been on Telegram for at least 6 months
GUARANTOR_CATEGORIES = ("rds_member", "spouse", "parent", "uncle_cousin_or_nephew", "approved_seller")

NONE_OPTION = "NONE"                 # the real "NONE" choice in the referring-executive list: it triggers round robin
REFERRING_EXECS = ["GMD"] + [f"ED{i}" for i in range(1, 12)] + [f"CEO{i}" for i in range(1, 51)]   # placeholder names, to be replaced later
                                     # The GMD is part of the round-robin rotation.


def special_class_allowed(already_taken: set[int], fsso_no: int) -> tuple[bool, str]:
    """No member can take more than one of FSSO33, FSSO34 and FSSO35."""
    if fsso_no in SPECIAL_CLASS and (set(already_taken) & set(SPECIAL_CLASS)):
        return False, "A member can take only one of FSSO33, FSSO34 and FSSO35."
    return True, "OK"


AUTO_DEDUCTION_ALLOWED = False       # the RDS NEVER deducts any fee automatically from a member's lifetime loan/gift


def special_class_eligible(fsso_no: int, lifetime_loan_gift_usd, ngn_per_usd) -> bool:
    """A qualifying member (the 200% rule) may choose one of the special class. The RDS then ASKS the member to pay
    the Admin Fee manually; it never deducts it. [OPEN: confirm that '200%' means 200% of that FSSO's Admin Fee.]"""
    if fsso_no not in SPECIAL_CLASS:
        return False
    fee_usd = Decimal(FSSO_SCHEDULE[fsso_no].admin_fee_ngn) / Decimal(str(ngn_per_usd))
    return Decimal(str(lifetime_loan_gift_usd)) >= fee_usd * 2


def special_activation(member_id: int, fsso_no: int, fee_confirmed_at: datetime) -> dict:
    """Once the RDS has CONFIRMED RECEIPT of the Admin Fee the member paid manually, the special FSSO is activated and a
    task ticket goes at once to the special-requests team, with a strict 7-day SLA."""
    if fsso_no not in SPECIAL_CLASS:
        raise ValueError("Not a special class FSSO.")
    return {"member_id": member_id, "fsso_no": fsso_no, "status": "activated", "ticket_sent_at": fee_confirmed_at,
            "deliver_by": fee_confirmed_at + timedelta(days=SPECIAL_DELIVERY_DAYS)}


def guarantor_eligible(category: str, age: int, telegram_account_days: int = 10 ** 6) -> tuple[bool, str]:
    """An approved guarantor is 25 or older, has been on Telegram for at least 6 months, and is an RDS member or, if not a member, the client's husband or wife, father or mother,
    uncle, cousin or nephew, or an approved seller of guarantees."""
    if category not in GUARANTOR_CATEGORIES:
        return False, "This person is not in an approved guarantor category."
    if age < GUARANTOR_MIN_AGE:
        return False, f"A guarantor must be at least {GUARANTOR_MIN_AGE} years old."
    if telegram_account_days < GUARANTOR_MIN_TELEGRAM_DAYS:
        return False, "A guarantor must have been on Telegram for at least 6 months."
    return True, "OK"


def round_robin_next(last_assigned: dict) -> str:
    """For a lead who picks NONE: the executive who was assigned a lead longest ago (never assigned counts as oldest;
    ties go to the earlier name in the list)."""
    def key(item):
        i, name = item
        when = last_assigned.get(name)
        return (when is not None, when or datetime.min.replace(tzinfo=LAGOS), i)
    return min(enumerate(REFERRING_EXECS), key=key)[1]


def checkin_week(moment: datetime) -> tuple[datetime, datetime]:
    """A check-in week runs from Sunday 12:01am to Saturday 11:59pm (Lagos time)."""
    m = moment.astimezone(LAGOS)
    days_since_sunday = (m.weekday() + 1) % 7
    start = (m - timedelta(days=days_since_sunday)).replace(hour=0, minute=1, second=0, microsecond=0)
    end = (start + timedelta(days=6)).replace(hour=23, minute=59, second=0, microsecond=0)
    return start, end


def next_ed_digest_time(now: datetime) -> datetime:
    """The next 10:00 (Lagos time) at which each line ED receives, as one schedule, the requests their CEOs approved."""
    now = now.astimezone(LAGOS)
    today_ten = now.replace(hour=WAIVER_ED_DIGEST_HOUR, minute=0, second=0, microsecond=0)
    return today_ten if now < today_ten else today_ten + timedelta(days=1)


def next_gmd_digest_time(now: datetime) -> datetime:
    """The next 11:00 (Lagos time) at which the GMD receives, as one schedule, the requests the EDs approved."""
    now = now.astimezone(LAGOS)
    today_eleven = now.replace(hour=WAIVER_GMD_DIGEST_HOUR, minute=0, second=0, microsecond=0)
    return today_eleven if now < today_eleven else today_eleven + timedelta(days=1)


def pending_for_gmd(waivers: list[dict]) -> list[dict]:
    """The schedule presented to the GMD: requests approved by the CEO and the ED, waiting for the final decision."""
    return sorted((w for w in waivers if w["status"] == "pending_gmd"), key=lambda w: w["created_at"])


def pending_for_ed(waivers: list[dict], ed_id: int) -> list[dict]:
    """The schedule presented to a line ED: requests approved by the CEO and waiting for the final decision."""
    return sorted((w for w in waivers if w["status"] == "pending_ed" and w["ed_id"] == ed_id),
                  key=lambda w: w["created_at"])


if __name__ == "__main__":
    # Quick self-check
    assert is_funding_window(date(2026, 10, 25))                     # last 7 days of Oct
    assert not is_funding_window(date(2026, 10, 24))                 # 8th day from the end
    assert not is_funding_window(date(2026, 10, 3))                  # first weekend: not allowed
    assert first_cycle_start(date(2026, 10, 28)) == date(2026, 11, 2)  # Mon 2 Nov
    assert first_cycle_start(date(2026, 12, 28)) == date(2027, 1, 1)   # year roll-over, Fri
    assert next_cycle_start(date(2026, 10, 30)) == date(2026, 11, 2)   # Fri -> next Mon
    assert renewal_available_from(date(2026, 12, 1)) == date(2026, 12, 15)
    assert subsequent_capital_cap(1000) == Decimal("500.00")
    assert len(FSSO_SCHEDULE) == 35
    assert [n for n in FSSO_SCHEDULE if is_lifetime(n)] == [1, 24, 26, 28, 29, 30, 33, 34, 35]
    assert FSSO_SCHEDULE[7].duration_days == 1460 and FSSO_SCHEDULE[7].renewal_fee_ngn == 30000
    assert FSSO_SCHEDULE[28].admin_fee_ngn == 250000 and FSSO_SCHEDULE[22].admin_fee_ngn == 500000
    assert FSSO_SCHEDULE[22].renewal_fee_ngn == 200000 and FSSO_SCHEDULE[27].duration_days == 1095
    assert FSSO_SCHEDULE[8].duration_days == 90 and FSSO_SCHEDULE[1].master_min_usd == 10
    assert FSSO_SCHEDULE[35].slave_min_usd == 4500 and FSSO_SCHEDULE[3].equity_target_usd == 1150
    assert [n for n, i in FSSO_SCHEDULE.items() if i.exits_rds] == [33, 34, 35]
    assert [n for n, i in FSSO_SCHEDULE.items() if i.lifetime_ownership] == [33, 34]
    t0 = datetime(2026, 10, 29, 10, 0, tzinfo=LAGOS)
    assert not funding_timed_out(t0, t0 + timedelta(minutes=59), t0 + timedelta(hours=5))
    assert funding_timed_out(t0, t0 + timedelta(minutes=61), t0 + timedelta(hours=5))
    assert funding_timed_out(t0, None, t0 + timedelta(minutes=61)) and not funding_timed_out(t0, None, t0 + timedelta(minutes=30))
    assert restriction_end(datetime(2026, 10, 29, tzinfo=LAGOS)).date() == date(2027, 4, 29)
    assert restriction_end(datetime(2026, 8, 31, tzinfo=LAGOS)).date() == date(2027, 2, 28)
    assert restriction_end(datetime(2026, 12, 15, tzinfo=LAGOS)).date() == date(2027, 6, 15)
    assert funding_timed_out(t0, t0 + timedelta(minutes=60), t0 + timedelta(hours=5)) is False   # exactly 60:00 is on time
    assert is_funded(1, 10) and not is_funded(1, 9.99) and is_funded(11, 100) and not is_funded(11, 99)
    assert trading_may_commence(50, 50) and trading_may_commence(40, 50) and not trading_may_commence(51, 50)
    assert remittance_consequence("paid") == "lifetime_ban" and remittance_consequence("vip") == "strip_to_paid"
    assert remittance_consequence("resident") == remittance_consequence("citizen") == "restrict_and_fine"
    assert upgrade_allowed("vip", 400, 1500) is True       # fee N250,000 = $166.67; 200% = $333.33
    assert upgrade_allowed("vip", 300, 1500) is False
    assert upgrade_allowed("citizen", 4000, 1500) is True and upgrade_allowed("citizen", 3000, 1500) is False
    assert upgrade_allowed("paid", 10 ** 6, 1500) is False
    assert subsequent_capital_cap(500) == Decimal("250.00")
    assert subsequent_capital_cap(500, 250) == Decimal("125.00") and subsequent_capital_cap(500, 375) == Decimal("62.50")
    assert check_funding_for_fsso(3, 50, 500, 375)[0] is True and check_funding_for_fsso(3, 50, 400, 320)[0] is False
    r0 = datetime(2026, 10, 30, 9, 0, tzinfo=LAGOS)
    assert remittance_status(r0, r0 + timedelta(minutes=59), r0 + timedelta(hours=3)) == "on_time"
    assert remittance_status(r0, None, r0 + timedelta(minutes=30)) == "pending"
    assert remittance_status(r0, None, r0 + timedelta(minutes=61)) == "late_ban_due"
    assert remittance_status(r0, None, r0 + timedelta(hours=1, minutes=30), waived_at=r0 + timedelta(hours=1, minutes=10)) == "pending_after_waiver"
    assert remittance_status(r0, r0 + timedelta(hours=2), r0 + timedelta(hours=3), waived_at=r0 + timedelta(hours=1, minutes=10)) == "paid_after_waiver"
    assert remittance_status(r0, None, r0 + timedelta(hours=3), waived_at=r0 + timedelta(hours=1, minutes=10)) == "permanent_ban_due"
    assert fees_in_usd(3, 1500) == Decimal("33.33") and net_balance_usd(3, 1500) == Decimal("66.67")
    assert net_balance_usd(33, 1500) is None
    assert age_requirement_met(4, 24)[0] is False and age_requirement_met(4, 25)[0] is True
    assert "no waiver privilege" in age_requirement_met(4, 24)[1]
    assert age_requirement_met(11, 21)[0] is False and "waiver privilege for this. Apply" in age_requirement_met(11, 21)[1]
    assert age_requirement_met(11, 21, waiver_granted=True)[0] is True and age_requirement_met(11, 19, waiver_granted=True)[0] is False
    assert FSSO_SCHEDULE[26].age_limit == 30 and FSSO_SCHEDULE[26].proof_document == "Pension Certificate"
    assert FSSO_SCHEDULE[35].name == "On My Own (OMO) Level" and FSSO_SCHEDULE[35].category == "Last Destination" and FSSO_SCHEDULE[35].admin_fee_ngn == 2_000_000
    assert FSSO_SCHEDULE[31].proof_required is True and FSSO_SCHEDULE[33].deliverable.startswith("$50K") and "1k trading balance" in FSSO_SCHEDULE[34].deliverable
    assert FSSO_SCHEDULE[2].duration_days == 730 and FSSO_SCHEDULE[2].must_renew and not any(i.must_renew for n, i in FSSO_SCHEDULE.items() if n != 2)
    assert check_fsso_access(2, "paid", {1, 2}, set())[0] is True and check_fsso_access(1, "paid", {1}, set())[0] is False   # FSSO2 renews, FSSO1 is once for life
    assert guarantor_eligible("spouse", 25)[0] and not guarantor_eligible("spouse", 24)[0] and not guarantor_eligible("parent", 50, 100)[0]
    assert len(REFERRING_EXECS) == 62 and REFERRING_EXECS[0] == "GMD" and REFERRING_EXECS[1] == "ED1" and REFERRING_EXECS[-1] == "CEO50"
    assert new_baby_fund_check("F", 23, [], date(2026, 5, 1))[0] and not new_baby_fund_check("M", 30, [], date(2026, 5, 1))[0]
    assert not new_baby_fund_check("F", 22, [], date(2026, 5, 1))[0]
    assert not new_baby_fund_check("F", 30, [date(2025, 1, 15)], date(2026, 6, 1))[0] and new_baby_fund_check("F", 30, [date(2025, 1, 15)], date(2027, 1, 15))[0]
    assert not new_baby_fund_check("F", 30, [date(2020, 1, 1), date(2023, 1, 1)], date(2026, 1, 1))[0]
    assert FSSO_SCHEDULE[33].admin_fee_ngn == 5_000_000 and FSSO_SCHEDULE[33].slave_min_usd is None
    assert check_funding_for_fsso(33, 100, 10_000)[0] is False and 33 not in eligible_fssos(10 ** 6)
    c0 = datetime(2026, 11, 4, 10, 0, tzinfo=LAGOS)
    act, st, _ = consent_next(None, False, c0); assert act == "wait"
    assert consent_next(st, True, c0 + timedelta(hours=5))[0] == "too_early"
    assert consent_next(st, True, c0 + timedelta(hours=25))[0] == "proceed"
    act, st2, _ = consent_next(st, False, c0 + timedelta(hours=25)); assert act == "disqualified" and st2["until"].date() == date(2027, 5, 5)
    assert consent_next(st2, True, c0 + timedelta(days=30))[0] == "blocked"
    assert consent_next(st2, False, c0 + timedelta(days=200))[0] == "wait"          # the loop starts over
    assert consent_next(None, True, c0)[0] == "proceed"
    assert next_digest_time(datetime(2026, 11, 4, 8, 0, tzinfo=LAGOS)).hour == 9 and next_digest_time(datetime(2026, 11, 4, 8, 0, tzinfo=LAGOS)).day == 4
    assert next_digest_time(datetime(2026, 11, 4, 9, 30, tzinfo=LAGOS)).day == 5
    w = waiver_new(555, "age_requirement_intensive_medicine", "my doctor advised the procedure now", 300, 200, c0, gmd_id=100)
    assert pending_for_ceo([w], 300) == [w] and pending_for_ceo([w], 301) == []
    assert waiver_decide(w, "ed", True, 200, c0)[0] is False and waiver_decide(w, "gmd", True, 100, c0)[0] is False   # strict order
    assert waiver_decide(w, "ceo", True, 999, c0)[0] is False                                                         # not this member's CEO
    ok, _, w1 = waiver_decide(w, "ceo", True, 300, c0); assert ok and w1["status"] == "pending_ed" and w1["notify_member"] is False
    assert waiver_decide(w1, "gmd", True, 100, c0)[0] is False                                                        # the GMD waits for the ED
    ok, _, w2 = waiver_decide(w1, "ed", True, 200, c0); assert ok and w2["status"] == "pending_gmd" and w2["notify_member"] is False
    assert pending_for_gmd([w, w1, w2]) == [w2] and waiver_decide(w2, "gmd", True, 999, c0)[0] is False
    ok, _, w3 = waiver_decide(w2, "gmd", True, 100, c0); assert ok and w3["status"] == "approved" and w3["notify_member"] and "approved" in waiver_notice(w3)
    ok, _, w4 = waiver_decide(w2, "gmd", False, 100, c0); assert w4["status"] == "declined_by_gmd" and "final level" in waiver_notice(w4)
    ok, _, w5 = waiver_decide(w, "ceo", False, 300, c0); assert w5["status"] == "declined_by_ceo" and w5["notify_member"]
    ok, _, w6 = waiver_decide(w1, "ed", False, 200, c0); assert w6["status"] == "declined_by_ed" and "second level" in waiver_notice(w6)
    assert next_gmd_digest_time(datetime(2026, 11, 4, 10, 30, tzinfo=LAGOS)).hour == 11 and next_gmd_digest_time(datetime(2026, 11, 4, 11, 30, tzinfo=LAGOS)).day == 5
    assert pending_for_ed([w1], 200) == [w1] and pending_for_ed([w1], 201) == [] and pending_for_ed([w], 200) == []
    t = special_activation(555, 33, c0); assert t["status"] == "activated" and t["deliver_by"] == c0 + timedelta(days=7) and AUTO_DEDUCTION_ALLOWED is False
    assert "no waiver privilege" in disqualification_notice("Identity Mismatch.") and "Apply for a waiver" in disqualification_notice("Late.", "remittance_timeout")
    assert add_months(datetime(2026, 8, 31, tzinfo=LAGOS), 6).date() == date(2027, 2, 28)
    assert special_class_allowed(set(), 33)[0] and special_class_allowed({1, 2, 33}, 34)[0] is False and special_class_allowed({1, 2}, 5)[0]
    assert special_class_eligible(35, 20000, 1500) is True and special_class_eligible(35, 2000, 1500) is False
    assert special_class_eligible(33, 7000, 1500) is True and special_class_eligible(33, 6000, 1500) is False and special_class_eligible(33, 7000, 1000) is False and not special_class_eligible(5, 10 ** 6, 1500)
    assert not guarantor_eligible("friend", 40)[0]
    assert round_robin_next({}) == "GMD" and "CEO50" in REFERRING_EXECS
    full = {n: datetime(2026, 11, 1, tzinfo=LAGOS) + timedelta(days=i) for i, n in enumerate(REFERRING_EXECS)}
    assert round_robin_next(full) == "GMD"                                            # the oldest assignment goes next
    full["GMD"] = datetime(2026, 12, 1, tzinfo=LAGOS); assert round_robin_next(full) == "ED1"
    del full["CEO5"]; assert round_robin_next(full) == "CEO5"                         # never assigned goes first
    st, en = checkin_week(datetime(2026, 11, 4, 15, 0, tzinfo=LAGOS))                 # a Wednesday
    assert st.date() == date(2026, 11, 1) and (st.hour, st.minute) == (0, 1) and en.date() == date(2026, 11, 7) and (en.hour, en.minute) == (23, 59)
    assert checkin_week(datetime(2026, 11, 8, 0, 30, tzinfo=LAGOS))[0].date() == date(2026, 11, 8)   # Sunday starts a new week
    assert next_ed_digest_time(datetime(2026, 11, 4, 9, 30, tzinfo=LAGOS)).hour == 10 and next_ed_digest_time(datetime(2026, 11, 4, 9, 30, tzinfo=LAGOS)).day == 4
    assert next_ed_digest_time(datetime(2026, 11, 4, 10, 30, tzinfo=LAGOS)).day == 5
    assert requires_exit_acknowledgement(33) and requires_exit_acknowledgement(35) and not requires_exit_acknowledgement(32)
    assert 2 in eligible_fssos(150) and 11 not in eligible_fssos(150) and 11 in eligible_fssos(900)
    assert check_funding_for_fsso(11, 100, 400)[0] is True and check_funding_for_fsso(11, 100, 150)[0] is False
    assert loss_recovery_cap(400) == Decimal("200.00")
    assert check_funding_amount(150, 150, 400)[0] is True      # minimum within the $200 cap
    assert check_funding_amount(250, 150, 400)[0] is False     # above 50% of 400
    assert check_funding_amount(100, 150, 400)[0] is False     # below the designated minimum
    assert check_funding_amount(150, 250, 400)[0] is False     # minimum itself above the cap
    assert check_fsso_access(2, "paid", set(), set())[0] is False
    assert check_fsso_access(3, "paid", {1, 2}, {5, 6, 7})[0] is False
    assert check_fsso_access(3, "vip", {1, 2}, {5, 6})[0] is True
    assert check_fsso_access(3, "vip", {1, 2}, {5, 6, 7, 8})[0] is False
    assert check_fsso_access(3, "lead", set(), set())[0] is False
    assert check_fsso_access(1, "lead", set(), set())[0] is True
    assert [(t.max_simultaneous, t.max_guarantees) for t in (TIERS["paid"], TIERS["vip"], TIERS["resident"], TIERS["citizen"])] == [(3, 4), (4, 6), (5, 8), (6, 10)]
    assert check_fsso_access(1, "paid", set(), set())[0] is True   # Paid keeps running FSSO1 until the first WIN
    assert check_fsso_access(1, "paid", {1}, set())[0] is False    # closed once completed
    assert cycle_allowed(5, 3) and not cycle_allowed(5, 4) and cycle_allowed(1, 9)
    assert lifetime_summary([100, 300])["investment_ceiling"] == Decimal("200.00")
    assert "50%" in new_fsso_report_text(lifetime_summary([100, 300]))
    print("rules_engine self-check passed")
