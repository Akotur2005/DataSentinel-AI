"""Tests for Business Glossary, Conversational Follow-Up Memory, Shareable Reports, and Semantic Cache."""

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from datasentinel.agents.graph import run_multi_agent_workflow
from datasentinel.agents.memory import get_session_memory
from datasentinel.api.main import app
from datasentinel.db.manager import get_connection_manager


def _make_sales_db(tmp_path: Path, name: str = "sales_feat.db") -> Path:
    db_path = tmp_path / name
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer TEXT, revenue REAL)")
    conn.executemany(
        "INSERT INTO orders (customer, revenue) VALUES (?, ?)",
        [
            ("Acme Corp", 1200.0),
            ("Beacon Ltd", 450.0),
            ("Crest Inc", 980.0),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_business_glossary_crud_api_and_workflow(tmp_path: Path) -> None:
    db_path = _make_sales_db(tmp_path)
    mgr = get_connection_manager()
    mgr.set_structured("Sales DB", f"sqlite:///{db_path.as_posix()}", department="Sales")

    client = TestClient(app)
    created = client.post(
        "/api/v1/glossary",
        json={
            "term": "VIP Customer",
            "definition": "customer with revenue > 500",
            "department": "Sales",
        },
    )
    assert created.status_code == 200
    term_id = created.json()["term_id"]

    listed = client.get("/api/v1/glossary")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1
    assert listed.json()["terms"][0]["term"] == "VIP Customer"

    res = run_multi_agent_workflow("Show VIP Customer orders from Sales DB", target_hint="auto")
    assert res["status"] == "executed"
    assert any(t["term"] == "VIP Customer" for t in res["glossary_terms"])

    deleted = client.delete(f"/api/v1/glossary/{term_id}")
    assert deleted.status_code == 200
    assert deleted.json()["removed"] is True


def test_conversational_followup_memory_and_reset_api(tmp_path: Path) -> None:
    sales_path = _make_sales_db(tmp_path, "sales_mem.db")
    fin_path = tmp_path / "fin_mem.db"
    conn = sqlite3.connect(fin_path)
    conn.execute("CREATE TABLE loans (id INTEGER PRIMARY KEY, borrower TEXT, amount REAL)")
    conn.execute("INSERT INTO loans (borrower, amount) VALUES ('Delta', 5000.0)")
    conn.commit()
    conn.close()

    mgr = get_connection_manager()
    s_src = mgr.set_structured("Sales DB", f"sqlite:///{sales_path.as_posix()}", department="Sales")
    mgr.set_structured("Finance DB", f"sqlite:///{fin_path.as_posix()}", department="Finance")

    sid = "sess-followup-test"
    get_session_memory().clear_session(sid)

    t1 = run_multi_agent_workflow("Show orders in Sales DB", target_hint="auto", session_id=sid)
    assert t1["status"] == "executed"
    assert t1["followup_used"] is False
    assert t1["memory_turns"] == 1
    assert [s["id"] for s in t1["included_sources"]] == [s_src["id"]]

    t2 = run_multi_agent_workflow("Now show only top 2 of those", target_hint="auto", session_id=sid)
    assert t2["status"] == "executed"
    assert t2["followup_used"] is True
    assert t2["memory_turns"] == 2
    assert [s["id"] for s in t2["included_sources"]] == [s_src["id"]]

    client = TestClient(app)
    hist = client.get(f"/api/v1/sessions/{sid}")
    assert hist.status_code == 200
    assert hist.json()["count"] == 2

    cleared = client.delete(f"/api/v1/sessions/{sid}")
    assert cleared.status_code == 200
    assert cleared.json()["cleared"] is True


def test_shareable_snapshot_links_crud_and_redaction(tmp_path: Path) -> None:
    db_path = _make_sales_db(tmp_path, "sales_share.db")
    mgr = get_connection_manager()
    mgr.set_structured("Sales DB", f"sqlite:///{db_path.as_posix()}", department="Sales")

    client = TestClient(app)
    ask_res = client.post("/api/v1/ask", json={"question": "Show Sales orders", "target": "auto"})
    assert ask_res.status_code == 200
    payload = ask_res.json()
    payload["debug_uri"] = "postgresql://admin:supersecretpw@localhost:5432/prod"

    created = client.post("/api/v1/reports", json={"question": "Show Sales orders", "payload": payload})
    assert created.status_code == 200
    rid = created.json()["report_id"]
    assert created.json()["share_path"] == f"/report/{rid}"

    fetched = client.get(f"/api/v1/reports/{rid}")
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["report_id"] == rid
    assert body["payload"]["status"] == "executed"
    assert "supersecretpw" not in json.dumps(body)

    listed = client.get("/api/v1/reports")
    assert listed.status_code == 200
    assert any(r["report_id"] == rid for r in listed.json()["reports"])
    assert client.get("/api/v1/reports/doesnotexist").status_code == 404


def test_semantic_query_cache_hits_and_executes_live(tmp_path: Path) -> None:
    db_path = _make_sales_db(tmp_path, "sales_cache.db")
    mgr = get_connection_manager()
    mgr.set_structured("Sales DB", f"sqlite:///{db_path.as_posix()}", department="Sales")

    r1 = run_multi_agent_workflow("Show orders in Sales DB", target_hint="auto")
    assert r1["status"] == "executed"
    assert r1["cache_hit"] is False
    initial_count = len(r1["rows"])

    # Mutate live database to verify cache hits execute queries live instead of returning stale rows
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO orders (customer, revenue) VALUES ('Zenith LLC', 777.0)")
    conn.commit()
    conn.close()

    r2 = run_multi_agent_workflow("Show orders in Sales DB", target_hint="auto")
    assert r2["status"] == "executed"
    assert r2["cache_hit"] is True
    assert len(r2["rows"]) == initial_count + 1
    assert any(step["agent"] == "Semantic Cache" for step in r2["agent_trace"])


def test_cloud_vercel_cors_and_auto_seed_demo(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    from datasentinel.api.main import _auto_seed_demo_if_empty, app
    from datasentinel.config import get_settings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    get_settings.cache_clear()
    try:
        _auto_seed_demo_if_empty()
        mgr = get_connection_manager()
        sources = mgr.list_sources()
        assert len(sources) == 6
        assert all(s.department == "Enterprise" for s in sources)

        client = TestClient(app)
        resp = client.options(
            "/api/v1/ask",
            headers={
                "Origin": "https://datasentinel-ai.vercel.app",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == "https://datasentinel-ai.vercel.app"
    finally:
        monkeypatch.delenv("AUTO_SEED_DEMO", raising=False)
        get_settings.cache_clear()
