"""Phase 1 plug-and-play tests for Structured and Semi-Structured connectors."""

import json
import sqlite3
from pathlib import Path

from datasentinel.db.manager import ConnectionManager


def _create_sample_sqlite(db_path: Path) -> str:
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE inventory (item_id INTEGER PRIMARY KEY, category TEXT, stock INTEGER, unit_cost REAL)"
    )
    conn.executemany(
        "INSERT INTO inventory (category, stock, unit_cost) VALUES (?, ?, ?)",
        [
            ("Sensors", 42, 29.5),
            ("Gateways", 15, 180.0),
            ("Cables", 120, 9.0),
        ],
    )
    conn.commit()
    conn.close()
    return f"sqlite:///{db_path.as_posix()}"


def _create_sample_json_dir(json_dir: Path) -> str:
    json_dir.mkdir(parents=True, exist_ok=True)
    events = [
        {"event_id": "E1", "severity": "warning", "payload": {"node": "edge-01", "temp_c": 71}},
        {"event_id": "E2", "severity": "info", "payload": {"node": "edge-02", "temp_c": 44}},
    ]
    (json_dir / "telemetry_events.json").write_text(json.dumps(events), encoding="utf-8")
    return f"json://{json_dir.as_posix()}"


def test_connection_manager_starts_unconnected_when_no_uris_configured() -> None:
    manager = ConnectionManager()
    summary_struct = manager.structured_summary()
    summary_semi = manager.semi_structured_summary()
    assert summary_struct["connected"] is False
    assert summary_struct["status"] == "not_connected"
    assert summary_semi["connected"] is False
    assert summary_semi["status"] == "not_connected"


def test_plug_and_play_structured_and_semi_structured(tmp_path: Path) -> None:
    manager = ConnectionManager()

    sql_uri = _create_sample_sqlite(tmp_path / "custom_warehouse.db")
    struct_res = manager.set_structured("Custom Warehouse SQL", sql_uri)
    assert struct_res["connected"] is True
    assert "inventory" in struct_res["tables"]

    schema = manager.structured_schema()
    assert "inventory" in schema["entities"]
    preview = manager.preview_structured("inventory", limit=5)
    assert len(preview) == 3

    semi_uri = _create_sample_json_dir(tmp_path / "semi_data")
    semi_res = manager.set_semi_structured("Custom Telemetry JSON", semi_uri)
    assert semi_res["connected"] is True
    assert "telemetry_events" in semi_res["entities"]

    semi_schema = manager.semi_structured_schema()
    assert "telemetry_events" in semi_schema["entities"]
    docs = manager.preview_semi_structured("telemetry_events", limit=5)
    assert len(docs) == 2

    # Simulate backend restart / reload with a fresh ConnectionManager instance
    reloaded = ConnectionManager()
    conns = reloaded.describe_connections()
    assert conns["structured"]["source_count"] == 1
    assert conns["semi_structured"]["source_count"] == 1
    assert conns["structured"]["sources"][0]["name"] == "Custom Warehouse SQL"


def test_resolve_container_uri_rewrites_localhost_only_in_container(monkeypatch) -> None:
    from datasentinel.config import resolve_container_uri

    monkeypatch.setenv("DOCKER_CONTAINER", "1")
    assert (
        resolve_container_uri("mongodb://user:p%40ss@localhost:27017/sales")
        == "mongodb://user:p%40ss@host.docker.internal:27017/sales"
    )
    assert (
        resolve_container_uri("postgresql+psycopg://postgres:secret@127.0.0.1:5432/vec")
        == "postgresql+psycopg://postgres:secret@host.docker.internal:5432/vec"
    )
    assert resolve_container_uri("mysql://relational.fel.cvut.cz:3306/sales") == "mysql://relational.fel.cvut.cz:3306/sales"
    assert resolve_container_uri("sqlite:///data/test.db") == "sqlite:///data/test.db"
    assert resolve_container_uri("json://C:/tmp/semi") == "json://C:/tmp/semi"

    monkeypatch.delenv("DOCKER_CONTAINER", raising=False)
    monkeypatch.setattr("datasentinel.config.os.path.exists", lambda _p: False)
    assert resolve_container_uri("mongodb://localhost:27017/sales") == "mongodb://localhost:27017/sales"


