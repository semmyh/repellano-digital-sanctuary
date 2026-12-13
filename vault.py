"""The encrypted vault (AES-256-GCM) for NINs and biometric tokens. The key is VAULT_KEY: 32 random bytes, base64-encoded.
Make one with:  python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"  and set it once on Render. Never change it."""
import base64
import os

_EPHEMERAL = None


class VaultError(Exception):
    pass


def _key() -> bytes:
    global _EPHEMERAL
    raw = os.getenv("VAULT_KEY", "").strip()
    if raw:
        try:
            key = base64.b64decode(raw)
        except Exception:
            raise VaultError("VAULT_KEY is not valid base64")
        if len(key) != 32:
            raise VaultError("VAULT_KEY must decode to exactly 32 bytes")
        return key
    if os.getenv("PROFILING_TEST_MODE", "").strip() == "1":          # test copy only: a throw-away key
        _EPHEMERAL = _EPHEMERAL or os.urandom(32)
        return _EPHEMERAL
    raise VaultError("VAULT_KEY is not set")


def available() -> bool:
    try:
        _key()
        return True
    except VaultError:
        return False


def seal(plain: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return base64.b64encode(nonce + AESGCM(_key()).encrypt(nonce, plain.encode("utf-8"), None)).decode()


def unseal(token: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    raw = base64.b64decode(token)
    return AESGCM(_key()).decrypt(raw[:12], raw[12:], None).decode("utf-8")


if __name__ == "__main__":
    os.environ["PROFILING_TEST_MODE"] = "1"
    t = seal("12345678901")
    assert "12345678901" not in t and unseal(t) == "12345678901" and available()
    print("vault self-check passed")
