"""Tests for Option 2 (Direct File Upload: CSV/SQLite/JSON) and Option 3 (datasentinel-agent WebSocket Bridge)."""

import base64
import importlib.util
import json
from pathlib import Path
import sqlite3
import threading

from fastapi.testclient import TestClient
import pytest

from datasentinel.api.main import app
from datasentinel.auth import reset_current_user_id, set_current_user_id
from datasentinel.config import get_settings
from datasentinel.db.manager import get_connection_manager


def _load_agent_module():
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "datasentinel_agent.py"
    spec = importlib.util.spec_from_file_location("datasentinel_agent", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_file_upload_csv_json_sqlite_and_user_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)

        alice = client.post(
            "/api/v1/auth/signup",
            json={"name": "Alice", "email": "alice_up@example.com", "password": "password123"},
        ).json()
        bob = client.post(
            "/api/v1/auth/signup",
            json={"name": "Bob", "email": "bob_up@example.com", "password": "password123"},
        ).json()
        alice_hdr = {"Authorization": f"Bearer {alice['token']}"}
        bob_hdr = {"Authorization": f"Bearer {bob['token']}"}

        # 1) CSV upload -> auto-converted to read-only SQLite table
        csv_bytes = b"region,revenue,orders\nNorth,12500.5,40\nSouth,8400.0,25\n"
        up_csv = client.post(
            "/api/v1/connections/upload",
            headers=alice_hdr,
            json={
                "name": "Q4 Store Sales",
                "department": "Retail",
                "filename": "store_sales.csv",
                "content_base64": base64.b64encode(csv_bytes).decode("ascii"),
            },
        )
        assert up_csv.status_code == 200
        csv_data = up_csv.json()
        assert csv_data["connected"] is True
        assert csv_data["dialect"] == "sqlite"
        assert "store_sales" in csv_data["tables"]

        # 2) JSON upload -> registered as semi-structured collection
        json_bytes = json.dumps([
            {"ticket_id": "T1", "priority": "High", "status": "open"},
            {"ticket_id": "T2", "priority": "Low", "status": "closed"},
        ]).encode("utf-8")
        up_json = client.post(
            "/api/v1/connections/upload",
            headers=alice_hdr,
            json={
                "name": "Support Snapshot",
                "department": "Support",
                "filename": "tickets_export.json",
                "content_base64": base64.b64encode(json_bytes).decode("ascii"),
            },
        )
        assert up_json.status_code == 200
        assert up_json.json()["connected"] is True
        assert "tickets_export" in up_json.json()["entities"]

        # 3) SQLite .db upload -> binary SQLite validated & registered
        local_db = tmp_path / "clinic.db"
        with sqlite3.connect(local_db) as conn:
            conn.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, doctor TEXT, fee REAL)")
            conn.execute("INSERT INTO visits VALUES (1, 'Dr. Rao', 120.0)")
            conn.commit()
        up_db = client.post(
            "/api/v1/connections/upload",
            headers=alice_hdr,
            json={
                "name": "Clinic Snapshot",
                "department": "Ops",
                "filename": "clinic.db",
                "content_base64": base64.b64encode(local_db.read_bytes()).decode("ascii"),
            },
        )
        assert up_db.status_code == 200
        assert "visits" in up_db.json()["tables"]

        # Query CSV-derived SQLite source via /api/v1/ask (deterministic fallback)
        ask_resp = client.post(
            "/api/v1/ask",
            headers=alice_hdr,
            json={"question": "Show store_sales revenue in Retail", "department": "Retail"},
        )
        assert ask_resp.status_code == 200
        assert ask_resp.json()["status"] == "executed"
        assert len(ask_resp.json()["rows"]) == 2

        # Strict isolation: Bob sees 0 uploaded sources
        bob_conns = client.get("/api/v1/connections", headers=bob_hdr).json()
        assert bob_conns["structured"]["source_count"] == 0
        assert bob_conns["semi_structured"]["source_count"] == 0
    finally:
        get_settings.cache_clear()


