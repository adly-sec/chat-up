"""Wi-Fi + QR + GPS attendance & live zone-tracking app for Faculty of Specific Education - Assiut University.

Config: ATT_CONFIG_JSON env var or config.json (see config.example.json).
Optional overrides: ATT_PEOPLE_JSON, ATT_ADMINS_JSON, ATT_SESSION_SECRET, ATT_QR_SECRET,
ATT_WIFI_SSID, ATT_WIFI_PASSWORD, ATT_WIFI_ALLOWED_CIDRS, ATT_NETWORK_WEBHOOK_SECRET.
Secrets: GMAIL_APP_PASSWORD or BREVO_API_KEY or APPS_SCRIPT_URL/APPS_SCRIPT_KEY.
Storage: Upstash Redis (UPSTASH_REDIS_REST_URL / KV_REST_API_URL) or SQLite WAL (ATT_DB_PATH).
"""
import hashlib
import hmac
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from flask import Flask, abort, jsonify, redirect, request, send_from_directory

from geo import distance_m, validate_location
from notify import dispatch_event, send_event
from security import (
    SESSION_HOURS,
    client_ip,
    hash_pin,
    ip_in_cidrs,
    make_presence_token,
    make_session,
    make_wifi_qr_payload,
    normalize_mac,
    parse_presence_token,
    parse_session,
    qr_status,
    records_token,
    verify_admin_password,
    verify_pin,
    verify_qr_token,
)
from storage import (
    append_audit,
    append_presence_alert,
    atomic_record_scan,
    delete_staff_override,
    find_presence_by_device,
    get_presence_map,
    get_staff_overrides,
    is_redis,
    is_session_revoked,
    list_audit,
    list_presence_alerts,
    list_records,
    lookup_mac_by_ip,
    mark_record_emailed,
    rate_limit_bump,
    rate_limit_clear,
    rate_limit_count,
    revoke_session,
    upsert_presence,
    upsert_router_lease,
    upsert_staff_override,
)

HERE = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIST = os.path.join(HERE, "frontend", "dist")
FRONTEND_SOURCE = os.path.join(HERE, "frontend")
DEFAULT_RADIUS_M = 150

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("att")

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Africa/Cairo")
except Exception:
    TZ = timezone(timedelta(hours=2))

ID_RE = re.compile(r"^[a-zA-Z0-9_-]{2,48}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


# ---------- Configuration & Staff Roster ----------
def base_cfg() -> dict:
    env = os.environ.get("ATT_CONFIG_JSON")
    if env:
        c = json.loads(env)
    else:
        path = os.environ.get("ATT_CONFIG", os.path.join(HERE, "config.json"))
        with open(path, encoding="utf-8") as fh:
            c = json.load(fh)
    ppl = os.environ.get("ATT_PEOPLE_JSON")
    if ppl:
        c["people"] = json.loads(ppl)
    return c


def cfg() -> dict:
    c = base_cfg()
    people = dict(c.get("people", {}))
    try:
        overrides = get_staff_overrides()
    except Exception as exc:
        log.warning("staff overrides read failed: %s", type(exc).__name__)
        overrides = {}
    for pid, entry in overrides.items():
        if entry.get("deleted"):
            people.pop(pid, None)
        else:
            existing = dict(people.get(pid, {}))
            existing.update(entry.get("data", {}))
            people[pid] = existing
    c["people"] = people
    return c


def wifi_cfg(c: dict) -> dict:
    """Resolve college Wi-Fi, Captive Portal, IP allowlist, and presence tracking settings."""
    w = dict(c.get("wifi", {}) or {})
    ssid = str(os.environ.get("ATT_WIFI_SSID") or w.get("ssid") or "").strip()
    password = str(os.environ.get("ATT_WIFI_PASSWORD") or w.get("password") or "")
    security = str(os.environ.get("ATT_WIFI_SECURITY") or w.get("security") or "WPA").upper()
    hidden_env = os.environ.get("ATT_WIFI_HIDDEN")
    hidden = hidden_env.lower() in ("1", "true", "yes") if hidden_env is not None else bool(w.get("hidden", False))

    cidrs_env = os.environ.get("ATT_WIFI_ALLOWED_CIDRS")
    if cidrs_env is not None:
        allowed_cidrs = [x.strip() for x in cidrs_env.split(",") if x.strip()]
    else:
        raw_cidrs = w.get("allowed_cidrs") or []
        allowed_cidrs = [str(x).strip() for x in raw_cidrs if str(x).strip()]

    req_env = os.environ.get("ATT_REQUIRE_WIFI")
    if req_env is not None:
        require_wifi = req_env.lower() in ("1", "true", "yes")
    elif "require_wifi" in w:
        require_wifi = bool(w["require_wifi"])
    else:
        require_wifi = bool(allowed_cidrs)

    webhook_secret = str(
        os.environ.get("ATT_NETWORK_WEBHOOK_SECRET") or w.get("webhook_secret") or ""
    ).strip()

    return {
        "ssid": ssid,
        "password": password,
        "security": security,
        "hidden": hidden,
        "allowed_cidrs": allowed_cidrs,
        "require_wifi": require_wifi and bool(allowed_cidrs),
        "captive_portal_url": str(
            os.environ.get("ATT_CAPTIVE_PORTAL_URL") or w.get("captive_portal_url") or ""
        ).strip(),
        "webhook_secret": webhook_secret,
        "heartbeat_interval_seconds": max(30, int(w.get("heartbeat_interval_seconds", 120))),
        "heartbeat_timeout_seconds": max(90, int(w.get("heartbeat_timeout_seconds", 360))),
        "alert_cooldown_seconds": max(60, int(w.get("alert_cooldown_seconds", 600))),
    }


def names_by_id(c: dict) -> dict[str, str]:
    return {k: v.get("name", k) for k, v in c.get("people", {}).items()}


def fix_names(rows: list[dict], c: dict) -> list[dict]:
    """Old log rows keep their person id; show the current official name."""
    nm = names_by_id(c)
    return [dict(r, name=nm.get(r.get("person"), r.get("name"))) for r in rows]


def qr_secret_of(c: dict) -> str:
    return str(os.environ.get("ATT_QR_SECRET") or c.get("qr_secret") or "").strip()


def qr_required_of(c: dict) -> bool:
    secret = qr_secret_of(c)
    if not secret:
        return False
    if "require_qr" in c:
        return bool(c["require_qr"])
    env_req = os.environ.get("ATT_REQUIRE_QR")
    if env_req is not None:
        return env_req.lower() in ("1", "true", "yes")
    return True


def qr_step_of(c: dict) -> int:
    return max(15, int(c.get("qr_step_seconds", 60)))


def radius_of(c: dict) -> float:
    return float(c.get("radius_m", DEFAULT_RADIUS_M))


# ---------- Time Helpers ----------
def local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, TZ)


