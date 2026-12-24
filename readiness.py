"""
The go-live check. The GMD sends /readiness in the chat with the bot and gets a plain list: what is ready, what is a warning, and what must be fixed
before real members arrive. It changes nothing; it only looks.
"""
import os
from pathlib import Path

import db
import denylist
import emailer
import overrides
import profiling
import security
import terms_text
import vault

OK, WARN, BAD = "✅", "⚠️", "❌"


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


async def check() -> list[tuple[str, str]]:
    rows = []
    add = lambda mark, text: rows.append((mark, text))

    add(OK if db.enabled() else BAD, "Database: member records are ON" if db.enabled() else "Database is OFF: nothing is saved and several steps cannot work")

    data = terms_text.load()
    if not data["ready"]:
        add(BAD, "Terms text: terms_text.md is missing or has too few clauses")
    elif not data["live_ready"]:
        add(BAD, "Terms text is not final: " + "; ".join(data["problems"])[:200])
    else:
        add(OK, f"Terms text: {len([c for c in data['clauses'] if c['no']])} clauses, {len(data['blocks'])} blocks, {data['version']}, fingerprint {data['sha'][:12]}")
    add(OK if _env("TERMS_LIVE") == "1" else BAD, "TERMS_LIVE=1 is set" if _env("TERMS_LIVE") == "1" else "TERMS_LIVE is not 1: the reader still shows the testing banner")

    pp = Path(__file__).with_name("privacy_policy.md")
    add(OK if pp.exists() and pp.stat().st_size > 200 else BAD, "Privacy Policy page: privacy_policy.md is in place" if pp.exists() and pp.stat().st_size > 200 else "privacy_policy.md is missing or empty: clause 25 of the Terms points members to it")

    if _env("PROFILING_TEST_MODE") == "1":
        add(BAD, "PROFILING_TEST_MODE=1 is ON: the NIN, photo and account-age checks are FAKE. Remove it before real members arrive")
    ident = profiling.providers.identity
    add(OK if ident.__class__.__name__ != "_NotConnected" else BAD, "NIN check (Korapay Identity): key is set" if ident.__class__.__name__ != "_NotConnected" else "NIN check (Korapay Identity): NOT connected (set KORAPAY_SECRET_KEY), so every member stops at Lead Profiling")
    bnk = profiling.providers.bank
    add(OK if bnk.__class__.__name__ != "_NotConnected" else BAD, "Bank account-name check (Korapay): key is set" if bnk.__class__.__name__ != "_NotConnected" else "Bank account-name check (Korapay): NOT connected (set KORAPAY_SECRET_KEY), so members cannot register a bank account")
    add(OK if denylist.twofa_on() else WARN, "Denylist: the GMD confirms every change with a code in the chat" if denylist.twofa_on() else "Denylist: DENYLIST_2FA=0, so changes are NOT confirmed with a code")
    face_ok = ident.__class__.__name__ == "KorapayIdentity"
    add(OK if face_ok else BAD, "Face check: selfie-to-NIN matching through Korapay (needs facial matching switched on for our account)" if face_ok else "Face check: needs KORAPAY_SECRET_KEY (selfie-to-NIN matching), so every member stops at Lead Profiling")
    age = profiling.providers.account_age
    if hasattr(age, "status"):
        ok, msg = await age.status()
        add(OK if ok else BAD, msg)
    else:
        add(OK if age.__class__.__name__ != "_NotConnected" else BAD, "Telegram account-age check: connected" if age.__class__.__name__ != "_NotConnected" else "Telegram account-age check: NOT connected")

    add(OK if vault.available() and _env("VAULT_KEY") else BAD, "VAULT_KEY is set" if vault.available() and _env("VAULT_KEY") else "VAULT_KEY is not set: NINs and photo tokens cannot be stored")
    add(OK if _env("DENYLIST_PEPPER") else WARN, "DENYLIST_PEPPER is set" if _env("DENYLIST_PEPPER") else "DENYLIST_PEPPER is not set (the bot token is used instead; set it once and never change it)")

    otp_on, smtp = _env("OTP_REQUIRED") == "1", emailer.configured()
    if otp_on and smtp:
        add(OK, "Email one-time code is ON and email sending is configured")
    elif otp_on:
        add(BAD, "OTP_REQUIRED=1 but SMTP is not configured: members could not sign")
    else:
        add(WARN, "Email one-time code is OFF: signing works without confirming the email (the Terms describe a code)")

    base = _env("PORTAL_URL")
    add(OK if base.startswith("https://") and base.endswith("/portal") else WARN, "PORTAL_URL is https and ends in /portal" if base.startswith("https://") and base.endswith("/portal") else "PORTAL_URL is not https ending in /portal: set TERMS_URL, ONBOARDING_URL and MSLA_URL too")
    add(OK if overrides.GMD_IDS else BAD, f"GMD_IDS is set ({len(overrides.GMD_IDS)})" if overrides.GMD_IDS else "GMD_IDS is not set: nobody can use the GMD pages and commands")
    import rules_engine
    add(OK if rules_engine.ONBOARDING_RULE_DEFINED else WARN, "Express Admission: the rule for when onboarding is open is defined" if rules_engine.ONBOARDING_RULE_DEFINED else "Express Admission: no rule says when onboarding is open, so it is always open. Tell us the rule and it goes into rules_engine.onboarding_open")
    import launch
    if launch.is_live():
        add(OK, "Pre-launch gate: OPEN to everyone (LAUNCH_LIVE=1)")
    else:
        n = len(await db.tester_ids())
        add(WARN, f"Pre-launch gate: CLOSED. Only staff and {n} tester(s) can use the RDS. At launch, set LAUNCH_LIVE=1 on Render")
    mode = security.csp_mode()
    add(OK if mode == "enforce" else WARN, "Browser security policy is ENFORCED" if mode == "enforce" else "Browser security policy is in report-only mode: open every page in Telegram, check the Render log for 'CSP violation' lines, then set CSP_MODE=enforce")
    seen = security.recent_ips()
    add(OK if seen else WARN, ("Client address as the bot sees it: " + seen[-1][0] + " (raw header: " + (seen[-1][1] or "none") + "). Compare with your own address; if it is wrong, set TRUSTED_PROXY_HOPS") if seen else "Client address: no web request seen yet. Open a page in Telegram, then run /readiness again")
    add(OK, "Packages: " + security.package_versions() + " (pin these in requirements.txt)")
    add(OK if _env("BROKER_LINKS_EXNESS") else WARN, "Exness approved links are set" if _env("BROKER_LINKS_EXNESS") else "BROKER_LINKS_EXNESS is not set (needed when members reach the FSSO1 account steps)")
    add(OK if _env("COMMUNITY_CHAT_ID") else WARN, "COMMUNITY_CHAT_ID is set: weekly check-in is ON" if _env("COMMUNITY_CHAT_ID") else "COMMUNITY_CHAT_ID is not set: the weekly check-in and community scan are OFF")
    return rows


