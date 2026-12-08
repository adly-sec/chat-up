"""QR attendance web app. Staff scan a QR code at the workplace, the page asks for
the phone location, the server checks distance to the college center and emails the
supervisor "X arrived at HH:MM". The next scan the same day is a departure.
Config: ATT_CONFIG_JSON env var (see config.example.json).
Secrets (separate env vars): GMAIL_APP_PASSWORD  or  BREVO_API_KEY.
Optional state store: UPSTASH_REDIS_REST_URL / _TOKEN (or KV_REST_API_URL / _TOKEN)."""
import hmac, html, json, os, time, logging, smtplib, ssl, hashlib, base64
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from flask import Flask, request, jsonify, abort, Response, send_from_directory
from geo import distance_m

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.environ.get("ATT_STATE", "/tmp/att_log.json")
app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("att")
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Africa/Cairo")
except Exception:
    TZ = None

def cfg():
    env = os.environ.get("ATT_CONFIG_JSON")
    if env:
        c = json.loads(env)
    else:
        with open(os.environ.get("ATT_CONFIG", os.path.join(HERE, "config.json")), encoding="utf-8") as f:
            c = json.load(f)
    # Official staff roster (names, titles, PINs, greetings). When set it replaces c["people"].
    # Unset it to go back to the roster inside ATT_CONFIG_JSON.
    ppl = os.environ.get("ATT_PEOPLE_JSON")
    if ppl:
        c["people"] = json.loads(ppl)
    return c
def names_by_id(c):
    return {k: v.get("name", k) for k, v in c.get("people", {}).items()}
def fix_names(rows, c):
    """Old log rows keep their person id; show the current official name."""
    nm = names_by_id(c)
    return [dict(r, name=nm.get(r.get("person"), r.get("name"))) for r in rows]

# ---------- storage: Upstash Redis (one JSON list) or a /tmp file ----------
def UP_URL():
    return os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL")

def UP_TOKEN():
    return os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN")

def _redis(cmd):
    req = urllib.request.Request(UP_URL().rstrip("/"), data=json.dumps(cmd).encode(),
                                 headers={"Authorization": "Bearer " + UP_TOKEN(), "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=8)).get("result")

def load_log():
    try:
        if UP_URL():
            v = _redis(["GET", "att_log"])
            return json.loads(v) if v else []
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []
    except Exception as e:
        log.warning("load failed: %s", type(e).__name__)
        raise

def save_log(rows):
    rows = rows[-3000:]
    if UP_URL():
        _redis(["SET", "att_log", json.dumps(rows, ensure_ascii=False)])
        return
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)

# ---------- time ----------
def local(ts):
    return datetime.fromtimestamp(ts, TZ) if TZ else datetime.utcfromtimestamp(ts + 7200)

def hhmm(ts):
    return local(ts).strftime("%H:%M")

def day(ts):
    return local(ts).strftime("%Y-%m-%d")

# ---------- email ----------
def send_event(c, name, kind, t, date, dist, acc, subject, body):
    """Structured event to the Apps Script relay (it builds the mail and owns the recipient list).
    Falls back to send_email when no relay is configured."""
    if os.environ.get("APPS_SCRIPT_URL"):
        try:
            payload = {"key": os.environ.get("APPS_SCRIPT_KEY", ""),
                       "event": {"name": name, "status": kind, "time": t, "date": date,
                                 "dist_m": dist, "acc_m": acc}}
            req = urllib.request.Request(os.environ["APPS_SCRIPT_URL"], data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "text/plain;charset=utf-8"})
            out = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore").strip()
            return out == "ok"
        except Exception as e:
            log.warning("relay failed: %s", type(e).__name__)
            return False
    return send_email(c, subject, body)