def hhmm(ts: float) -> str:
    return local(ts).strftime("%H:%M")


def day(ts: float) -> str:
    return local(ts).strftime("%Y-%m-%d")


def _parse_hhmm_minutes(val: str, default_minutes: int = 9 * 60) -> int:
    m = TIME_RE.match(str(val or "").strip())
    if not m:
        return default_minutes
    return int(m.group(1)) * 60 + int(m.group(2))


def build_daily_summary(
    people: list[dict],
    records: list[dict],
    work_start: str = "09:00",
    grace_minutes: int = 15,
    presence_map: dict[str, dict] | None = None,
    is_today: bool = False,
    now_ts: float | None = None,
    heartbeat_timeout_seconds: int = 360,
) -> list[dict]:
    """Compute per-staff daily status, work duration, lateness, and live zone presence."""
    start_min = _parse_hhmm_minutes(work_start, 9 * 60)
    grace = max(0, int(grace_minutes or 0))
    pmap = presence_map or {}
    cur = now_ts if now_ts is not None else time.time()

    by_person: dict[str, list[dict]] = {}
    for rec in sorted(records, key=lambda r: r.get("ts", 0)):
        by_person.setdefault(rec.get("person", ""), []).append(rec)

    summary = []
    for person in people:
        pid = person["id"]
        events = by_person.get(pid, [])
        if not events:
            summary.append(
                {
                    "id": pid,
                    "name": person["name"],
                    "title": person.get("title", ""),
                    "status": "absent",
                    "first_arrival": None,
                    "last_departure": None,
                    "last_event": None,
                    "events_count": 0,
                    "work_minutes": 0,
                    "late_minutes": 0,
                    "dist_m": None,
                    "emailed": None,
                    "has_manual": False,
                    "live_zone": None,
                }
            )
            continue

        first_arrival = next((e for e in events if e.get("kind") == "arrival"), None)
        last_departure = next((e for e in reversed(events) if e.get("kind") == "departure"), None)
        last_event = events[-1]
        status = "present" if last_event.get("kind") == "arrival" else "departed"

        work_seconds = 0.0
        open_arrival_ts = None
        for ev in events:
            if ev.get("kind") == "arrival":
                if open_arrival_ts is None:
                    open_arrival_ts = float(ev.get("ts", 0))
            elif ev.get("kind") == "departure":
                if open_arrival_ts is not None:
                    work_seconds += max(0.0, float(ev.get("ts", 0)) - open_arrival_ts)
                    open_arrival_ts = None

        late_minutes = 0
        if first_arrival and first_arrival.get("time"):
            arr_min = _parse_hhmm_minutes(first_arrival["time"], start_min)
            if arr_min > start_min + grace:
                late_minutes = arr_min - start_min

        non_manual = [e for e in events if not e.get("manual")]
        emailed = all(bool(e.get("emailed")) for e in non_manual) if non_manual else True

        live_zone = None
        p_state = pmap.get(pid)
        if status == "present":
            if p_state:
                z_status = p_state.get("status", "in_zone")
                last_seen = float(p_state.get("last_seen_ts", 0))
                age_sec = max(0, int(cur - last_seen))
                if is_today and z_status == "in_zone" and age_sec > heartbeat_timeout_seconds:
                    z_status = "stale"
                live_zone = {
                    "status": z_status,
                    "last_seen_time": hhmm(last_seen) if last_seen else None,
                    "age_seconds": age_sec,
                    "dist_m": p_state.get("last_dist_m"),
                    "ip": p_state.get("last_ip", ""),
                    "mac": p_state.get("mac", ""),
                    "source": p_state.get("source", "scan"),
                    "violation_count": int(p_state.get("violation_count", 0)),
                }
            elif is_today:
                live_zone = {
                    "status": "in_zone",
                    "last_seen_time": last_event.get("time"),
                    "age_seconds": max(0, int(cur - float(last_event.get("ts", cur)))),
                    "dist_m": last_event.get("dist_m"),
                    "ip": "",
                    "mac": "",
                    "source": last_event.get("method", "scan"),
                    "violation_count": 0,
                }

        summary.append(
            {
                "id": pid,
                "name": person["name"],
                "title": person.get("title", ""),
                "status": status,
                "first_arrival": first_arrival.get("time") if first_arrival else None,
                "last_departure": last_departure.get("time") if last_departure else None,
                "last_event": {"kind": last_event.get("kind"), "time": last_event.get("time")},
                "events_count": len(events),
                "work_minutes": int(round(work_seconds / 60.0)),
                "late_minutes": late_minutes,
                "dist_m": first_arrival.get("dist_m") if first_arrival else None,
                "emailed": emailed,
                "has_manual": any(bool(e.get("manual")) for e in events),
                "live_zone": live_zone,
            }
        )
    return summary


# ---------- Auth & Security Helpers ----------
def key_ok(c: dict) -> bool:
    want = str(c.get("admin_key", ""))
    return len(want) >= 16 and hmac.compare_digest(request.headers.get("X-Admin-Key", ""), want)


def admins() -> dict:
    raw = os.environ.get("ATT_ADMINS_JSON")
    return json.loads(raw) if raw else {}


def _secret() -> bytes:
    s = os.environ.get("ATT_SESSION_SECRET") or ""
    return s.encode("utf-8") if len(s) >= 32 else b""


