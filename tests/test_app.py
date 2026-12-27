"""Comprehensive test suite for security, concurrency, QR, RBAC, and reporting."""
import concurrent.futures
import json
import os
import secrets
import time

import pytest

import app as att_app
from geo import distance_m, validate_location
from security import hash_pin, make_qr_token, pw_hash, records_token, verify_pin, verify_qr_token


@pytest.fixture
def env_setup(tmp_path, monkeypatch):
    db_file = tmp_path / "test_attendance.db"
    admin_salt = secrets.token_hex(16)
    viewer_salt = secrets.token_hex(16)
    admins = {
        "boss": {
            "name": "عميد الكلية",
            "role": "admin",
            "salt": admin_salt,
            "hash": pw_hash("AdminPass#123", admin_salt),
        },
        "observer": {
            "name": "مشرف متابعة",
            "role": "viewer",
            "salt": viewer_salt,
            "hash": pw_hash("ViewerPass#123", viewer_salt),
        },
    }
    people = {
        "u1": {"name": "د. أحمد علي", "title": "أستاذ", "pin": hash_pin("1234"), "greet": "أهلاً دكتور"},
        "u2": {"name": "أ. سارة محمد", "title": "مدرس", "pin": "5678"},  # legacy plaintext PIN
    }
    for i in range(3, 13):
        people[f"u{i}"] = {"name": f"عضو {i}", "pin": hash_pin(f"{1000 + i}")}

    config = {
        "center": {"lat": 27.1869, "lon": 31.1837},
        "radius_m": 200,
        "max_accuracy_m": 100,
        "min_gap_seconds": 120,
        "work_start": "09:00",
        "grace_minutes": 15,
        "admin_key": "super_strong_admin_key_32_characters_long",
        "sender_email": "att@example.com",
        "supervisor_emails": [],
        "people": people,
    }

    monkeypatch.setenv("ATT_DB_PATH", str(db_file))
    monkeypatch.setenv("ATT_CONFIG_JSON", json.dumps(config))
    monkeypatch.setenv("ATT_ADMINS_JSON", json.dumps(admins))
    monkeypatch.setenv("ATT_SESSION_SECRET", "session_secret_with_more_than_32_characters_here")
    monkeypatch.setenv("ATT_SYNC_EMAIL", "1")
    monkeypatch.delenv("UPSTASH_REDIS_REST_URL", raising=False)
    monkeypatch.delenv("KV_REST_API_URL", raising=False)
    monkeypatch.delenv("ATT_QR_SECRET", raising=False)
    monkeypatch.delenv("ATT_ALLOW_QUERY_TOKEN", raising=False)
    monkeypatch.delenv("ATT_CORS_ORIGINS", raising=False)

    att_app.app.config["TESTING"] = True
    return {"config": config, "db_file": db_file, "tmp_path": tmp_path}


@pytest.fixture
def client(env_setup):
    with att_app.app.test_client() as c:
        yield c


# ---------- Geo & Security Unit Tests ----------
def test_geo_distance_and_antipodal_safety():
    assert distance_m(27.1869, 31.1837, 27.1869, 31.1837) == pytest.approx(0.0, abs=1e-6)
    # Antipodal points must not trigger math domain error
    d = distance_m(0.0, 0.0, 0.0, 180.0)
    assert d > 20_000_000

    lat, lon, acc = validate_location(27.1869, 31.1837, 15)
    assert (lat, lon, acc) == (27.1869, 31.1837, 15.0)

    for bad in [
        ("NaN", 31.18, 10),
        (27.18, "Infinity", 10),
        (27.18, 31.18, "NaN"),
        (27.18, 31.18, -5),
        (95.0, 31.18, 10),
        (27.18, 190.0, 10),
        (27.18, 31.18, None),
    ]:
        with pytest.raises(ValueError):
            validate_location(*bad)


