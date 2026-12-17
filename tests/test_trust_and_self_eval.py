"""Tests for Evidence & Trust Layer and Self-Evaluating Agent (regression tracker & API)."""

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from datasentinel.agents.graph import run_multi_agent_workflow
from datasentinel.agents.trust import verify_answer_evidence
from datasentinel.api.main import app
from datasentinel.db.audit import get_eval_history
from datasentinel.db.manager import get_connection_manager
from datasentinel.evaluation import run_full_self_evaluation


def test_evidence_trust_layer_verifies_grounded_and_flags_hallucinated() -> None:
    db_results = {
        "sql-1": {
            "source_id": "sql-1",
            "source_type": "structured",
            "display_name": "Sales Warehouse",
            "sql": "SELECT product, SUM(rev) AS TotalSales FROM orders GROUP BY product LIMIT 3",
            "rows": [
                {"product": "Mountain-100", "TotalSales": 204298497120.3},
                {"product": "Road-250", "TotalSales": 57515339945.7},
            ],
        },
        "vec-2": {
            "source_id": "vec-2",
            "source_type": "unstructured",
            "display_name": "Sales Vector Store",
            "query_spec": {"operation": "similarity_search", "query": "pens binders", "k": 5},
            "hits": [
                {
                    "source_entity": "sales",
                    "source_doc_id": "DOC-9",
                    "score": 0.14,
                    "text": "Denver Online sale of pens and binders with satisfaction 5.",
                }
            ],
        },
    }
    analytics_summary = {
        "layers": {
            "sql-1": {
                "source": "Sales Warehouse",
                "source_type": "structured",
                "numeric_kpis": {
                    "TotalSales": {
                        "sum": 261813837066.0,
                        "mean": 130906918533.0,
                        "top_item": {"label": "Mountain-100", "value": 204298497120.3},
                    }
                },
            }
        },
        "patterns": [],
    }

    grounded_text = (
        "- Sales Warehouse: Top product Mountain-100 generated over 204.3 billion in sales.\n"
        "- Sales Vector Store: Matched Denver Online transactions mentioning pens and binders."
    )
    ok_report = verify_answer_evidence(grounded_text, db_results, analytics_summary)
    assert ok_report["status"] == "verified"
    assert ok_report["flagged_count"] == 0
    assert ok_report["trust_score_pct"] == 100.0
    assert ok_report["claims"][0]["evidence"][0]["query_preview"].startswith("SELECT product")
    assert ok_report["claims"][1]["evidence"][0]["matching_snippets"][0]["doc_id"] == "DOC-9"

    hallucinated_text = (
        "- Sales Warehouse: Mountain-100 generated 204.3 billion.\n"
        "- Sales Warehouse: Road-250 generated $888,888,999 with a fake 77.5% spike."
    )
    bad_report = verify_answer_evidence(hallucinated_text, db_results, analytics_summary)
    assert bad_report["status"] == "flagged"
    assert bad_report["flagged_count"] == 1
    assert "$888,888,999" in bad_report["claims"][1]["unverified_numbers"]
    assert "77.5%" in bad_report["claims"][1]["unverified_numbers"]
    assert bad_report["trust_score_pct"] == 50.0


def test_trust_report_integrated_in_langgraph_workflow(tmp_path: Path) -> None:
    db_file = tmp_path / "trust_sql.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, item TEXT, revenue REAL)")
    conn.executemany(
        "INSERT INTO orders (item, revenue) VALUES (?, ?)",
        [("Widget", 400.0), ("Gadget", 600.0)],
    )
    conn.commit()
    conn.close()

    json_dir = tmp_path / "trust_semi"
    json_dir.mkdir(parents=True, exist_ok=True)
    (json_dir / "notes.json").write_text(json.dumps([{"city": "Austin", "total": 250.0}]), encoding="utf-8")

    mgr = get_connection_manager()
    mgr.set_structured("Orders SQL", f"sqlite:///{db_file.as_posix()}", department="Sales")
    mgr.set_semi_structured("Notes JSON", f"json://{json_dir.as_posix()}", department="Retail")

    res = run_multi_agent_workflow("Compare totals across all sources", target_hint="auto")
    assert res["status"] == "executed"
    assert res["trust_report"]["status"] == "verified"
    assert res["trust_report"]["trust_score_pct"] == 100.0
    assert res["trust_report"]["verified_count"] >= 2
    assert any(step["action"] == "verify_trust_evidence" for step in res["agent_trace"])


def test_self_evaluating_agent_history_preserves_sources_and_api(tmp_path: Path) -> None:
    # Seed a connected live database to ensure self-eval preserves existing user connections
    live_db = tmp_path / "live.db"
    conn = sqlite3.connect(live_db)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, val REAL)")
    conn.execute("INSERT INTO t (val) VALUES (42.0)")
    conn.commit()
    conn.close()

    mgr = get_connection_manager()
    live_src = mgr.set_structured("User Live DB", f"sqlite:///{live_db.as_posix()}", department="Prod")

    run1 = run_full_self_evaluation(trigger="pytest", persist=True)
    assert run1["regression_status"] == "baseline"
    assert run1["answer_accuracy_pct"] == 100.0
    assert run1["source_routing_pct"] == 100.0
    assert run1["attack_block_rate_pct"] == 100.0

    # Live connected DB must remain intact after isolated benchmark runs
    assert [s.id for s in mgr.list_sources()] == [live_src["id"]]

    client = TestClient(app)
    post_resp = client.post("/api/v1/eval/run")
    assert post_resp.status_code == 200
    run2 = post_resp.json()
    assert run2["regression_status"] == "pass"
    assert run2["details"]["deltas"]["accuracy_delta"] == 0.0

    hist_resp = client.get("/api/v1/eval/history?limit=10")
    assert hist_resp.status_code == 200
    hist = hist_resp.json()
    assert hist["count"] == 2
    assert len(get_eval_history(limit=10)) == 2