def _presence_secret(c: dict) -> bytes:
    """Derive signing key for browser presence heartbeat tokens."""
    sec = _secret()
    if sec:
        return sec
    ak = str(c.get("admin_key", "")).encode("utf-8")
    if len(ak) >= 16:
        return hashlib.sha256(b"presence:" + ak).digest()
    qr = qr_secret_of(c).encode("utf-8")
    if qr:
        return hashlib.sha256(b"presence:" + qr).digest()
    return hashlib.sha256(b"presence-fallback:" + HERE.encode("utf-8")).digest()


def read_session() -> dict | None:
    key = _secret()
    tok = request.cookies.get("att_s", "")
    data = parse_session(tok, key)
    if not data:
        return None
    jti = data.get("jti", "")
    if jti and is_session_revoked(jti):
        return None
    a = admins().get(data["u"])
    if not a:
        return None
    return {
        "user": data["u"],
        "name": a.get("name", data["u"]),
        "role": a.get("role", "viewer"),
        "jti": jti,
        "exp": data["exp"],
    }


def _require_session(admin_only: bool = False):
    sess = read_session()
    if not sess:
        return None, (jsonify({"ok": False, "message": "انتهت الجلسة، يرجى تسجيل الدخول"}), 401)
    if admin_only and sess.get("role") != "admin":
        return None, (jsonify({"ok": False, "message": "هذا الإجراء متاح للمسؤولين فقط"}), 403)
    return sess, None


def reply(ok: bool, msg: str, code: int = 200, extra: dict | None = None):
    payload = {"ok": ok, "message": msg}
    if extra:
        payload.update(extra)
    return jsonify(payload), code


def _dist_built() -> bool:
    return os.path.isfile(os.path.join(FRONTEND_DIST, "index.html"))


def frontend_index():
    if _dist_built():
        return send_from_directory(FRONTEND_DIST, "index.html")
    return send_from_directory(FRONTEND_SOURCE, "dev-index.html")


def _is_person_currently_present(pid: str, today: str) -> bool:
    rows = list_records(day_filter=today, limit=2000)
    mine = [r for r in rows if r.get("person") == pid]
    return bool(mine and mine[-1].get("kind") == "arrival")


def _notify_violation(c: dict, *, name: str, alert_type: str, today: str, t: str, dist_m, details: str):
    titles = {
        "out_of_zone": f"تنبيه خروج عن النطاق: {name}",
        "wrong_network": f"تنبيه انقطاع عن واي فاي الكلية: {name}",
        "disconnected": f"تنبيه فصل الجهاز عن شبكة الكلية: {name}",
    }
    subject = titles.get(alert_type, f"تنبيه متابعة حضور: {name}")
    body = f"{subject}\nالتاريخ: {today} — الساعة: {t}\nالتفاصيل: {details}"
    dispatch_event(
        c,
        record_id="",
        on_result=lambda _rid, _ok: None,
        name=name,
        kind=alert_type,
        t=t,
        date=today,
        dist=dist_m if dist_m is not None else -1,
        acc=0,
        subject=subject,
        body=body,
    )


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "DENY")

    if (
        request.path.startswith("/api/")
        or request.path.startswith("/admin")
        or request.path in ("/log", "/test-email")
    ):
        resp.headers["Cache-Control"] = "no-store"

    allowed = os.environ.get("ATT_CORS_ORIGINS", "").strip()
    origin = request.headers.get("Origin", "")
    if allowed and origin and not request.path.startswith("/api/admin/"):
        origins = [o.strip() for o in allowed.split(",") if o.strip()]
        if "*" in origins:
            resp.headers["Access-Control-Allow-Origin"] = "*"
        elif origin in origins:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        if "Access-Control-Allow-Origin" in resp.headers:
            resp.headers["Access-Control-Allow-Headers"] = (
                "Content-Type, Authorization, X-Admin-Key, X-Records-Token, X-Network-Secret"
            )
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


# ---------- Captive Portal Probe Routes (Android / iOS / Windows / macOS) ----------
@app.route("/generate_204")
@app.route("/gen_204")
@app.route("/hotspot-detect.html")
@app.route("/library/test/success.html")
@app.route("/connecttest.txt")
@app.route("/ncsi.txt")
@app.route("/redirect")
def captive_portal_probe():
    """Redirect OS captive-portal probes straight to the attendance page."""
    return redirect("/?portal=1", code=302)


# ---------- Frontend Routes ----------
@app.route("/")
def index():
    return frontend_index()


@app.route("/admin")
@app.route("/admin/")
@app.route("/admin/<path:_subpath>")
def admin_page(_subpath=None):
    return frontend_index()


@app.route("/assets/<path:filename>")
def frontend_assets(filename):
    return send_from_directory(os.path.join(FRONTEND_DIST, "assets"), filename)


@app.route("/src/<path:filename>")
def frontend_source(filename):
    if _dist_built() and os.environ.get("FLASK_DEBUG") != "1":
        abort(404)
    return send_from_directory(os.path.join(FRONTEND_SOURCE, "src"), filename)


# ---------- Public API ----------
@app.route("/health")
def health():
    return jsonify({"ok": True, "storage": "redis" if is_redis() else "sqlite"})


@app.route("/api/public-config")
def public_config():
    c = cfg()
    w = wifi_cfg(c)
    ip = client_ip(request)
    on_college_wifi = ip_in_cidrs(ip, w["allowed_cidrs"]) if w["allowed_cidrs"] else None
    people = [
        {"id": k, "name": v.get("name", k), "title": v.get("title", "")}
        for k, v in c.get("people", {}).items()
    ]
    return jsonify(
        {
            "ok": True,
            "people": people,
            "radius_m": int(round(radius_of(c))),
            "qr_required": qr_required_of(c),
            "wifi_ssid": w["ssid"],
            "wifi_required": w["require_wifi"],
            "on_college_wifi": on_college_wifi,
            "heartbeat_interval_seconds": w["heartbeat_interval_seconds"],
            "work_start": c.get("work_start", "09:00"),
            "grace_minutes": c.get("grace_minutes", 15),
            "college": "Faculty of Specific Education - Assiut University",
            "college_ar": "كلية التربية النوعية - جامعة أسيوط",
            "address": "Corniche El Nile Street, Al Hamra, Assiut, Egypt",
            "address_ar": "شارع كورنيش النيل، الحمراء، أسيوط، مصر",
            "official_url": "https://aun.gov.eg/specific-education/",
        }
    )


