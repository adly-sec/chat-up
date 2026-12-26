"""QR & GPS attendance web app for Faculty of Specific Education - Assiut University.

Config: ATT_CONFIG_JSON env var or config.json (see config.example.json).
Optional overrides: ATT_PEOPLE_JSON, ATT_ADMINS_JSON, ATT_SESSION_SECRET, ATT_QR_SECRET.
Secrets: GMAIL_APP_PASSWORD or BREVO_API_KEY or APPS_SCRIPT_URL/APPS_SCRIPT_KEY.
Storage: Upstash Redis (UPSTASH_REDIS_REST_URL / KV_REST_API_URL) or SQLite WAL (ATT_DB_PATH).
"""
import hmac
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from flask import Flask, abort, jsonify, request, send_from_directory

from geo import distance_m, validate_location
from notify import dispatch_event, send_event
from security import (
    SESSION_HOURS,
    client_ip,
    hash_pin,
    make_session,
    parse_session,
    qr_status,
    records_token,
    verify_admin_password,
    verify_pin,
    verify_qr_token,
)
from storage import (
    append_audit,
    atomic_record_scan,
    delete_staff_override,
    get_staff_overrides,
    is_redis,
    is_session_revoked,
    list_audit,
    list_records,
    mark_record_emailed,
    rate_limit_bump,
    rate_limit_clear,
    rate_limit_count,
    revoke_session,
    upsert_staff_override,
)

HERE = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIST = os.path.join(HERE, "frontend", "dist")
FRONTEND_SOURCE = os.path.join(HERE, "frontend")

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
) -> list[dict]:
    """Compute per-staff daily status, work duration, and lateness from chronological records."""
    start_min = _parse_hhmm_minutes(work_start, 9 * 60)
    grace = max(0, int(grace_minutes or 0))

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
                }
            )
            continue

        first_arrival = next((e for e in events if e.get("kind") == "arrival"), None)
        last_departure = next((e for e in reversed(events) if e.get("kind") == "departure"), None)
        last_event = events[-1]
        status = "present" if last_event.get("kind") == "arrival" else "departed"

        # Pair consecutive arrival -> departure intervals for total work minutes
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

    # Scoped CORS: never blindly grant '*' to admin endpoints.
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
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Admin-Key, X-Records-Token"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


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
    # Only expose raw source files when Vite dist build is absent (dev fallback).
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
    people = [
        {"id": k, "name": v.get("name", k), "title": v.get("title", "")}
        for k, v in c.get("people", {}).items()
    ]
    return jsonify(
        {
            "ok": True,
            "people": people,
            "radius_m": c.get("radius_m", 200),
            "qr_required": qr_required_of(c),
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
    ip = client_ip(request)
    if rate_limit_count(f"scan_ip:{ip}") >= 20:
        return reply(False, "محاولات كثيرة من هذا الجهاز. يرجى الانتظار 15 دقيقة.", 429)

    d = request.get_json(silent=True) or {}
    pid = str(d.get("person", "")).strip()
    person_cfg = c.get("people", {}).get(pid)
    if not person_cfg:
        return reply(False, "الاسم غير معروف", 400)

    pin_bucket = f"scan_pin:{ip}:{pid[:40]}"
    if rate_limit_count(pin_bucket) >= 5:
        return reply(False, "محاولات رقم سري خاطئة كثيرة. انتظر 15 دقيقة.", 429)

    # Validate GPS coordinates & accuracy strictly before PIN / distance checks
    try:
        lat, lon, acc = validate_location(d.get("lat"), d.get("lon"), d.get("acc"))
    except ValueError as err:
        reason = str(err)
        if reason in ("missing_accuracy", "invalid_accuracy"):
            return reply(False, "قراءة دقة الموقع غير صالحة. فعّل الـ GPS وحاول مرة أخرى.", 422)
        return reply(False, "بيانات الموقع ناقصة أو غير صالحة.", 400)

    # Optional/Required rotating QR token check
    q_secret = qr_secret_of(c)
    q_required = qr_required_of(c)
    q_token = str(d.get("qr", "")).strip()
    qr_valid = False
    if q_secret and q_token:
        qr_valid = verify_qr_token(q_secret, q_token, step_seconds=qr_step_of(c))
    if q_required and not qr_valid:
        return reply(False, "رمز QR غير صالح أو منتهي الصلاحية. امسح الرمز الحالي من شاشة الكلية.", 403)

    # Verify PIN (supports both scrypt hashes and legacy plaintext)
    stored_pin = person_cfg.get("pin")
    if stored_pin and not verify_pin(d.get("pin", ""), stored_pin):
        rate_limit_bump(pin_bucket, window_seconds=900)
        rate_limit_bump(f"scan_ip:{ip}", window_seconds=900)
        return reply(False, "الرقم السري غير صحيح", 403)
    rate_limit_clear(pin_bucket)

    ctr = c["center"]
    dist = distance_m(lat, lon, ctr["lat"], ctr["lon"])
    radius = float(c.get("radius_m", 200))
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
            f"أنت خارج نطاق الكلية (حوالي {round(dist)} متر من المركز). لم يتم التسجيل.",
            403,
        )

    now = time.time()
    today = day(now)
    t = hhmm(now)
    name = person_cfg.get("name", pid)
    min_gap = int(c.get("min_gap_seconds", 120))
    method = "qr+gps" if qr_valid else "gps"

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
    subject = f"{name} وصل الساعة {t}" if kind == "arrival" else f"{name} غادر الساعة {t}"
    body = (
        f"{subject}\n"
        f"التاريخ: {today}\n"
        f"المسافة من مركز الكلية: {round(dist)} متر (دقة الموقع ±{round(acc)} متر)"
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
    return reply(True, msg, extra={"kind": kind, "time": t, "method": method})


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

    # Prefer header tokens; query string token only allowed when explicitly opted-in.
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
            "radius_m": c.get("radius_m", 200),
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
    summary = [] if d == "all" else build_daily_summary(people, rows, work_start, grace_minutes)

    return jsonify(
        {
            "ok": True,
            "day": d,
            "people": people,
            "records": rows,
            "summary": summary,
            "work_start": work_start,
            "grace_minutes": grace_minutes,
            "qr_enabled": bool(qr_secret_of(c)),
            "qr_required": qr_required_of(c),
            "center": c.get("center"),
            "radius_m": c.get("radius_m", 200),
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
    secret = qr_secret_of(c)
    if not secret:
        return jsonify({"ok": True, "enabled": False, "required": False})
    info = qr_status(secret, step_seconds=qr_step_of(c))
    base_url = request.host_url.rstrip("/")
    info["enabled"] = True
    info["required"] = qr_required_of(c)
    info["scan_url"] = f"{base_url}/?qr={info['token']}"
    return jsonify({"ok": True, **info})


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
    new_pin = str(d.get("pin", "")).strip()

    if not ID_RE.match(pid):
        return reply(False, "المعرف يجب أن يتكون من 2 إلى 48 حرفاً إنجليزياً أو أرقاماً أو _ أو -.", 400)
    if not name or len(name) > 120:
        return reply(False, "الاسم مطلوب ويجب ألا يتجاوز 120 حرفاً.", 400)

    c = cfg()
    existing = c.get("people", {}).get(pid, {})
    is_new = pid not in c.get("people", {})

    record_data = {
        "name": name,
        "title": title[:120],
        "greet": greet[:160],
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
        details=f"name={name}" + (", pin_updated=true" if new_pin else ""),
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
