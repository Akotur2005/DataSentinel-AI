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


def test_unreachable_timeout_source_skipped_gracefully(tmp_path: Path, monkeypatch) -> None:
    """Offline/timed-out databases (e.g. relational.fel.cvut.cz) must be skipped instead of crashing."""
    healthy_path = tmp_path / "healthy_sales.db"
    conn = sqlite3.connect(healthy_path)
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, region TEXT, revenue REAL)")
    conn.executemany(
        "INSERT INTO orders (region, revenue) VALUES (?, ?)",
        [("North", 4200.0), ("South", 3100.0)],
    )
    conn.commit()
    conn.close()

    offline_placeholder = tmp_path / "offline_placeholder.db"
    sqlite3.connect(offline_placeholder).close()

    mgr = get_connection_manager()
    healthy_src = mgr.set_structured(
        "Healthy Sales DB", f"sqlite:///{healthy_path.as_posix()}", department="Sales"
    )
    offline_src = mgr.set_structured(
        "Offline Remote MySQL", f"sqlite:///{offline_placeholder.as_posix()}", department="Sales"
    )

    orig_structured_schema = mgr.structured_schema

    def fake_structured_schema(source_id: str | None = None):
        if source_id == offline_src["id"]:
            raise TimeoutError(
                "Can't connect to MySQL server on 'relational.fel.cvut.cz' (timed out)"
            )
        return orig_structured_schema(source_id=source_id)

    monkeypatch.setattr(mgr, "structured_schema", fake_structured_schema)

    res = run_multi_agent_workflow("Compare overall revenue across all sources", target_hint="auto")
    assert res["status"] == "executed"
    assert any(s["source_id"] == healthy_src["id"] for s in res["source_results"])
    assert any(
        e.get("id") == offline_src["id"] and "unreachable" in str(e.get("exclude_reason", "")).lower()
        for e in res["excluded_sources"]
    )

    # All connected sources offline -> clean structured response listing skipped sources, no crash
    mgr.remove_source(healthy_src["id"])
    all_offline_res = run_multi_agent_workflow("Show revenue overall", target_hint="structured")
    assert all_offline_res["status"] in {"failed", "executed", "no_results"}
    assert any(
        e.get("id") == offline_src["id"] and "unreachable" in str(e.get("exclude_reason", "")).lower()
        for e in all_offline_res["excluded_sources"]
    )
    assert "Offline Remote MySQL" in all_offline_res["answer"]


