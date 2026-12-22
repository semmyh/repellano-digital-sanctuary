"""
The outside checks Lead Profiling needs. Each one is a small, replaceable class, so the wizard never depends on a vendor.

  identity     lookup_nin(nin)    -> {"valid", "full_name", "dob" (date), "reference"}      (Korapay Identity API, to be connected)
  vision       check_face(bytes)  -> {"valid", "token"}                                    (an AI vision service, to be connected)
  account_age  days(telegram_id)  -> int or None                                           (telegram_age.py: estimated from the user ID)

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


class BadPhoto(Exception):
    """The selfie could not be used (not a readable picture of a face). The member is asked to retake it."""


class _NotConnected:
    def __init__(self, what): self.what = what
    async def lookup_nin(self, nin): raise NotConnected(self.what)
    async def check_face(self, image): raise NotConnected(self.what)
    async def days(self, telegram_id): raise NotConnected(self.what)
    async def list_banks(self): raise NotConnected(self.what)
    async def resolve(self, bank_code, account): raise NotConnected(self.what)


# Words in a Korapay error that mean "something is wrong with OUR account or request", never "this NIN is wrong".
_ACCOUNT_WORDS = ("balance", "insufficient", "fund", "access", "permission", "enabled", "consent", "limit", "authori", "unauthor", "api key", "secret")


def parse_nin_response(status: int, body: dict, with_selfie: bool = False) -> dict:
    """Turns Korapay's answer to the NIN lookup into {"valid", "full_name", "dob", "reference"}.
    Anything that is not a clear 'found' or a clear 'no such NIN' raises NotConnected, so a member is never disqualified because of OUR problem
    (a wrong key, an empty balance, Korapay being down)."""
    body = body if isinstance(body, dict) else {}
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    message = str(body.get("message") or "").lower()
    if status in (401, 403):
        raise NotConnected("the NIN check (Korapay rejected our API key)")
    if status == 429 or status >= 500:
        raise NotConnected("the NIN check (Korapay is busy)")
    if with_selfie and status in (400, 413, 422) and any(w in message for w in ("selfie", "image", "photo", "face", "picture")):
        raise BadPhoto(message[:100])
    if status == 200 and body.get("status") and data.get("first_name"):
        try:
            dob = date.fromisoformat(str(data.get("date_of_birth") or "")[:10])
        except ValueError:
            raise NotConnected("the NIN check (Korapay gave no date of birth)")
        name = " ".join(x for x in (data.get("first_name"), data.get("middle_name"), data.get("last_name")) if x)
        out = {"valid": True, "full_name": name.upper(), "dob": dob, "reference": str(data.get("reference") or "")}
        if with_selfie:                                         # only the face result is kept; the government photo and the rest are never stored
            sv = ((data.get("validation") or {}).get("selfie")) if isinstance(data.get("validation"), dict) else None
            if not isinstance(sv, dict) or "match" not in sv:
                raise NotConnected("the face check (Korapay returned no face-match result; is facial matching switched on for our account?)")
            conf = sv.get("confidence_rating")
            out["face"] = {"match": bool(sv.get("match")), "confidence": int(conf) if isinstance(conf, (int, float)) else None}
        return out
    if any(w in message for w in _ACCOUNT_WORDS):
        raise NotConnected("the NIN check (a problem with our Korapay account: " + message[:70] + ")")
    if status in (400, 404, 422):
        return {"valid": False, "full_name": "", "dob": None, "reference": str(data.get("reference") or "")}
    raise NotConnected("the NIN check (Korapay gave an answer we did not expect)")


class KorapayIdentity:
    """The NIN lookup (POST /api/v1/identities/ng/nin). Needs KORAPAY_SECRET_KEY; KORAPAY_BASE_URL is only for a sandbox."""
    def __init__(self):
        self.key = os.getenv("KORAPAY_SECRET_KEY", "").strip()
        self.base = (os.getenv("KORAPAY_BASE_URL", "").strip() or "https://api.korapay.com/merchant").rstrip("/")

    async def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        import aiohttp
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
            async with session.post(self.base + path, json=payload, headers={"Authorization": f"Bearer {self.key}"}) as r:
                try:
                    return r.status, await r.json(content_type=None)
                except Exception:
                    return r.status, {}

    async def lookup_nin(self, nin, selfie_b64: str | None = None):
        """The NIN lookup. With a selfie (base64 JPEG) Korapay also compares it with the NIN holder's government photo and returns a match result."""
        nin = "".join(c for c in str(nin) if c.isdigit())
        payload = {"id": nin, "verification_consent": True}
        if selfie_b64:
            payload["validation"] = {"selfie": "data:image/jpeg;base64," + selfie_b64}
        try:
            status, body = await self._post("/api/v1/identities/ng/nin", payload)
        except Exception as e:
            raise NotConnected(f"the NIN check (Korapay could not be reached: {type(e).__name__})")
        return parse_nin_response(status, body, with_selfie=bool(selfie_b64))


