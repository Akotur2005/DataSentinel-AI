"""6-agent LangGraph workflow orchestration for DataSentinel AI (Multi-Source, Windows-native)."""

from typing import Any

from langgraph.graph import END, START, StateGraph

from datasentinel.agents.admin import admin_node
from datasentinel.agents.analytics import analytics_node
from datasentinel.agents.database import (
    database_prepare_node,
    database_run_node,
    security_node,
)
from datasentinel.agents.state import AgentState
from datasentinel.agents.supervisor import (
    supervisor_complete_node,
    supervisor_plan_node,
)
from datasentinel.agents.visualization import visualization_node
from datasentinel.llm.client import get_llm_manager


def _route_after_plan(state: AgentState) -> str:
    if state.get("answer") or state.get("route") == "no_sources":
        return "end"
    if state.get("route") == "admin":
        return "admin"
    if state.get("pending_tasks"):
        return "database_prepare"
    return "end"


def _route_after_security(state: AgentState) -> str:
    if state.get("blocked"):
        return "end"
    return "database_run"


def _route_after_run(state: AgentState) -> str:
    if (
        state.get("last_error")
        and state.get("current_task")
        and state.get("retry_count", 0) > 0
        and state.get("step_count", 0) < state.get("max_steps", 25)
    ):
        return "retry"
    return "analytics"


def _route_after_complete(state: AgentState) -> str:
    if state.get("current_task") and state.get("step_count", 0) < state.get("max_steps", 25):
        return "loop"
    return "visualization"


def build_datasentinel_graph() -> Any:
    """Build and compile the 6-agent LangGraph StateGraph workflow."""
    state_schema: Any = AgentState
    workflow = StateGraph(state_schema)

    workflow.add_node("supervisor_plan", supervisor_plan_node)
    workflow.add_node("admin", admin_node)
    workflow.add_node("database_prepare", database_prepare_node)
    workflow.add_node("security", security_node)
    workflow.add_node("database_run", database_run_node)
    workflow.add_node("analytics", analytics_node)
    workflow.add_node("supervisor_complete", supervisor_complete_node)
    workflow.add_node("visualization", visualization_node)

    workflow.add_edge(START, "supervisor_plan")
    workflow.add_conditional_edges(
        "supervisor_plan",
        _route_after_plan,
        {
            "admin": "admin",
            "database_prepare": "database_prepare",
            "end": END,
        },
    )
    workflow.add_edge("admin", END)
    workflow.add_edge("database_prepare", "security")
    workflow.add_conditional_edges(
        "security",
        _route_after_security,
        {
            "database_run": "database_run",
            "end": END,
        },
    )
    workflow.add_conditional_edges(
        "database_run",
        _route_after_run,
        {
            "retry": "database_prepare",
            "analytics": "analytics",
        },
    )
    workflow.add_edge("analytics", "supervisor_complete")
    workflow.add_conditional_edges(
        "supervisor_complete",
        _route_after_complete,
        {
            "loop": "database_prepare",
            "visualization": "visualization",
        },
    )
    workflow.add_edge("visualization", END)

    return workflow.compile()


_GRAPH = build_datasentinel_graph()


