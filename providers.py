"""
The outside checks Lead Profiling needs. Each one is a small, replaceable class, so the wizard never depends on a vendor.

  identity     lookup_nin(nin)    -> {"valid", "full_name", "dob" (date), "reference"}      (Korapay Identity API, to be connected)
  vision       check_face(bytes)  -> {"valid", "token"}                                    (an AI vision service, to be connected)
  account_age  days(telegram_id)  -> int or None                                           (see the note below)

Until a real provider is connected, the live classes raise NotConnected. The wizard then tells the member "this check is not available
yet, please try again later" and does NOT disqualify anyone for a check that could not run.

Note on Telegram account age: the Bot API does not tell a bot when an account was created. A real provider needs another source
(for example an MTProto lookup or a vendor that estimates it).

PROFILING_TEST_MODE=1 switches on TestProviders, which accept almost anything. Use it only on a test copy, never live.
"""
import os
from datetime import date


class NotConnected(Exception):
    """This check has no real provider yet."""


class _NotConnected:
    def __init__(self, what): self.what = what
    async def lookup_nin(self, nin): raise NotConnected(self.what)
    async def check_face(self, image): raise NotConnected(self.what)
    async def days(self, telegram_id): raise NotConnected(self.what)


class TestProviders:
    """Deterministic stand-ins. TEST_NINS maps a NIN to (full name, date of birth); any other 11 digits not ending in 0000 gets a default."""
    TEST_NINS: dict = {}
    ACCOUNT_DAYS: dict = {}          # telegram_id -> days, to test the 180-day rule

    async def lookup_nin(self, nin):
        nin = "".join(c for c in str(nin) if c.isdigit())
        if len(nin) != 11 or nin.endswith("0000"):
            return {"valid": False, "full_name": "", "dob": None, "reference": ""}
        name, dob = self.TEST_NINS.get(nin, ("TEST PERSON", date(1990, 1, 1)))
        return {"valid": True, "full_name": name, "dob": dob, "reference": f"test-{nin[-4:]}"}

    async def check_face(self, image):
        return {"valid": bool(image) and len(image) > 10, "token": "test-face-token"}

    async def days(self, telegram_id):
        return self.ACCOUNT_DAYS.get(telegram_id, 1000)


class Providers:
    def __init__(self, identity, vision, account_age):
        self.identity, self.vision, self.account_age = identity, vision, account_age


def load() -> Providers:
    if os.getenv("PROFILING_TEST_MODE", "").strip() == "1":
        t = TestProviders()
        return Providers(t, t, t)
    return Providers(_NotConnected("the NIN check (Korapay Identity)"), _NotConnected("the photo check"), _NotConnected("the Telegram account-age check"))
