"""Stateless HMAC token authentication, scrypt password hashing, and per-user ContextVar."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from contextvars import ContextVar, Token
from pathlib import Path

from datasentinel.config import get_settings

_CURRENT_USER_ID: ContextVar[str] = ContextVar("datasentinel_current_user_id", default="")
_TOKEN_TTL_SECONDS = 7 * 24 * 3600


def get_current_user_id() -> str:
    """Return the active request's authenticated user_id (or '' for legacy/unscoped mode)."""
    return _CURRENT_USER_ID.get()


def set_current_user_id(user_id: str) -> Token[str]:
    """Bind user_id to the current execution context."""
    return _CURRENT_USER_ID.set((user_id or "").strip())


def reset_current_user_id(token: Token[str]) -> None:
    """Restore previous user_id execution context."""
    _CURRENT_USER_ID.reset(token)


def _get_signing_secret() -> bytes:
    env_secret = os.environ.get("DATASENTINEL_SECRET_KEY", "").strip()
    if env_secret:
        return hashlib.sha256(f"auth:{env_secret}".encode("utf-8")).digest()

    audit_path = Path(get_settings().audit_db_path)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    key_file = audit_path.parent / ".datasentinel_key"
    if key_file.exists():
        raw = key_file.read_bytes().strip()
        if raw:
            return hashlib.sha256(b"auth:" + raw).digest()

    from datasentinel.db.audit import encrypt_uri

    encrypt_uri("bootstrap")
    if key_file.exists():
        raw = key_file.read_bytes().strip()
        if raw:
            return hashlib.sha256(b"auth:" + raw).digest()
    return hashlib.sha256(b"datasentinel-ephemeral-dev-secret").digest()


def hash_password(password: str) -> str:
    """Hash a plaintext password using salted scrypt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify plaintext password against stored scrypt hash in constant time."""
    try:
        algo, salt_hex, digest_hex = (stored_hash or "").split("$", 2)
        if algo != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(val: str) -> bytes:
    pad = "=" * (-len(val) % 4)
    return base64.urlsafe_b64decode(f"{val}{pad}".encode("ascii"))


def create_access_token(user_id: str, email: str, name: str) -> str:
    """Issue a signed HMAC-SHA256 bearer token for a user."""
    payload = {
        "sub": user_id,
        "email": email,
        "name": name,
        "exp": int(time.time()) + _TOKEN_TTL_SECONDS,
    }
    encoded = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_get_signing_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(sig)}"


def verify_access_token(token: str) -> dict[str, str] | None:
    """Verify bearer token signature and expiry; return user claims or None."""
    try:
        encoded, sig_b64 = (token or "").strip().split(".", 1)
        expected_sig = hmac.new(_get_signing_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(actual_sig, expected_sig):
            return None
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        uid = str(payload.get("sub") or "").strip()
        if not uid:
            return None
        return {
            "user_id": uid,
            "email": str(payload.get("email") or ""),
            "name": str(payload.get("name") or ""),
        }
    except Exception:
        return None


def create_bridge_token(user_id: str, ttl_days: int = 30) -> str:
    """Issue a signed HMAC-SHA256 pairing token scoped to the local bridge agent."""
    payload = {
        "sub": (user_id or "").strip(),
        "purpose": "bridge",
        "exp": int(time.time()) + max(1, ttl_days) * 24 * 3600,
    }
    encoded = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_get_signing_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64url_encode(sig)}"


def verify_bridge_token(token: str) -> str | None:
    """Verify a local bridge token and return the owning user_id (or '' if valid anon), else None."""
    try:
        encoded, sig_b64 = (token or "").strip().split(".", 1)
        expected_sig = hmac.new(_get_signing_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(actual_sig, expected_sig):
            return None
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
        if payload.get("purpose") != "bridge":
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return str(payload.get("sub") or "").strip()
    except Exception:
        return None