async def text() -> str:
    rows = await check()
    bad = sum(1 for m, _ in rows if m == BAD)
    warn = sum(1 for m, _ in rows if m == WARN)
    head = "READY to open to members." if bad == 0 else f"NOT READY: {bad} item(s) must be fixed."
    return head + (f" {warn} warning(s)." if warn else "") + "\n\n" + "\n".join(f"{m} {t}" for m, t in rows)


if __name__ == "__main__":
    import asyncio
    overrides.GMD_IDS = {99}
    for k in ("TERMS_LIVE", "VAULT_KEY", "PROFILING_TEST_MODE", "OTP_REQUIRED", "PORTAL_URL"):
        os.environ.pop(k, None)
    async def demo():
        out = await text()
        assert out.startswith("NOT READY") and "NIN check" in out and "TERMS_LIVE is not 1" in out and "Database is OFF" in out and "anchors loaded" in out
        os.environ.update(PROFILING_TEST_MODE="1", TERMS_LIVE="1", OTP_REQUIRED="1")
        out = await text(); assert "FAKE" in out and "OTP_REQUIRED=1 but SMTP" in out and "TERMS_LIVE=1 is set" in out
        os.environ.pop("PROFILING_TEST_MODE")
        print("readiness self-check passed")
        print(await text())
    asyncio.run(demo())