def test_parallel_multi_source_execution_runs_concurrently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multi-source queries must prepare, validate, and run sources concurrently in parallel_execute."""
    from threading import Lock
    from typing import Any
    import time

    mgr = get_connection_manager()
    src_ids: list[str] = []
    for idx, dept in enumerate(("Sales", "Finance", "Support"), start=1):
        p = tmp_path / f"par_{idx}.db"
        conn = sqlite3.connect(p)
        conn.execute("CREATE TABLE metrics (id INTEGER PRIMARY KEY, label TEXT, amount REAL)")
        conn.execute("INSERT INTO metrics (label, amount) VALUES (?, ?)", (dept, 100.0 * idx))
        conn.commit()
        conn.close()
        res = mgr.set_structured(f"DB {dept}", f"sqlite:///{p.as_posix()}", department=dept)
        src_ids.append(res["id"])

    orig_execute_sql = mgr.execute_sql
    lock = Lock()
    concurrency: dict[str, Any] = {"active": 0, "peak": 0, "first_start": None, "last_end": None}

    def slow_execute_sql(sql: str, timeout_ms: int = 5000, source_id: str | None = None):
        now = time.perf_counter()
        with lock:
            concurrency["active"] += 1
            concurrency["peak"] = max(concurrency["peak"], concurrency["active"])
            if concurrency["first_start"] is None:
                concurrency["first_start"] = now
        try:
            time.sleep(0.30)
            return orig_execute_sql(sql, timeout_ms=timeout_ms, source_id=source_id)
        finally:
            done = time.perf_counter()
            with lock:
                concurrency["active"] -= 1
                concurrency["last_end"] = done

    monkeypatch.setattr(mgr, "execute_sql", slow_execute_sql)

    res = run_multi_agent_workflow("Compare totals across all sources", target_hint="auto")

    assert res["status"] == "executed"
    assert {s["source_id"] for s in res["source_results"]} == set(src_ids)
    # Verify genuine concurrent overlap (>= 2 active simultaneously) and concurrent window < 3 x 0.30s
    assert concurrency["peak"] >= 2
    assert concurrency["first_start"] is not None and concurrency["last_end"] is not None
    exec_window = concurrency["last_end"] - concurrency["first_start"]
    assert exec_window < 0.65
    actions = {step["action"] for step in res["agent_trace"]}
    assert {"prepare_structured_sql", "validate_sql", "run_structured"}.issubset(actions)


def test_schema_cache_ttl_and_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ConnectionManager.structured_schema caches schemas until invalidated or source list mutates."""
    import datasentinel.db.manager as mgr_mod

    p = tmp_path / "cached.db"
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total REAL)")
    conn.commit()
    conn.close()

    mgr = get_connection_manager()
    src = mgr.set_structured("Cached DB", f"sqlite:///{p.as_posix()}", department="Sales")

    calls = {"count": 0}
    orig_get_schema = mgr_mod.get_structured_schema

    def counted_get_schema(uri: str):
        calls["count"] += 1
        return orig_get_schema(uri)

    monkeypatch.setattr(mgr_mod, "get_structured_schema", counted_get_schema)

    s1 = mgr.structured_schema(source_id=src["id"])
    s2 = mgr.structured_schema(source_id=src["id"])
    assert calls["count"] == 1
    assert s1["entities"] == s2["entities"]

    mgr.invalidate_schema_cache()
    mgr.structured_schema(source_id=src["id"])
    assert calls["count"] == 2


