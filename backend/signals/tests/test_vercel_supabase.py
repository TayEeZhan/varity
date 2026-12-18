"""Vercel + Supabase hosting: Supabase login (mocked, no network), shared job state, the daily cron route,
and the Postgres lock-down (RLS on, no rights for Supabase's public API roles)."""

import os
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from trendsignal.jobs import load_context
from trendsignal.web import accounts_store as store
from trendsignal.web import auth_api
from trendsignal.web.app import create_app, run_daily_jobs

SUPA = "https://abc.supabase.co"
SESSION = {"access_token": "at", "user": {"id": "uuid-1", "email": "ada@example.com",
                                          "user_metadata": {"full_name": "Ada L", "avatar_url": "https://img/ada.png"}}}


@pytest.fixture
def supa(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("SUPABASE_URL", SUPA + "/")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    for name in ("DATABASE_URL", "PUBLIC_BASE_URL", "REPLIT_DOMAINS", "REPL_ID", "CRON_SECRET", "VERCEL"):
        monkeypatch.delenv(name, raising=False)
    calls = []

    def exchange(code, verifier):
        calls.append((code, verifier))
        return SESSION
    monkeypatch.setattr(auth_api, "supabase_exchange", exchange)
    return calls


@pytest.fixture
def client(settings, supa):
    return TestClient(create_app(load_context(settings)), follow_redirects=False, base_url="http://localhost")


def test_supabase_wins_over_replit_and_needs_the_secret(monkeypatch, supa):
    monkeypatch.setenv("REPL_ID", "repl-123")
    assert auth_api.provider() == "supabase"
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY")
    assert auth_api.provider() == "replit"
    monkeypatch.delenv("SESSION_SECRET")
    assert auth_api.provider() is None


def test_login_redirects_to_supabase_google_with_pkce(client):
    response = client.get("/api/login", params={"returnTo": "/#/cv"})
    assert response.status_code == 302
    url = urlparse(response.headers["location"])
    query = parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == SUPA + "/auth/v1/authorize"
    assert query["provider"] == ["google"] and query["code_challenge_method"] == ["s256"]
    assert query["redirect_to"] == ["http://localhost/api/callback"] and len(query["code_challenge"][0]) == 43
    assert "varity_oidc" in response.cookies


def test_callback_signs_in_and_moves_the_anonymous_profile(client, supa):
    from tests.test_accounts import anonymous_profile

    token = anonymous_profile(client)
    client.post("/api/login/prepare", headers={"X-Profile-Token": token})
    client.get("/api/login", params={"returnTo": "/#/cv"})
    response = client.get("/api/callback", params={"code": "the-code"})
    assert response.status_code == 302 and response.headers["location"] == "/#/cv"
    assert supa[0][0] == "the-code" and len(supa[0][1]) > 40  # our verifier went with the code
    me = client.get("/api/me").json()["data"]
    assert me["signedIn"] and me["user"] == {"email": "ada@example.com", "name": "Ada L", "imageUrl": "https://img/ada.png"}
    assert me["hasProfile"]  # the anonymous profile now belongs to the account


def test_callback_without_the_flow_cookie_or_code_fails(client, supa):
    assert client.get("/api/callback", params={"code": "c"}).headers["location"].endswith("login=failed")
    client.get("/api/login")
    assert client.get("/api/callback").headers["location"].endswith("login=failed")
    assert supa == []  # nothing was sent to Supabase


@pytest.mark.parametrize("session", [{"access_token": "at"}, {"user": {"email": "x@example.com"}}, None])
def test_session_without_a_user_id_fails(client, monkeypatch, session):
    monkeypatch.setattr(auth_api, "supabase_exchange", lambda code, verifier: session)
    client.get("/api/login")
    assert client.get("/api/callback", params={"code": "c"}).headers["location"].endswith("login=failed")
    assert not client.get("/api/me").json()["data"]["signedIn"]


def test_failed_exchange_fails_and_logout_stays_local(client, monkeypatch):
    def boom(code, verifier):
        raise RuntimeError("400 from Supabase")
    monkeypatch.setattr(auth_api, "supabase_exchange", boom)
    client.get("/api/login")
    assert client.get("/api/callback", params={"code": "c"}).headers["location"].endswith("login=failed")
    assert client.get("/api/logout").headers["location"] == "/"


def test_job_claim_gap_and_stale_run(settings, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert store.claim_job(settings, "j", 600, 1000.0)
    assert not store.claim_job(settings, "j", 600, 1001.0)          # running
    store.finish_job(settings, "j", 1002.0, None, "2026-12-01T00:00:00Z")
    assert not store.claim_job(settings, "j", 600, 1300.0)          # finished, but under the gap
    assert store.claim_job(settings, "j", 600, 1700.0)              # gap passed
    assert store.job_state(settings, "j", 1701.0)["running"]
    assert store.job_state(settings, "j", 1701.0)["fetched_at"] == "2026-12-01T00:00:00Z"  # kept from the last good run
    assert not store.job_state(settings, "j", 1700.0 + store.JOB_STALE_SECONDS + 1)["running"]
    assert store.claim_job(settings, "j", 600, 1700.0 + store.JOB_STALE_SECONDS + 1)  # a crashed run expires


def test_cron_route_needs_the_secret(client, monkeypatch):
    assert client.get("/api/cron/daily").status_code == 404
    monkeypatch.setenv("CRON_SECRET", "s" * 20)
    assert client.get("/api/cron/daily").status_code == 401
    assert client.get("/api/cron/daily", headers={"Authorization": "Bearer wrong"}).status_code == 401
    from engine import scheduled
    monkeypatch.setattr(scheduled, "run", lambda: {"ok": True, "snapshot_id": "20261218T000000Z", "store": "local"})
    body = client.get("/api/cron/daily", headers={"Authorization": "Bearer " + "s" * 20}).json()
    assert body["success"] and body["data"]["forecast_refresh"]["ok"] and body["data"]["retention"]["ok"]
    assert "keepalive" not in body["data"]  # no DATABASE_URL here


def test_daily_jobs_report_a_failed_refresh(settings, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    report = run_daily_jobs(load_context(settings), refresh=lambda: {"ok": False, "error": "HN down"})
    assert report["retention"]["ok"] and report["forecast_refresh"] == {"ok": False, "error": "RuntimeError"}


PG = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL for a real Postgres run")
def test_postgres_tables_are_closed_to_supabase_api_roles(settings, monkeypatch):
    import psycopg

    with psycopg.connect(PG, autocommit=True) as conn:
        for role in ("anon", "authenticated"):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(f"CREATE ROLE {role} NOLOGIN")
            conn.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {role}")  # what Supabase's defaults give
    monkeypatch.setenv("DATABASE_URL", PG)
    store._ready.clear()
    store._pg.update(conn=None, url=None)
    store.put_profile_json(settings, "u:lock", "{}", "t")  # first use runs the DDL and the lock-down
    with psycopg.connect(PG, autocommit=True) as conn:
        for table in store.TABLE_NAMES:
            assert conn.execute("SELECT relrowsecurity FROM pg_class WHERE relname = %s", (table,)).fetchone() == (True,)
            for role in ("anon", "authenticated"):
                assert conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)).fetchone() == (False,)
    assert store.claim_job(None, "pg", 600, 1.0) and not store.claim_job(None, "pg", 600, 2.0)
    store._run(None, "DELETE FROM job_state WHERE name = 'pg'")
    store.delete_profile_row(settings, "u:lock")


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL for a real Postgres run")
def test_postgres_reconnects_after_the_connection_drops(settings, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", PG)
    store._run(settings, "SELECT 1", fetch=True)
    store._pg["conn"].close()  # as when the pooler or a paused project drops it
    assert store._run(settings, "SELECT 1", fetch=True) == (1,)


def test_deleting_an_account_also_deletes_the_supabase_auth_user(settings, monkeypatch):
    import httpx
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SUPABASE_URL", SUPA)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_test")
    calls = []

    def fake_delete(url, headers, timeout):
        calls.append((url, headers["apikey"]))
        return httpx.Response(200)
    monkeypatch.setattr(httpx, "delete", fake_delete)
    store.upsert_user(settings, "uuid-1", "a@example.com", "A", None, "2024-01-01T00:00:00Z")
    store.delete_user(settings, "uuid-1")
    assert calls == [(SUPA + "/auth/v1/admin/users/uuid-1", "sb_secret_test")]
    assert store.get_user(settings, "uuid-1") is None
    monkeypatch.setattr(httpx, "delete", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    store.upsert_user(settings, "uuid-2", None, None, None, "2024-01-01T00:00:00Z")
    store.delete_user(settings, "uuid-2")  # Supabase down: the local delete still happens
    assert store.get_user(settings, "uuid-2") is None
