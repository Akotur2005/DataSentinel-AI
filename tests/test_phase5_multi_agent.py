"""Phase 5 tests: 6-agent LangGraph routing, security blocking, analytics, visualization, and admin."""

import json
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from datasentinel.agents import database as db_agent
from datasentinel.agents.graph import run_multi_agent_workflow
from datasentinel.db.manager import get_connection_manager


def _setup_multi_source(tmp_path: Path) -> None:
    db_path = tmp_path / "sales_multi.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, region TEXT, month TEXT, revenue REAL)")
    conn.executemany(
        "INSERT INTO sales (region, month, revenue) VALUES (?, ?, ?)",
        [
            ("North", "2026-05", 9000.0),
            ("South", "2026-05", 2100.0),
            ("East", "2026-05", 6400.0),
        ],
    )
    conn.commit()
    conn.close()

    json_dir = tmp_path / "semi"
    json_dir.mkdir(parents=True, exist_ok=True)
    reviews = [
        {"review_id": "R1", "region": "South", "severity": "critical", "text": "Delayed shipping"},
        {"review_id": "R2", "region": "North", "severity": "info", "text": "Fast delivery"},
    ]
    (json_dir / "reviews.json").write_text(json.dumps(reviews), encoding="utf-8")

    mgr = get_connection_manager()
    mgr.set_structured("Sales SQLite", f"sqlite:///{db_path.as_posix()}")
    mgr.set_semi_structured("Reviews JSON", f"json://{json_dir.as_posix()}")


def test_admin_agent_route(tmp_path: Path) -> None:
    _setup_multi_source(tmp_path)
    res = run_multi_agent_workflow("Show system status and schemas", target_hint="admin")
    assert res["status"] == "executed"
    assert res["target"] == "admin"
    agents_visited = [step["agent"] for step in res["agent_trace"]]
    assert agents_visited == ["Supervisor", "Admin"]
    assert "structured" in res["admin_report"]


def test_security_agent_blocks_unsafe_query_in_graph(tmp_path: Path) -> None:
    _setup_multi_source(tmp_path)
    res = run_multi_agent_workflow("DROP TABLE sales;", target_hint="structured")
    assert res["status"] == "blocked"
    assert res["validation"]["approved"] is False
    agents_visited = [step["agent"] for step in res["agent_trace"]]
    assert "Security" in agents_visited
    # Database run never executes after Security blocks
    assert not any(
        step["agent"] == "Database" and step["action"].startswith("run_")
        for step in res["agent_trace"]
    )


def test_multi_agent_cross_source_analytics_and_visualization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup_multi_source(tmp_path)

    # Also simulate connected pgvector hits without needing live Postgres in unit test
    mgr = get_connection_manager()
    orig_active = mgr.get_active()
    monkeypatch.setattr(
        mgr,
        "get_active",
        lambda: MagicMock(
            structured_name=orig_active.structured_name,
            structured_uri=orig_active.structured_uri,
            semi_structured_name=orig_active.semi_structured_name,
            semi_structured_uri=orig_active.semi_structured_uri,
            vector_name="Mock pgvector",
            vector_write_uri="postgresql+psycopg://u:p@localhost:5432/db",
            vector_ro_uri="postgresql+psycopg://ro:p@localhost:5432/db",
            vector_table_name="datasentinel_embeddings",
        ),
    )
    monkeypatch.setattr(
        db_agent,
        "semantic_search",
        lambda query, k=5: (
            [
                {
                    "source_entity": "reviews",
                    "source_doc_id": "R1",
                    "title": "Shipping delay",
                    "chunk_index": 0,
                    "score": 0.11,
                    "text": "South region hub suffered severe shipping delays.",
                }
            ],
            12.5,
        ),
    )

    res = run_multi_agent_workflow("Why did sales drop in the South region?", target_hint="auto")
    assert res["status"] == "executed"
    assert "structured" in res["target"]
    assert "semi_structured" in res["target"]
    assert "unstructured" in res["target"]

    agents_visited = {step["agent"] for step in res["agent_trace"]}
    assert {"Supervisor", "Database", "Security", "Analytics", "Visualization"}.issubset(
        agents_visited
    )
    assert res["analytics_summary"]["layers"]
    assert res["chart_spec"] is not None
    assert len(res["sources"]) >= 3
    assert "Structured Source (SQL)" in res["answer"]
    assert "Semi-Structured Source (Document / JSON)" in res["answer"]
    assert "###" not in res["answer"]
    assert "**" not in res["answer"]


def test_fastapi_status_connections_logs_endpoints() -> None:
    from datasentinel.api.main import health, list_connections, query_logs, system_status

    assert health()["status"] == "ok"
    assert system_status()["current_phase"] >= 5
    assert "structured" in list_connections()
    assert "logs" in query_logs(limit=20)