def test_security_pin_qr_and_records_token():
    hashed = hash_pin("9876")
    assert hashed.startswith("scrypt:")
    assert verify_pin("9876", hashed)
    assert not verify_pin("0000", hashed)
    assert verify_pin("5678", "5678")  # legacy plaintext compatibility

    # Empty or short admin_key must never generate a valid records token
    assert records_token("") == ""
    assert records_token("short_key") == ""
    assert len(records_token("a" * 16)) == 32

    secret = "my_rotating_qr_secret_key_123456"
    now = 1_700_000_120.0
    tok = make_qr_token(secret, now=now, step_seconds=60)
    assert verify_qr_token(secret, tok, now=now, step_seconds=60)
    assert verify_qr_token(secret, tok, now=now + 55, step_seconds=60)
    assert not verify_qr_token(secret, tok, now=now + 300, step_seconds=60)
    assert not verify_qr_token(secret, tok + "x", now=now, step_seconds=60)


# ---------- Scan Validation, Rate Limiting, QR, & Concurrency ----------
def test_scan_rejects_nan_negative_acc_and_outside_radius(client):
    for payload, expected_code in [
        ({"person": "u1", "pin": "1234", "lat": "NaN", "lon": 31.1837, "acc": 10}, 400),
        ({"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": "NaN"}, 422),
        ({"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": -10}, 422),
        ({"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": 150}, 422),
        ({"person": "u1", "pin": "1234", "lat": 30.0444, "lon": 31.2357, "acc": 15}, 403),
    ]:
        resp = client.post("/api/scan", json=payload)
        assert resp.status_code == expected_code
        assert resp.get_json()["ok"] is False


def test_scan_pin_brute_force_rate_limiting(client):
    payload = {"person": "u1", "pin": "0000", "lat": 27.1869, "lon": 31.1837, "acc": 15}
    for _ in range(5):
        resp = client.post("/api/scan", json=payload)
        assert resp.status_code == 403
    blocked = client.post("/api/scan", json={**payload, "pin": "1234"})
    assert blocked.status_code == 429


def test_scan_rotating_qr_enforcement(client, monkeypatch):
    qr_secret = "very_strong_rotating_qr_secret_value_2026"
    monkeypatch.setenv("ATT_QR_SECRET", qr_secret)

    pub = client.get("/api/public-config").get_json()
    assert pub["qr_required"] is True

    base_payload = {"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": 15}
    # Missing QR -> rejected
    r1 = client.post("/api/scan", json=base_payload)
    assert r1.status_code == 403

    # Valid rotating QR -> accepted
    valid_qr = make_qr_token(qr_secret, step_seconds=60)
    r2 = client.post("/api/scan", json={**base_payload, "qr": valid_qr})
    assert r2.status_code == 200
    body = r2.get_json()
    assert body["ok"] is True
    assert body["method"] == "qr+gps"
    assert body["kind"] == "arrival"

    # Duplicate scan immediately -> 429
    r3 = client.post("/api/scan", json={**base_payload, "qr": valid_qr})
    assert r3.status_code == 429


def test_concurrent_scans_never_lose_records(env_setup):
    def do_scan(idx):
        with att_app.app.test_client() as local_client:
            return local_client.post(
                "/api/scan",
                json={
                    "person": f"u{idx}",
                    "pin": f"{1000 + idx}",
                    "lat": 27.1869,
                    "lon": 31.1837,
                    "acc": 12,
                },
            ).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        codes = list(pool.map(do_scan, range(3, 13)))

    assert all(c == 200 for c in codes)
    records = att_app.list_records(day_filter="all")
    assert len(records) == 10
    assert {r["person"] for r in records} == {f"u{i}" for i in range(3, 13)}


