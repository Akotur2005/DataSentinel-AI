"""Production security hardening tests: SSRF blocking, login rate limiting, auth gates, share expiry/revoke, and planted-error check."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import socket
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from datasentinel.agents.graph import run_multi_agent_workflow
from datasentinel.agents.trust import verify_answer_evidence
from datasentinel.api.main import app
from datasentinel.config import get_settings
from datasentinel.db.audit import _connect
from datasentinel.db.manager import get_connection_manager
from datasentinel.db.net_security import validate_public_https_url
from datasentinel.db.semi_structured import test_semi_structured_connection as check_semi_structured_connection
from datasentinel.db.structured import test_structured_connection as check_structured_connection


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/data.json",
        "https://127.0.0.1/secret.db",
        "https://10.0.0.5/internal.json",
        "https://172.16.0.12/admin",
        "https://192.168.1.1/router.json",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/local",
        "https://[::ffff:127.0.0.1]/mapped",
        "https://localhost/db.sqlite",
        "https://internal.service.local/data.json",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://user:pass@example.com/data.json",
    ],
)
def test_ssrf_blocks_http_and_private_internal_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_public_https_url(bad_url)

    s_chk = check_structured_connection(bad_url)
    assert s_chk["connected"] is False

    m_chk = check_semi_structured_connection(bad_url)
    assert m_chk["connected"] is False


def test_ssrf_blocks_dns_resolving_to_private_and_redirects_to_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    # DNS resolution returning loopback IP must be rejected
    monkeypatch.setattr(
        "datasentinel.db.net_security.socket.getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))],
    )
    with pytest.raises(ValueError, match="Blocked private/internal resolved IP"):
        validate_public_https_url("https://rebind.attacker.example/data.db")

    # Initial host resolves publicly, but 302 Location redirects to localhost -> must block!
    def _dns(host: str, port: int, **kw):
        if host == "public.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr("datasentinel.db.net_security.socket.getaddrinfo", _dns)

    class _RedirectJsonResp:
        status_code = 302
        headers = {"location": "https://127.0.0.1:8000/internal"}

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _RedirectJsonResp())
    json_chk = check_semi_structured_connection("https://public.example.com/redirect.json")
    assert json_chk["connected"] is False
    assert "Blocked" in (json_chk["error"] or "")

    @contextmanager
    def _redirect_stream(*a, **kw):
        class _R:
            status_code = 302
            headers = {"location": "https://169.254.169.254/latest/meta-data/"}

        yield _R()

    monkeypatch.setattr(httpx, "stream", _redirect_stream)
    sql_chk = check_structured_connection("https://public.example.com/redirect.sqlite")
    assert sql_chk["connected"] is False
    assert "Blocked" in (sql_chk["error"] or "")


def test_login_rate_limiting_and_all_endpoints_require_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)

        # Every sensitive endpoint must reject unauthenticated calls when REQUIRE_AUTH=true
        protected_calls = [
            ("GET", "/api/v1/connections"),
            ("POST", "/api/v1/ask"),
            ("GET", "/api/v1/logs"),
            ("GET", "/api/v1/metrics"),
            ("GET", "/api/v1/eval/history"),
            ("POST", "/api/v1/eval/run"),
            ("GET", "/api/v1/llm"),
            ("POST", "/api/v1/llm"),
            ("GET", "/api/v1/glossary"),
            ("GET", "/api/v1/reports"),
            ("POST", "/api/v1/reports"),
            ("POST", "/api/v1/bridge/token"),
            ("GET", "/api/v1/bridge/status"),
        ]
        for method, path in protected_calls:
            resp = client.request(method, path, json={})
            assert resp.status_code == 401, f"{method} {path} unexpectedly returned {resp.status_code}"

        # Create user then trigger login brute-force rate limit (8 failures -> 9th is 429)
        signup = client.post(
            "/api/v1/auth/signup",
            json={"name": "SecUser", "email": "sec@example.com", "password": "correct-password"},
        )
        assert signup.status_code == 200

        for _ in range(8):
            bad = client.post(
                "/api/v1/auth/login",
                json={"email": "sec@example.com", "password": "wrong-password"},
            )
            assert bad.status_code == 401

        blocked = client.post(
            "/api/v1/auth/login",
            json={"email": "sec@example.com", "password": "correct-password"},
        )
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
    finally:
        get_settings.cache_clear()


def test_shared_report_entropy_expiry_and_owner_revoke(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        alice = client.post(
            "/api/v1/auth/signup",
            json={"name": "Alice", "email": "alice_shr@example.com", "password": "password123"},
        ).json()
        bob = client.post(
            "/api/v1/auth/signup",
            json={"name": "Bob", "email": "bob_shr@example.com", "password": "password123"},
        ).json()
        alice_hdr = {"Authorization": f"Bearer {alice['token']}"}
        bob_hdr = {"Authorization": f"Bearer {bob['token']}"}

        created = client.post(
            "/api/v1/reports",
            headers=alice_hdr,
            json={"question": "Q4 Sales", "payload": {"answer": "Total $1,200", "status": "executed"}, "ttl_days": 7},
        )
        assert created.status_code == 200
        cdata = created.json()
        rid = cdata["report_id"]
        assert len(rid) >= 20  # >= 144-bit token entropy
        assert cdata["expires_at"]

        # Public read succeeds while active
        pub = client.get(f"/api/v1/reports/{rid}")
        assert pub.status_code == 200

        # Bob cannot revoke Alice's report
        bob_del = client.delete(f"/api/v1/reports/{rid}", headers=bob_hdr)
        assert bob_del.status_code == 404
        assert client.get(f"/api/v1/reports/{rid}").status_code == 200

        # Alice can revoke -> subsequent reads return 404
        alice_del = client.delete(f"/api/v1/reports/{rid}", headers=alice_hdr)
        assert alice_del.status_code == 200
        assert client.get(f"/api/v1/reports/{rid}").status_code == 404

        # Expiry enforcement: expired snapshot returns 404
        created2 = client.post(
            "/api/v1/reports",
            headers=alice_hdr,
            json={"question": "Old Report", "payload": {"answer": "Ok", "status": "executed"}},
        ).json()
        rid2 = created2["report_id"]
        past_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with _connect() as conn:
            conn.execute("UPDATE shared_reports SET expires_at = ? WHERE report_id = ?", (past_iso, rid2))
            conn.commit()
        assert client.get(f"/api/v1/reports/{rid2}").status_code == 404
    finally:
        get_settings.cache_clear()


def test_planted_error_trust_verifier_catches_fabricated_numbers(tmp_path: Path) -> None:
    db_file = tmp_path / "planted_sales.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE sales (region TEXT, revenue REAL)")
        conn.executemany(
            "INSERT INTO sales VALUES (?, ?)",
            [("North", 1200.0), ("South", 800.0)],
        )
        conn.commit()

    mgr = get_connection_manager()
    mgr.set_structured("Planted Sales DB", f"sqlite:///{db_file.as_posix()}", department="Sales")

    real_res = run_multi_agent_workflow("Show sales revenue by region", target_hint="auto")
    assert real_res["status"] == "executed"
    assert real_res["trust_report"]["trust_score_pct"] == 100.0

    # Plant fabricated numbers against the real retrieved rows
    db_results = {
        s["source_id"]: {
            "source_id": s["source_id"],
            "source_type": s["source_type"],
            "display_name": s["display_name"],
            "sql": s["sql"],
            "rows": s["rows"],
        }
        for s in real_res["source_results"]
    }
    planted_answer = (
        "- Planted Sales DB: Total regional revenue is $2,000.\n"
        "- Planted Sales DB: East region surged by 88.4% reaching $9,999,999."
    )
    flagged = verify_answer_evidence(planted_answer, db_results, real_res["analytics_summary"])
    assert flagged["status"] == "flagged"
    assert flagged["flagged_count"] >= 1
    assert flagged["trust_score_pct"] < 100.0
