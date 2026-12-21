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


def test_gmail_otp_signup_and_passwordless_login(monkeypatch: pytest.MonkeyPatch) -> None:
    import re
    import smtplib

    sent_messages: list[dict] = []

    class _FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            self.host = host
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self) -> None:
            pass

        def starttls(self) -> None:
            pass

        def login(self, user: str, password: str) -> None:
            self.logged_in = (user, password)

        def send_message(self, msg) -> None:
            sent_messages.append({"from": msg["From"], "to": msg["To"], "subject": msg["Subject"]})

    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    monkeypatch.setenv("REQUIRE_EMAIL_OTP", "true")
    monkeypatch.setenv("SMTP_USER", "aryankotur69@gmail.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.setenv("SMTP_FROM_EMAIL", "aryankotur69@gmail.com")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        cfg = client.get("/api/v1/auth/config").json()
        assert cfg["email_otp_enabled"] is True
        assert cfg["email_otp_required"] is True
        assert cfg["sender"] == "ary***@gmail.com"

        # Signup without code fails when OTP is required
        no_code = client.post(
            "/api/v1/auth/signup",
            json={"name": "Sam", "email": "sam@example.com", "password": "password-sam"},
        )
        assert no_code.status_code == 400

        # Request 6-digit code from Gmail SMTP
        sc = client.post(
            "/api/v1/auth/send-code",
            json={"email": "sam@example.com", "purpose": "signup"},
        )
        assert sc.status_code == 200
        assert len(sent_messages) == 1
        assert "aryankotur69@gmail.com" in sent_messages[0]["from"]
        m = re.search(r"(\d{6})", sent_messages[0]["subject"])
        assert m is not None
        signup_code = m.group(1)

        # Wrong code fails
        bad_code = client.post(
            "/api/v1/auth/signup",
            json={"name": "Sam", "email": "sam@example.com", "password": "password-sam", "code": "000000"},
        )
        assert bad_code.status_code == 400

        # Valid code succeeds
        ok_signup = client.post(
            "/api/v1/auth/signup",
            json={"name": "Sam", "email": "sam@example.com", "password": "password-sam", "code": signup_code},
        )
        assert ok_signup.status_code == 200
        assert ok_signup.json()["user"]["email"] == "sam@example.com"

        # Passwordless login via 6-digit Gmail code
        lc = client.post(
            "/api/v1/auth/send-code",
            json={"email": "sam@example.com", "purpose": "login"},
        )
        assert lc.status_code == 200
        login_code = re.search(r"(\d{6})", sent_messages[-1]["subject"]).group(1)
        verified = client.post(
            "/api/v1/auth/verify-code",
            json={"email": "sam@example.com", "code": login_code},
        )
        assert verified.status_code == 200
        assert verified.json()["token"]
        # Re-using the same consumed code is rejected
        reused = client.post(
            "/api/v1/auth/verify-code",
            json={"email": "sam@example.com", "code": login_code},
        )
        assert reused.status_code == 401
    finally:
        for k in ("REQUIRE_EMAIL_OTP", "SMTP_USER", "SMTP_APP_PASSWORD", "SMTP_FROM_EMAIL"):
            monkeypatch.delenv(k, raising=False)
        get_settings.cache_clear()


def test_https_email_webhook_on_render(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    captured: list[dict] = []

    class _FakeResp:
        status_code = 200
        text = '{"ok":true}'

        def raise_for_status(self) -> None:
            pass

    def _fake_post(url: str, json: dict, **kwargs):
        captured.append({"url": url, "json": json, **kwargs})
        return _FakeResp()

    monkeypatch.setattr(httpx, "post", _fake_post)
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setenv("SMTP_USER", "aryankotur69@gmail.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "blocked-on-render-free")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        # On Render Free without HTTPS email webhook/Brevo, SMTP-only does not block signup
        cfg_no_https = client.get("/api/v1/auth/config").json()
        assert cfg_no_https["email_otp_enabled"] is False
        assert cfg_no_https["email_otp_required"] is False

        # Once EMAIL_WEBHOOK_URL is set, HTTPS OTP activates automatically on Render
        monkeypatch.setenv("EMAIL_WEBHOOK_URL", "https://script.google.com/macros/s/demo/exec")
        monkeypatch.setenv("EMAIL_WEBHOOK_SECRET", "top-secret")
        get_settings.cache_clear()

        cfg_https = client.get("/api/v1/auth/config").json()
        assert cfg_https["email_otp_enabled"] is True
        assert cfg_https["email_otp_required"] is True

        res = client.post(
            "/api/v1/auth/send-code",
            json={"email": "koturaryan@gmail.com", "purpose": "signup"},
        )
        assert res.status_code == 200
        assert len(captured) == 1
        assert captured[0]["url"] == "https://script.google.com/macros/s/demo/exec"
        assert captured[0]["follow_redirects"] is True
        assert captured[0]["json"]["to"] == "koturaryan@gmail.com"
        assert captured[0]["json"]["secret"] == "top-secret"
    finally:
        for k in ("RENDER", "SMTP_USER", "SMTP_APP_PASSWORD", "EMAIL_WEBHOOK_URL", "EMAIL_WEBHOOK_SECRET"):
            monkeypatch.delenv(k, raising=False)
        get_settings.cache_clear()