@app.route("/api/scan", methods=["POST"])
def scan():
    c = cfg()
    w = wifi_cfg(c)
    ip = client_ip(request)
    if rate_limit_count(f"scan_ip:{ip}") >= 20:
        return reply(False, "محاولات كثيرة من هذا الجهاز. يرجى الانتظار 15 دقيقة.", 429)

    # Enforce college Wi-Fi network allowlist when configured
    on_wifi = ip_in_cidrs(ip, w["allowed_cidrs"]) if w["allowed_cidrs"] else False
    if w["require_wifi"] and not on_wifi:
        ssid_hint = f" ({w['ssid']})" if w["ssid"] else ""
        return reply(
            False,
            f"يجب الاتصال بشبكة واي فاي الكلية المعتمدة{ssid_hint} أولاً ثم المحاولة مرة أخرى.",
            403,
            extra={"wifi_blocked": True},
        )

    d = request.get_json(silent=True) or {}
    pid = str(d.get("person", "")).strip()
    person_cfg = c.get("people", {}).get(pid)
    if not person_cfg:
        return reply(False, "الاسم غير معروف", 400)

    pin_bucket = f"scan_pin:{ip}:{pid[:40]}"
    if rate_limit_count(pin_bucket) >= 5:
        return reply(False, "محاولات رقم سري خاطئة كثيرة. انتظر 15 دقيقة.", 429)

    try:
        lat, lon, acc = validate_location(d.get("lat"), d.get("lon"), d.get("acc"))
    except ValueError as err:
        reason = str(err)
        if reason in ("missing_accuracy", "invalid_accuracy"):
            return reply(False, "قراءة دقة الموقع غير صالحة. فعّل الـ GPS وحاول مرة أخرى.", 422)
        return reply(False, "بيانات الموقع ناقصة أو غير صالحة.", 400)

    q_secret = qr_secret_of(c)
    q_required = qr_required_of(c)
    q_token = str(d.get("qr", "")).strip()
    qr_valid = False
    if q_secret and q_token:
        qr_valid = verify_qr_token(q_secret, q_token, step_seconds=qr_step_of(c))
    if q_required and not qr_valid:
        return reply(False, "رمز QR غير صالح أو منتهي الصلاحية. امسح الرمز الحالي من شاشة الكلية.", 403)

    stored_pin = person_cfg.get("pin")
    if stored_pin and not verify_pin(d.get("pin", ""), stored_pin):
        rate_limit_bump(pin_bucket, window_seconds=900)
        rate_limit_bump(f"scan_ip:{ip}", window_seconds=900)
        return reply(False, "الرقم السري غير صحيح", 403)
    rate_limit_clear(pin_bucket)

    ctr = c["center"]
    dist = distance_m(lat, lon, ctr["lat"], ctr["lon"])
    radius = radius_of(c)
    max_acc = float(c.get("max_accuracy_m", 100))

    if acc > max_acc:
        return reply(
            False,
            f"دقة الموقع ضعيفة (±{round(acc)} متر). اطلع لمكان مفتوح أو فعّل الـ GPS وحاول مرة أخرى.",
            422,
        )
    if dist > radius:
        return reply(
            False,
            f"أنت خارج نطاق الكلية المسموح ({int(round(radius))} متر — موقعك يبعد حوالي {round(dist)} متر). لم يتم التسجيل.",
            403,
        )

    now = time.time()
    today = day(now)
    t = hhmm(now)
    name = person_cfg.get("name", pid)
    min_gap = int(c.get("min_gap_seconds", 120))

    parts = []
    if on_wifi:
        parts.append("wifi")
    if qr_valid:
        parts.append("qr")
    parts.append("gps")
    method = "+".join(parts)

    record, previous = atomic_record_scan(
        person=pid,
        name=name,
        ts=now,
        day_str=today,
        time_str=t,
        dist_m=round(dist),
        acc_m=round(acc),
        min_gap_seconds=min_gap,
        method=method,
    )
    if record is None:
        prev_time = previous.get("time") if previous else t
        return reply(
            False,
            f"تم تسجيلك للتو ({prev_time}). انتظر دقيقتين قبل التسجيل مرة أخرى.",
            429,
        )

    kind = record["kind"]
    device_id = str(d.get("device_id", "")).strip()[:64]
    bound_mac = normalize_mac(person_cfg.get("mac", "")) or lookup_mac_by_ip(ip)

    presence_token = ""
    if kind == "arrival":
        upsert_presence(
            person=pid,
            day_str=today,
            status="in_zone",
            ts=now,
            dist_m=round(dist),
            acc_m=round(acc),
            ip=ip,
            mac=bound_mac,
            device_id=device_id,
            source="scan",
        )
        presence_token = make_presence_token(pid, today, _presence_secret(c))
    else:
        upsert_presence(
            person=pid,
            day_str=today,
            status="departed",
            ts=now,
            dist_m=round(dist),
            acc_m=round(acc),
            ip=ip,
            mac=bound_mac,
            device_id=device_id,
            source="scan",
        )

    subject = f"{name} وصل الساعة {t}" if kind == "arrival" else f"{name} غادر الساعة {t}"
    body = (
        f"{subject}\n"
        f"التاريخ: {today}\n"
        f"المسافة من مركز الكلية: {round(dist)} متر (دقة الموقع ±{round(acc)} متر)\n"
        f"طريقة التحقق: {method}"
    )

    sent_now, queued = dispatch_event(
        c,
        record_id=record["id"],
        on_result=mark_record_emailed,
        name=name,
        kind=kind,
        t=t,
        date=today,
        dist=round(dist),
        acc=round(acc),
        subject=subject,
        body=body,
    )

    word = "حضورك" if kind == "arrival" else "انصرافك"
    msg = f"تم تسجيل {word} الساعة {t}."
    greet = person_cfg.get("greet")
    if greet and kind == "arrival":
        msg = f"{greet}، {msg}"
    if not sent_now and not queued:
        msg += " (تنبيه: لم يتم إرسال إشعار بريد، التسجيل محفوظ.)"
    return reply(
        True,
        msg,
        extra={
            "kind": kind,
            "time": t,
            "method": method,
            "presence_token": presence_token,
            "heartbeat_interval_seconds": w["heartbeat_interval_seconds"],
            "radius_m": int(round(radius)),
            "dist_m": round(dist),
        },
    )