def test_multiple_sources_per_type_and_included_visibility(tmp_path: Path) -> None:
    db_sales = tmp_path / "sales_dept.db"
    c1 = sqlite3.connect(db_sales)
    c1.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, region TEXT, amount REAL)")
    c1.executemany("INSERT INTO orders (region, amount) VALUES (?, ?)", [("North", 500.0), ("South", 300.0)])
    c1.commit()
    c1.close()

    db_fin = tmp_path / "finance_dept.db"
    c2 = sqlite3.connect(db_fin)
    c2.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, status TEXT, total REAL)")
    c2.executemany("INSERT INTO invoices (status, total) VALUES (?, ?)", [("Paid", 1200.0), ("Due", 450.0)])
    c2.commit()
    c2.close()

    json_dir = tmp_path / "retail_semi"
    json_dir.mkdir(parents=True, exist_ok=True)
    (json_dir / "feedback.json").write_text(
        json.dumps([{"id": "F1", "store": "Austin", "rating": 5}]),
        encoding="utf-8",
    )

    mgr = get_connection_manager()
    r1 = mgr.set_structured("Sales DB", f"sqlite:///{db_sales.as_posix()}", department="Sales")
    r2 = mgr.set_structured("Finance DB", f"sqlite:///{db_fin.as_posix()}", department="Finance")
    r3 = mgr.set_semi_structured("Retail Feedback", f"json://{json_dir.as_posix()}", department="Retail")

    conns = mgr.describe_connections()
    assert conns["structured"]["source_count"] == 2
    assert conns["structured"]["included_count"] == 2
    assert len(conns["included_sources"]) == 3

    # Query across all included sources
    all_res = run_multi_agent_workflow(
        "Compare totals across both sources and departments",
        target_hint="auto",
    )
    assert all_res["status"] == "executed"
    assert len(all_res["included_sources"]) == 3
    assert len(all_res["source_results"]) == 3
    assert "Included Sources (3):" in all_res["answer"]

    # Department-targeted query picks only Finance DB and shows others as excluded
    fin_res = run_multi_agent_workflow("Show Finance records", target_hint="auto")
    assert fin_res["status"] == "executed"
    assert [s["id"] for s in fin_res["included_sources"]] == [r2["id"]]
    assert {s["id"] for s in fin_res["excluded_sources"]} == {r1["id"], r3["id"]}

    # Pause Sales DB and verify it stays excluded
    mgr.set_source_included(r1["id"], False)
    paused_res = run_multi_agent_workflow("Compare overall metrics", target_hint="auto")
    assert {s["id"] for s in paused_res["included_sources"]} == {r2["id"], r3["id"]}
    assert any(s["id"] == r1["id"] and s["exclude_reason"] == "paused" for s in paused_res["excluded_sources"])


def test_multiple_intra_department_vector_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    import datasentinel.db.manager as mgr_mod
    from datasentinel.agents import database as db_agent

    monkeypatch.setattr(
        mgr_mod,
        "test_vector_connection",
        lambda uri, table_name="datasentinel_embeddings": {
            "connected": True,
            "pgvector_enabled": True,
            "pgvector_version": "0.8.6",
            "table_exists": True,
            "table_name": table_name,
            "chunk_count": 4,
            "masked_uri": "postgresql+psycopg://u:***@localhost:5432/db",
            "error": None,
        },
    )

    mgr = get_connection_manager()
    v1 = mgr.set_vector(
        name="Support KB",
        write_uri="postgresql://u:p@localhost:5432/db",
        table_name="support_embeddings",
        department="Support",
    )
    v2 = mgr.set_vector(
        name="Legal Policies",
        write_uri="postgresql://u:p@localhost:5432/db",
        table_name="legal_embeddings",
        department="Legal",
    )

    monkeypatch.setattr(
        db_agent,
        "semantic_search",
        lambda query, k=5, source_id=None: (
            [
                {
                    "source_entity": source_id or "kb",
                    "source_doc_id": "D1",
                    "title": f"Policy ({source_id})",
                    "chunk_index": 0,
                    "score": 0.12,
                    "text": f"Matched intra-department content for {source_id}.",
                }
            ],
            5.0,
        ),
    )

    res = run_multi_agent_workflow("Search policies across departments", target_hint="auto")
    assert res["status"] == "executed"
    assert res["target"] == "unstructured"
    assert {s["id"] for s in res["included_sources"]} == {v1["id"], v2["id"]}
    assert len(res["source_results"]) == 2
    assert "Support KB (Support)" in res["answer"]
    assert "Legal Policies (Legal)" in res["answer"]


