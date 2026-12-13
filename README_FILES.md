# Repellano Digital Sanctuary (RDS) - file guide (release 2026-12-14a)

Put every file in ONE folder (next to bot.py), commit and push; Render redeploys by itself. version.py needs no editing: it builds its label from Render's commit id.

## New in this release (add to the folder)
- profiling.py, profiling_web.py, onboarding.html   Lead Profiling and Onboarding: the six-gate wizard (Part 13) and the guarantor page
- executives.py     the 62 executives, the round robin, lead ownership
- providers.py      the NIN, photo and account-age checks (live ones are NOT connected yet; see below)
- vault.py          AES-256 vault for NINs and photo tokens (needs VAULT_KEY)
- otp.py, emailer.py   the email code at T&C signing (switched on by OTP_REQUIRED=1)
- fraud_job.py, fsso2_service.py, fsso2_bank.py   from the earlier releases

## New in 14a: the bot refuses to start without its database (db.py and bot.py only)
If DATABASE_URL is set but 'asyncpg' is missing, or the database cannot be reached after 4 tries (5 seconds apart), the bot stops with a clear
"STOPPING: ..." message and Render shows the deploy as failed, instead of running without member records. With no DATABASE_URL at all it
still starts, in a clearly labelled memory-only test mode.

## New in 13a: the Continue-in-the-chat hand-off (bot.py and terms.py only)
Replace just these two files. The hand-off now: (1) runs the full clean sweep, (2) neutralises any remembered message Telegram refuses to delete
(older than 48 hours), (3) sends the step the member is really at (Terms, Onboarding, the Agreements, or an all-clear). Look in the Render log for
"Continue tapped by ...", "Sweep done for ...", "Hand-off for ... finished: sent the ... step".

## New in 12d: the Mutual Service Level Agreements (Part 14) and broker setup
- msla.py, msla_content.py, msla_web.py, msla.html   the three-section reader, unlocked one at a time, ending in "I Accept & Complete Onboarding Check"
- brokers.py        Exness guides and the round-robin approved links (set BROKER_LINKS_EXNESS on Render, links separated by commas)
Replace also: bot.py (routes /msla and /api/msla/*), profiling.py (sends the MSLA step on approval).
Optional Render variable: MSLA_URL (only if PORTAL_URL does not end in /portal).

## Replace your old copy
bot.py, terms.py, terms_web.py, terms.html, db.py, checkin.py, fraud_job.py, version.py, rules_engine.py, fraud.py

## Unchanged
content.py, denylist.py, denylist_web.py, denylist.html, overrides.py, portal.py, portal.html, privacy_web.py, rops.py, terms_text.py, tgauth.py

## You still add yourself
terms_text.md, privacy_policy.md, and in requirements.txt add:  cryptography   (with aiogram, aiohttp, asyncpg)

## New Render environment variables
VAULT_KEY        32 random bytes, base64. Make one:  python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"   Set once, never change.
ONBOARDING_URL   only if PORTAL_URL does not end in /portal
OTP_REQUIRED=1   to require the email code; also SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM
PROFILING_TEST_MODE=1   TEST COPY ONLY: fake NIN/photo/age checks. Never set it on the live service.
(Existing: BOT_TOKEN, DATABASE_URL, PORTAL_URL, GMD_IDS, ADMIN_IDS, COMMUNITY_CHAT_ID, COMMUNITY_INVITE_LINK, DENYLIST_PEPPER, TERMS_LIVE ...)

## New GMD commands (in your chat with the bot)
/setexec ED2 123456789 Ada Obi   link an executive code to a person (use 0 instead of the ID to unlink)
/execs                           list the linked executives

## Still needs a decision or a connection
1. NIN check: connect Korapay Identity in providers.py (live mode refuses to run without it).
2. Photo check: connect an AI vision service in providers.py.
3. Telegram account age: the Bot API cannot tell this; choose a source (providers.py).
4. Guarantor tiers are not stored: every RDS member counts as 'paid' for the Limit Checker (profiling.tier_of).
5. Two disqualification reasons were added that are not in the blueprint's list of nine: 10 (under 20) and 11 (guarantor silent for 24 hours).
6. The FSSO hub (Part 15) is not built: after the member accepts, the chat says the hub will appear shortly. brokers.py is ready for the FSSO1 step (Part 4) to call; it has no screen yet.
