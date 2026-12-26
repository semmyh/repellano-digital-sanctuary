# Repellano Digital Sanctuary (RDS) - file guide (release 2026-12-25a)

Put every file in ONE folder (next to bot.py), commit and push; Render redeploys by itself. version.py needs no editing: it builds its label from Render's commit id.

## New in this release (add to the folder)
- profiling.py, profiling_web.py, onboarding.html   Lead Profiling and Onboarding: the six-gate wizard (Part 13) and the guarantor page
- executives.py     the 62 executives, the round robin, lead ownership
- providers.py      the NIN, photo and account-age checks (live ones are NOT connected yet; see below)
- vault.py          AES-256 vault for NINs and photo tokens (needs VAULT_KEY)
- otp.py, emailer.py   the email code at T&C signing (switched on by OTP_REQUIRED=1)
- fraud_job.py, fsso2_service.py, fsso2_bank.py   from the earlier releases

## New in 25a: the closed message shows the person's Telegram ID (launch.py)
Before launch, anyone who is not staff or a tester is told the RDS opens soon, and now also sees their own Telegram ID. A tester passes it to the GMD for
/addtester. The GMD can also check that their own ID is in GMD_IDS on Render: if it is not, the GMD is turned away too.

## New in 23a: HOTFIX for the failed deploy (denylist.py only)
denylist.py had one line (in bank_key) that only runs on Python 3.12. On an older Python the bot stops at start-up, the deploy fails, and the Mini App pages
show "can't reach this page". The line is rewritten so the code runs on Python 3.10 and newer. Every file was scanned for the same kind of problem: none left.
Also fixed in launch.py: the tester list is always re-read after /addtester, even just after a restart (the reset used a clock value that can be small on a freshly started server).
If a deploy still fails, copy the lines of the Render log that start with the first "Traceback" or "ERROR" and send them.

## New in 20a: the pre-launch gate and the clean slate (launch.py, test_launch.py, stubs.py + bot.py, db.py, security.py, readiness.py, pages)
- launch.py (yours, unchanged): until LAUNCH_LIVE=1 is set on Render, only the GMD, ADMIN_IDS, ED_APPROVER_IDS, TESTER_IDS and anyone added with /addtester can use the
  bot in private chats. Everyone else is told the RDS opens soon. The community group keeps working. The web API is shut to the same people.
- GMD commands: /addtester ID, /removetester ID, /testers, /erase ID (one test member), /wipeall (every member; needs a code sent to your chat).
  /erase and /wipeall REFUSE to run once LAUNCH_LIVE=1, so live member data can never be wiped by them. Executives, denylist profiles, anchors and testers are kept.
- test_launch.py runs as you wrote it (stubs.py stands in for aiogram on a computer that does not have it). /readiness shows whether the gate is open.
- AT LAUNCH: send /wipeall for a clean slate, then set LAUNCH_LIVE=1.