def test_deep_analytics_pattern_judgments() -> None:
    from datasentinel.agents.analytics import analytics_node

    state = {
        "db_results": {
            "structured:Sales SQL": {
                "source_type": "structured",
                "display_name": "Sales SQL",
                "rows": [
                    {"region": "North", "revenue": 100.0, "units": 10},
                    {"region": "East", "revenue": 120.0, "units": 12},
                    {"region": "South", "revenue": 140.0, "units": 14},
                    {"region": "West", "revenue": 160.0, "units": 16},
                    {"region": "Enterprise", "revenue": 900.0, "units": 90},
                    {"region": "Online", "revenue": None, "units": 18},
                ],
            },
            "semi_structured:Retail Orders": {
                "source_type": "semi_structured",
                "display_name": "Retail Orders",
                "rows": [
                    {"store": "NYC", "total": 250.0},
                    {"store": "LA", "total": 180.0},
                ],
            },
            "unstructured:Feedback Docs": {
                "source_type": "unstructured",
                "display_name": "Feedback Docs",
                "hits": [
                    {
                        "source_entity": "reviews",
                        "source_doc_id": "D1",
                        "title": "Q4 Review",
                        "score": 0.12,
                        "text": "Great shipping speed, no delayed order issue.",
                    },
                    {
                        "source_entity": "reviews",
                        "source_doc_id": "D2",
                        "title": "Support Notes",
                        "score": 0.18,
                        "text": "Late delivery issue reported in slow region.",
                    },
                ],
            },
        },
        "agent_trace": [],
    }

    out = analytics_node(state)
    summary = out["analytics_summary"]
    assert out["agent_trace"][-1]["action"] == "compute_kpis_and_patterns"

    sales_layer = summary["layers"]["structured:Sales SQL"]
    rev_kpi = sales_layer["numeric_kpis"]["revenue"]
    assert rev_kpi["count"] == 5
    assert rev_kpi["null_count"] == 1
    assert rev_kpi["median"] == 140.0
    assert rev_kpi["std_dev"] > 0
    assert rev_kpi["top_item"]["label"] == "Enterprise"
    assert rev_kpi["pareto"]["top1_share_pct"] > 50.0
    assert rev_kpi["trend"]["direction"] == "increasing"
    assert len(rev_kpi["outliers"]) >= 1

    # Strong positive correlation between revenue and units
    assert sales_layer["correlations"]
    assert sales_layer["correlations"][0]["pearson_r"] >= 0.99
    assert sales_layer["data_quality"]["null_cells"] == 1

    kinds = {p["kind"] for p in summary["patterns"]}
    assert {"trend", "concentration", "outlier", "correlation", "quality", "text_theme", "cross_source"}.issubset(kinds)
    assert len(summary["cross_source_findings"]) >= 2
    assert summary["text_highlights"]


def test_graph_uses_langgraph_state_graph() -> None:
    from langgraph.graph.state import CompiledStateGraph

    from datasentinel.agents.graph import _GRAPH

    assert isinstance(_GRAPH, CompiledStateGraph)
    node_names = set(_GRAPH.get_graph().nodes.keys())
    expected = {
        "supervisor_plan",
        "admin",
        "database_prepare",
        "security",
        "database_run",
        "analytics",
        "supervisor_complete",
        "visualization",
    }
    assert expected.issubset(node_names)


def test_supervisor_llm_router_with_deterministic_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json as _json
    from unittest.mock import MagicMock

    from datasentinel.agents import supervisor as sup_mod

    db_path = tmp_path / "ops_sql.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE shipments (id INTEGER PRIMARY KEY, region TEXT, cost REAL)")
    conn.execute("INSERT INTO shipments (region, cost) VALUES ('East', 300.0)")
    conn.commit()
    conn.close()

    semi_dir = tmp_path / "tickets_semi"
    semi_dir.mkdir(parents=True, exist_ok=True)
    (semi_dir / "tickets.json").write_text(
        _json.dumps([{"ticket_id": "T1", "priority": "high", "status": "open"}]),
        encoding="utf-8",
    )

    mgr = get_connection_manager()
    sql_src = mgr.set_structured("Logistics SQL", f"sqlite:///{db_path.as_posix()}", department="Logistics")
    semi_src = mgr.set_semi_structured("Service Desk", f"json://{semi_dir.as_posix()}", department="Helpdesk")

    # 1. Ambiguous prompt routed by LLM to Service Desk
    fake_llm = MagicMock()
    fake_llm.is_configured.return_value = True
    fake_llm.invoke_text.side_effect = [
        _json.dumps({"route": "data", "source_ids": [semi_src["id"]], "reason": "Urgent open queue lives here."}),
        _json.dumps({"complete": True, "next_source_ids": [], "reason": "Sufficient evidence found."}),
    ]
    monkeypatch.setattr(sup_mod, "get_llm_manager", lambda: fake_llm)

    res = run_multi_agent_workflow("What needs urgent attention right now?", target_hint="auto")
    assert res["status"] == "executed"
    assert [s["id"] for s in res["included_sources"]] == [semi_src["id"]]
    assert "[LLM Router]" in res["agent_trace"][0]["detail"]

    # 2. Malformed LLM router reply falls back cleanly to deterministic route (SQL default)
    bad_llm = MagicMock()
    bad_llm.is_configured.return_value = True
    bad_llm.invoke_text.side_effect = ["not json at all", RuntimeError("LLM timeout")]
    monkeypatch.setattr(sup_mod, "get_llm_manager", lambda: bad_llm)

    fallback_res = run_multi_agent_workflow("What needs urgent attention right now?", target_hint="auto")
    assert fallback_res["status"] == "executed"
    assert [s["id"] for s in fallback_res["included_sources"]] == [sql_src["id"]]
    assert "[Deterministic]" in fallback_res["agent_trace"][0]["detail"]