def send_email(c, subject, body):
    """Returns True if sent. Never logs credentials."""
    to = c.get("supervisor_emails", [])
    if not to:
        return False
    try:
        if os.environ.get("BREVO_API_KEY"):
            payload = {"sender": {"email": c["sender_email"], "name": "Attendance"},
                       "to": [{"email": e} for e in to], "subject": subject, "textContent": body}
            req = urllib.request.Request("https://api.brevo.com/v3/smtp/email", data=json.dumps(payload).encode(),
                                         headers={"api-key": os.environ["BREVO_API_KEY"], "content-type": "application/json"})
            urllib.request.urlopen(req, timeout=15).read()
            return True
        pw = os.environ.get("GMAIL_APP_PASSWORD")
        if not pw:
            log.warning("no email credentials configured")
            return False
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = c["sender_email"], ", ".join(to), subject
        m.set_content(body)
        pw = pw.replace(" ", "")
        last = None
        for mode in ("ssl465", "tls587"):
            try:
                if mode == "ssl465":
                    s = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15, context=ssl.create_default_context())
                else:
                    s = smtplib.SMTP("smtp.gmail.com", 587, timeout=15)
                    s.ehlo(); s.starttls(context=ssl.create_default_context()); s.ehlo()
                try:
                    s.login(c["sender_email"], pw)
                    s.send_message(m)
                finally:
                    try: s.quit()
                    except Exception: pass
                return True
            except Exception as e:
                last = e
                log.warning("smtp %s failed: %s %s", mode, type(e).__name__, str(e)[:120] if "Authentication" in type(e).__name__ else "")
        raise last
        return True
    except Exception as e:
        log.warning("email failed: %s", type(e).__name__)
        return False

# ---------- helpers ----------
def key_ok(c):
    want = str(c.get("admin_key", ""))
    return len(want) >= 16 and hmac.compare_digest(request.headers.get("X-Admin-Key", ""), want)

# React frontend (build with: cd frontend && npm install && npm run build)
FRONTEND_DIST = os.path.join(HERE, "frontend", "dist")
FRONTEND_SOURCE = os.path.join(HERE, "frontend")

def frontend_index():
    index_file = os.path.join(FRONTEND_DIST, "index.html")
    if os.path.isfile(index_file):
        return send_from_directory(FRONTEND_DIST, "index.html")
    # Source-mode fallback keeps the React app runnable before a Vite production build.
    return send_from_directory(FRONTEND_SOURCE, "dev-index.html")

@app.route("/")
def index():
    return frontend_index()

@app.route("/assets/<path:filename>")
def frontend_assets(filename):
    return send_from_directory(os.path.join(FRONTEND_DIST, "assets"), filename)

@app.route("/src/<path:filename>")
def frontend_source(filename):
    return send_from_directory(os.path.join(FRONTEND_SOURCE, "src"), filename)

@app.route("/api/public-config")
def public_config():
    c = cfg()
    people = [{"id": k, "name": v.get("name", k)} for k, v in c.get("people", {}).items()]
    return jsonify({"ok": True, "people": people, "radius_m": c.get("radius_m", 200),
                    "college": "Faculty of Specific Education - Assiut University",
                    "address": "Corniche El Nile Street, Al Hamra, Assiut, Egypt",
                    "official_url": "https://aun.gov.eg/specific-education/"})

@app.route("/health")
def health():
    return jsonify({"ok": True})

def reply(ok, msg, code=200):
    return jsonify({"ok": ok, "message": msg}), code