# ---------- Live Presence Tracking: Browser Heartbeat & Router Webhook ----------
@app.route("/api/presence/heartbeat", methods=["POST"])
def presence_heartbeat():
    """Receive periodic Wi-Fi + GPS presence checks from a checked-in browser session."""
    c = cfg()
    w = wifi_cfg(c)
    ip = client_ip(request)
    d = request.get_json(silent=True) or {}

    tok_data = parse_presence_token(d.get("presence_token", ""), _presence_secret(c))
    if not tok_data:
        return reply(False, "انتهت جلسة المتابعة، يرجى إعادة تسجيل الحضور.", 401)

    pid = tok_data["person"]
    today = day(time.time())
    if tok_data["day"] != today:
        return reply(False, "انتهى يوم العمل لهذه الجلسة.", 401)

    person_cfg = c.get("people", {}).get(pid)
    if not person_cfg:
        return reply(False, "العضو غير موجود.", 404)

    if not _is_person_currently_present(pid, today):
        return reply(True, "تم تسجيل الانصراف، توقفت المتابعة.", extra={"status": "departed", "active": False})

    dist_m = None
    acc_m = None
    if d.get("lat") is not None and d.get("lon") is not None:
        try:
            lat, lon, acc = validate_location(d.get("lat"), d.get("lon"), d.get("acc"))
            ctr = c["center"]
            dist_m = round(distance_m(lat, lon, ctr["lat"], ctr["lon"]))
            acc_m = round(acc)
        except ValueError:
            pass

    radius = radius_of(c)
    on_wifi = ip_in_cidrs(ip, w["allowed_cidrs"]) if w["allowed_cidrs"] else True
    now = time.time()
    t = hhmm(now)
    name = person_cfg.get("name", pid)

    prev_map = get_presence_map(today)
    prev = prev_map.get(pid, {})
    prev_status = prev.get("status", "in_zone")
    last_alert_ts = float(prev.get("last_alert_ts", 0))

    violation_type = None
    details = ""
    if w["require_wifi"] and not on_wifi:
        violation_type = "wrong_network"
        details = f"اتصال من خارج شبكة واي فاي الكلية (IP: {ip})"
    elif dist_m is not None and dist_m > radius:
        violation_type = "out_of_zone"
        details = f"الموقع خارج نطاق الكلية ({dist_m} متر > {int(round(radius))} متر)"

    mac = normalize_mac(person_cfg.get("mac", "")) or lookup_mac_by_ip(ip)
    device_id = str(d.get("device_id", "")).strip()[:64]

    if violation_type:
        should_alert = (prev_status != violation_type) or (now - last_alert_ts >= w["alert_cooldown_seconds"])
        upsert_presence(
            person=pid,
            day_str=today,
            status=violation_type,
            ts=now,
            dist_m=dist_m,
            acc_m=acc_m,
            ip=ip,
            mac=mac,
            device_id=device_id,
            source="heartbeat",
            increment_violation=(prev_status != violation_type),
            mark_alert_ts=now if should_alert else None,
        )
        if should_alert:
            append_presence_alert(
                ts=now,
                day_str=today,
                time_str=t,
                person=pid,
                name=name,
                alert_type=violation_type,
                dist_m=dist_m,
                ip=ip,
                mac=mac,
                source="heartbeat",
                details=details,
            )
            _notify_violation(c, name=name, alert_type=violation_type, today=today, t=t, dist_m=dist_m, details=details)

        msg = (
            "تنبيه: أنت غير متصل بشبكة واي فاي الكلية!"
            if violation_type == "wrong_network"
            else f"تنبيه: أنت خارج النطاق المسموح ({dist_m} متر من المركز)!"
        )
        return reply(
            True,
            msg,
            extra={
                "status": violation_type,
                "active": True,
                "in_zone": False,
                "on_wifi": on_wifi,
                "dist_m": dist_m,
                "radius_m": int(round(radius)),
                "server_time": t,
            },
        )

    upsert_presence(
        person=pid,
        day_str=today,
        status="in_zone",
        ts=now,
        dist_m=dist_m,
        acc_m=acc_m,
        ip=ip,
        mac=mac,
        device_id=device_id,
        source="heartbeat",
    )
    if prev_status in ("out_of_zone", "wrong_network", "disconnected"):
        append_presence_alert(
            ts=now,
            day_str=today,
            time_str=t,
            person=pid,
            name=name,
            alert_type="returned",
            dist_m=dist_m,
            ip=ip,
            mac=mac,
            source="heartbeat",
            details="عاد الجهاز إلى شبكة ونطاق الكلية.",
        )

    return reply(
        True,
        f"متصل داخل نطاق الكلية ({dist_m} متر)" if dist_m is not None else "متصل بشبكة الكلية",
        extra={
            "status": "in_zone",
            "active": True,
            "in_zone": True,
            "on_wifi": on_wifi,
            "dist_m": dist_m,
            "radius_m": int(round(radius)),
            "server_time": t,
        },
    )