def test_supervisor_llm_completeness_check_and_loop_with_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json as _json
    from unittest.mock import MagicMock

    from datasentinel.agents import supervisor as sup_mod

    db_path = tmp_path / "sales_loop.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE revenue_log (id INTEGER PRIMARY KEY, quarter TEXT, revenue REAL)")
    conn.executemany(
        "INSERT INTO revenue_log (quarter, revenue) VALUES (?, ?)",
        [("Q1", 1200.0), ("Q2", 750.0)],
    )
    conn.commit()
    conn.close()

    notes_dir = tmp_path / "feedback_semi"
    notes_dir.mkdir(parents=True, exist_ok=True)
    (notes_dir / "feedback.json").write_text(
        _json.dumps([{"note_id": "N1", "issue": "shipping_delay", "impact": "high"}]),
        encoding="utf-8",
    )

    mgr = get_connection_manager()
    sql_src = mgr.set_structured("Sales DB", f"sqlite:///{db_path.as_posix()}", department="Sales")
    semi_src = mgr.set_semi_structured("Customer Notes", f"json://{notes_dir.as_posix()}", department="Support")

    # Initial question targets Sales DB only; LLM completeness check triggers loop to Customer Notes
    fake_llm = MagicMock()
    fake_llm.is_configured.return_value = True
    fake_llm.invoke_text.side_effect = [
        _json.dumps(
            {
                "complete": False,
                "next_source_ids": [semi_src["id"]],
                "reason": "Revenue fell in Q2; check customer notes for root cause.",
            }
        ),
        _json.dumps(
            {
                "complete": True,
                "next_source_ids": [],
                "reason": "Both Q2 drop and shipping delay feedback are now captured.",
            }
        ),
    ]
    monkeypatch.setattr(sup_mod, "get_llm_manager", lambda: fake_llm)

    res = run_multi_agent_workflow("How did Sales perform last quarter?", target_hint="auto")
    assert res["status"] == "executed"
    queried_ids = {s["source_id"] for s in res["source_results"]}
    assert {sql_src["id"], semi_src["id"]}.issubset(queried_ids)
    actions = [step["action"] for step in res["agent_trace"]]
    assert "completeness_loop" in actions
    assert "verify_completeness" in actions

    # Also verify loop stops cleanly at max_followups even if LLM keeps saying complete=false
    extra_dir = tmp_path / "extra_semi"
    extra_dir.mkdir(parents=True, exist_ok=True)
    (extra_dir / "ops.json").write_text(_json.dumps([{"op": "ok"}]), encoding="utf-8")
    extra_src = mgr.set_semi_structured("Extra Ops", f"json://{extra_dir.as_posix()}", department="Operations")

    extra2_dir = tmp_path / "extra2_semi"
    extra2_dir.mkdir(parents=True, exist_ok=True)
    (extra2_dir / "audit.json").write_text(_json.dumps([{"event": "check"}]), encoding="utf-8")
    extra2_src = mgr.set_semi_structured("Extra Audit", f"json://{extra2_dir.as_posix()}", department="Compliance")

    unbounded_llm = MagicMock()
    unbounded_llm.is_configured.return_value = True
    unbounded_llm.invoke_text.side_effect = [
        _json.dumps({"complete": False, "next_source_ids": [semi_src["id"]], "reason": "loop 1"}),
        _json.dumps({"complete": False, "next_source_ids": [extra_src["id"]], "reason": "loop 2"}),
        _json.dumps({"complete": False, "next_source_ids": [extra2_src["id"]], "reason": "loop 3 should be capped"}),
    ]
    monkeypatch.setattr(sup_mod, "get_llm_manager", lambda: unbounded_llm)

    capped_res = run_multi_agent_workflow("How did Sales perform last quarter?", target_hint="auto")
    assert capped_res["status"] == "executed"
    loop_steps = [s for s in capped_res["agent_trace"] if s["action"] == "completeness_loop"]
    assert len(loop_steps) == 2