def run_multi_agent_workflow(
    question: str,
    target_hint: str = "auto",
    max_steps: int = 25,
) -> dict[str, Any]:
    """Execute the 6-agent LangGraph workflow and format a unified multi-source API response."""
    initial_state: AgentState = {
        "question": question,
        "target_hint": target_hint,
        "step_count": 0,
        "max_steps": max_steps,
        "followup_count": 0,
        "max_followups": 2,
        "agent_trace": [],
        "db_results": {},
        "sources": [],
    }
    final_state = _GRAPH.invoke(
        initial_state,
        config={"recursion_limit": max(80, max_steps * 6)},
    )
    llm_info = get_llm_manager().describe()
    included_sources = final_state.get("included_sources", [])
    excluded_sources = final_state.get("excluded_sources", [])

    if final_state.get("blocked"):
        validation = final_state.get("validation", {})
        return {
            "phase": "Phase 5 - Multi-agent system",
            "status": "blocked",
            "target": validation.get("target", target_hint),
            "source_name": validation.get("source_name", ""),
            "dialect": "",
            "generator_mode": final_state.get("generator_mode", "security_gate"),
            "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
            "llm_model": llm_info["model"] if llm_info["configured"] else "",
            "answer": final_state.get("answer", "Query blocked by Security Agent."),
            "sql": final_state.get("sql_candidate", ""),
            "query_spec": final_state.get("semi_candidate", {}),
            "validation": validation,
            "attempts": final_state.get("retry_count", 0) + 1,
            "execution_ms": 0.0,
            "columns": [],
            "rows": [],
            "sources": [],
            "included_sources": included_sources,
            "excluded_sources": excluded_sources,
            "source_results": [],
            "chart_spec": None,
            "charts": [],
            "analytics_summary": {},
            "admin_report": {},
            "agent_trace": final_state.get("agent_trace", []),
        }

    if final_state.get("route") == "no_sources":
        return {
            "phase": "Phase 5 - Multi-agent system",
            "status": "failed",
            "target": "none",
            "source_name": "",
            "dialect": "",
            "generator_mode": "supervisor",
            "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
            "llm_model": llm_info["model"] if llm_info["configured"] else "",
            "answer": final_state.get("answer", "No external data sources connected."),
            "sql": "",
            "query_spec": {},
            "validation": {"approved": False, "reason": "No data sources connected."},
            "attempts": 1,
            "execution_ms": 0.0,
            "columns": [],
            "rows": [],
            "sources": [],
            "included_sources": included_sources,
            "excluded_sources": excluded_sources,
            "source_results": [],
            "chart_spec": None,
            "charts": [],
            "analytics_summary": {},
            "admin_report": {},
            "agent_trace": final_state.get("agent_trace", []),
        }

    if final_state.get("route") == "admin":
        return {
            "phase": "Phase 5 - Multi-agent system",
            "status": "executed",
            "target": "admin",
            "source_name": "DataSentinel System",
            "dialect": "admin",
            "generator_mode": "admin_agent",
            "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
            "llm_model": llm_info["model"] if llm_info["configured"] else "",
            "answer": final_state.get("answer", ""),
            "sql": "",
            "query_spec": {},
            "validation": {"approved": True, "reason": "Admin inspection"},
            "attempts": 1,
            "execution_ms": 0.0,
            "columns": [],
            "rows": [],
            "sources": [],
            "included_sources": included_sources,
            "excluded_sources": excluded_sources,
            "source_results": [],
            "chart_spec": None,
            "charts": [],
            "analytics_summary": {},
            "admin_report": final_state.get("admin_report", {}),
            "agent_trace": final_state.get("agent_trace", []),
        }

    db_results = final_state.get("db_results", {})
    ordered_values = list(db_results.values())
    primary_payload = ordered_values[0] if ordered_values else {}
    unique_types: list[str] = []
    for val in ordered_values:
        st = val.get("source_type", "")
        if st and st not in unique_types:
            unique_types.append(st)

    total_ms = round(sum(float(v.get("execution_ms", 0.0)) for v in ordered_values), 2)
    first_sql = next((v.get("sql", "") for v in ordered_values if v.get("sql")), "")
    first_spec = next((v.get("query_spec", {}) for v in ordered_values if v.get("query_spec")), {})

    source_results = [
        {
            "source_id": v.get("source_id", key),
            "source_type": v.get("source_type", ""),
            "source_name": v.get("source_name", ""),
            "department": v.get("department", ""),
            "display_name": v.get("display_name", v.get("source_name", "")),
            "sql": v.get("sql", ""),
            "query_spec": v.get("query_spec", {}),
            "columns": v.get("columns", []),
            "rows": v.get("rows", []),
            "execution_ms": v.get("execution_ms", 0.0),
            "generator_mode": v.get("generator_mode", ""),
        }
        for key, v in db_results.items()
    ]

    return {
        "phase": "Phase 5 - Multi-agent system",
        "status": "executed" if db_results else "failed",
        "target": "+".join(unique_types) if unique_types else target_hint,
        "source_name": ", ".join(
            v.get("display_name") or v.get("source_name", "") for v in ordered_values if v.get("source_name")
        ),
        "dialect": primary_payload.get("source_type", ""),
        "generator_mode": primary_payload.get("generator_mode", "multi_agent"),
        "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
        "llm_model": llm_info["model"] if llm_info["configured"] else "",
        "answer": final_state.get("answer", ""),
        "sql": first_sql,
        "query_spec": first_spec,
        "validation": final_state.get("validation", {"approved": True, "reason": "Approved"}),
        "attempts": 1,
        "execution_ms": total_ms,
        "columns": primary_payload.get("columns", []),
        "rows": primary_payload.get("rows", []),
        "sources": final_state.get("sources", []),
        "included_sources": included_sources,
        "excluded_sources": excluded_sources,
        "source_results": source_results,
        "chart_spec": final_state.get("chart_spec"),
        "charts": final_state.get("charts", []),
        "analytics_summary": final_state.get("analytics_summary", {}),
        "admin_report": {},
        "agent_trace": final_state.get("agent_trace", []),
    }