@app.route("/api/scan", methods=["POST"])
def scan():
    c = cfg()
    d = request.get_json(silent=True) or {}
    pid = str(d.get("person", ""))
    p = c.get("people", {}).get(pid)
    if not p:
        return reply(False, "الاسم غير معروف", 400)
    if p.get("pin") and not hmac.compare_digest(str(d.get("pin", "")), str(p["pin"])):
        return reply(False, "الرقم السري غير صحيح", 403)
    try:
        lat, lon = float(d["lat"]), float(d["lon"])
        acc = float(d["acc"]) if d.get("acc") is not None else None
    except Exception:
        return reply(False, "بيانات الموقع ناقصة", 400)
    ctr = c["center"]
    dist = distance_m(lat, lon, ctr["lat"], ctr["lon"])
    radius = c.get("radius_m", 200)
    max_acc = c.get("max_accuracy_m", 100)
    if acc is None or acc > max_acc:
        return reply(False, "دقة الموقع ضعيفة (±%s متر). اطلع مكان مفتوح أو فعّل الـ GPS وحاول تاني." % (int(acc) if acc else "؟"), 422)
    # the position error may not push someone into the circle: require dist <= radius
    if dist > radius:
        return reply(False, "أنت خارج نطاق الكلية (حوالي %d متر من المركز). لم يتم التسجيل." % round(dist), 403)
    now = time.time()
    rows = load_log()
    mine = [r for r in rows if r["person"] == pid and r["day"] == day(now)]
    if mine and now - mine[-1]["ts"] < c.get("min_gap_seconds", 120):
        return reply(False, "تم تسجيلك للتو (%s). انتظر دقيقتين قبل التسجيل مرة أخرى." % hhmm(mine[-1]["ts"]), 429)
    kind = "departure" if mine and mine[-1]["kind"] == "arrival" else "arrival"
    name = p.get("name", pid)
    t = hhmm(now)
    subject = ("%s وصل الساعة %s" if kind == "arrival" else "%s غادر الساعة %s") % (name, t)
    body = "%s\nالتاريخ: %s\nالمسافة من مركز الكلية: %d متر (دقة الموقع ±%d متر)" % (subject, day(now), round(dist), round(acc))
    sent = send_event(c, name, kind, t, day(now), round(dist), round(acc), subject, body)
    rows.append({"person": pid, "name": name, "kind": kind, "ts": now, "day": day(now), "time": t,
                 "dist_m": round(dist), "acc_m": round(acc), "emailed": sent})
    save_log(rows)
    word = "حضورك" if kind == "arrival" else "انصرافك"
    msg = "تم تسجيل %s الساعة %s." % (word, t)
    greet = p.get("greet")
    if greet and kind == "arrival":
        msg = greet + "، " + msg
    if not sent:
        msg += " (تنبيه: تعذر إرسال الإيميل للمشرف، التسجيل محفوظ.)"
    return reply(True, msg)

@app.route("/log")
def get_log():
    c = cfg()
    if not key_ok(c):
        abort(403)
    rows = load_log()
    only = request.args.get("day")
    return jsonify(fix_names([r for r in rows if not only or r["day"] == only][-200:], c))

@app.route("/test-email")
def test_email():
    c = cfg()
    if not key_ok(c):
        abort(403)
    ok = send_event(c, "اختبار", "test", hhmm(time.time()), day(time.time()), 0, 0, "اختبار نظام الحضور", "لو وصلتك الرسالة دي، الإيميل شغال.")
    return jsonify({"ok": ok})



# ---------- read-only admin API for the desktop dashboard ----------
def records_token(c):
    """Read-only token derived from admin_key: it can fetch records, nothing else."""
    return hashlib.sha256(("records:" + str(c.get("admin_key", ""))).encode()).hexdigest()[:32]

@app.after_request
def _cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Admin-Key"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp

@app.route("/api/records")
def api_records():
    c = cfg()
    tok = request.args.get("token", "")
    if not tok or not hmac.compare_digest(tok, records_token(c)):
        return jsonify({"ok": False, "message": "token"}), 403
    rows = load_log()
    d = request.args.get("day") or day(time.time())
    people = [{"id": k, "name": v.get("name", k), "title": v.get("title", "")} for k, v in c.get("people", {}).items()]
    sel = rows if d == "all" else [r for r in rows if r.get("day") == d]
    return jsonify({"ok": True, "day": d, "people": people, "records": fix_names(sel[-1000:], c),
                    "center": c.get("center"), "radius_m": c.get("radius_m", 200),
                    "server_day": day(time.time()), "server_time": hhmm(time.time())})


# ---------- admin web page: personal login + session cookie ----------
# Env: ATT_ADMINS_JSON = {"user": {"name": "...", "role": "viewer|admin", "salt": hex, "hash": hex(scrypt)}}
#      ATT_SESSION_SECRET = long random string (32+ chars). If either is missing the admin page stays disabled.
SESSION_HOURS = 8
def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")
def _unb64(t):
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))
def admins():
    j = os.environ.get("ATT_ADMINS_JSON")
    return json.loads(j) if j else {}