def test_https_json_semi_structured_source(monkeypatch) -> None:
    import socket
    import httpx
    from datasentinel.db.semi_structured import (
        execute_readonly_semi_structured,
        get_semi_structured_schema,
        preview_semi_structured_entity,
        test_semi_structured_connection,
    )

    monkeypatch.setattr(
        "datasentinel.db.net_security.socket.getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    class _FakeResp:
        def raise_for_status(self) -> None:
            pass

        def json(self):
            return {
                "products": [
                    {"id": 1, "title": "Laptop", "category": "electronics", "price": 1200.0},
                    {"id": 2, "title": "Desk", "category": "furniture", "price": 450.0},
                    {"id": 3, "title": "Chair", "category": "furniture", "price": 250.0},
                ],
                "total": 3,
            }

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _FakeResp())
    url = "https://example.com/products"

    chk = test_semi_structured_connection(url)
    assert chk["connected"] is True
    assert chk["kind"] == "json"
    assert chk["entities"] == ["products"]

    schema = get_semi_structured_schema(url)
    assert "products" in schema["entities"]

    rows_preview = preview_semi_structured_entity(url, "products", limit=2)
    assert len(rows_preview) == 2

    agg_rows, _ = execute_readonly_semi_structured(
        url,
        {
            "collection": "products",
            "operation": "aggregate",
            "pipeline": [
                {"$group": {"_id": "$category", "total_price": {"$sum": "$price"}}},
                {"$sort": {"total_price": -1}},
            ],
        },
    )
    assert agg_rows[0]["_id"] == "electronics"
    assert agg_rows[0]["total_price"] == 1200.0


def test_https_remote_sqlite_structured_source(tmp_path: Path, monkeypatch) -> None:
    from contextlib import contextmanager
    import socket
    import httpx
    from datasentinel.db.structured import (
        detect_dialect,
        execute_readonly_sql,
        get_structured_schema,
        mask_uri,
        preview_structured_entity,
        test_structured_connection,
    )

    monkeypatch.setattr(
        "datasentinel.db.net_security.socket.getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    sample_db = tmp_path / "remote_retail.db"
    _create_sample_sqlite(sample_db)
    db_bytes = sample_db.read_bytes()

    cache_root = tmp_path / "tmp_cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("datasentinel.db.structured.tempfile.gettempdir", lambda: str(cache_root))

    requested_urls: list[str] = []

    @contextmanager
    def _fake_stream(method: str, url: str, **kwargs):
        requested_urls.append(url)
        payload = db_bytes if "retail.sqlite" in url else b"<html>not sqlite</html>"

        class _Resp:
            def raise_for_status(self) -> None:
                pass

            def iter_bytes(self, chunk_size: int = 65536):
                for i in range(0, len(payload), chunk_size):
                    yield payload[i : i + chunk_size]

        yield _Resp()

    monkeypatch.setattr(httpx, "stream", _fake_stream)

    github_blob_url = "https://github.com/acme/demo/blob/main/retail.sqlite"
    assert detect_dialect(github_blob_url) == "sqlite"
    assert mask_uri(github_blob_url) == github_blob_url
    assert requested_urls == []

    chk = test_structured_connection(github_blob_url)
    assert chk["connected"] is True
    assert chk["dialect"] == "sqlite"
    assert chk["tables"] == ["inventory"]
    assert requested_urls == ["https://raw.githubusercontent.com/acme/demo/main/retail.sqlite"]

    schema = get_structured_schema(github_blob_url)
    assert "inventory" in schema["entities"]

    preview = preview_structured_entity(github_blob_url, "inventory", limit=2)
    assert len(preview) == 2

    cols, rows, _elapsed = execute_readonly_sql(
        github_blob_url,
        "SELECT category, stock FROM inventory ORDER BY stock DESC",
    )
    assert cols == ["category", "stock"]
    assert rows[0]["category"] == "Cables"
    assert rows[0]["stock"] == 120
    # Cached locally on second/subsequent reads without re-downloading
    assert len(requested_urls) == 1

    bad_chk = test_structured_connection("https://example.com/not_a_db.html")
    assert bad_chk["connected"] is False
    assert "valid SQLite" in (bad_chk["error"] or "")
