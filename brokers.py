"""
Broker setup (Part 14): only trading accounts opened with the approved links provided inside the RDS are approved for an FSSO.

The links are shared out by round robin, so members are spread evenly among the brokers. Exness comes first; four more brokers will be
added after Exness is implemented successfully. The approved links are NOT written into the code: put them on Render as
BROKER_LINKS_EXNESS, separated by commas (one link per approved referral, or just one link).
The guides are shown to the member in order, as part of choosing a broker, registering, opening an account and funding it (Part 4).
"""
import os

import db

BROKERS = ["Exness"]


def links(broker: str) -> list[str]:
    return [x.strip() for x in os.getenv(f"BROKER_LINKS_{broker.upper()}", "").split(",") if x.strip().startswith("https://")]


async def assign(tid: int) -> dict | None:
    """The member's broker link, by round robin; the same member always gets the same link back."""
    got = await db.doc_get("broker", tid)
    if got:
        return got
    pool = [(b, l) for b in BROKERS for l in links(b)]
    if not pool:
        return None                                    # no approved link is set yet
    broker, link = pool[await db.next_counter("broker_link") % len(pool)]
    got = {"broker": broker, "link": link}
    await db.doc_put("broker", tid, got)
    return got


GUIDES = {"Exness": {
    "open_account": [
        "Create your Exness Personal Area. Go to exness.com or use the Exness Trade app. Tap Open Account, select Nigeria as the country of residence, enter an active, secure email address and a strong password, tick the box confirming you are not a US resident, and continue.",
        "Choose your account setup. Exness opens a Demo account by default. Open the Real tab and tap Open New Account.",
        "Configure the live account. Choose the account type (Standard Cent for FSSO1, where balances are shown in cents, so $10 is 1,000 cents, and a USD account such as Standard for every other FSSO), the Real execution type, the trading platform (MetaTrader 4 or MetaTrader 5), the maximum leverage you prefer, and USD as the account currency, which allows automatic Naira to dollar conversion when you deposit. Create a trading password that is used only to log into the MetaTrader terminal, then tap Create an Account.",
        "Complete profile verification (KYC). Verify your email and mobile number with the 6-digit codes Exness sends. Fill in your full name exactly as it appears on your IDs. Upload a proof of identity (NIN slip or card, international passport, driver's licence or voter's card) and a proof of residence (a bank statement, a utility bill or your digital NIN slip showing your address). Verification usually completes within 10 to 30 minutes.",
        "Make your first Naira deposit. Open the Deposit tab, choose Nigeria local bank transfer or bank app transfer, select the USD trading account, and type the amount in Naira. The calculator shows the dollar equivalent. Tap Next, and the payment gateway gives you a temporary local bank account. Pay it from your banking app, then tap I have paid. Your balance updates within minutes."],
    "funding_rules": "Before depositing, your Exness profile must be verified. The bank account or debit card you use must carry the same name as your Exness account, because third-party deposits are strictly prohibited. Exness charges no deposit fees, although your own bank may charge a standard transfer fee.",
    "funding_options": [
        "Option 1: instant bank transfer (recommended). Log in, open the Deposit tab, choose Bank Transfer or Instant Bank Transfer, select the MT4 or MT5 account to fund, and enter the amount in Naira. The minimum for this method is typically around ₦15,000, depending on the current exchange rate. Confirm to generate temporary bank details (a bank name, a unique account number and the exact amount), make an instant transfer for that exact amount from your banking app, then tap I have paid. The balance usually shows instantly or within 5 to 10 minutes.",
        "Option 2: local debit card (Visa or Mastercard), if your bank allows online merchant payments. Choose Bank Card in the Deposit section, select the account, enter the Naira amount, then your 16-digit card number, name, expiry date and 3-digit security code, and tap Pay. Enter the one-time password your bank sends. The funds reach your account immediately after authorisation."],
    "withdrawing": "Log in to your Personal Area on the website or the app and choose the live account that holds the funds. Open the Withdraw tab, choose Online Banking or a local Nigerian bank transfer or mobile money option for Naira, enter the amount and your Nigerian bank account details (the account name must match your verified Exness name), enter the security code sent by SMS, email or your authenticator app, and tap Confirm. Local bank payouts usually complete within a short time, or up to 24 hours, depending on the bank.",
}}

if __name__ == "__main__":
    import asyncio
    os.environ["BROKER_LINKS_EXNESS"] = "https://one.example/a, https://two.example/b, http://insecure.example"
    async def demo():
        assert links("Exness") == ["https://one.example/a", "https://two.example/b"]
        got = [(await assign(t))["link"] for t in (1, 2, 3)]
        assert got == ["https://one.example/a", "https://two.example/b", "https://one.example/a"] and (await assign(1))["link"] == got[0]
        os.environ["BROKER_LINKS_EXNESS"] = ""
        assert await assign(99) is None and len(GUIDES["Exness"]["open_account"]) == 5
        print("brokers self-check passed")
    asyncio.run(demo())
