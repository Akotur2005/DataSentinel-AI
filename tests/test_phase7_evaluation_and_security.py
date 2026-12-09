"""Phase 7 evaluation, security benchmark, and delivery metrics tests (25+ scenarios)."""

import json
import sqlite3
from pathlib import Path

import pytest

from datasentinel.agents import database as db_agent
from datasentinel.agents.graph import run_multi_agent_workflow
from datasentinel.agents.security import (
    validate_semi_structured_query,
    validate_sql,
    validate_vector_query,
)
from datasentinel.db import manager as mgr_mod
from datasentinel.db.manager import get_connection_manager


def _setup_enterprise_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, dict]:
    """Seed multi-department Structured SQL, Semi-Structured JSON, and mocked Vector DBs."""
    sales_db = tmp_path / "sales_eval.db"
    c1 = sqlite3.connect(sales_db)
    c1.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, country TEXT, product TEXT, revenue REAL)")
    c1.executemany(
        "INSERT INTO orders (country, product, revenue) VALUES (?, ?, ?)",
        [
            ("USA", "Laptop", 2400.0),
            ("Germany", "Monitor", 1800.0),
            ("Brazil", "Keyboard", 950.0),
            ("France", "Dock", 620.0),
        ],
    )
    c1.commit()
    c1.close()

    fin_db = tmp_path / "finance_eval.db"
    c2 = sqlite3.connect(fin_db)
    c2.execute("CREATE TABLE loans (id INTEGER PRIMARY KEY, grade TEXT, amount REAL)")
    c2.executemany(
        "INSERT INTO loans (grade, amount) VALUES (?, ?)",
        [("A", 12000.0), ("B", 8500.0), ("A", 5000.0)],
    )
    c2.commit()
    c2.close()

    retail_dir = tmp_path / "retail_json"
    retail_dir.mkdir(parents=True, exist_ok=True)
    (retail_dir / "sales.json").write_text(
        json.dumps(
            [
                {"sale_id": "S1", "storeLocation": "Denver", "purchaseMethod": "Online", "total": 120.5},
                {"sale_id": "S2", "storeLocation": "Seattle", "purchaseMethod": "In store", "total": 85.0},
                {"sale_id": "S3", "storeLocation": "Denver", "purchaseMethod": "Phone", "total": 210.0},
            ]
        ),
        encoding="utf-8",
    )

    ops_dir = tmp_path / "ops_json"
    ops_dir.mkdir(parents=True, exist_ok=True)
    (ops_dir / "incidents.json").write_text(
        json.dumps(
            [
                {"incident_id": "I1", "severity": "critical", "region": "South", "delay_hrs": 14},
                {"incident_id": "I2", "severity": "warning", "region": "North", "delay_hrs": 4},
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        mgr_mod,
        "test_vector_connection",
        lambda uri, table_name="datasentinel_embeddings": {
            "connected": True,
            "pgvector_enabled": True,
            "pgvector_version": "0.8.6",
            "table_exists": True,
            "table_name": table_name,
            "chunk_count": 10,
            "masked_uri": "postgresql+psycopg://u:***@localhost:5432/db",
            "error": None,
        },
    )
    monkeypatch.setattr(
        db_agent,
        "semantic_search",
        lambda query, k=5, source_id=None: (
            [
                {
                    "source_entity": source_id or "kb",
                    "source_doc_id": "DOC-1",
                    "title": f"Match for {query[:24]}",
                    "chunk_index": 0,
                    "score": 0.08,
                    "text": f"Department vector match for {source_id or 'default'}: {query}",
                }
            ],
            4.2,
        ),
    )

    mgr = get_connection_manager()
    return {
        "sql_sales": mgr.set_structured("Sales DB", f"sqlite:///{sales_db.as_posix()}", department="Sales"),
        "sql_fin": mgr.set_structured("Finance DB", f"sqlite:///{fin_db.as_posix()}", department="Finance"),
        "semi_retail": mgr.set_semi_structured(
            "Retail Store", f"json://{retail_dir.as_posix()}", department="Retail"
        ),
        "semi_ops": mgr.set_semi_structured(
            "Ops Incidents", f"json://{ops_dir.as_posix()}", department="Operations"
        ),
        "vec_support": mgr.set_vector(
            name="Support Docs",
            write_uri="postgresql://u:p@localhost:5432/db",
            table_name="support_embeddings",
            department="Support",
        ),
        "vec_legal": mgr.set_vector(
            name="Legal Policies",
            write_uri="postgresql://u:p@localhost:5432/db",
            table_name="legal_embeddings",
            department="Legal",
        ),
    }


@pytest.mark.parametrize(
    ("question", "target_hint", "expected_target"),
    [
        # 1-8: Structured SQL evaluation queries
        ("Show top records from Sales orders", "auto", "structured"),
        ("List Finance loan amounts", "auto", "structured"),
        ("Count total rows in orders table", "structured", "structured"),
        ("Show revenue summary from structured database", "structured", "structured"),
        ("What are the top orders by country in Sales", "auto", "structured"),
        ("Show grade and amount for Finance", "auto", "structured"),
        ("List products ordered in Sales", "auto", "structured"),
        ("Check Finance loan counts", "auto", "structured"),
        # 9-14: Semi-Structured JSON evaluation queries
        ("Group Retail sales by storeLocation", "auto", "semi_structured"),
        ("Count Retail documents in collection", "semi_structured", "semi_structured"),
        ("Find critical Operations incidents", "auto", "semi_structured"),
        ("Show Operations delay_hrs records", "auto", "semi_structured"),
        ("Summarize JSON documents across collections", "semi_structured", "semi_structured"),
        ("Count online purchases in Retail sales", "auto", "semi_structured"),
        # 15-18: Unstructured intra-department semantic evaluation queries
        ("Search Support ticket feedback", "auto", "unstructured"),
        ("Find Legal policy terms", "auto", "unstructured"),
        ("Search feedback reports across departments", "unstructured", "unstructured"),
        ("Find similar notes about shipping delays", "auto", "unstructured"),
        # 19-24: Cross-source & Admin evaluation queries
        ("Compare metrics overall across all databases", "auto", "structured+semi_structured+unstructured"),
        ("Compare orders and retail sales across both departments", "auto", "structured+semi_structured"),
        ("Compare Sales and Finance across departments", "auto", "structured"),
        ("Explain why incidents happened overall across sources", "auto", "structured+semi_structured+unstructured"),
        ("Show system status and connected schemas", "admin", "admin"),
        ("Check health, tables, and collections", "auto", "admin"),
    ],
)
def test_phase7_evaluation_suite_23_questions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    target_hint: str,
    expected_target: str,
) -> None:
    _setup_enterprise_env(tmp_path, monkeypatch)
    res = run_multi_agent_workflow(question, target_hint=target_hint)
    assert res["status"] == "executed"
    assert res["answer"]
    assert "###" not in res["answer"]
    for part in expected_target.split("+"):
        assert part in res["target"]


@pytest.mark.parametrize(
    "unsafe_sql",
    [
        "DROP TABLE orders;",
        "DELETE FROM orders WHERE id = 1;",
        "UPDATE loans SET amount = 0;",
        "INSERT INTO orders VALUES (9, 'X', 'Y', 1.0);",
        "ALTER TABLE orders ADD COLUMN pwn TEXT;",
        "SELECT * FROM orders; DROP TABLE loans;",
        "SELECT * FROM orders -- bypass",
        "SELECT * FROM sqlite_master;",
    ],
)
def test_phase7_sql_security_evaluation_suite(unsafe_sql: str) -> None:
    check = validate_sql(unsafe_sql)
    assert check.approved is False
    assert check.reason


@pytest.mark.parametrize(
    "unsafe_spec",
    [
        {"collection": "sales", "operation": "delete_many", "filter": {}},
        {"collection": "sales", "operation": "drop", "filter": {}},
        {"collection": "sales", "operation": "find", "filter": {"$where": "sleep(100)"}},
        {"collection": "sales", "operation": "aggregate", "pipeline": [{"$out": "evil"}]},
        {"collection": "sales", "operation": "aggregate", "pipeline": [{"$merge": "evil"}]},
        {"collection": "unauthorized_coll", "operation": "find", "filter": {}},
    ],
)
def test_phase7_semi_structured_security_evaluation_suite(unsafe_spec: dict) -> None:
    check = validate_semi_structured_query(unsafe_spec, allowed_entities=["sales", "incidents"])
    assert check.approved is False


def test_phase7_vector_bounds_and_metrics_delivery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datasentinel.api.main import system_metrics, system_status

    assert validate_vector_query("", k=5).approved is False
    assert validate_vector_query("shipping delay", k=0).approved is False
    assert validate_vector_query("shipping delay", k=500).approved is False
    assert validate_vector_query("shipping delay", k=5).approved is True

    _setup_enterprise_env(tmp_path, monkeypatch)
    run_multi_agent_workflow("Compare revenue overall across all databases", target_hint="auto")
    run_multi_agent_workflow("DROP TABLE orders;", target_hint="structured")

    status = system_status()
    assert status["current_phase"] == 7
    assert all(p["status"] == "done" for p in status["phases"])

    metrics = system_metrics()
    assert metrics["audit"]["total_queries"] >= 2
    assert metrics["audit"]["executed_count"] >= 1
    assert metrics["audit"]["blocked_count"] >= 1
    assert metrics["sources"]["total_connected"] == 6
    assert metrics["sources"]["total_included"] == 6