def test_llm_client_cache_and_gemini_no_think_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM clients reuse pooled SDK instances and set thinking_budget=0 on Gemini 2.5 Flash."""
    from types import SimpleNamespace
    from typing import Any

    import datasentinel.llm.client as llm_mod

    llm_mod.clear_llm_client_cache()
    g1 = llm_mod._get_gemini_client("test-key-1")
    g2 = llm_mod._get_gemini_client("test-key-1")
    assert g1 is g2

    o1 = llm_mod._get_openai_client("groq", "test-key-1", "https://api.groq.com/openai/v1")
    o2 = llm_mod._get_openai_client("groq", "test-key-1", "https://api.groq.com/openai/v1")
    assert o1 is o2

    captured: dict[str, Any] = {}

    class _FakeModels:
        def generate_content(self, **kwargs):
            captured["kwargs"] = kwargs
            return SimpleNamespace(text="SELECT 1")

    fake_client = SimpleNamespace(models=_FakeModels())
    monkeypatch.setattr(llm_mod, "_get_gemini_client", lambda api_key: fake_client)

    cfg = llm_mod.LLMConfig(provider="gemini", model="gemini-2.5-flash", api_key="fake-key")
    out = llm_mod._invoke_with_config(cfg, system_prompt="sys", user_prompt="usr")
    assert out == "SELECT 1"
    cfg_obj = captured["kwargs"]["config"]
    assert getattr(cfg_obj.thinking_config, "thinking_budget", None) == 0
    llm_mod.clear_llm_client_cache()


def test_analytics_emits_decisions_lead_gap_and_hhi() -> None:
    """Analytics node computes HHI, lead_gap, avoids false ranked trend, and emits decisions."""
    from datasentinel.agents.analytics import analytics_node

    state = {
        "question": "Compare top products across sources",
        "db_results": {
            "sql-1": {
                "source_type": "structured",
                "display_name": "Sales Warehouse (sales)",
                "rows": [
                    {"ProductName": "Laptop Pro 16", "TotalRevenue": 80000},
                    {"ProductName": "4K Monitor", "TotalRevenue": 15000},
                    {"ProductName": "Chair", "TotalRevenue": 5000},
                    {"ProductName": "Headset", "TotalRevenue": 2500},
                    {"ProductName": "Mouse", "TotalRevenue": 1000},
                ],
            },
            "semi-4": {
                "source_type": "semi_structured",
                "display_name": "GIT SS (Sales)",
                "rows": [
                    {"_id": "Laptop", "totalRevenue": 120000},
                    {"_id": "Binder", "totalRevenue": 10000},
                    {"_id": "Pens", "totalRevenue": 5000},
                ],
            },
        },
        "step_count": 1,
        "agent_trace": [],
    }

    out = analytics_node(state)
    summary = out["analytics_summary"]
    sql_kpi = summary["layers"]["sql-1"]["numeric_kpis"]["TotalRevenue"]
    assert "trend" not in sql_kpi  # Ranked DESC list should not emit a false downward time trend
    assert sql_kpi["lead_gap"]["leader"] == "Laptop Pro 16"
    assert sql_kpi["pareto"]["hhi"] >= 2500
    assert len(summary["decisions"]) >= 2
    assert any(p.get("kind") == "decision" for p in summary["patterns"])


def test_department_section_isolation_in_workflow(tmp_path: Path) -> None:
    """Passing department='finance' scopes workflow strictly to Finance without touching Sales."""
    sales_db = tmp_path / "sales_sec.db"
    fin_db = tmp_path / "fin_sec.db"
    with sqlite3.connect(sales_db) as conn:
        conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, item TEXT, revenue REAL)")
        conn.execute("INSERT INTO orders VALUES (1, 'Laptop', 2000.0), (2, 'Mouse', 100.0)")
        conn.commit()
    with sqlite3.connect(fin_db) as conn:
        conn.execute("CREATE TABLE expenses (id INTEGER PRIMARY KEY, team TEXT, spend REAL)")
        conn.execute("INSERT INTO expenses VALUES (1, 'Cloud', 5400.0), (2, 'Payroll', 9200.0)")
        conn.commit()

    mgr = get_connection_manager()
    mgr.set_structured("Sales DB", f"sqlite:///{sales_db.as_posix()}", department="Sales")
    mgr.set_structured("Finance DB", f"sqlite:///{fin_db.as_posix()}", department="Finance")

    res_fin = run_multi_agent_workflow("Compare metrics across all sources", target_hint="auto", department="finance")
    assert res_fin["status"] == "executed"
    queried_names = [s["source_name"] for s in res_fin["source_results"]]
    assert queried_names == ["Finance DB"]
    assert all(s.get("department", "").lower() == "finance" for s in res_fin["included_sources"])
    assert res_fin["excluded_sources"] == []

    res_sales = run_multi_agent_workflow("Compare metrics across all sources", target_hint="auto", department="Sales")
    assert res_sales["status"] == "executed"
    assert [s["source_name"] for s in res_sales["source_results"]] == ["Sales DB"]

    from fastapi.testclient import TestClient
    from datasentinel.api.main import app

    client = TestClient(app)
    fin_logs = client.get("/api/v1/logs?department=finance").json()
    fin_metrics = client.get("/api/v1/metrics?department=finance").json()
    hr_metrics = client.get("/api/v1/metrics?department=hr").json()
    assert fin_logs["count"] >= 1
    assert all((r.get("department") or "").lower() == "finance" for r in fin_logs["logs"])
    assert fin_metrics["sources"]["total_connected"] == 1
    assert fin_metrics["audit"]["total_queries"] >= 1
    assert hr_metrics["sources"]["total_connected"] == 0
    assert hr_metrics["audit"]["total_queries"] == 0


def test_supervisor_explicit_all_sources_even_with_multiple_dept_mentions(tmp_path: Path) -> None:
    """Explicit 'across all sources' must include every connected source even when 2+ dept names appear."""
    from datasentinel.agents.supervisor import _plan_tasks

    hr_db = tmp_path / "hr.db"
    sup_db = tmp_path / "sup.db"
    fin_db = tmp_path / "fin.db"
    for p in (hr_db, sup_db, fin_db):
        with sqlite3.connect(p) as conn:
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val REAL)")
            conn.execute("INSERT INTO items VALUES (1, 10.0), (2, 20.0)")
            conn.commit()

    json_dir = tmp_path / "ops_tel"
    json_dir.mkdir()
    (json_dir / "events.json").write_text('[{"project_id": "PRJ-1", "delay": 5}]', encoding="utf-8")

    mgr = get_connection_manager()
    mgr.set_structured("HR Workforce", f"sqlite:///{hr_db.as_posix()}", department="23")
    mgr.set_structured("Support Desk", f"sqlite:///{sup_db.as_posix()}", department="23")
    mgr.set_structured("Finance Budgets", f"sqlite:///{fin_db.as_posix()}", department="23")
    mgr.set_semi_structured("Ops Telemetry JSON", f"json://{json_dir.as_posix()}", department="23")

    target_layer, tasks, mode, _ = _plan_tasks(
        "Compare top 5 projects by spend, HR overtime, and support SLA breaches across all sources.",
        target_hint="auto",
        department="23",
    )
    assert mode == "deterministic"
    assert len(tasks) == 4
    assert target_layer == "data"
    assert {s.name for s in tasks} == {"HR Workforce", "Support Desk", "Finance Budgets", "Ops Telemetry JSON"}

    # Without explicit "all sources", naming two specific sources still narrows
    _, narrow_tasks, _, _ = _plan_tasks(
        "Compare HR Workforce and Support Desk across departments.",
        target_hint="auto",
        department="23",
    )
    assert {s.name for s in narrow_tasks} == {"HR Workforce", "Support Desk"}


def test_visualization_includes_unstructured_relevance_chart() -> None:
    """Visualization Agent emits a RelevancePct chart for unstructured hits without polluting tabular cross-source totals."""
    from datasentinel.agents.visualization import visualization_node

    state = {
        "question": "Compare all sources",
        "db_results": {
            "sql-1": {
                "source_id": "sql-1",
                "source_type": "structured",
                "display_name": "Finance Budgets (23)",
                "rows": [
                    {"project_id": "PRJ-1", "spend": 1000.0},
                    {"project_id": "PRJ-2", "spend": 2000.0},
                ],
            },
            "semi-1": {
                "source_id": "semi-1",
                "source_type": "semi_structured",
                "display_name": "Ops Telemetry JSON (23)",
                "rows": [
                    {"project_id": "PRJ-1", "delay": 10},
                    {"project_id": "PRJ-2", "delay": 25},
                ],
            },
            "vec-1": {
                "source_id": "vec-1",
                "source_type": "unstructured",
                "display_name": "Enterprise Incident Vector (23)",
                "hits": [
                    {"source_doc_id": "INC-104", "title": "PRJ-104 Root Cause", "score": 0.2},
                    {"source_doc_id": "INC-102", "title": "PRJ-102 Overtime", "score": 0.4},
                ],
            },
        },
        "step_count": 1,
        "agent_trace": [],
    }

    out = visualization_node(state)  # type: ignore[arg-type]
    charts = out["charts"]
    names = [c["source_name"] for c in charts]
    assert "Finance Budgets (23)" in names
    assert "Ops Telemetry JSON (23)" in names
    assert "Enterprise Incident Vector (23)" in names
    assert "Cross-Source Interconnection" in names
    assert len(charts) == 4
    vec_chart = next(c for c in charts if c["source_name"] == "Enterprise Incident Vector (23)")
    assert vec_chart["data"][0]["y"] == [80.0, 60.0]
    inter_chart = next(c for c in charts if c["source_name"] == "Cross-Source Interconnection")
    assert inter_chart["data"][0]["x"] == ["Finance Budgets (23)", "Ops Telemetry JSON (23)"]