## New in 19a: Express Admission (express.py, express_web.py, express.html, plus changes in bot.py, profiling*.py, terms.py, onboarding.html, fraud*.py, denylist.py, security.py, rules_engine.py, readiness.py)
- An Executive (the GMD 5 slots a year, each ED 3, each CEO 2) opens /express, ticks the vouching ribbon, and submits a person's full name, Telegram username and NIN
  (confirmed with a code sent to the Executive's own chat). The person must have finished the Anthem, the Introduction and the Terms.
- The person is alerted, confirms the NIN, gives the one bank account (the holder's name must match), accepts the condition, and is admitted. The Executive owns the lead.
- The denylist still applies. A confirmed breach by an Express member is reported as a LIFETIME BAN, with no waiver. Nothing falls on the Executive.
- rules_engine.onboarding_open() is the single place for "when onboarding is open". It is always open until you tell us the rule.

## New in 18a: the hardening release (security.py, requirements.txt, bot.py, *_web.py, pages, readiness.py)
- Rate limits per member and per address; stricter on the NIN + selfie step, the codes, signing and GMD changes. A refused call returns "Too many requests".
- Browser security headers on every answer, and a Content-Security-Policy that allows each page's own scripts by hash. It starts in REPORT-ONLY mode:
  deploy, open every page in Telegram, look in the Render log for "CSP violation" lines, then set CSP_MODE=enforce on Render.
- Signed Telegram data is accepted for 1 hour on the GMD pages, 4 hours on identity and money steps, 24 hours elsewhere. An old page says "Session expired".
- The signing-evidence IP is read from the right of X-Forwarded-For (set TRUSTED_PROXY_HOPS if /readiness shows the wrong address).
- requirements.txt now has version ranges. /readiness prints the exact installed versions, so you can pin them with ==.
IF YOUR requirements.txt ALREADY HAS EXACT VERSIONS, KEEP YOURS and only add any package that is missing.

## New in 17b: the face check is Korapay's selfie-to-NIN matching (providers.py, profiling.py, onboarding.html, readiness.py, fraud.py)
- Gate 1 is now only the Telegram account-age check (and the denylist). The selfie is taken at Gate 2 and sent to Korapay with the NIN, which compares it with
  the NIN holder's government photo and returns match + confidence. Only that result is kept: no selfie and no government photo are stored.
- The member must tick a consent box. Two retakes are allowed; the third failure disqualifies (reason 12 "Photo Match" for a mismatch, reason 2 for a photo that cannot be read).
- Facial matching must be switched on for the Korapay account. FACE_MIN_CONFIDENCE (default 0) can add a stricter score on top of Korapay's own match.
- The separate "photo check" provider is gone, so /readiness no longer asks for it.

## New in 17a: the two-clue denylist (denylist.py, denylist.html, denylist_web.py, profiling.py, providers.py, onboarding.html, readiness.py, bot.py)
- A person is stopped only when 2 separate clues match the SAME profile (name, Telegram ID or username, phone, bank account, NIN). One coincidence never blocks.
- The GMD page takes a name, phone, Telegram ID/username, bank + account number, NIN; a bank account brings its holder's name (Korapay name lookup).
- Phone, NUBAN and NIN are kept only as keyed fingerprints. Every change needs a 6-digit code sent to the GMD's own Telegram chat (DENYLIST_2FA=0 turns it off, for tests only).
- Blocks appear under "Blocks to review": the GMD clears a person (they restart onboarding) or upholds the block, with a reason.
- Gate 2 of onboarding now also asks for a phone number, a bank and a 10-digit account number; the account name must match the NIN name.
- OLD single-clue profiles are NOT carried over: re-enter any you still need.

## New in 16c: Privacy Policy, Korapay NIN check, Telegram account-age check
- privacy_policy.md   your Privacy Policy version 1 (the /privacy page shows it)
- providers.py        KorapayIdentity: the NIN lookup. Live as soon as KORAPAY_SECRET_KEY is set. TEST WITH KORAPAY'S TEST KEY FIRST.
- telegram_age.py + telegram_anchors.json   account age from the Telegram ID by interpolation. telegram_anchors.json is EMPTY ([]): fill it from the
  open-source dataset (MIT licence), e.g. data/tg_points.json of github.com/WizardLoop/CreationDate, then keep it current with /anchor ID DATE.
- readiness.py, bot.py   /readiness now reports the real state of both checks; new GMD commands /anchor and /anchors.
Still not connected: the face-photo check.

## New in 16b: the go-live check (readiness.py and bot.py)
The GMD sends /readiness to the bot and gets a plain checklist (database, Terms text and TERMS_LIVE, Privacy Policy file, the three profiling checks,
VAULT_KEY, email code, URLs, GMD_IDS ...) ending in READY or NOT READY. It changes nothing.

## New in 16a: Terms v3.1 (terms_text.md only)
Four edits to your v3: clause 26 limited to rules with a waiver privilege (clause 34), 180 days in clauses 17 and 24, and "this agreement" in clause 32.
The version label is now v3.1. See Terms_v3_review.md.

## New in 15a: your Terms and Conditions version 3 (terms_text.md and terms_text.py)
terms_text.md is your RDS_T_C_Document.txt: 37 clauses, 55 paragraphs, 18 blocks. The drafting header and the "Recommended way..." notes are left out.
The reader now also joins a lone "Purpose." / "Preamble." line to the paragraph after it. The text passes every completeness check, so TERMS_LIVE=1 is allowed
once counsel has reviewed it. See Terms_v3_review.md.

## New in 14c: the Terms reader shows blocks of 2 to 4 PARAGRAPHS (27 blocks for the current text)
Replace terms_text.py, terms.py, terms.html (terms_text.md is unchanged). A block that starts in the middle of a clause is headed "(continued)".
The reader also reports a missing "Annex A". The Terms file is still incomplete: no clause after 22, no Schedule, no Annex A.

## New in 14b: your real Terms and Conditions (terms_text.md, terms_text.py, terms.py, terms.html)
terms_text.md is built from Terms & Conditions.txt (clauses 1 to 22). The reader now keeps the PREAMBLE and PURPOSE (shown as the first item), keeps
"PART A / PART B" headings, rejoins sentences the source broke across lines (no word is changed), and treats only a "Part ... change log / notes"
as the end of the text. It also refuses to go live (TERMS_LIVE=1) while the text refers to a clause that does not exist or stops mid-sentence.
TERMS_MIN_CLAUSES (default 20) replaces the old fixed 30.
THE SOURCE TEXT IS INCOMPLETE: it stops inside clause 22.1 and refers to clauses 26, 30, 31, 44 and 49. Do NOT set TERMS_LIVE=1 until the full text is in.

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
