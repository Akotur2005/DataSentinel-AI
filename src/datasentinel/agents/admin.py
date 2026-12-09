"""Admin Agent: reports multi-source health, included sources, schemas, and query audit logs."""

from typing import Any

from datasentinel.agents.state import AgentState, add_trace
from datasentinel.db.audit import get_recent_query_logs
from datasentinel.db.manager import get_connection_manager
from datasentinel.llm.client import get_llm_manager


def admin_node(state: AgentState) -> dict[str, Any]:
    """Inspect system connectivity across all sources per type, schemas, LLM config, and audit logs."""
    manager = get_connection_manager()
    llm_mgr = get_llm_manager()

    structured = manager.structured_summary()
    semi_structured = manager.semi_structured_summary()
    unstructured = manager.vector_summary()
    connections = manager.describe_connections()
    llm_status = llm_mgr.describe()
    recent_logs = get_recent_query_logs(limit=10)

    schemas: dict[str, Any] = {}
    for src in manager.list_sources("structured"):
        try:
            schemas[f"structured:{src.id}"] = manager.structured_schema(source_id=src.id)["schema_text"]
        except Exception as exc:
            schemas[f"structured:{src.id}"] = f"Error reading schema: {exc}"
    for src in manager.list_sources("semi_structured"):
        try:
            schemas[f"semi_structured:{src.id}"] = manager.semi_structured_schema(source_id=src.id)[
                "schema_text"
            ]
        except Exception as exc:
            schemas[f"semi_structured:{src.id}"] = f"Error reading schema: {exc}"

    admin_report = {
        "structured": structured,
        "semi_structured": semi_structured,
        "unstructured": unstructured,
        "connections": connections,
        "llm": llm_status,
        "schemas": schemas,
        "recent_logs": recent_logs,
    }

    answer = _format_admin_fallback(admin_report)

    return {
        "admin_report": admin_report,
        "included_sources": connections.get("included_sources", []),
        "answer": answer,
        "step_count": state.get("step_count", 0) + 1,
        "agent_trace": add_trace(
            state,
            agent="Admin",
            action="inspect_system_status",
            detail=f"Checked {len(connections.get('all_sources', []))} source(s) and {len(recent_logs)} recent audit log(s).",
        ),
    }


def _format_source_list_line(label: str, layer_summary: dict[str, Any], unit: str) -> str:
    sources = layer_summary.get("sources", [])
    if not sources:
        return f"{label}: Not connected"
    details = []
    for src in sources:
        flag = "INCLUDED" if src.get("included", True) else "PAUSED"
        if "entities" in src:
            count_txt = f"{len(src.get('entities', {}))} {unit}"
        else:
            count_txt = f"{src.get('chunk_count', 0)} {unit}"
        details.append(f"{src.get('display_name', src.get('name'))} [{flag}, {count_txt}]")
    return f"{label} ({len(sources)}): " + " | ".join(details)


def _format_admin_fallback(report: dict[str, Any]) -> str:
    s = report["structured"]
    m = report["semi_structured"]
    u = report["unstructured"]
    llm = report["llm"]
    lines = [
        "System Status Overview",
        f"1. {_format_source_list_line('Structured Sources', s, 'tables')}",
        f"2. {_format_source_list_line('Semi-Structured Sources', m, 'collections')}",
        f"3. {_format_source_list_line('Unstructured Vector DBs', u, 'chunks')}",
        f"4. Query Generator Model: {llm.get('provider')} ({llm.get('model')}) {'configured' if llm.get('configured') else 'fallback mode'}",
        f"5. Recent Audit Logs: {len(report.get('recent_logs', []))} entry(ies)",
    ]
    return "\n".join(lines)