def test_legacy_json_migration(tmp_path, monkeypatch):
    legacy_json = tmp_path / "legacy_att.json"
    legacy_json.write_text(
        json.dumps(
            [
                {
                    "person": "u1",
                    "name": "قديم",
                    "kind": "arrival",
                    "ts": 1700000000.0,
                    "day": "2023-11-14",
                    "time": "08:30",
                    "dist_m": 25,
                    "acc_m": 10,
                    "emailed": True,
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("ATT_DB_PATH", raising=False)
    monkeypatch.setenv("ATT_STATE", str(legacy_json))
    rows = att_app.list_records(day_filter="all")
    assert len(rows) == 1
    assert rows[0]["person"] == "u1"
    assert rows[0]["day"] == "2023-11-14"


# ---------- Records Endpoint & HTTP Security ----------
def test_records_endpoint_hardening(client, env_setup, monkeypatch):
    valid_tok = records_token(env_setup["config"]["admin_key"])

    # Query token disabled by default
    r_query = client.get(f"/api/records?token={valid_tok}")
    assert r_query.status_code == 403

    # Bearer header works
    r_hdr = client.get("/api/records", headers={"Authorization": f"Bearer {valid_tok}"})
    assert r_hdr.status_code == 200
    assert r_hdr.get_json()["ok"] is True

    # Empty admin_key returns 503 instead of predictable hash
    weak_cfg = dict(env_setup["config"], admin_key="")
    monkeypatch.setenv("ATT_CONFIG_JSON", json.dumps(weak_cfg))
    r_weak = client.get("/api/records", headers={"Authorization": f"Bearer {valid_tok}"})
    assert r_weak.status_code == 503


def test_test_email_requires_post_and_routes_work(client):
    assert client.get("/test-email").status_code == 405
    assert client.get("/admin").status_code == 200
    assert client.get("/admin/").status_code == 200

    resp = client.get("/health", headers={"Origin": "https://evil.example"})
    assert resp.status_code == 200
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert "Access-Control-Allow-Origin" not in resp.headers


# ---------- Admin Sessions, Revocation, RBAC, Manual Records, Work Hours ----------
def test_admin_session_revocation_on_logout(client):
    login = client.post("/api/admin/login", json={"user": "boss", "password": "AdminPass#123"})
    assert login.status_code == 200
    cookie_header = login.headers.get("Set-Cookie")
    assert "att_s=" in cookie_header
    stolen_cookie = cookie_header.split("att_s=", 1)[1].split(";", 1)[0]

    assert client.get("/api/admin/me").status_code == 200
    assert client.post("/api/admin/logout").status_code == 200
    assert client.get("/api/admin/me").status_code == 401

    # Replaying the pre-logout cookie must be rejected by server-side revocation
    client.set_cookie("att_s", stolen_cookie)
    assert client.get("/api/admin/me").status_code == 401


def test_rbac_viewer_blocked_and_admin_crud_plus_work_hours(client):
    # Login as viewer
    r = client.post("/api/admin/login", json={"user": "observer", "password": "ViewerPass#123"})
    assert r.status_code == 200
    assert client.get("/api/admin/data").status_code == 200
    assert client.get("/api/admin/qr").status_code == 200
    # Viewer cannot mutate staff, add manual records, or view audit
    assert client.get("/api/admin/staff").status_code == 403
    assert client.post("/api/admin/staff", json={"id": "new_u", "name": "Test", "pin": "4321"}).status_code == 403
    assert client.post("/api/admin/records/manual", json={"person": "u1", "kind": "arrival", "note": "test"}).status_code == 403
    assert client.get("/api/admin/audit").status_code == 403
    client.post("/api/admin/logout")

    # Login as admin
    r = client.post("/api/admin/login", json={"user": "boss", "password": "AdminPass#123"})
    assert r.status_code == 200

    # Add new staff member (PIN must be scrypt-hashed)
    add_res = client.post(
        "/api/admin/staff",
        json={"id": "dr_mona", "name": "د. منى حسن", "title": "أستاذ مساعد", "pin": "9988"},
    )
    assert add_res.status_code == 200

    staff_list = client.get("/api/admin/staff").get_json()["staff"]
    mona = next(s for s in staff_list if s["id"] == "dr_mona")
    assert mona["pin_hashed"] is True

    # New staff member can immediately scan with their PIN
    scan_res = client.post(
        "/api/scan",
        json={"person": "dr_mona", "pin": "9988", "lat": 27.1869, "lon": 31.1837, "acc": 15},
    )
    assert scan_res.status_code == 200

    # Add manual multi-cycle records for u1 on 2026-05-10:
    # Arrive 09:30 (30 min late vs 09:00 with 15 min grace), depart 11:30 (2h), re-arrive 12:00 -> status must be 'present'!
    for kind, tm in [("arrival", "09:30"), ("departure", "11:30"), ("arrival", "12:00")]:
        m_res = client.post(
            "/api/admin/records/manual",
            json={
                "person": "u1",
                "kind": kind,
                "day": "2026-05-10",
                "time": tm,
                "note": "تصحيح إداري معتمد",
            },
        )
        assert m_res.status_code == 200

    day_data = client.get("/api/admin/data?day=2026-05-10").get_json()
    u1_sum = next(s for s in day_data["summary"] if s["id"] == "u1")
    assert u1_sum["status"] == "present"  # Fixed multi-scan bug!
    assert u1_sum["first_arrival"] == "09:30"
    assert u1_sum["last_departure"] == "11:30"
    assert u1_sum["work_minutes"] == 120
    assert u1_sum["late_minutes"] == 30
    assert u1_sum["has_manual"] is True

    # Audit log recorded staff_create & manual_record & logins
    audit = client.get("/api/admin/audit").get_json()["audit"]
    actions = {a["action"] for a in audit}
    assert {"login", "staff_create", "manual_record"}.issubset(actions)

    # Delete staff member
    del_res = client.delete("/api/admin/staff/dr_mona")
    assert del_res.status_code == 200
    pub_ids = {p["id"] for p in client.get("/api/public-config").get_json()["people"]}
    assert "dr_mona" not in pub_ids


def test_production_hides_raw_src_and_serves_built_index(client):
    idx = client.get("/")
    assert idx.status_code == 200
    assert b"/assets/" in idx.data
    assert client.get("/src/main.jsx").status_code == 404


def test_admin_login_rate_limit_isolated_per_ip(client):
    for _ in range(8):
        r = client.post(
            "/api/admin/login",
            json={"user": "boss", "password": "wrong"},
            environ_base={"REMOTE_ADDR": "10.0.0.1"},
        )
        assert r.status_code == 401

    # Attacker IP is blocked (429)
    blocked = client.post(
        "/api/admin/login",
        json={"user": "boss", "password": "AdminPass#123"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )
    assert blocked.status_code == 429

    # Legitimate admin from another IP is NOT locked out (no Lockout DoS)
    ok = client.post(
        "/api/admin/login",
        json={"user": "boss", "password": "AdminPass#123"},
        environ_base={"REMOTE_ADDR": "10.0.0.2"},
    )
    assert ok.status_code == 200


# ---------- Wi-Fi QR, CIDR Enforcement, 150m Radius, Heartbeat, & Router Webhook ----------
def test_wifi_qr_escaping_and_cidr_enforcement(client, env_setup, monkeypatch):
    from security import ip_in_cidrs, make_wifi_qr_payload

    payload = make_wifi_qr_payload("FSE;Lab:1", "P@ss\\word;1", "WPA", hidden=True)
    assert payload == r"WIFI:T:WPA;S:FSE\;Lab\:1;P:P@ss\\word\;1;H:true;;"
    assert ip_in_cidrs("192.168.10.55", ["192.168.10.0/24"]) is True
    assert ip_in_cidrs("10.5.5.5", ["192.168.10.0/24"]) is False

    # Configure college Wi-Fi & 150m radius
    cfg = dict(env_setup["config"])
    cfg["radius_m"] = 150
    cfg["wifi"] = {
        "ssid": "FSE-Assiut-WiFi",
        "password": "CollegeWiFi#2026",
        "security": "WPA",
        "require_wifi": True,
        "allowed_cidrs": ["192.168.10.0/24"],
        "webhook_secret": "router_webhook_secret_32_characters_long",
    }
    monkeypatch.setenv("ATT_CONFIG_JSON", json.dumps(cfg))

    # Captive portal probes redirect to /?portal=1
    for probe in ("/generate_204", "/hotspot-detect.html", "/connecttest.txt"):
        r = client.get(probe)
        assert r.status_code == 302
        assert r.headers["Location"].endswith("/?portal=1")

    # Outside Wi-Fi CIDR -> blocked (403)
    blocked = client.post(
        "/api/scan",
        json={"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": 15},
        environ_base={"REMOTE_ADDR": "41.33.99.99"},
    )
    assert blocked.status_code == 403
    assert blocked.get_json()["wifi_blocked"] is True

    # On college Wi-Fi but ~180m away (> 150m limit) -> blocked (403)
    too_far = client.post(
        "/api/scan",
        json={"person": "u1", "pin": "1234", "lat": 27.1886, "lon": 31.1837, "acc": 15},
        environ_base={"REMOTE_ADDR": "192.168.10.42"},
    )
    assert too_far.status_code == 403

    # On college Wi-Fi & inside 150m -> succeeds and returns presence_token
    ok = client.post(
        "/api/scan",
        json={"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": 15},
        environ_base={"REMOTE_ADDR": "192.168.10.42"},
    )
    assert ok.status_code == 200
    body = ok.get_json()
    assert body["method"] == "wifi+gps"
    assert body["radius_m"] == 150
    assert body["presence_token"]

    # Admin QR endpoint returns standard WIFI: QR payload
    client.post("/api/admin/login", json={"user": "boss", "password": "AdminPass#123"})
    qr_res = client.get("/api/admin/qr").get_json()
    assert qr_res["wifi"]["enabled"] is True
    assert qr_res["wifi"]["ssid"] == "FSE-Assiut-WiFi"
    assert qr_res["wifi"]["qr_payload"].startswith("WIFI:T:WPA;S:FSE-Assiut-WiFi;")


def test_heartbeat_and_router_webhook_presence_tracking(client, env_setup, monkeypatch):
    cfg = dict(env_setup["config"])
    cfg["radius_m"] = 150
    cfg["wifi"] = {
        "ssid": "FSE-Assiut-WiFi",
        "password": "CollegeWiFi#2026",
        "require_wifi": True,
        "allowed_cidrs": ["192.168.10.0/24"],
        "webhook_secret": "router_webhook_secret_32_characters_long",
    }
    monkeypatch.setenv("ATT_CONFIG_JSON", json.dumps(cfg))

    # 1. Router reports device connected on college Wi-Fi (binds IP <-> MAC)
    wh_headers = {"X-Network-Secret": "router_webhook_secret_32_characters_long"}
    assert client.post("/api/network/webhook", json={"event": "connected"}).status_code == 403
    r_conn = client.post(
        "/api/network/webhook",
        headers=wh_headers,
        json={"event": "connected", "ip": "192.168.10.77", "mac": "aa-bb-cc-dd-ee-01"},
    )
    assert r_conn.status_code == 200

    # 2. Staff scans arrival from 192.168.10.77 -> automatically binds MAC
    scan = client.post(
        "/api/scan",
        json={"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": 10},
        environ_base={"REMOTE_ADDR": "192.168.10.77"},
    )
    assert scan.status_code == 200
    ptok = scan.get_json()["presence_token"]

    # 3. Heartbeat inside 150m on Wi-Fi -> in_zone
    hb_ok = client.post(
        "/api/presence/heartbeat",
        json={"presence_token": ptok, "lat": 27.1870, "lon": 31.1837, "acc": 12},
        environ_base={"REMOTE_ADDR": "192.168.10.77"},
    )
    assert hb_ok.status_code == 200
    assert hb_ok.get_json()["status"] == "in_zone"

    # 4. Heartbeat outside 150m -> out_of_zone violation!
    hb_out = client.post(
        "/api/presence/heartbeat",
        json={"presence_token": ptok, "lat": 27.1900, "lon": 31.1837, "acc": 12},
        environ_base={"REMOTE_ADDR": "192.168.10.77"},
    )
    assert hb_out.status_code == 200
    assert hb_out.get_json()["status"] == "out_of_zone"
    assert hb_out.get_json()["in_zone"] is False

    # 5. Heartbeat from mobile data IP -> wrong_network violation!
    hb_net = client.post(
        "/api/presence/heartbeat",
        json={"presence_token": ptok, "lat": 27.1869, "lon": 31.1837, "acc": 12},
        environ_base={"REMOTE_ADDR": "41.33.10.20"},
    )
    assert hb_net.status_code == 200
    assert hb_net.get_json()["status"] == "wrong_network"

    # 6. Router webhook reports MAC disconnected (even with locked screen!) -> disconnected
    r_disc = client.post(
        "/api/network/webhook",
        headers=wh_headers,
        json={"event": "disconnected", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.10.77"},
    )
    assert r_disc.status_code == 200
    assert r_disc.get_json()["matched"] == 1

    # 7. Admin dashboard sees live_zone = disconnected + recorded alerts
    client.post("/api/admin/login", json={"user": "boss", "password": "AdminPass#123"})
    dash = client.get("/api/admin/data").get_json()
    u1_sum = next(s for s in dash["summary"] if s["id"] == "u1")
    assert u1_sum["live_zone"]["status"] == "disconnected"
    assert u1_sum["live_zone"]["mac"] == "AA:BB:CC:DD:EE:01"
    alert_types = {a["alert_type"] for a in dash["alerts"]}
    assert {"out_of_zone", "wrong_network", "disconnected"}.issubset(alert_types)

    # 8. Router reports device reconnected -> status returns to in_zone and logs returned
    r_back = client.post(
        "/api/network/webhook",
        headers=wh_headers,
        json={"event": "connected", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.10.77"},
    )
    assert r_back.status_code == 200
    dash2 = client.get("/api/admin/data").get_json()
    u1_sum2 = next(s for s in dash2["summary"] if s["id"] == "u1")
    assert u1_sum2["live_zone"]["status"] == "in_zone"
    assert any(a["alert_type"] == "returned" for a in dash2["alerts"])


def test_vercel_serverless_defaults(client, env_setup, monkeypatch):
    import storage

    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("ATT_DB_PATH", raising=False)
    monkeypatch.delenv("ATT_STATE", raising=False)
    assert storage._db_path() == "/tmp/attendance.db"

    # Re-point test DB to tmp_path while keeping VERCEL=1 to verify X-Forwarded-For Wi-Fi check
    monkeypatch.setenv("ATT_DB_PATH", str(env_setup["db_file"]))
    cfg = dict(env_setup["config"])
    cfg["wifi"] = {
        "ssid": "FSE-Assiut-WiFi",
        "require_wifi": True,
        "allowed_cidrs": ["41.33.120.5/32"],
    }
    monkeypatch.setenv("ATT_CONFIG_JSON", json.dumps(cfg))

    ok = client.post(
        "/api/scan",
        json={"person": "u1", "pin": "1234", "lat": 27.1869, "lon": 31.1837, "acc": 15},
        headers={"X-Forwarded-For": "41.33.120.5, 10.0.0.1"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )
    assert ok.status_code == 200
    assert ok.get_json()["method"] == "wifi+gps"



