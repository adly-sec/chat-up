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
import time
import urllib.request
import uuid

log = logging.getLogger("att.storage")

HERE = os.path.dirname(os.path.abspath(__file__))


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
    return os.path.join(HERE, "data", "attendance.db")


def _legacy_json_path() -> str | None:
    state = os.environ.get("ATT_STATE", "/tmp/att_log.json")
    return state if state and state.endswith(".json") else None


def _connect() -> sqlite3.Connection:
    path = _db_path()
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=10000")
    _init_schema(conn)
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