def test_local_bridge_agent_end_to_end_and_readonly_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    get_settings.cache_clear()
    agent_mod = _load_agent_module()

    # Prepare local private SQLite & JSON folder on "client machine"
    private_db = tmp_path / "private_pos.db"
    with sqlite3.connect(private_db) as conn:
        conn.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, store TEXT, total REAL)")
        conn.executemany(
            "INSERT INTO orders VALUES (?, ?, ?)",
            [(1, "Downtown", 450.0), (2, "Airport", 920.0)],
        )
        conn.commit()

    json_dir = tmp_path / "private_json"
    json_dir.mkdir(parents=True, exist_ok=True)
    (json_dir / "leads.json").write_text(
        json.dumps([{"lead": "Acme", "stage": "Won", "value": 3200}]),
        encoding="utf-8",
    )

    local_sources = {
        "pos_1": {
            "key": "pos_1",
            "name": "Private POS DB",
            "department": "Retail",
            "uri": f"sqlite:///{private_db.as_posix()}",
            "source_type": "structured",
            "dialect": "sqlite",
            "kind": "",
        },
        "leads_2": {
            "key": "leads_2",
            "name": "Private CRM JSON",
            "department": "Sales",
            "uri": f"json://{json_dir.as_posix()}",
            "source_type": "semi_structured",
            "dialect": "",
            "kind": "json",
        },
    }

    # Verify agent's own local read-only guard rejects writes even directly
    blocked_write = agent_mod._dispatch_rpc(
        local_sources,
        {"req_id": "r-bad", "source_key": "pos_1", "action": "structured_execute", "payload": {"sql": "DELETE FROM orders"}},
    )
    assert blocked_write["ok"] is False
    assert "Blocked" in blocked_write["error"]

    try:
        client = TestClient(app)

        # Download standalone script endpoint works
        dl = client.get("/api/v1/bridge/agent.py")
        assert dl.status_code == 200
        assert "def _dispatch_rpc" in dl.text

        alice = client.post(
            "/api/v1/auth/signup",
            json={"name": "Alice", "email": "alice_br@example.com", "password": "password123"},
        ).json()
        bob = client.post(
            "/api/v1/auth/signup",
            json={"name": "Bob", "email": "bob_br@example.com", "password": "password123"},
        ).json()
        alice_hdr = {"Authorization": f"Bearer {alice['token']}"}
        bob_hdr = {"Authorization": f"Bearer {bob['token']}"}

        tok_resp = client.post("/api/v1/bridge/token", headers=alice_hdr)
        assert tok_resp.status_code == 200
        bridge_token = tok_resp.json()["token"]
        assert bridge_token

        stop_event = threading.Event()
        registered_event = threading.Event()
        ws_errors: list[Exception] = []

        def _agent_loop() -> None:
            try:
                with client.websocket_connect(f"/api/v1/bridge/ws?token={bridge_token}") as ws:
                    ws.send_json(
                        {
                            "type": "register",
                            "agent_id": "ag-test1",
                            "agent_name": "Office-Laptop",
                            "sources": [
                                {
                                    "key": "pos_1",
                                    "name": "Private POS DB",
                                    "source_type": "structured",
                                    "department": "Retail",
                                    "dialect": "sqlite",
                                    "masked_uri": "private-agent://Office-Laptop/pos_1",
                                },
                                {
                                    "key": "leads_2",
                                    "name": "Private CRM JSON",
                                    "source_type": "semi_structured",
                                    "department": "Sales",
                                    "kind": "json",
                                    "masked_uri": "private-agent://Office-Laptop/leads_2",
                                },
                            ],
                        }
                    )
                    ack = ws.receive_json()
                    assert ack["type"] == "registered"
                    registered_event.set()
                    while not stop_event.is_set():
                        try:
                            msg = ws.receive_json()
                        except Exception:
                            break
                        if msg.get("type") == "rpc":
                            ws.send_json(agent_mod._dispatch_rpc(local_sources, msg))
            except Exception as exc:
                ws_errors.append(exc)

        t = threading.Thread(target=_agent_loop, daemon=True)
        t.start()
        assert registered_event.wait(timeout=5.0)

        try:
            # Verify live agent status & connections (no raw DB path leaked!)
            st = client.get("/api/v1/bridge/status", headers=alice_hdr).json()
            assert st["connected_count"] == 1
            assert st["agents"][0]["agent_name"] == "Office-Laptop"

            alice_conns = client.get("/api/v1/connections", headers=alice_hdr).json()
            assert alice_conns["structured"]["source_count"] == 1
            assert alice_conns["semi_structured"]["source_count"] == 1
            assert "private-agent://" in alice_conns["structured"]["sources"][0]["masked_uri"]
            assert str(private_db) not in json.dumps(alice_conns)

            # Bob cannot see Alice's bridged DBs
            bob_conns = client.get("/api/v1/connections", headers=bob_hdr).json()
            assert bob_conns["structured"]["source_count"] == 0

            # Live schema discovery + query over the bridge
            schema_res = client.get("/api/v1/schema/structured", headers=alice_hdr)
            assert schema_res.status_code == 200
            assert "orders" in schema_res.json()["entities"]

            tok = set_current_user_id(alice["user"]["user_id"])
            try:
                mgr = get_connection_manager()
                cols, rows, _ = mgr.execute_sql("SELECT store, total FROM orders ORDER BY total DESC")
                assert cols == ["store", "total"]
                assert rows[0]["store"] == "Airport"
                assert rows[0]["total"] == 920.0
            finally:
                reset_current_user_id(tok)
        finally:
            stop_event.set()
            t.join(timeout=3.0)

        assert not ws_errors
    finally:
        get_settings.cache_clear()
