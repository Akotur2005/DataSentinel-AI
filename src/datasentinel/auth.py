"""Stateless HMAC token authentication, scrypt password hashing, Gmail OTP, and per-user ContextVar."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import smtplib
import time
from contextvars import ContextVar, Token
from email.message import EmailMessage
from pathlib import Path

import httpx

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

    # Fall back to creating a stable key file via audit module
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


def is_https_email_configured() -> bool:
    """Return True when an HTTPS email transport (Apps Script webhook or Brevo API) is set."""
    s = get_settings()
    return bool(s.email_webhook_url.strip() or s.brevo_api_key.strip())


def is_smtp_configured() -> bool:
    """Return True when an active email transport is available in this environment."""
    s = get_settings()
    if is_https_email_configured():
        return True
    has_smtp = bool(s.smtp_user.strip() and s.smtp_app_password.strip())
    # Render Free tier blocks outbound SMTP ports (25/465/587) at firewall level
    if os.environ.get("RENDER"):
        return False
    return has_smtp


def is_email_otp_required() -> bool:
    """Require email verification code on sign-up when email delivery is configured or REQUIRE_EMAIL_OTP=true."""
    s = get_settings()
    if os.environ.get("RENDER") and not is_https_email_configured():
        return bool(s.require_email_otp)
    return bool(s.require_email_otp or is_smtp_configured())


def mask_email(email: str) -> str:
    """Mask email address for public UI hints (e.g. ary***@gmail.com)."""
    cleaned = (email or "").strip()
    if "@" not in cleaned:
        return ""
    local, domain = cleaned.split("@", 1)
    prefix = local[:3] if len(local) > 3 else local[:1]
    return f"{prefix}***@{domain}"


def generate_otp_code() -> str:
    """Generate a cryptographically random 6-digit verification code."""
    return f"{100000 + secrets.randbelow(900000)}"


def hash_otp(email: str, purpose: str, code: str) -> str:
    """Compute HMAC-SHA256 digest of an OTP scoped to email + purpose."""
    msg = f"{email.strip().lower()}:{purpose.strip().lower()}:{code.strip()}".encode("utf-8")
    return hmac.new(_get_signing_secret(), msg, hashlib.sha256).hexdigest()


def verify_otp_hash(email: str, purpose: str, code: str, expected_hash: str) -> bool:
    """Constant-time OTP digest comparison."""
    actual = hash_otp(email, purpose, code)
    return hmac.compare_digest(actual, (expected_hash or "").strip())


def send_otp_email(to_email: str, code: str, purpose: str = "signup") -> None:
    """Send a 6-digit verification code via HTTPS email API (Webhook/Brevo) or SMTP."""
    settings = get_settings()
    smtp_user = settings.smtp_user.strip()
    smtp_pass = settings.smtp_app_password.strip()
    sender = settings.smtp_from_email.strip() or smtp_user or "noreply@datasentinel.ai"
    action_label = "create your workspace" if purpose == "signup" else "sign in to your workspace"
    subject = f"DataSentinel AI verification code: {code}"
    text_body = (
        f"Your DataSentinel AI verification code is: {code}\n\n"
        f"Enter this 6-digit code to {action_label}.\n"
        "This code expires in 10 minutes. If you did not request it, you can ignore this email.\n"
    )
    html_body = (
        f'<div style="font-family:Arial,sans-serif;max-width:480px;margin:0 auto;padding:24px;'
        f'background:#0f172a;color:#e2e8f0;border-radius:12px;">'
        f'<h2 style="margin:0 0 8px;color:#ffffff;">DataSentinel AI</h2>'
        f'<p style="margin:0 0 18px;color:#94a3b8;">Use this verification code to {action_label}:</p>'
        f'<div style="font-size:32px;font-weight:700;letter-spacing:6px;padding:14px 20px;'
        f'background:#1e293b;border:1px solid #334155;border-radius:8px;text-align:center;color:#60a5fa;">'
        f'{code}</div>'
        f'<p style="margin:18px 0 0;font-size:12px;color:#94a3b8;">'
        f'Expires in 10 minutes. Never share this code with anyone.</p></div>'
    )

    webhook_url = settings.email_webhook_url.strip()
    if webhook_url:
        resp = httpx.post(
            webhook_url,
            json={
                "to": to_email.strip(),
                "subject": subject,
                "body": text_body,
                "html": html_body,
                "secret": settings.email_webhook_secret.strip(),
            },
            follow_redirects=True,
            timeout=15.0,
        )
        resp.raise_for_status()
        if resp.text and "error" in resp.text.lower() and resp.status_code >= 400:
            raise RuntimeError(resp.text[:200])
        return

    brevo_key = settings.brevo_api_key.strip()
    if brevo_key:
        resp = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": brevo_key, "Content-Type": "application/json"},
            json={
                "sender": {"name": "DataSentinel AI", "email": sender},
                "to": [{"email": to_email.strip()}],
                "subject": subject,
                "textContent": text_body,
                "htmlContent": html_body,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        return

    if not smtp_user or not smtp_pass:
        raise RuntimeError(
            "Email delivery is not configured. Set EMAIL_WEBHOOK_URL, BREVO_API_KEY, or SMTP credentials."
        )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"DataSentinel AI <{sender}>"
    msg["To"] = to_email.strip()
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(settings.smtp_host.strip() or "smtp.gmail.com", int(settings.smtp_port or 587), timeout=15) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(smtp_user, smtp_pass)
        server.send_message(msg)
