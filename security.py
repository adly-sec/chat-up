"""Security helpers: scrypt hashing, sessions, Wi-Fi CIDR/QR, presence tokens, and rotating QR."""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import time

SESSION_HOURS = 8
DUMMY_SALT_HEX = "00" * 16
MAC_CLEAN_RE = re.compile(r"[^0-9a-fA-F]")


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


def make_presence_token(person: str, day_str: str, secret: bytes, hours: int = 16, now: float | None = None) -> str:
    """Create a signed presence heartbeat token scoped to (person, day) without exposing PIN."""
    if not secret:
        return ""
    exp = int((now if now is not None else time.time()) + hours * 3600)
    payload = _b64(json.dumps({"p": person, "d": day_str, "exp": exp}, separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(secret, b"presence:" + payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def parse_presence_token(token: str, secret: bytes, now: float | None = None) -> dict | None:
    """Verify signed presence heartbeat token."""
    if not secret or not token or "." not in str(token):
        return None
    payload, sig = str(token).split(".", 1)
    want = _b64(hmac.new(secret, b"presence:" + payload.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return None
    try:
        data = json.loads(_unb64(payload))
    except Exception:
        return None
    cur = now if now is not None else time.time()
    if not isinstance(data, dict) or not data.get("p") or not data.get("d") or data.get("exp", 0) < cur:
        return None
    return {"person": data["p"], "day": data["d"], "exp": data["exp"]}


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


def _wifi_escape(value: str) -> str:
    """Escape special characters according to standard WIFI: QR code format."""
    out = str(value or "")
    for ch in ("\\", ";", ",", '"', ":"):
        out = out.replace(ch, "\\" + ch)
    return out


def make_wifi_qr_payload(ssid: str, password: str = "", security: str = "WPA", hidden: bool = False) -> str:
    """Build standard Android/iOS Wi-Fi QR code string (WIFI:T:WPA;S:...;P:...;;)."""
    if not ssid:
        return ""
    sec = str(security or "WPA").upper()
    if sec not in ("WPA", "WEP", "NOPASS"):
        sec = "WPA"
    if sec == "NOPASS" or not password:
        sec = "NOPASS"
        pw_part = ""
    else:
        pw_part = f"P:{_wifi_escape(password)};"
    hidden_part = "H:true;" if hidden else ""
    return f"WIFI:T:{sec};S:{_wifi_escape(ssid)};{pw_part}{hidden_part};"


def ip_in_cidrs(ip_str: str, cidrs: list[str]) -> bool:
    """Return True if ip_str falls inside any IPv4/IPv6 CIDR or exact IP in cidrs."""
    if not ip_str or not cidrs:
        return False
    try:
        addr = ipaddress.ip_address(str(ip_str).strip())
    except ValueError:
        return False
    for raw in cidrs:
        entry = str(raw or "").strip()
        if not entry:
            continue
        try:
            net = ipaddress.ip_network(entry, strict=False)
            if addr in net:
                return True
        except ValueError:
            continue
    return False


def normalize_mac(mac: str) -> str:
    """Normalize a MAC address to uppercase colon-separated AA:BB:CC:DD:EE:FF, or '' if invalid."""
    if not mac:
        return ""
    hex_only = MAC_CLEAN_RE.sub("", str(mac)).upper()
    if len(hex_only) != 12:
        return ""
    return ":".join(hex_only[i : i + 2] for i in range(0, 12, 2))


def client_ip(req) -> str:
    """Resolve client IP without trusting spoofable headers unless behind Vercel or ATT_TRUST_PROXY=1."""
    if os.environ.get("ATT_TRUST_PROXY") == "1" or os.environ.get("VERCEL"):
        forwarded = req.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
    return (req.remote_addr or "unknown")[:64]
