"""Tests for Email/Password Sign-Up, Sign-In, REQUIRE_AUTH enforcement, and strict per-user isolation."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from datasentinel.api.main import app
from datasentinel.config import get_settings


def _make_db(tmp_path: Path, filename: str, table: str, rows: list[tuple[str, float]]) -> Path:
    db_path = tmp_path / filename
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, label TEXT, amount REAL)")
        for idx, (lbl, amt) in enumerate(rows, start=1):
            conn.execute(f"INSERT INTO {table} VALUES (?, ?, ?)", (idx, lbl, amt))
        conn.commit()
    return db_path


def test_signup_login_and_require_auth_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)

        # Public health check remains accessible; workspace APIs require auth
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/connections").status_code == 401
        assert client.post("/api/v1/ask", json={"question": "Show status"}).status_code == 401

        # Sign up
        s_resp = client.post(
            "/api/v1/auth/signup",
            json={"name": "Alice", "email": "alice@example.com", "password": "secret-password-1"},
        )
        assert s_resp.status_code == 200
        s_data = s_resp.json()
        assert s_data["token"]
        assert s_data["user"]["email"] == "alice@example.com"
        assert s_data["user"]["name"] == "Alice"

        # Duplicate email rejected
        dup = client.post(
            "/api/v1/auth/signup",
            json={"name": "Alice 2", "email": "alice@example.com", "password": "secret-password-2"},
        )
        assert dup.status_code == 400

        # Invalid password rejected
        bad_login = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@example.com", "password": "wrong-password"},
        )
        assert bad_login.status_code == 401

        # Valid login + /auth/me check
        l_resp = client.post(
            "/api/v1/auth/login",
            json={"email": "alice@example.com", "password": "secret-password-1"},
        )
        assert l_resp.status_code == 200
        token = l_resp.json()["token"]

        me_resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me_resp.status_code == 200
        assert me_resp.json()["user"]["email"] == "alice@example.com"

        # Tampered token rejected
        bad_me = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer invalid.token"})
        assert bad_me.status_code == 401
    finally:
        monkeypatch.delenv("REQUIRE_AUTH", raising=False)
        get_settings.cache_clear()


def test_per_user_isolation_across_sources_glossary_logs_and_reports(tmp_path: Path) -> None:
    client = TestClient(app)

    tok_a = client.post(
        "/api/v1/auth/signup",
        json={"name": "User A", "email": "usera@example.com", "password": "password-a"},
    ).json()["token"]
    tok_b = client.post(
        "/api/v1/auth/signup",
        json={"name": "User B", "email": "userb@example.com", "password": "password-b"},
    ).json()["token"]

    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    db_a = _make_db(tmp_path, "user_a_fin.db", "expenses", [("Cloud", 4200.0), ("Ads", 1800.0)])
    db_b = _make_db(tmp_path, "user_b_hr.db", "bonuses", [("Engineering", 9500.0), ("Support", 3100.0)])

    # User A & User B both add a primary SQL source (ensuring no PK collision on sql-1)
    conn_a = client.post(
        "/api/v1/connections/structured",
        headers=hdr_a,
        json={"name": "Alpha Finance", "uri": f"sqlite:///{db_a.as_posix()}", "department": "Finance"},
    )
    conn_b = client.post(
        "/api/v1/connections/structured",
        headers=hdr_b,
        json={"name": "Beta HR", "uri": f"sqlite:///{db_b.as_posix()}", "department": "HR"},
    )
    assert conn_a.status_code == 200
    assert conn_b.status_code == 200

    # Each user sees only their own sources
    list_a = client.get("/api/v1/connections", headers=hdr_a).json()["all_sources"]
    list_b = client.get("/api/v1/connections", headers=hdr_b).json()["all_sources"]
    assert [s["name"] for s in list_a] == ["Alpha Finance"]
    assert [s["name"] for s in list_b] == ["Beta HR"]

    # Glossary rules are isolated per user
    client.post(
        "/api/v1/glossary",
        headers=hdr_a,
        json={"term": "High Spend", "definition": "amount > 3000", "department": "Finance"},
    )
    assert len(client.get("/api/v1/glossary", headers=hdr_a).json()["terms"]) == 1
    assert len(client.get("/api/v1/glossary", headers=hdr_b).json()["terms"]) == 0

    # Queries and audit logs are strictly isolated per user
    ask_a = client.post(
        "/api/v1/ask",
        headers=hdr_a,
        json={"question": "Show expenses across all sources", "target": "auto"},
    ).json()
    assert ask_a["status"] == "executed"
    assert [s["source_name"] for s in ask_a["source_results"]] == ["Alpha Finance"]

    logs_a = client.get("/api/v1/logs", headers=hdr_a).json()["logs"]
    logs_b = client.get("/api/v1/logs", headers=hdr_b).json()["logs"]
    assert len(logs_a) >= 1
    assert len(logs_b) == 0

    # Shared report link remains publicly readable via ID while /reports list stays scoped
    rep_res = client.post(
        "/api/v1/reports",
        headers=hdr_a,
        json={"question": "Show expenses", "payload": ask_a},
    ).json()
    assert client.get(f"/api/v1/reports/{rep_res['report_id']}").status_code == 200
    assert len(client.get("/api/v1/reports", headers=hdr_a).json()["reports"]) == 1
    assert len(client.get("/api/v1/reports", headers=hdr_b).json()["reports"]) == 0


def test_audit_pg_uri_postgres_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    import psycopg
    from datasentinel.db import audit

    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row

    class _FakePgCur:
        def __init__(self, cur: sqlite3.Cursor, row_override: dict | None = None) -> None:
            self._cur = cur
            self._override = row_override
            self.rowcount = cur.rowcount

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def fetchone(self):
            if self._override is not None:
                return self._override
            r = self._cur.fetchone()
            return dict(r) if r is not None else None

        def fetchall(self):
            return [dict(r) for r in self._cur.fetchall()]

        def executemany(self, sql_str: str, seq):
            self._cur.executemany(sql_str.replace("%s", "?"), seq)

    class _FakePgConn:
        def __init__(self, sq_conn: sqlite3.Connection) -> None:
            self._sq = sq_conn

        def execute(self, sql_str: str, params=()):
            s = (
                sql_str.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
                .replace("DOUBLE PRECISION", "REAL")
                .replace("%s", "?")
            )
            returning_col = None
            for col in ("run_id", "term_id"):
                suffix = f" RETURNING {col}"
                if s.endswith(suffix):
                    s = s[: -len(suffix)]
                    returning_col = col
            cur = self._sq.execute(s, params)
            override = {returning_col: cur.lastrowid} if returning_col else None
            return _FakePgCur(cur, row_override=override)

        def cursor(self):
            return _FakePgCur(self._sq.cursor())

        def commit(self) -> None:
            self._sq.commit()

        def close(self) -> None:
            pass

    monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: _FakePgConn(mem))
    monkeypatch.setenv("AUDIT_PG_URI", "postgres://user:pass@ep-demo.neon.tech/neondb?sslmode=require")
    get_settings.cache_clear()
    audit._PG_INIT_DONE.clear()
    try:
        u = audit.create_user("persist@example.com", "Persist User", "scrypt$00$00")
        assert u["email"] == "persist@example.com"
        fetched = audit.get_user_by_email("persist@example.com")
        assert fetched is not None and fetched["user_id"] == u["user_id"]

        audit.replace_saved_sources(
            [{"id": "sql-1", "source_type": "structured", "name": "Cloud SQL", "uri": "sqlite:///a.db"}],
            user_id=u["user_id"],
        )
        loaded = audit.load_saved_sources(user_id=u["user_id"])
        assert len(loaded) == 1 and loaded[0]["name"] == "Cloud SQL"

        term = audit.add_glossary_term("VIP", "spend > 1000", "Sales")
        assert term["term_id"] >= 1
    finally:
        monkeypatch.setenv("AUDIT_PG_URI", "")
        get_settings.cache_clear()
        audit._PG_INIT_DONE.clear()
        mem.close()