def _secret():
    s = os.environ.get("ATT_SESSION_SECRET") or ""
    return s.encode() if len(s) >= 32 else b""
def pw_hash(pw, salt_hex):
    return hashlib.scrypt(pw.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=16384, r=8, p=1, dklen=32).hex()
def make_session(user, a):
    p = _b64(json.dumps({"u": user, "exp": int(time.time()) + SESSION_HOURS * 3600}).encode())
    return p + "." + _b64(hmac.new(_secret(), p.encode(), hashlib.sha256).digest())
def read_session():
    key = _secret()
    tok = request.cookies.get("att_s", "")
    if not key or "." not in tok:
        return None
    p, sig = tok.split(".", 1)
    want = _b64(hmac.new(key, p.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return None
    try:
        d = json.loads(_unb64(p))
        a = admins().get(d["u"])
        if not a or d["exp"] < time.time():
            return None
        return {"user": d["u"], "name": a.get("name", d["u"]), "role": a.get("role", "viewer")}
    except Exception:
        return None
def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp
def _fails(user, bump=False):
    """Failed-login counter per user in Redis (15 min). No Redis: no lockout, only a 1 s delay."""
    try:
        if not UP_URL():
            return 0
        k = "att_fail:" + user[:40]
        if bump:
            n = _redis(["INCR", k])
            if n == 1:
                _redis(["EXPIRE", k, 900])
            return n
        return int(_redis(["GET", k]) or 0)
    except Exception:
        return 0
@app.route("/admin")
def admin_page():
    return _no_store(frontend_index())
@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    if not _secret() or not admins():
        return _no_store(jsonify({"ok": False, "message": "غير مفعّل"})), 503
    d = request.get_json(silent=True) or {}
    user = str(d.get("user", "")).strip().lower()
    pw = str(d.get("password", ""))
    if _fails(user) >= 8:
        return _no_store(jsonify({"ok": False, "message": "محاولات كثيرة. انتظر 15 دقيقة."})), 429
    a = admins().get(user)
    ok = False
    if a:
        try:
            ok = hmac.compare_digest(pw_hash(pw, a["salt"]), a["hash"])
        except Exception:
            ok = False
    else:
        pw_hash(pw, "00" * 16)  # same work for unknown users
    if not ok:
        _fails(user, bump=True)
        time.sleep(1)
        return _no_store(jsonify({"ok": False, "message": "اسم المستخدم أو كلمة المرور غير صحيحة"})), 401
    resp = jsonify({"ok": True, "user": user, "name": a.get("name", user), "role": a.get("role", "viewer")})
    secure = request.is_secure or request.headers.get("X-Forwarded-Proto", "") == "https"
    resp.set_cookie("att_s", make_session(user, a), max_age=SESSION_HOURS * 3600, httponly=True,
                    secure=secure, samesite="Strict", path="/")
    return _no_store(resp)
@app.route("/api/admin/logout", methods=["POST"])
def admin_logout():
    resp = jsonify({"ok": True})
    resp.delete_cookie("att_s", path="/")
    return _no_store(resp)
@app.route("/api/admin/me")
def admin_me():
    s = read_session()
    if not s:
        return _no_store(jsonify({"ok": False})), 401
    return _no_store(jsonify(dict(s, ok=True)))
@app.route("/api/admin/data")
def admin_data():
    if not read_session():
        return _no_store(jsonify({"ok": False, "message": "login"})), 401
    c = cfg()
    rows = load_log()
    d = request.args.get("day") or day(time.time())
    people = [{"id": k, "name": v.get("name", k), "title": v.get("title", "")} for k, v in c.get("people", {}).items()]
    sel = rows if d == "all" else [r for r in rows if r.get("day") == d]
    return _no_store(jsonify({"ok": True, "day": d, "people": people, "records": fix_names(sel[-1000:], c),
                              "center": c.get("center"), "radius_m": c.get("radius_m", 200),
                              "server_day": day(time.time()), "server_time": hhmm(time.time())}))