@app.route("/api/network/webhook", methods=["POST"])
def network_webhook():
    """Router webhook (MikroTik / UniFi / OpenWrt) for Wi-Fi connect/disconnect tracking even when screen is locked."""
    ip_src = client_ip(request)
    if rate_limit_count(f"wh_ip:{ip_src}") >= 20:
        return reply(False, "rate limit", 429)

    c = cfg()
    w = wifi_cfg(c)
    want = w["webhook_secret"]
    if len(want) < 16:
        return reply(False, "webhook secret not configured", 503)

    got = request.headers.get("X-Network-Secret", "").strip()
    if not got:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            got = auth[7:].strip()
    if not got or not hmac.compare_digest(got, want):
        rate_limit_bump(f"wh_ip:{ip_src}", window_seconds=900)
        return reply(False, "unauthorized", 403)

    body = request.get_json(silent=True) or {}
    events = body.get("events") if isinstance(body.get("events"), list) else [body]

    now = time.time()
    today = day(now)
    t = hhmm(now)
    people = c.get("people", {})
    mac_to_person = {
        normalize_mac(v.get("mac", "")): k
        for k, v in people.items()
        if normalize_mac(v.get("mac", ""))
    }
    prev_map = get_presence_map(today)

    processed = 0
    matched = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ev_type = str(ev.get("event", "")).strip().lower()
        if ev_type not in ("connected", "disconnected", "seen"):
            continue
        processed += 1

        dev_ip = str(ev.get("ip", "")).strip()[:64]
        dev_mac = normalize_mac(ev.get("mac", ""))
        if dev_ip and dev_mac:
            upsert_router_lease(dev_ip, dev_mac, connected=(ev_type != "disconnected"), ts=now)

        # Resolve staff member by explicit person id -> permanent MAC -> today's active device presence
        pid = str(ev.get("person", "")).strip()
        if pid not in people:
            pid = mac_to_person.get(dev_mac, "") if dev_mac else ""
        if not pid:
            found = find_presence_by_device(today, mac=dev_mac, ip=dev_ip)
            if found:
                pid = found["person"]
        if not pid or pid not in people:
            continue
        if not _is_person_currently_present(pid, today):
            continue

        matched += 1
        name = people[pid].get("name", pid)
        prev = prev_map.get(pid, {})
        prev_status = prev.get("status", "in_zone")
        last_alert_ts = float(prev.get("last_alert_ts", 0))

        if ev_type == "disconnected":
            details = f"راوتر الكلية رصد انفصال الجهاز عن الواي فاي ({dev_mac or dev_ip})"
            should_alert = (prev_status != "disconnected") or (now - last_alert_ts >= w["alert_cooldown_seconds"])
            upsert_presence(
                person=pid,
                day_str=today,
                status="disconnected",
                ts=now,
                ip=dev_ip,
                mac=dev_mac,
                source="router",
                increment_violation=(prev_status != "disconnected"),
                mark_alert_ts=now if should_alert else None,
            )
            if should_alert:
                append_presence_alert(
                    ts=now,
                    day_str=today,
                    time_str=t,
                    person=pid,
                    name=name,
                    alert_type="disconnected",
                    ip=dev_ip,
                    mac=dev_mac,
                    source="router",
                    details=details,
                )
                _notify_violation(c, name=name, alert_type="disconnected", today=today, t=t, dist_m=None, details=details)
        else:
            upsert_presence(
                person=pid,
                day_str=today,
                status="in_zone",
                ts=now,
                ip=dev_ip,
                mac=dev_mac,
                source="router",
            )
            if prev_status in ("disconnected", "wrong_network"):
                append_presence_alert(
                    ts=now,
                    day_str=today,
                    time_str=t,
                    person=pid,
                    name=name,
                    alert_type="returned",
                    ip=dev_ip,
                    mac=dev_mac,
                    source="router",
                    details=f"راوتر الكلية رصد عودة اتصال الجهاز بالواي فاي ({dev_mac or dev_ip})",
                )

    return jsonify({"ok": True, "processed": processed, "matched": matched})


# ---------- Key-Protected Service Endpoints ----------
@app.route("/log")
def get_log():
    ip = client_ip(request)
    if rate_limit_count(f"key_ip:{ip}") >= 15:
        abort(429)
    c = cfg()
    if not key_ok(c):
        rate_limit_bump(f"key_ip:{ip}", window_seconds=900)
        abort(403)
    only = request.args.get("day")
    rows = list_records(day_filter=only, limit=200)
    return jsonify(fix_names(rows, c))


@app.route("/test-email", methods=["POST"])
def test_email():
    ip = client_ip(request)
    if rate_limit_count(f"key_ip:{ip}") >= 15:
        abort(429)
    c = cfg()
    if not key_ok(c):
        rate_limit_bump(f"key_ip:{ip}", window_seconds=900)
        abort(403)
    now = time.time()
    ok = send_event(
        c,
        "اختبار",
        "test",
        hhmm(now),
        day(now),
        0,
        0,
        "اختبار نظام الحضور",
        "لو وصلتك الرسالة دي، الإيميل شغال.",
    )
    return jsonify({"ok": ok})


@app.route("/api/records")
def api_records():
    ip = client_ip(request)
    if rate_limit_count(f"rec_ip:{ip}") >= 20:
        return reply(False, "محاولات كثيرة", 429)

    c = cfg()
    want_tok = records_token(c.get("admin_key", ""))
    if not want_tok:
        return reply(False, "مفتاح الإدارة غير مفعّل", 503)

    auth = request.headers.get("Authorization", "")
    tok = ""
    if auth.startswith("Bearer "):
        tok = auth[7:].strip()
    elif request.headers.get("X-Records-Token"):
        tok = request.headers.get("X-Records-Token", "").strip()
    elif os.environ.get("ATT_ALLOW_QUERY_TOKEN") == "1":
        tok = request.args.get("token", "").strip()

    if not tok or not hmac.compare_digest(tok, want_tok):
        rate_limit_bump(f"rec_ip:{ip}", window_seconds=900)
        return reply(False, "token", 403)

    now = time.time()
    d = request.args.get("day") or day(now)
    rows = fix_names(list_records(day_filter=d, limit=1000), c)
    people = [
        {"id": k, "name": v.get("name", k), "title": v.get("title", "")}
        for k, v in c.get("people", {}).items()
    ]
    return jsonify(
        {
            "ok": True,
            "day": d,
            "people": people,
            "records": rows,
            "center": c.get("center"),
            "radius_m": int(round(radius_of(c))),
            "server_day": day(now),
            "server_time": hhmm(now),
        }
    )


