"""Shared multi-agent state definition for DataSentinel AI (Phase 5 Multi-Source)."""

from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    """Shared state passed across all 6 agents in the workflow."""

    question: str
    target_hint: str
    department: str
    route: str  # "admin" | "data" | "no_sources"
    pending_tasks: list[Any]  # ordered queue of source task dicts
    current_task: Any
    completed_tasks: list[str]
    included_sources: list[dict[str, Any]]
    excluded_sources: list[dict[str, Any]]

    # Prepared query candidates & validation
    sql_candidate: str
    semi_candidate: dict[str, Any]
    vector_query: str
    generator_mode: str
    validation: dict[str, Any]
    blocked: bool

    # Supervisor routing & agentic loop tracking
    routing_mode: str
    followup_count: int
    max_followups: int
    completeness_verdict: str

    # Retry & error tracking
    retry_count: int
    max_retries: int
    last_error: str

    # Results from Database, Admin, Analytics, Visualization
    db_results: dict[str, dict[str, Any]]
    admin_report: dict[str, Any]
    analytics_summary: dict[str, Any]
    chart_spec: dict[str, Any] | None
    charts: list[dict[str, Any]]

    # Final output fields
    answer: str
    trust_report: dict[str, Any]
    sources: list[dict[str, Any]]
    agent_trace: list[dict[str, Any]]
    step_count: int
    max_steps: int

    # Business glossary, follow-up memory & semantic cache metadata
    glossary_context: str
    glossary_terms: list[dict[str, Any]]
    session_id: str
    conversation_history: list[dict[str, Any]]
    followup_used: bool
    cache_hit: bool


def add_trace(
    state: AgentState,
    agent: str,
    action: str,
    detail: str = "",
    status: str = "ok",
) -> list[dict[str, Any]]:
    """Return updated agent trace list with a new step entry."""
    trace = list(state.get("agent_trace", []))
    trace.append(
        {
            "step": len(trace) + 1,
            "agent": agent,
            "action": action,
            "status": status,
            "detail": detail,
        }
    )
    return trace
