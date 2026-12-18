"""Profiles and users. Postgres when DATABASE_URL is set (Supabase), else the SQLite file.

owner_key is "t:"+sha256(browser token) for anonymous use or "u:"+sub for a signed-in account.
The old SQLite table `profiles(token_hash, ...)` is read as a fallback and copied over on first read.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from trendsignal.config import Settings
from trendsignal.db import connect

TABLES = (
    "CREATE TABLE IF NOT EXISTS owner_profiles (owner_key TEXT PRIMARY KEY, profile_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS users (sub TEXT PRIMARY KEY, email TEXT, display_name TEXT, image_url TEXT, "
    "created_at TEXT NOT NULL, last_login_at TEXT NOT NULL)",
    # The cleaned CV (contacts already [email]/[phone]), kept apart so profile responses never carry it.
    "CREATE TABLE IF NOT EXISTS owner_cvs (owner_key TEXT PRIMARY KEY, cv_text TEXT NOT NULL, updated_at TEXT NOT NULL)",
    # The CV builder: the accepted draft (CvDraft + facts the user added) and the user's saved CV notes.
    "CREATE TABLE IF NOT EXISTS owner_cv_drafts (owner_key TEXT PRIMARY KEY, draft_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS owner_cv_notes (owner_key TEXT PRIMARY KEY, notes_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
    # Project and cert stations (proof/): boarded projects, reviews with jury votes, certs.
    "CREATE TABLE IF NOT EXISTS owner_proof (owner_key TEXT PRIMARY KEY, proof_json TEXT NOT NULL, updated_at TEXT NOT NULL)",
    # One running review per project, shared by every server copy. A lock older than REVIEW_LOCK_SECONDS is stale.
    "CREATE TABLE IF NOT EXISTS proof_review_locks (owner_key TEXT NOT NULL, project_id TEXT NOT NULL, "
    "started_at DOUBLE PRECISION NOT NULL, PRIMARY KEY (owner_key, project_id))",
    # Shared state of a background job (the manual data refresh), so every server copy sees it.
    "CREATE TABLE IF NOT EXISTS job_state (name TEXT PRIMARY KEY, running INTEGER NOT NULL DEFAULT 0, "
    "started_at DOUBLE PRECISION, finished_at DOUBLE PRECISION, error TEXT, fetched_at TEXT)",
)
TABLE_NAMES = ("owner_profiles", "users", "owner_cvs", "owner_cv_drafts", "owner_cv_notes", "owner_proof",
               "proof_review_locks", "job_state")
# Supabase serves every table in the public schema through its Data API to the anon and authenticated roles.
# This app reads the tables only through DATABASE_URL (the table owner, which RLS does not limit), so RLS goes on
# with no policies and those two roles lose every privilege. Plain Postgres has no such roles: the IF skips them.
PG_LOCKDOWN = (
    "DO $$ DECLARE t text; r text; BEGIN "
    "FOREACH t IN ARRAY ARRAY['" + "','".join(TABLE_NAMES) + "'] LOOP "
    "EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t); "
    "FOREACH r IN ARRAY ARRAY['anon','authenticated'] LOOP "
    "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN EXECUTE format('REVOKE ALL ON %I FROM %I', t, r); END IF; "
    "END LOOP; END LOOP; END $$"
)
REVIEW_LOCK_SECONDS = 600
# Owner-keyed text tables that go with the profile: deleted and moved with it. (table, column)
OWNED = (("owner_cvs", "cv_text"), ("owner_cv_drafts", "draft_json"), ("owner_cv_notes", "notes_json"),
         ("owner_proof", "proof_json"))
_ready: set[str] = set()


def token_owner(token: str | None) -> str | None:
    if not token or len(token) > 100:
        return None
    return "t:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def database_url() -> str | None:
    return os.environ.get("DATABASE_URL") or None


def to_postgres(sql: str) -> str:
    """The SQL below is written with ? placeholders; psycopg wants %s."""
    return sql.replace("?", "%s")


_pg: dict = {"conn": None, "url": None}
_pg_lock = threading.Lock()


def _pg_connect(url: str):
    """One connection per server process, reused. autocommit: each statement is its own transaction, as before.

    prepare_threshold=None: the Supabase transaction pooler (port 6543) does not support prepared statements."""
    import psycopg

    conn = psycopg.connect(url, autocommit=True, prepare_threshold=None, connect_timeout=10)
    if url not in _ready:
        for ddl in TABLES:
            conn.execute(ddl)
        conn.execute(PG_LOCKDOWN)
        _ready.add(url)
    return conn


def _pg_run(url: str, sql: str, params: tuple, fetch: bool):
    import psycopg

    with _pg_lock:
        for attempt in (1, 2):
            conn = _pg["conn"]
            if conn is None or conn.closed or _pg["url"] != url:
                conn = _pg_connect(url)
                _pg.update(conn=conn, url=url)
            try:
                cur = conn.execute(to_postgres(sql), params)
                return cur.fetchone() if fetch else cur.rowcount
            except psycopg.OperationalError:
                # The pooler or a pause closed the connection: open a new one once. Only a broken
                # connection is retried, so a statement never runs twice.
                broken = conn.closed or conn.broken
                _pg["conn"] = None
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                if attempt == 2 or not broken:
                    raise
    raise AssertionError("unreachable")


def _run(settings: Settings, sql: str, params: tuple = (), *, fetch: bool = False):
    """Run one statement; returns the first row (or None) when fetch, else the affected row count."""
    url = database_url()
    if url:
        return _pg_run(url, sql, params, fetch)
    with connect(settings.db_path) as conn:
        for ddl in TABLES:
            conn.execute(ddl)
        cur = conn.execute(sql, params)
        return cur.fetchone() if fetch else cur.rowcount


def _legacy_json(settings: Settings, owner_key: str) -> str | None:
    if database_url() or not owner_key.startswith("t:"):
        return None
    try:
        row = _run(settings, "SELECT profile_json FROM profiles WHERE token_hash = ?", (owner_key[2:],), fetch=True)
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def get_profile_json(settings: Settings, owner_key: str) -> str | None:
    row = _run(settings, "SELECT profile_json FROM owner_profiles WHERE owner_key = ?", (owner_key,), fetch=True)
    if row:
        return row[0]
    return _legacy_json(settings, owner_key)


def put_profile_json(settings: Settings, owner_key: str, profile_json: str, updated_at: str) -> None:
    _run(settings, "INSERT INTO owner_profiles (owner_key, profile_json, updated_at) VALUES (?, ?, ?) "
         "ON CONFLICT(owner_key) DO UPDATE SET profile_json = excluded.profile_json, updated_at = excluded.updated_at",
         (owner_key, profile_json, updated_at))


def _get_owned(settings: Settings, table: str, column: str, owner_key: str) -> str | None:
    row = _run(settings, f"SELECT {column} FROM {table} WHERE owner_key = ?", (owner_key,), fetch=True)
    return row[0] if row else None


def _put_owned(settings: Settings, table: str, column: str, owner_key: str, value: str, updated_at: str) -> None:
    _run(settings, f"INSERT INTO {table} (owner_key, {column}, updated_at) VALUES (?, ?, ?) "
         f"ON CONFLICT(owner_key) DO UPDATE SET {column} = excluded.{column}, updated_at = excluded.updated_at",
         (owner_key, value, updated_at))


def get_cv_text(settings: Settings, owner_key: str) -> str | None:
    return _get_owned(settings, "owner_cvs", "cv_text", owner_key)


def put_cv_text(settings: Settings, owner_key: str, cv_text: str, updated_at: str) -> None:
    _put_owned(settings, "owner_cvs", "cv_text", owner_key, cv_text, updated_at)


def get_cv_draft(settings: Settings, owner_key: str) -> str | None:
    return _get_owned(settings, "owner_cv_drafts", "draft_json", owner_key)


def put_cv_draft(settings: Settings, owner_key: str, draft_json: str, updated_at: str) -> None:
    _put_owned(settings, "owner_cv_drafts", "draft_json", owner_key, draft_json, updated_at)


def get_cv_notes(settings: Settings, owner_key: str) -> str | None:
    return _get_owned(settings, "owner_cv_notes", "notes_json", owner_key)


def put_cv_notes(settings: Settings, owner_key: str, notes_json: str, updated_at: str) -> None:
    _put_owned(settings, "owner_cv_notes", "notes_json", owner_key, notes_json, updated_at)


def get_proof(settings: Settings, owner_key: str) -> str | None:
    return _get_owned(settings, "owner_proof", "proof_json", owner_key)


def put_proof(settings: Settings, owner_key: str, proof_json: str, updated_at: str) -> None:
    _put_owned(settings, "owner_proof", "proof_json", owner_key, proof_json, updated_at)


def acquire_review(settings: Settings, owner_key: str, project_id: str, now: float) -> bool:
    """Take the review lock in one statement: true only for the caller that inserted the row."""
    _run(settings, "DELETE FROM proof_review_locks WHERE owner_key = ? AND project_id = ? AND started_at < ?",
         (owner_key, project_id, now - REVIEW_LOCK_SECONDS))
    return _run(settings, "INSERT INTO proof_review_locks (owner_key, project_id, started_at) VALUES (?, ?, ?) "
                "ON CONFLICT (owner_key, project_id) DO NOTHING", (owner_key, project_id, now)) == 1


def release_review(settings: Settings, owner_key: str, project_id: str) -> None:
    _run(settings, "DELETE FROM proof_review_locks WHERE owner_key = ? AND project_id = ?", (owner_key, project_id))


def review_running(settings: Settings, owner_key: str, project_id: str, now: float) -> bool:
    row = _run(settings, "SELECT started_at FROM proof_review_locks WHERE owner_key = ? AND project_id = ?",
               (owner_key, project_id), fetch=True)
    return bool(row) and row[0] >= now - REVIEW_LOCK_SECONDS


def delete_profile_row(settings: Settings, owner_key: str) -> bool:
    for table, _ in OWNED:
        _run(settings, f"DELETE FROM {table} WHERE owner_key = ?", (owner_key,))
    deleted = _run(settings, "DELETE FROM owner_profiles WHERE owner_key = ?", (owner_key,)) > 0
    if not database_url() and owner_key.startswith("t:"):
        try:
            deleted |= _run(settings, "DELETE FROM profiles WHERE token_hash = ?", (owner_key[2:],)) > 0
        except sqlite3.OperationalError:
            pass
    return deleted


def move_profile(settings: Settings, src: str, dst: str) -> bool:
    """Give the anonymous profile to an account. Never overwrites: false when dst has one or src has none."""
    if get_profile_json(settings, dst) is not None:
        return False
    row = _run(settings, "SELECT profile_json, updated_at FROM owner_profiles WHERE owner_key = ?", (src,), fetch=True)
    if row is None:
        legacy = _legacy_json(settings, src)
        row = (legacy, "") if legacy else None
    if row is None:
        return False
    put_profile_json(settings, dst, row[0], row[1])
    for table, column in OWNED:
        value = _get_owned(settings, table, column, src)
        if value is not None:
            _put_owned(settings, table, column, dst, value, row[1])
    delete_profile_row(settings, src)
    return True


def upsert_user(settings: Settings, sub: str, email: str | None, name: str | None, image: str | None, now: str) -> None:
    _run(settings, "INSERT INTO users (sub, email, display_name, image_url, created_at, last_login_at) VALUES (?, ?, ?, ?, ?, ?) "
         "ON CONFLICT(sub) DO UPDATE SET email = excluded.email, display_name = excluded.display_name, "
         "image_url = excluded.image_url, last_login_at = excluded.last_login_at",
         (sub, email, name, image, now, now))


def get_user(settings: Settings, sub: str) -> dict | None:
    row = _run(settings, "SELECT email, display_name, image_url FROM users WHERE sub = ?", (sub,), fetch=True)
    return {"email": row[0], "name": row[1], "imageUrl": row[2]} if row else None


def delete_auth_user(sub: str) -> bool | None:
    """Delete Supabase Auth's own record of the user (auth.users), so PDPA deletion covers it too.

    Needs SUPABASE_URL and SUPABASE_SECRET_KEY (server side). None when not set up; else True when gone.
    A user Supabase does not know (404) counts as gone. Never raises: the local delete must still happen."""
    url, key = os.environ.get("SUPABASE_URL", "").rstrip("/"), os.environ.get("SUPABASE_SECRET_KEY", "")
    if not (url and key):
        return None
    import httpx
    from urllib.parse import quote

    try:
        response = httpx.delete(f"{url}/auth/v1/admin/users/{quote(sub, safe='')}", timeout=10,
                                headers={"apikey": key, "Authorization": f"Bearer {key}"})
        return response.status_code in (200, 204, 404)
    except httpx.HTTPError:
        return False


def delete_user(settings: Settings, sub: str) -> None:
    delete_auth_user(sub)
    _run(settings, "DELETE FROM users WHERE sub = ?", (sub,))
    delete_profile_row(settings, "u:" + sub)


RETENTION_DAYS = 365


def delete_stale_users(settings: Settings, now: datetime | None = None) -> int:
    """PDPA retention: delete accounts (and their profiles) with no login for 365 days. Returns how many."""
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=RETENTION_DAYS)).replace(microsecond=0)
    cutoff_iso = cutoff.isoformat().replace("+00:00", "Z")  # same format as last_login_at, so text order is time order
    count = 0
    while row := _run(settings, "SELECT sub FROM users WHERE last_login_at < ? LIMIT 1", (cutoff_iso,), fetch=True):
        delete_user(settings, row[0])
        count += 1
    return count


# ---- shared job state (the manual data refresh). Wall-clock seconds, so every server copy agrees.

JOB_STALE_SECONDS = 900  # a "running" row older than this is treated as a crashed run


def claim_job(settings: Settings, name: str, gap_seconds: float, now: float) -> bool:
    """Start the job in one statement: true only when no run is going and the last start is gap_seconds old."""
    return _run(settings, "INSERT INTO job_state (name, running, started_at, finished_at, error) VALUES (?, 1, ?, NULL, NULL) "
                "ON CONFLICT (name) DO UPDATE SET running = 1, started_at = excluded.started_at, finished_at = NULL, "
                "error = NULL WHERE job_state.started_at IS NULL OR (job_state.started_at < ? "
                "AND (job_state.running = 0 OR job_state.started_at < ?))",
                (name, now, now - gap_seconds, now - JOB_STALE_SECONDS)) == 1


def finish_job(settings: Settings, name: str, now: float, error: str | None, fetched_at: str | None) -> None:
    _run(settings, "UPDATE job_state SET running = 0, finished_at = ?, error = ?, "
         "fetched_at = COALESCE(?, fetched_at) WHERE name = ?", (now, error, fetched_at, name))


def job_state(settings: Settings, name: str, now: float) -> dict:
    """running, started_at, error, fetched_at. A stale "running" row reads as not running."""
    row = _run(settings, "SELECT running, started_at, error, fetched_at FROM job_state WHERE name = ?", (name,), fetch=True)
    if not row:
        return {"running": False, "started_at": None, "error": None, "fetched_at": None}
    running = bool(row[0]) and row[1] is not None and row[1] >= now - JOB_STALE_SECONDS
    return {"running": running, "started_at": row[1], "error": row[2], "fetched_at": row[3]}
