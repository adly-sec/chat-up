"""Security helpers: scrypt password/PIN hashing, sessions, rotating QR tokens, and tokens."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time

SESSION_HOURS = 8
DUMMY_SALT_HEX = "00" * 16


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def pw_hash(password: str, salt_hex: str) -> str:
    """Compute scrypt hex digest using the same parameters as legacy ATT_ADMINS_JSON."""
    return hashlib.scrypt(
        str(password).encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    ).hex()


def hash_pin(pin: str) -> str:
    """Hash a staff PIN with a random 16-byte salt using scrypt."""
    salt_hex = secrets.token_hex(16)
    digest = pw_hash(str(pin), salt_hex)
    return f"scrypt:{salt_hex}:{digest}"


def verify_pin(pin_input: str, stored_pin: str) -> bool:
    """Verify a staff PIN supporting both scrypt-hashed and legacy plaintext values."""
    if not stored_pin:
        return True
    pin_str = str(pin_input or "")
    stored_str = str(stored_pin)
    if stored_str.startswith("scrypt:"):
        parts = stored_str.split(":", 2)
        if len(parts) != 3:
            return False
        _, salt_hex, expected_hex = parts
        try:
            computed = pw_hash(pin_str, salt_hex)
        except Exception:
            return False
        return hmac.compare_digest(computed, expected_hex)
    return hmac.compare_digest(pin_str, stored_str)


def verify_admin_password(password: str, admin_entry: dict | None) -> bool:
    """Constant-work verification for admin credentials."""
    if not admin_entry:
        pw_hash(password or "", DUMMY_SALT_HEX)
        return False
    try:
        computed = pw_hash(password or "", admin_entry["salt"])
        return hmac.compare_digest(computed, admin_entry["hash"])
    except Exception:
        return False


def make_session(user: str, secret: bytes, hours: int = SESSION_HOURS, now: float | None = None) -> tuple[str, str, int]:
    """Create a signed stateless session token containing a unique jti for revocation."""
    jti = secrets.token_urlsafe(16)
    exp = int((now if now is not None else time.time()) + hours * 3600)
    payload = _b64(json.dumps({"u": user, "exp": exp, "jti": jti}, separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{sig}", jti, exp


def parse_session(token: str, secret: bytes, now: float | None = None) -> dict | None:
    """Verify signature and expiration of a session cookie token."""
    if not secret or not token or "." not in token:
        return None
    payload, sig = token.split(".", 1)
    want = _b64(hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return None
    try:
        data = json.loads(_unb64(payload))
    except Exception:
        return None
    cur = now if now is not None else time.time()
    if not isinstance(data, dict) or not data.get("u") or data.get("exp", 0) < cur:
        return None
    return data


def records_token(admin_key: str) -> str:
    """Derive read-only records token. Returns empty string if admin_key is missing/weak."""
    want = str(admin_key or "")
    if len(want) < 16:
        return ""
    return hashlib.sha256(("records:" + want).encode("utf-8")).hexdigest()[:32]


def qr_window(now: float | None = None, step_seconds: int = 60) -> int:
    step = max(15, int(step_seconds or 60))
    cur = now if now is not None else time.time()
    return int(cur // step)


def make_qr_token(secret: str, window: int | None = None, step_seconds: int = 60, now: float | None = None) -> str:
    """Generate a rotating signed QR token for the given time window."""
    if not secret:
        return ""
    win = qr_window(now=now, step_seconds=step_seconds) if window is None else int(window)
    sig = hmac.new(secret.encode("utf-8"), f"qr:{win}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    return f"{win}.{sig}"


def verify_qr_token(
    secret: str,
    token: str,
    now: float | None = None,
    step_seconds: int = 60,
    skew: int = 1,
) -> bool:
    """Verify a rotating QR token within +/- skew time windows."""
    if not secret or not token or "." not in str(token):
        return False
    parts = str(token).strip().split(".", 1)
    if len(parts) != 2:
        return False
    try:
        win = int(parts[0])
    except ValueError:
        return False
    cur_win = qr_window(now=now, step_seconds=step_seconds)
    if abs(win - cur_win) > max(0, int(skew)):
        return False
    expected = make_qr_token(secret, window=win, step_seconds=step_seconds)
    return hmac.compare_digest(str(token).strip(), expected)


def qr_status(secret: str, now: float | None = None, step_seconds: int = 60) -> dict:
    """Return current rotating QR token and remaining lifetime in seconds."""
    step = max(15, int(step_seconds or 60))
    cur = now if now is not None else time.time()
    win = int(cur // step)
    expires_in = max(1, int(((win + 1) * step) - cur))
    return {
        "token": make_qr_token(secret, window=win, step_seconds=step),
        "window": win,
        "step_seconds": step,
        "expires_in": expires_in,
    }


def client_ip(req) -> str:
    """Resolve client IP without trusting spoofable headers unless ATT_TRUST_PROXY=1."""
    if os.environ.get("ATT_TRUST_PROXY") == "1":
        forwarded = req.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return (req.remote_addr or "unknown")[:64]