# ---------- Admin Authentication & Dashboard API ----------
@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    if not _secret() or not admins():
        return reply(False, "لوحة الإدارة غير مفعّلة", 503)

    ip = client_ip(request)
    d = request.get_json(silent=True) or {}
    user = str(d.get("user", "")).strip().lower()
    pw = str(d.get("password", ""))

    user_bucket = f"adm_u:{ip}:{user[:40]}"
    ip_bucket = f"adm_ip:{ip}"
    if rate_limit_count(user_bucket) >= 8 or rate_limit_count(ip_bucket) >= 20:
        return reply(False, "محاولات كثيرة. انتظر 15 دقيقة.", 429)

    admin_entry = admins().get(user)
    ok = verify_admin_password(pw, admin_entry)
    if not ok:
        rate_limit_bump(user_bucket, window_seconds=900)
        rate_limit_bump(ip_bucket, window_seconds=900)
        return reply(False, "اسم المستخدم أو كلمة المرور غير صحيحة", 401)

    rate_limit_clear(user_bucket)
    token, _jti, _exp = make_session(user, _secret(), hours=SESSION_HOURS)
    now = time.time()
    append_audit(
        ts=now,
        day_str=day(now),
        time_str=hhmm(now),
        actor=user,
        role=admin_entry.get("role", "viewer"),
        action="login",
        ip=ip,
    )

    resp = jsonify(
        {
            "ok": True,
            "user": user,
            "name": admin_entry.get("name", user),
            "role": admin_entry.get("role", "viewer"),
        }
    )
    secure = request.is_secure or request.headers.get("X-Forwarded-Proto", "") == "https"
    resp.set_cookie(
        "att_s",
        token,
        max_age=SESSION_HOURS * 3600,
        httponly=True,
        secure=secure,
        samesite="Strict",
        path="/",
    )
    return resp


@app.route("/api/admin/logout", methods=["POST"])
def admin_logout():
    sess = read_session()
    if sess:
        revoke_session(sess.get("jti", ""), sess.get("exp", time.time() + 3600))
        now = time.time()
        append_audit(
            ts=now,
            day_str=day(now),
            time_str=hhmm(now),
            actor=sess["user"],
            role=sess["role"],
            action="logout",
            ip=client_ip(request),
        )
    resp = jsonify({"ok": True})
    resp.delete_cookie("att_s", path="/")
    return resp


@app.route("/api/admin/me")
def admin_me():
    sess, err = _require_session()
    if err:
        return err
    return jsonify({"ok": True, "user": sess["user"], "name": sess["name"], "role": sess["role"]})


@app.route("/api/admin/data")
def admin_data():
    sess, err = _require_session()
    if err:
        return err
    c = cfg()
    w = wifi_cfg(c)
    now = time.time()
    today = day(now)
    d = request.args.get("day") or today
    if d != "all" and not DAY_RE.match(d):
        return reply(False, "صيغة التاريخ غير صحيحة", 400)

    rows = fix_names(list_records(day_filter=d, limit=2000), c)
    people = [
        {"id": k, "name": v.get("name", k), "title": v.get("title", "")}
        for k, v in c.get("people", {}).items()
    ]
    work_start = c.get("work_start", "09:00")
    grace_minutes = int(c.get("grace_minutes", 15))
    presence_map = {} if d == "all" else get_presence_map(d)
    summary = (
        []
        if d == "all"
        else build_daily_summary(
            people,
            rows,
            work_start,
            grace_minutes,
            presence_map=presence_map,
            is_today=(d == today),
            now_ts=now,
            heartbeat_timeout_seconds=w["heartbeat_timeout_seconds"],
        )
    )
    alerts = list_presence_alerts(day_filter=d, limit=80)

    return jsonify(
        {
            "ok": True,
            "day": d,
            "people": people,
            "records": rows,
            "summary": summary,
            "alerts": alerts,
            "work_start": work_start,
            "grace_minutes": grace_minutes,
            "wifi": {
                "ssid": w["ssid"],
                "require_wifi": w["require_wifi"],
                "allowed_cidrs_count": len(w["allowed_cidrs"]),
                "webhook_enabled": len(w["webhook_secret"]) >= 16,
                "heartbeat_interval_seconds": w["heartbeat_interval_seconds"],
                "heartbeat_timeout_seconds": w["heartbeat_timeout_seconds"],
            },
            "qr_enabled": bool(qr_secret_of(c)),
            "qr_required": qr_required_of(c),
            "center": c.get("center"),
            "radius_m": int(round(radius_of(c))),
            "server_day": today,
            "server_time": hhmm(now),
            "role": sess["role"],
        }
    )


@app.route("/api/admin/qr")
def admin_qr():
    _sess, err = _require_session()
    if err:
        return err
    c = cfg()
    w = wifi_cfg(c)
    base_url = request.host_url.rstrip("/")

    wifi_payload = make_wifi_qr_payload(
        ssid=w["ssid"],
        password=w["password"],
        security=w["security"],
        hidden=w["hidden"],
    )
    wifi_info = {
        "enabled": bool(w["ssid"]),
        "ssid": w["ssid"],
        "security": w["security"],
        "hidden": w["hidden"],
        "qr_payload": wifi_payload,
        "require_wifi": w["require_wifi"],
        "allowed_cidrs_count": len(w["allowed_cidrs"]),
        "captive_portal_url": w["captive_portal_url"] or f"{base_url}/",
        "webhook_enabled": len(w["webhook_secret"]) >= 16,
        "radius_m": int(round(radius_of(c))),
    }

    secret = qr_secret_of(c)
    rotating_info = {"enabled": False, "required": False}
    if secret:
        rotating_info = qr_status(secret, step_seconds=qr_step_of(c))
        rotating_info["enabled"] = True
        rotating_info["required"] = qr_required_of(c)
        rotating_info["scan_url"] = f"{base_url}/?qr={rotating_info['token']}"

    return jsonify(
        {
            "ok": True,
            "wifi": wifi_info,
            "rotating_qr": rotating_info,
            # Legacy top-level keys preserved for compatibility
            "enabled": rotating_info["enabled"],
            "required": rotating_info["required"],
            "token": rotating_info.get("token", ""),
            "scan_url": rotating_info.get("scan_url", ""),
            "expires_in": rotating_info.get("expires_in", 0),
        }
    )


