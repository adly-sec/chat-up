"""Atomic attendance, staff override, audit log, session revocation, and rate-limit storage.

Supports two backends transparently:
1. Upstash Redis REST API (atomic RPUSH lists + INCR/EXPIRE keys) when
   UPSTASH_REDIS_REST_URL / KV_REST_API_URL is configured.
2. SQLite in WAL mode (zero extra dependencies, unlimited history, atomic
   transactions) as the default local/server store, with automatic one-time
   migration from legacy JSON state files.
"""
import json
import logging
import os
import sqlite3
import threading
import time
import urllib.request
import uuid

log = logging.getLogger("att.storage")

HERE = os.path.dirname(os.path.abspath(__file__))
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[str] = set()


def _up_url() -> str | None:
    return os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL")


def _up_token() -> str:
    return os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN") or ""


def is_redis() -> bool:
    return bool(_up_url())


def _redis(cmd: list):
    url = _up_url()
    if not url:
        raise RuntimeError("Redis URL not configured")
    req = urllib.request.Request(
        url.rstrip("/"),
        data=json.dumps(cmd).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + _up_token(),
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if isinstance(body, dict) and body.get("error"):
        raise RuntimeError(f"Redis error: {body['error']}")
    return body.get("result") if isinstance(body, dict) else None


def _db_path() -> str:
    explicit = os.environ.get("ATT_DB_PATH")
    if explicit:
        return explicit
    state = os.environ.get("ATT_STATE")
    if state:
        return state + ".db" if state.endswith(".json") else state
    if os.environ.get("VERCEL"):
        return "/tmp/attendance.db"
    return os.path.join(HERE, "data", "attendance.db")


def _legacy_json_path() -> str | None:
    state = os.environ.get("ATT_STATE", "/tmp/att_log.json")
    return state if state and state.endswith(".json") else None


def _connect() -> sqlite3.Connection:
    path = os.path.abspath(_db_path())
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    if path not in _INITIALIZED_DBS or not os.path.exists(path):
        with _INIT_LOCK:
            if path not in _INITIALIZED_DBS or not os.path.exists(path):
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                _init_schema(conn)
                _INITIALIZED_DBS.add(path)
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS records (
            id TEXT PRIMARY KEY,
            person TEXT NOT NULL,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            ts REAL NOT NULL,
            day TEXT NOT NULL,
            time TEXT NOT NULL,
            dist_m INTEGER,
            acc_m INTEGER,
            emailed INTEGER NOT NULL DEFAULT 0,
            method TEXT NOT NULL DEFAULT 'gps',
            manual INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_records_day ON records(day, ts);
        CREATE INDEX IF NOT EXISTS idx_records_person_day ON records(person, day, ts);

        CREATE TABLE IF NOT EXISTS staff_overrides (
            id TEXT PRIMARY KEY,
            data TEXT NOT NULL,
            deleted INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            day TEXT NOT NULL,
            time TEXT NOT NULL,
            actor TEXT NOT NULL,
            role TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT NOT NULL DEFAULT '',
            details TEXT NOT NULL DEFAULT '',
            ip TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);

        CREATE TABLE IF NOT EXISTS revoked_sessions (
            jti TEXT PRIMARY KEY,
            exp REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS rate_limits (
            bucket TEXT PRIMARY KEY,
            count INTEGER NOT NULL,
            reset_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS presence_state (
            person TEXT NOT NULL,
            day TEXT NOT NULL,
            status TEXT NOT NULL,
            last_seen_ts REAL NOT NULL,
            last_dist_m INTEGER,
            last_acc_m INTEGER,
            last_ip TEXT NOT NULL DEFAULT '',
            mac TEXT NOT NULL DEFAULT '',
            device_id TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'scan',
            violation_count INTEGER NOT NULL DEFAULT 0,
            last_alert_ts REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (person, day)
        );
        CREATE INDEX IF NOT EXISTS idx_presence_day ON presence_state(day);
        CREATE INDEX IF NOT EXISTS idx_presence_mac ON presence_state(mac, day);
        CREATE INDEX IF NOT EXISTS idx_presence_ip ON presence_state(last_ip, day);

        CREATE TABLE IF NOT EXISTS router_leases (
            ip TEXT PRIMARY KEY,
            mac TEXT NOT NULL,
            last_seen_ts REAL NOT NULL,
            connected INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS presence_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            day TEXT NOT NULL,
            time TEXT NOT NULL,
            person TEXT NOT NULL,
            name TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            dist_m INTEGER,
            ip TEXT NOT NULL DEFAULT '',
            mac TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'heartbeat',
            details TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_alerts_day ON presence_alerts(day, ts DESC);
        """
    )
    _maybe_migrate_legacy_json(conn)


def _maybe_migrate_legacy_json(conn: sqlite3.Connection) -> None:
    legacy = _legacy_json_path()
    if not legacy or not os.path.isfile(legacy):
        return
    existing = conn.execute("SELECT COUNT(1) FROM records").fetchone()[0]
    if existing > 0:
        return
    try:
        with open(legacy, encoding="utf-8") as fh:
            rows = json.load(fh)
        if not isinstance(rows, list) or not rows:
            return
        conn.execute("BEGIN IMMEDIATE")
        for row in rows:
            if not isinstance(row, dict) or not row.get("person"):
                continue
            rid = row.get("id") or str(uuid.uuid4())
            conn.execute(
                """
                INSERT OR IGNORE INTO records
                (id, person, name, kind, ts, day, time, dist_m, acc_m, emailed, method, manual, note, actor)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    str(row.get("person", "")),
                    str(row.get("name", "")),
                    str(row.get("kind", "arrival")),
                    float(row.get("ts", 0)),
                    str(row.get("day", "")),
                    str(row.get("time", "")),
                    row.get("dist_m"),
                    row.get("acc_m"),
                    1 if row.get("emailed") else 0,
                    str(row.get("method", "gps")),
                    1 if row.get("manual") else 0,
                    str(row.get("note", "")),
                    str(row.get("actor", "")),
                ),
            )
        conn.execute("COMMIT")
        log.info("Migrated %d legacy JSON records into SQLite", len(rows))
    except Exception as exc:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        log.warning("Legacy JSON migration skipped: %s", type(exc).__name__)


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "person": row["person"],
        "name": row["name"],
        "kind": row["kind"],
        "ts": row["ts"],
        "day": row["day"],
        "time": row["time"],
        "dist_m": row["dist_m"],
        "acc_m": row["acc_m"],
        "emailed": bool(row["emailed"]),
        "method": row["method"],
        "manual": bool(row["manual"]),
        "note": row["note"],
        "actor": row["actor"],
    }


def _redis_load_records() -> list[dict]:
    items = _redis(["LRANGE", "att_log_list", 0, -1]) or []
    if not items:
        legacy = _redis(["GET", "att_log"])
        if legacy:
            try:
                parsed = json.loads(legacy)
                if isinstance(parsed, list):
                    for r in parsed:
                        if isinstance(r, dict):
                            r.setdefault("id", str(uuid.uuid4()))
                            _redis(["RPUSH", "att_log_list", json.dumps(r, ensure_ascii=False)])
                    return parsed
            except Exception:
                pass
        return []
    out = []
    for raw in items:
        try:
            out.append(json.loads(raw))
        except Exception:
            continue
    return out


def list_records(day_filter: str | None = None, limit: int = 2000) -> list[dict]:
    """Return attendance records ordered chronologically."""
    if is_redis():
        rows = _redis_load_records()
        if day_filter and day_filter != "all":
            rows = [r for r in rows if r.get("day") == day_filter]
        return rows[-limit:] if limit else rows

    conn = _connect()
    try:
        if day_filter and day_filter != "all":
            cur = conn.execute(
                "SELECT * FROM records WHERE day = ? ORDER BY ts ASC",
                (day_filter,),
            )
            return [_row_to_dict(r) for r in cur.fetchall()]
        cur = conn.execute(
            "SELECT * FROM (SELECT * FROM records ORDER BY ts DESC LIMIT ?) ORDER BY ts ASC",
            (limit or 10000,),
        )
        return [_row_to_dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def atomic_record_scan(
    *,
    person: str,
    name: str,
    ts: float,
    day_str: str,
    time_str: str,
    dist_m: int | None,
    acc_m: int | None,
    min_gap_seconds: int = 120,
    method: str = "gps",
    manual: bool = False,
    forced_kind: str | None = None,
    note: str = "",
    actor: str = "",
) -> tuple[dict | None, dict | None]:
    """Atomically check min_gap_seconds, determine arrival/departure, and persist record.

    Returns (created_record, None) on success, or (None, last_record) if blocked by min_gap_seconds.
    """
    record_id = str(uuid.uuid4())
    if is_redis():
        rows = _redis_load_records()
        mine = [r for r in rows if r.get("person") == person and r.get("day") == day_str]
        if not manual and mine and (ts - float(mine[-1].get("ts", 0))) < min_gap_seconds:
            return None, mine[-1]
        kind = forced_kind or ("departure" if mine and mine[-1].get("kind") == "arrival" else "arrival")
        record = {
            "id": record_id,
            "person": person,
            "name": name,
            "kind": kind,
            "ts": ts,
            "day": day_str,
            "time": time_str,
            "dist_m": dist_m,
            "acc_m": acc_m,
            "emailed": False,
            "method": method,
            "manual": manual,
            "note": note,
            "actor": actor,
        }
        _redis(["RPUSH", "att_log_list", json.dumps(record, ensure_ascii=False)])
        max_rows = int(os.environ.get("ATT_MAX_ROWS", "50000"))
        if max_rows > 0:
            _redis(["LTRIM", "att_log_list", -max_rows, -1])
        return record, None

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        last_row = conn.execute(
            "SELECT * FROM records WHERE person = ? AND day = ? ORDER BY ts DESC LIMIT 1",
            (person, day_str),
        ).fetchone()
        if not manual and last_row and (ts - float(last_row["ts"])) < min_gap_seconds:
            conn.execute("ROLLBACK")
            return None, _row_to_dict(last_row)
        kind = forced_kind or ("departure" if last_row and last_row["kind"] == "arrival" else "arrival")
        record = {
            "id": record_id,
            "person": person,
            "name": name,
            "kind": kind,
            "ts": ts,
            "day": day_str,
            "time": time_str,
            "dist_m": dist_m,
            "acc_m": acc_m,
            "emailed": False,
            "method": method,
            "manual": manual,
            "note": note,
            "actor": actor,
        }
        conn.execute(
            """
            INSERT INTO records
            (id, person, name, kind, ts, day, time, dist_m, acc_m, emailed, method, manual, note, actor)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["id"],
                record["person"],
                record["name"],
                record["kind"],
                record["ts"],
                record["day"],
                record["time"],
                record["dist_m"],
                record["acc_m"],
                0,
                record["method"],
                1 if record["manual"] else 0,
                record["note"],
                record["actor"],
            ),
        )
        conn.execute("COMMIT")
        return record, None
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def mark_record_emailed(record_id: str, emailed: bool) -> None:
    """Update the emailed flag for a previously persisted record."""
    if not record_id:
        return
    if is_redis():
        try:
            total = int(_redis(["LLEN", "att_log_list"]) or 0)
            start = max(0, total - 100)
            tail = _redis(["LRANGE", "att_log_list", start, -1]) or []
            for offset in range(len(tail) - 1, -1, -1):
                item = json.loads(tail[offset])
                if item.get("id") == record_id:
                    item["emailed"] = bool(emailed)
                    _redis(["LSET", "att_log_list", start + offset, json.dumps(item, ensure_ascii=False)])
                    return
        except Exception as exc:
            log.warning("Redis emailed update failed: %s", type(exc).__name__)
        return

    conn = _connect()
    try:
        conn.execute("UPDATE records SET emailed = ? WHERE id = ?", (1 if emailed else 0, record_id))
    finally:
        conn.close()


# ---------- Staff overrides (admin CRUD without editing env vars) ----------
def get_staff_overrides() -> dict[str, dict]:
    """Return dict mapping person_id -> {'deleted': bool, 'data': dict}."""
    if is_redis():
        raw = _redis(["GET", "att_staff_overrides"])
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    conn = _connect()
    try:
        rows = conn.execute("SELECT id, data, deleted FROM staff_overrides").fetchall()
        out = {}
        for row in rows:
            out[row["id"]] = {"deleted": bool(row["deleted"]), "data": json.loads(row["data"])}
        return out
    finally:
        conn.close()


def upsert_staff_override(pid: str, data: dict) -> None:
    if is_redis():
        overrides = get_staff_overrides()
        overrides[pid] = {"deleted": False, "data": data}
        _redis(["SET", "att_staff_overrides", json.dumps(overrides, ensure_ascii=False)])
        return

    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO staff_overrides (id, data, deleted, updated_at)
            VALUES (?, ?, 0, ?)
            ON CONFLICT(id) DO UPDATE SET data = excluded.data, deleted = 0, updated_at = excluded.updated_at
            """,
            (pid, json.dumps(data, ensure_ascii=False), time.time()),
        )
    finally:
        conn.close()


def delete_staff_override(pid: str) -> None:
    if is_redis():
        overrides = get_staff_overrides()
        overrides[pid] = {"deleted": True, "data": {}}
        _redis(["SET", "att_staff_overrides", json.dumps(overrides, ensure_ascii=False)])
        return

    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO staff_overrides (id, data, deleted, updated_at)
            VALUES (?, '{}', 1, ?)
            ON CONFLICT(id) DO UPDATE SET deleted = 1, updated_at = excluded.updated_at
            """,
            (pid, time.time()),
        )
    finally:
        conn.close()


# ---------- Audit Log ----------
def append_audit(*, ts: float, day_str: str, time_str: str, actor: str, role: str, action: str, target: str = "", details: str = "", ip: str = "") -> None:
    entry = {
        "ts": ts,
        "day": day_str,
        "time": time_str,
        "actor": actor,
        "role": role,
        "action": action,
        "target": target,
        "details": details,
        "ip": ip,
    }
    if is_redis():
        try:
            _redis(["RPUSH", "att_audit_list", json.dumps(entry, ensure_ascii=False)])
            _redis(["LTRIM", "att_audit_list", -2000, -1])
        except Exception as exc:
            log.warning("Audit redis append failed: %s", type(exc).__name__)
        return

    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO audit_log (ts, day, time, actor, role, action, target, details, ip)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, day_str, time_str, actor, role, action, target, details, ip),
        )
    finally:
        conn.close()


def list_audit(limit: int = 100) -> list[dict]:
    if is_redis():
        items = _redis(["LRANGE", "att_audit_list", -limit, -1]) or []
        out = []
        for raw in reversed(items):
            try:
                out.append(json.loads(raw))
            except Exception:
                continue
        return out

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT ts, day, time, actor, role, action, target, details, ip FROM audit_log ORDER BY ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ---------- Session Revocation ----------
def revoke_session(jti: str, exp: float) -> None:
    if not jti:
        return
    ttl = max(60, int(exp - time.time()))
    if is_redis():
        try:
            _redis(["SETEX", f"att_revoked:{jti}", ttl, "1"])
        except Exception:
            pass
        return

    conn = _connect()
    try:
        now = time.time()
        conn.execute("DELETE FROM revoked_sessions WHERE exp < ?", (now,))
        conn.execute("INSERT OR REPLACE INTO revoked_sessions (jti, exp) VALUES (?, ?)", (jti, exp))
    finally:
        conn.close()


def is_session_revoked(jti: str) -> bool:
    if not jti:
        return False
    if is_redis():
        try:
            return bool(_redis(["GET", f"att_revoked:{jti}"]))
        except Exception:
            return False

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT 1 FROM revoked_sessions WHERE jti = ? AND exp >= ?",
            (jti, time.time()),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


# ---------- Rate Limiting (works on both Redis and SQLite) ----------
def rate_limit_count(bucket: str) -> int:
    """Return current failure count for bucket within active window."""
    if is_redis():
        try:
            return int(_redis(["GET", f"att_rl:{bucket}"]) or 0)
        except Exception:
            return 0

    conn = _connect()
    try:
        now = time.time()
        row = conn.execute("SELECT count, reset_at FROM rate_limits WHERE bucket = ?", (bucket,)).fetchone()
        if not row or row["reset_at"] <= now:
            return 0
        return int(row["count"])
    finally:
        conn.close()


def rate_limit_bump(bucket: str, window_seconds: int = 900) -> int:
    """Increment failure count for bucket within window_seconds."""
    if is_redis():
        try:
            k = f"att_rl:{bucket}"
            n = int(_redis(["INCR", k]) or 1)
            if n == 1:
                _redis(["EXPIRE", k, window_seconds])
            return n
        except Exception:
            return 0

    conn = _connect()
    try:
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT count, reset_at FROM rate_limits WHERE bucket = ?", (bucket,)).fetchone()
        if not row or row["reset_at"] <= now:
            new_count = 1
            reset_at = now + window_seconds
        else:
            new_count = int(row["count"]) + 1
            reset_at = row["reset_at"]
        conn.execute(
            "INSERT OR REPLACE INTO rate_limits (bucket, count, reset_at) VALUES (?, ?, ?)",
            (bucket, new_count, reset_at),
        )
        conn.execute("COMMIT")
        return new_count
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return 0
    finally:
        conn.close()


def rate_limit_clear(bucket: str) -> None:
    if is_redis():
        try:
            _redis(["DEL", f"att_rl:{bucket}"])
        except Exception:
            pass
        return

    conn = _connect()
    try:
        conn.execute("DELETE FROM rate_limits WHERE bucket = ?", (bucket,))
    finally:
        conn.close()


# ---------- Live Presence Tracking, Router Leases & Alerts ----------
def upsert_router_lease(ip: str, mac: str, connected: bool, ts: float | None = None) -> None:
    """Record the latest router-observed IP <-> MAC association."""
    if not ip or not mac:
        return
    now = ts if ts is not None else time.time()
    entry = {"ip": ip, "mac": mac, "last_seen_ts": now, "connected": bool(connected)}
    if is_redis():
        try:
            _redis(["HSET", "att_router_leases", ip, json.dumps(entry)])
        except Exception as exc:
            log.warning("Redis lease update failed: %s", type(exc).__name__)
        return

    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO router_leases (ip, mac, last_seen_ts, connected)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(ip) DO UPDATE SET mac = excluded.mac, last_seen_ts = excluded.last_seen_ts, connected = excluded.connected
            """,
            (ip, mac, now, 1 if connected else 0),
        )
    finally:
        conn.close()


def lookup_mac_by_ip(ip: str) -> str:
    """Look up most recent router-reported MAC for an IP address."""
    if not ip:
        return ""
    if is_redis():
        try:
            raw = _redis(["HGET", "att_router_leases", ip])
            if raw:
                return str(json.loads(raw).get("mac", ""))
        except Exception:
            return ""
        return ""

    conn = _connect()
    try:
        row = conn.execute("SELECT mac FROM router_leases WHERE ip = ?", (ip,)).fetchone()
        return row["mac"] if row else ""
    finally:
        conn.close()


def upsert_presence(
    *,
    person: str,
    day_str: str,
    status: str,
    ts: float,
    dist_m: int | None = None,
    acc_m: int | None = None,
    ip: str = "",
    mac: str = "",
    device_id: str = "",
    source: str = "scan",
    increment_violation: bool = False,
    mark_alert_ts: float | None = None,
) -> dict:
    """Update live presence state for (person, day) preserving existing bindings when omitted."""
    if is_redis():
        key = f"att_presence:{day_str}"
        raw = _redis(["HGET", key, person])
        prev = json.loads(raw) if raw else {}
        updated = {
            "person": person,
            "day": day_str,
            "status": status,
            "last_seen_ts": ts,
            "last_dist_m": dist_m if dist_m is not None else prev.get("last_dist_m"),
            "last_acc_m": acc_m if acc_m is not None else prev.get("last_acc_m"),
            "last_ip": ip or prev.get("last_ip", ""),
            "mac": mac or prev.get("mac", ""),
            "device_id": device_id or prev.get("device_id", ""),
            "source": source,
            "violation_count": int(prev.get("violation_count", 0)) + (1 if increment_violation else 0),
            "last_alert_ts": mark_alert_ts if mark_alert_ts is not None else float(prev.get("last_alert_ts", 0)),
        }
        _redis(["HSET", key, person, json.dumps(updated, ensure_ascii=False)])
        _redis(["EXPIRE", key, 86400 * 7])
        return updated

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        prev = conn.execute(
            "SELECT * FROM presence_state WHERE person = ? AND day = ?",
            (person, day_str),
        ).fetchone()
        prev_d = dict(prev) if prev else {}
        updated = {
            "person": person,
            "day": day_str,
            "status": status,
            "last_seen_ts": ts,
            "last_dist_m": dist_m if dist_m is not None else prev_d.get("last_dist_m"),
            "last_acc_m": acc_m if acc_m is not None else prev_d.get("last_acc_m"),
            "last_ip": ip or prev_d.get("last_ip", ""),
            "mac": mac or prev_d.get("mac", ""),
            "device_id": device_id or prev_d.get("device_id", ""),
            "source": source,
            "violation_count": int(prev_d.get("violation_count", 0)) + (1 if increment_violation else 0),
            "last_alert_ts": mark_alert_ts if mark_alert_ts is not None else float(prev_d.get("last_alert_ts", 0)),
        }
        conn.execute(
            """
            INSERT INTO presence_state
            (person, day, status, last_seen_ts, last_dist_m, last_acc_m, last_ip, mac, device_id, source, violation_count, last_alert_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(person, day) DO UPDATE SET
                status = excluded.status,
                last_seen_ts = excluded.last_seen_ts,
                last_dist_m = excluded.last_dist_m,
                last_acc_m = excluded.last_acc_m,
                last_ip = excluded.last_ip,
                mac = excluded.mac,
                device_id = excluded.device_id,
                source = excluded.source,
                violation_count = excluded.violation_count,
                last_alert_ts = excluded.last_alert_ts
            """,
            (
                updated["person"],
                updated["day"],
                updated["status"],
                updated["last_seen_ts"],
                updated["last_dist_m"],
                updated["last_acc_m"],
                updated["last_ip"],
                updated["mac"],
                updated["device_id"],
                updated["source"],
                updated["violation_count"],
                updated["last_alert_ts"],
            ),
        )
        conn.execute("COMMIT")
        return updated
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def get_presence_map(day_str: str) -> dict[str, dict]:
    """Return mapping person_id -> presence dict for a given day."""
    if is_redis():
        try:
            raw_list = _redis(["HGETALL", f"att_presence:{day_str}"]) or []
            out = {}
            for i in range(0, len(raw_list) - 1, 2):
                out[raw_list[i]] = json.loads(raw_list[i + 1])
            return out
        except Exception:
            return {}

    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM presence_state WHERE day = ?", (day_str,)).fetchall()
        return {r["person"]: dict(r) for r in rows}
    finally:
        conn.close()


def find_presence_by_device(day_str: str, *, mac: str = "", ip: str = "") -> dict | None:
    """Find a person's active presence state for day_str by MAC or IP."""
    pmap = get_presence_map(day_str)
    if mac:
        for entry in pmap.values():
            if entry.get("mac") and entry["mac"].upper() == mac.upper():
                return entry
    if ip:
        for entry in pmap.values():
            if entry.get("last_ip") and entry["last_ip"] == ip:
                return entry
    return None


def append_presence_alert(
    *,
    ts: float,
    day_str: str,
    time_str: str,
    person: str,
    name: str,
    alert_type: str,
    dist_m: int | None = None,
    ip: str = "",
    mac: str = "",
    source: str = "heartbeat",
    details: str = "",
) -> dict:
    entry = {
        "ts": ts,
        "day": day_str,
        "time": time_str,
        "person": person,
        "name": name,
        "alert_type": alert_type,
        "dist_m": dist_m,
        "ip": ip,
        "mac": mac,
        "source": source,
        "details": details,
    }
    if is_redis():
        try:
            _redis(["RPUSH", "att_alerts_list", json.dumps(entry, ensure_ascii=False)])
            _redis(["LTRIM", "att_alerts_list", -2000, -1])
        except Exception as exc:
            log.warning("Redis alert append failed: %s", type(exc).__name__)
        return entry

    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO presence_alerts (ts, day, time, person, name, alert_type, dist_m, ip, mac, source, details)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, day_str, time_str, person, name, alert_type, dist_m, ip, mac, source, details),
        )
    finally:
        conn.close()
    return entry


def list_presence_alerts(day_filter: str | None = None, limit: int = 100) -> list[dict]:
    if is_redis():
        items = _redis(["LRANGE", "att_alerts_list", -500, -1]) or []
        out = []
        for raw in reversed(items):
            try:
                row = json.loads(raw)
                if not day_filter or day_filter == "all" or row.get("day") == day_filter:
                    out.append(row)
                if len(out) >= limit:
                    break
            except Exception:
                continue
        return out

    conn = _connect()
    try:
        if day_filter and day_filter != "all":
            rows = conn.execute(
                "SELECT ts, day, time, person, name, alert_type, dist_m, ip, mac, source, details "
                "FROM presence_alerts WHERE day = ? ORDER BY ts DESC LIMIT ?",
                (day_filter, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT ts, day, time, person, name, alert_type, dist_m, ip, mac, source, details "
                "FROM presence_alerts ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()