class KorapayBanks:
    """Bank list (GET /api/v1/misc/banks) and account-name lookup (POST /api/v1/misc/banks/resolve): the 'NUBAN name enquiry'."""
    def __init__(self):
        self.key = os.getenv("KORAPAY_SECRET_KEY", "").strip()
        self.base = (os.getenv("KORAPAY_BASE_URL", "").strip() or "https://api.korapay.com/merchant").rstrip("/")
        self._banks = (0.0, [])

    async def _call(self, method: str, path: str, payload: dict | None = None):
        import aiohttp
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
            async with session.request(method, self.base + path, json=payload, headers={"Authorization": f"Bearer {self.key}"}) as r:
                try:
                    return r.status, await r.json(content_type=None)
                except Exception:
                    return r.status, {}

    async def list_banks(self) -> list[dict]:
        import time
        if time.time() - self._banks[0] < 6 * 3600 and self._banks[1]:
            return self._banks[1]
        try:
            status, body = await self._call("GET", "/api/v1/misc/banks?countryCode=NG")
        except Exception as e:
            raise NotConnected(f"the bank list (Korapay could not be reached: {type(e).__name__})")
        rows = body.get("data") if isinstance(body, dict) else None
        if status != 200 or not isinstance(rows, list):
            raise NotConnected("the bank list (Korapay did not return it)")
        banks = sorted(({"name": str(r.get("name")), "code": str(r.get("code"))} for r in rows if r.get("name") and r.get("code")), key=lambda b: b["name"])
        self._banks = (time.time(), banks)
        return banks

    async def resolve(self, bank_code: str, account: str) -> dict:
        """{"valid": bool, "account_name": str}. NotConnected for any problem on OUR side."""
        try:
            status, body = await self._call("POST", "/api/v1/misc/banks/resolve", {"bank": str(bank_code), "account": str(account), "currency": "NGN"})
        except Exception as e:
            raise NotConnected(f"the account-name check (Korapay could not be reached: {type(e).__name__})")
        data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
        message = str((body or {}).get("message") or "").lower() if isinstance(body, dict) else ""
        if status in (401, 403):
            raise NotConnected("the account-name check (Korapay rejected our API key)")
        if status == 429 or status >= 500:
            raise NotConnected("the account-name check (Korapay is busy)")
        if status == 200 and isinstance(body, dict) and body.get("status") and data.get("account_name"):
            return {"valid": True, "account_name": str(data["account_name"]).upper()}
        if any(w in message for w in _ACCOUNT_WORDS):
            raise NotConnected("the account-name check (a problem with our Korapay account: " + message[:70] + ")")
        if status in (400, 404, 422):
            return {"valid": False, "account_name": ""}
        raise NotConnected("the account-name check (Korapay gave an answer we did not expect)")


class TestProviders:
    """Deterministic stand-ins. TEST_NINS maps a NIN to (full name, date of birth); any other 11 digits not ending in 0000 gets a default."""
    TEST_NINS: dict = {}
    ACCOUNT_DAYS: dict = {}          # telegram_id -> days, to test the 180-day rule

    async def lookup_nin(self, nin, selfie_b64=None):
        import base64
        nin = "".join(c for c in str(nin) if c.isdigit())
        if len(nin) != 11 or nin.endswith("0000"):
            return {"valid": False, "full_name": "", "dob": None, "reference": ""}
        name, dob = self.TEST_NINS.get(nin, ("TEST PERSON", date(1990, 1, 1)))
        out = {"valid": True, "full_name": name, "dob": dob, "reference": f"test-{nin[-4:]}"}
        if selfie_b64 is not None:                               # a test picture that starts with NOFACE is unreadable, NOMATCH is a different person
            raw = base64.b64decode(selfie_b64)
            if raw.startswith(b"NOFACE"):
                raise BadPhoto("no face found")
            out["face"] = {"match": not raw.startswith(b"NOMATCH"), "confidence": 20 if raw.startswith(b"NOMATCH") else 95}
        return out

    async def check_face(self, image):
        return {"valid": bool(image) and len(image) > 10, "token": "test-face-token"}

    TEST_ACCOUNTS: dict = {}         # account number -> holder name; any other 10-digit number resolves to "TEST PERSON"

    async def list_banks(self):
        return [{"name": "Test Bank A", "code": "044"}, {"name": "Test Bank B", "code": "058"}]

    async def resolve(self, bank_code, account):
        account = "".join(c for c in str(account) if c.isdigit())
        if len(account) != 10 or account.endswith("0000"):
            return {"valid": False, "account_name": ""}
        return {"valid": True, "account_name": self.TEST_ACCOUNTS.get(account, "TEST PERSON")}

    async def days(self, telegram_id):
        return self.ACCOUNT_DAYS.get(telegram_id, 1000)


class Providers:
    def __init__(self, identity, vision, account_age, bank=None):
        self.identity, self.vision, self.account_age = identity, vision, account_age
        self.bank = bank if bank is not None else _NotConnected("the bank account-name check (Korapay)")


def load() -> Providers:
    if os.getenv("PROFILING_TEST_MODE", "").strip() == "1":
        t = TestProviders()
        return Providers(t, t, t, t)
    from telegram_age import TelegramIdAge                          # imported here because telegram_age needs this module
    identity = KorapayIdentity() if os.getenv("KORAPAY_SECRET_KEY", "").strip() else _NotConnected("the NIN check (Korapay Identity)")
    bank = KorapayBanks() if os.getenv("KORAPAY_SECRET_KEY", "").strip() else None
    return Providers(identity, _NotConnected("the photo check"), TelegramIdAge(), bank)