# ---------- Admin-Only RBAC Endpoints (Staff CRUD, Manual Records, Audit Log) ----------
@app.route("/api/admin/staff", methods=["GET"])
def admin_staff_list():
    _sess, err = _require_session(admin_only=True)
    if err:
        return err
    c = cfg()
    staff = []
    for pid, entry in c.get("people", {}).items():
        pin_val = str(entry.get("pin", "") or "")
        staff.append(
            {
                "id": pid,
                "name": entry.get("name", pid),
                "title": entry.get("title", ""),
                "greet": entry.get("greet", ""),
                "mac": normalize_mac(entry.get("mac", "")),
                "has_pin": bool(pin_val),
                "pin_hashed": pin_val.startswith("scrypt:"),
            }
        )
    return jsonify({"ok": True, "staff": staff})


@app.route("/api/admin/staff", methods=["POST"])
def admin_staff_upsert():
    sess, err = _require_session(admin_only=True)
    if err:
        return err
    d = request.get_json(silent=True) or {}
    pid = str(d.get("id", "")).strip()
    name = str(d.get("name", "")).strip()
    title = str(d.get("title", "")).strip()
    greet = str(d.get("greet", "")).strip()
    raw_mac = str(d.get("mac", "")).strip()
    new_pin = str(d.get("pin", "")).strip()

    if not ID_RE.match(pid):
        return reply(False, "المعرف يجب أن يتكون من 2 إلى 48 حرفاً إنجليزياً أو أرقاماً أو _ أو -.", 400)
    if not name or len(name) > 120:
        return reply(False, "الاسم مطلوب ويجب ألا يتجاوز 120 حرفاً.", 400)

    clean_mac = ""
    if raw_mac:
        clean_mac = normalize_mac(raw_mac)
        if not clean_mac:
            return reply(False, "صيغة عنوان MAC غير صالحة (مثال: AA:BB:CC:DD:EE:FF).", 400)

    c = cfg()
    existing = c.get("people", {}).get(pid, {})
    is_new = pid not in c.get("people", {})

    record_data = {
        "name": name,
        "title": title[:120],
        "greet": greet[:160],
        "mac": clean_mac,
    }
    if new_pin:
        if len(new_pin) < 4 or len(new_pin) > 32:
            return reply(False, "الرقم السري يجب أن يكون بين 4 و32 خانة.", 400)
        record_data["pin"] = hash_pin(new_pin)
    elif existing.get("pin"):
        record_data["pin"] = existing["pin"]
    else:
        return reply(False, "الرقم السري مطلوب عند إضافة عضو جديد.", 400)

    upsert_staff_override(pid, record_data)
    now = time.time()
    append_audit(
        ts=now,
        day_str=day(now),
        time_str=hhmm(now),
        actor=sess["user"],
        role=sess["role"],
        action="staff_create" if is_new else "staff_update",
        target=pid,
        details=f"name={name}" + (f", mac={clean_mac}" if clean_mac else "") + (", pin_updated=true" if new_pin else ""),
        ip=client_ip(request),
    )
    return reply(True, "تم حفظ بيانات العضو بنجاح.")


@app.route("/api/admin/staff/<pid>", methods=["DELETE"])
def admin_staff_delete(pid):
    sess, err = _require_session(admin_only=True)
    if err:
        return err
    c = cfg()
    if pid not in c.get("people", {}):
        return reply(False, "العضو غير موجود.", 404)
    old_name = c["people"][pid].get("name", pid)
    delete_staff_override(pid)
    now = time.time()
    append_audit(
        ts=now,
        day_str=day(now),
        time_str=hhmm(now),
        actor=sess["user"],
        role=sess["role"],
        action="staff_delete",
        target=pid,
        details=f"name={old_name}",
        ip=client_ip(request),
    )
    return reply(True, "تم حذف العضو من القائمة النشطة.")


@app.route("/api/admin/records/manual", methods=["POST"])
def admin_manual_record():
    sess, err = _require_session(admin_only=True)
    if err:
        return err
    c = cfg()
    d = request.get_json(silent=True) or {}
    pid = str(d.get("person", "")).strip()
    kind = str(d.get("kind", "")).strip()
    rec_day = str(d.get("day", "")).strip() or day(time.time())
    rec_time = str(d.get("time", "")).strip() or hhmm(time.time())
    note = str(d.get("note", "")).strip()

    person_cfg = c.get("people", {}).get(pid)
    if not person_cfg:
        return reply(False, "العضو غير موجود.", 400)
    if kind not in ("arrival", "departure"):
        return reply(False, "نوع الحركة يجب أن يكون حضور أو انصراف.", 400)
    if not DAY_RE.match(rec_day) or not TIME_RE.match(rec_time):
        return reply(False, "صيغة التاريخ أو الوقت غير صالحة.", 400)
    if len(note) < 3 or len(note) > 200:
        return reply(False, "يرجى كتابة سبب واضح للتسجيل اليدوي (3 إلى 200 حرف).", 400)

    dt = datetime.strptime(f"{rec_day} {rec_time}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    rec_ts = dt.timestamp()

    record, _ = atomic_record_scan(
        person=pid,
        name=person_cfg.get("name", pid),
        ts=rec_ts,
        day_str=rec_day,
        time_str=rec_time,
        dist_m=None,
        acc_m=None,
        method="manual",
        manual=True,
        forced_kind=kind,
        note=note,
        actor=sess["user"],
    )

    now = time.time()
    append_audit(
        ts=now,
        day_str=day(now),
        time_str=hhmm(now),
        actor=sess["user"],
        role=sess["role"],
        action="manual_record",
        target=pid,
        details=f"{kind} {rec_day} {rec_time}: {note}",
        ip=client_ip(request),
    )
    return reply(True, "تم تسجيل الحركة اليدوية وتوثيقها في سجل التدقيق.", extra={"record": record})


@app.route("/api/admin/audit")
def admin_audit():
    _sess, err = _require_session(admin_only=True)
    if err:
        return err
    return jsonify({"ok": True, "audit": list_audit(limit=150)})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_DEBUG") == "1")
