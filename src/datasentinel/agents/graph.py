"""6-agent LangGraph workflow orchestration for DataSentinel AI (Multi-Source, Windows-native)."""

import hashlib
import json
from typing import Any

from langgraph.graph import END, START, StateGraph

from datasentinel.agents import supervisor as sup_mod
from datasentinel.agents.admin import admin_node
from datasentinel.agents.analytics import analytics_node
from datasentinel.agents.database import (
    _sanitize_rows,
    database_prepare_node,
    database_run_node,
    parallel_execute_node,
    security_node,
)
from datasentinel.agents.memory import get_session_memory
from datasentinel.agents.security import validate_semi_structured_query, validate_sql
from datasentinel.agents.state import AgentState
from datasentinel.agents.supervisor import (
    _format_combined_answer,
    _synthesize_direct_answer,
    matches_section,
    supervisor_complete_node,
    supervisor_plan_node,
)
from datasentinel.agents.trust import verify_answer_evidence
from datasentinel.agents.visualization import visualization_node
from datasentinel.auth import get_current_user_id
from datasentinel.db.audit import (
    find_semantic_cache_match,
    format_glossary_context,
    list_glossary_terms,
    log_query_event,
    save_semantic_cache_entry,
)
from datasentinel.db.manager import get_connection_manager
from datasentinel.embeddings.ingest import embed_texts
from datasentinel.llm.client import LLMManager, get_llm_manager
from datasentinel.semi_structured.pipeline import UNSAFE_SEMI_HINT_PATTERN
from datasentinel.sql.pipeline import UNSAFE_SQL_HINT_PATTERN


def _route_after_plan(state: AgentState) -> str:
    if state.get("answer") or state.get("route") == "no_sources":
        return "end"
    if state.get("route") == "admin":
        return "admin"
    pending = state.get("pending_tasks") or []
    if len(pending) > 1:
        return "parallel_execute"
    if pending:
        return "database_prepare"
    return "end"


def _route_after_parallel(state: AgentState) -> str:
    if state.get("blocked") and not state.get("db_results"):
        return "end"
    return "analytics"


def _route_after_prepare(state: AgentState) -> str:
    if not state.get("current_task"):
        return "skip"
    return "security"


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
        if len(state.get("pending_tasks") or []) > 1:
            return "parallel_loop"
        return "loop"
    return "visualization"


def build_datasentinel_graph() -> Any:
    """Build and compile the 6-agent LangGraph StateGraph workflow."""
    state_schema: Any = AgentState
    workflow = StateGraph(state_schema)

    workflow.add_node("supervisor_plan", supervisor_plan_node)
    workflow.add_node("admin", admin_node)
    workflow.add_node("database_prepare", database_prepare_node)
    workflow.add_node("parallel_execute", parallel_execute_node)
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
            "parallel_execute": "parallel_execute",
            "end": END,
        },
    )
    workflow.add_conditional_edges(
        "parallel_execute",
        _route_after_parallel,
        {
            "analytics": "analytics",
            "end": END,
        },
    )
    workflow.add_edge("admin", END)
    workflow.add_conditional_edges(
        "database_prepare",
        _route_after_prepare,
        {
            "security": "security",
            "skip": "supervisor_complete",
        },
    )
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
            "parallel_loop": "parallel_execute",
            "visualization": "visualization",
        },
    )
    workflow.add_edge("visualization", END)

    return workflow.compile()


_GRAPH = build_datasentinel_graph()


def _compute_schema_fingerprint(manager: Any, department: str = "") -> str:
    """Compute a short hash of active section sources and glossary rules for cache safety."""
    included = [s for s in manager.list_sources(included_only=True) if matches_section(s.department, department)]
    terms = list_glossary_terms()
    clean_dept = (department or "").strip().lower()
    uid = get_current_user_id()
    sig_parts = [f"user:{uid}", f"section:{clean_dept}"]
    sig_parts.extend(f"{s.id}:{s.source_type}:{s.name}:{s.department}" for s in included)
    sig_parts.extend(f"g:{t['term_id']}:{t['term']}:{t['definition']}" for t in terms)
    return hashlib.sha256("|".join(sig_parts).encode("utf-8")).hexdigest()[:16]


def _format_data_result(
    final_state: dict[str, Any],
    question: str,
    target_hint: str,
    llm_info: dict[str, Any],
    session_id: str,
    memory_turns: int,
    cache_hit: bool,
) -> dict[str, Any]:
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
        "included_sources": final_state.get("included_sources", []),
        "excluded_sources": final_state.get("excluded_sources", []),
        "source_results": source_results,
        "chart_spec": final_state.get("chart_spec"),
        "charts": final_state.get("charts", []),
        "analytics_summary": final_state.get("analytics_summary", {}),
        "trust_report": final_state.get("trust_report", {}),
        "admin_report": {},
        "agent_trace": final_state.get("agent_trace", []),
        "session_id": session_id,
        "memory_turns": memory_turns,
        "followup_used": bool(final_state.get("followup_used", False)),
        "glossary_terms": final_state.get("glossary_terms", []),
        "cache_hit": cache_hit,
    }


def _try_semantic_cache_hit(
    question: str,
    target_hint: str,
    schema_fp: str,
    manager: Any,
    department: str = "",
) -> dict[str, Any] | None:
    """Re-validate and execute live DB queries from a semantically matched cached template."""
    q_vecs, _ = embed_texts([question])
    if not q_vecs:
        return None
    cached = find_semantic_cache_match(q_vecs[0], schema_fp, target_hint)
    if not cached:
        return None

    templates = cached.get("templates") or []
    if not templates:
        return None

    db_results: dict[str, dict[str, Any]] = {}
    sources: list[dict[str, Any]] = []
    included_ids: set[str] = set()
    trace: list[dict[str, Any]] = [
        {
            "step": 1,
            "agent": "Semantic Cache",
            "action": "match_template",
            "status": "ok",
            "detail": (
                f"Matched cached query ('{cached['matched_question'][:60]}', "
                f"similarity={cached['similarity']}); skipped LLM routing & query-gen."
            ),
        }
    ]

    for tpl in templates:
        stype = str(tpl.get("source_type", ""))
        src_id = str(tpl.get("source_id", ""))
        src_obj = manager.get_source(stype, source_id=src_id or None) if stype in {"structured", "semi_structured"} else None
        if not src_obj or not src_obj.included:
            return None
        display_name = src_obj.display_name
        src_name = src_obj.name
        dept = src_obj.department
        included_ids.add(src_obj.id)

        try:
            if stype == "structured":
                raw_sql = str(tpl.get("sql", ""))
                sec = validate_sql(raw_sql)
                if not sec.approved:
                    return None
                trace.append(
                    {
                        "step": len(trace) + 1,
                        "agent": "Security",
                        "action": "validate_sql",
                        "status": "approved",
                        "detail": f"[{display_name}] Re-validated cached SQL.",
                    }
                )
                columns, raw_rows, elapsed_ms = manager.execute_sql(sec.sanitized_sql, source_id=src_obj.id)
                rows = _sanitize_rows(raw_rows)
                log_query_event(
                    source_type="structured",
                    source_name=display_name,
                    query_text=sec.sanitized_sql,
                    status="executed",
                    row_count=len(rows),
                    execution_ms=elapsed_ms,
                )
                db_results[src_obj.id] = {
                    "source_id": src_obj.id,
                    "source_type": "structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "sql": sec.sanitized_sql,
                    "columns": columns,
                    "rows": rows,
                    "execution_ms": elapsed_ms,
                    "generator_mode": "semantic_cache",
                }
                sources.append(
                    {
                        "source_id": src_obj.id,
                        "source_type": "structured",
                        "source_name": src_name,
                        "department": dept,
                        "display_name": display_name,
                        "row_count": len(rows),
                    }
                )
            elif stype == "semi_structured":
                raw_spec = tpl.get("query_spec") or {}
                allowed_entities = list(
                    manager.semi_structured_schema(source_id=src_obj.id).get("entities", {}).keys()
                )
                sec_semi = validate_semi_structured_query(raw_spec, allowed_entities=allowed_entities)
                if not sec_semi.approved:
                    return None
                trace.append(
                    {
                        "step": len(trace) + 1,
                        "agent": "Security",
                        "action": "validate_semi_structured",
                        "status": "approved",
                        "detail": f"[{display_name}] Re-validated cached document query.",
                    }
                )
                raw_docs, elapsed_ms = manager.execute_semi_structured(
                    sec_semi.sanitized_query, source_id=src_obj.id
                )
                docs = _sanitize_rows(raw_docs)
                log_query_event(
                    source_type="semi_structured",
                    source_name=display_name,
                    query_text=json.dumps(sec_semi.sanitized_query),
                    status="executed",
                    row_count=len(docs),
                    execution_ms=elapsed_ms,
                )
                columns = list(docs[0].keys()) if docs else []
                db_results[src_obj.id] = {
                    "source_id": src_obj.id,
                    "source_type": "semi_structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "query_spec": sec_semi.sanitized_query,
                    "columns": columns,
                    "rows": docs,
                    "execution_ms": elapsed_ms,
                    "generator_mode": "semantic_cache",
                }
                sources.append(
                    {
                        "source_id": src_obj.id,
                        "source_type": "semi_structured",
                        "source_name": src_name,
                        "department": dept,
                        "display_name": display_name,
                        "collection": sec_semi.sanitized_query.get("collection"),
                        "row_count": len(docs),
                    }
                )
            else:
                return None

            trace.append(
                {
                    "step": len(trace) + 1,
                    "agent": "Database",
                    "action": f"run_{stype}",
                    "status": "ok",
                    "detail": f"[{display_name}] Executed cached query live ({len(db_results[src_obj.id]['rows'])} row(s)).",
                }
            )
        except Exception:
            return None

    all_sources = [s for s in manager.list_sources() if matches_section(s.department, department)]
    included_serialized = [manager._serialize_source(s) for s in all_sources if s.id in included_ids]
    excluded_serialized = [
        {
            **manager._serialize_source(s),
            "exclude_reason": "paused" if not s.included else "not_targeted",
        }
        for s in all_sources
        if s.id not in included_ids
    ]

    temp_state: AgentState = {
        "question": question,
        "db_results": db_results,
        "agent_trace": trace,
        "step_count": len(trace),
    }
    an_out = analytics_node(temp_state)
    analytics_summary = an_out.get("analytics_summary", {})
    trace = an_out.get("agent_trace", trace)

    glossary_ctx, glossary_terms = format_glossary_context(question)
    direct_answer = _synthesize_direct_answer(
        question,
        db_results,
        analytics_summary,
        glossary_context=glossary_ctx,
    )
    trust_report = verify_answer_evidence(
        direct_answer=direct_answer,
        db_results=db_results,
        analytics_summary=analytics_summary,
        question=question,
    )
    answer = _format_combined_answer(
        question=question,
        db_results=db_results,
        analytics=analytics_summary,
        included_sources=included_serialized,
        excluded_sources=excluded_serialized,
        precomputed_direct=direct_answer,
    )

    temp_state["analytics_summary"] = analytics_summary
    temp_state["agent_trace"] = trace
    viz_out = visualization_node(temp_state)

    return {
        "db_results": db_results,
        "sources": sources,
        "included_sources": included_serialized,
        "excluded_sources": excluded_serialized,
        "analytics_summary": analytics_summary,
        "trust_report": trust_report,
        "answer": answer,
        "chart_spec": viz_out.get("chart_spec"),
        "charts": viz_out.get("charts", []),
        "glossary_terms": glossary_terms,
        "followup_used": False,
        "validation": {"approved": True, "reason": "Re-validated cached query templates"},
        "agent_trace": viz_out.get("agent_trace", trace),
    }


def _scoped_session_id(session_id: str) -> str:
    sid = (session_id or "").strip()
    if not sid:
        return ""
    uid = get_current_user_id()
    return f"{uid}:{sid}" if uid else sid


def _record_turn_memory(session_id: str, question: str, final_state: dict[str, Any]) -> int:
    scoped_sid = _scoped_session_id(session_id)
    if not scoped_sid:
        return 0
    db_results = final_state.get("db_results", {})
    if not db_results:
        return len(get_session_memory().get_history(scoped_sid))
    source_ids = [str(v.get("source_id") or k) for k, v in db_results.items()]
    source_labels = [str(v.get("display_name") or v.get("source_name") or k) for k, v in db_results.items()]
    sql_by_source = {
        str(v.get("source_id") or k): str(v.get("sql"))
        for k, v in db_results.items()
        if v.get("sql")
    }
    semi_by_source = {
        str(v.get("source_id") or k): v.get("query_spec")
        for k, v in db_results.items()
        if v.get("query_spec") and v.get("source_type") == "semi_structured"
    }
    return get_session_memory().append_turn(
        scoped_sid,
        {
            "question": question,
            "source_ids": source_ids,
            "source_labels": source_labels,
            "sql_by_source": sql_by_source,
            "semi_by_source": semi_by_source,
            "answer_preview": str(final_state.get("answer", ""))[:320],
        },
    )


def run_multi_agent_workflow(
    question: str,
    target_hint: str = "auto",
    max_steps: int = 25,
    session_id: str = "",
    use_semantic_cache: bool = True,
    department: str = "",
) -> dict[str, Any]:
    """Execute the 6-agent LangGraph workflow and format a unified multi-source API response."""
    manager = get_connection_manager()
    llm_info = get_llm_manager().describe()
    scoped_sid = _scoped_session_id(session_id)
    history = get_session_memory().get_history(scoped_sid) if scoped_sid else []
    schema_fp = _compute_schema_fingerprint(manager, department=department)

    is_probe = bool(
        UNSAFE_SQL_HINT_PATTERN.search(question)
        or UNSAFE_SEMI_HINT_PATTERN.search(question)
        or ";" in question
        or "--" in question
        or "/*" in question
    )
    using_real_llm_mgr = isinstance(sup_mod.get_llm_manager(), LLMManager)

    section_included = [
        s for s in manager.list_sources(included_only=True) if matches_section(s.department, department)
    ]
    if (
        use_semantic_cache
        and not history
        and target_hint != "admin"
        and not is_probe
        and using_real_llm_mgr
        and section_included
    ):
        cached_state = _try_semantic_cache_hit(
            question, target_hint, schema_fp, manager, department=department
        )
        if cached_state is not None:
            turns = _record_turn_memory(session_id, question, cached_state)
            return _format_data_result(
                cached_state,
                question=question,
                target_hint=target_hint,
                llm_info=llm_info,
                session_id=session_id,
                memory_turns=turns,
                cache_hit=True,
            )

    initial_state: AgentState = {
        "question": question,
        "target_hint": target_hint,
        "department": department,
        "session_id": session_id,
        "conversation_history": history,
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
    if llm_info.get("last_used_provider"):
        llm_info["provider"] = llm_info["last_used_provider"]
        llm_info["model"] = llm_info.get("last_used_model") or llm_info["model"]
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
            "trust_report": {},
            "admin_report": {},
            "agent_trace": final_state.get("agent_trace", []),
            "session_id": session_id,
            "memory_turns": len(history),
            "followup_used": False,
            "glossary_terms": final_state.get("glossary_terms", []),
            "cache_hit": False,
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
            "trust_report": {},
            "admin_report": {},
            "agent_trace": final_state.get("agent_trace", []),
            "session_id": session_id,
            "memory_turns": len(history),
            "followup_used": False,
            "glossary_terms": final_state.get("glossary_terms", []),
            "cache_hit": False,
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
            "trust_report": {},
            "admin_report": final_state.get("admin_report", {}),
            "agent_trace": final_state.get("agent_trace", []),
            "session_id": session_id,
            "memory_turns": len(history),
            "followup_used": False,
            "glossary_terms": final_state.get("glossary_terms", []),
            "cache_hit": False,
        }

    db_results = final_state.get("db_results", {})
    turns = _record_turn_memory(session_id, question, final_state)

    if (
        use_semantic_cache
        and db_results
        and not history
        and not is_probe
        and target_hint != "admin"
        and using_real_llm_mgr
        and final_state.get("trust_report", {}).get("flagged_count", 0) == 0
    ):
        templates: list[dict[str, Any]] = []
        cacheable = True
        for k, v in db_results.items():
            stype = v.get("source_type")
            if stype not in {"structured", "semi_structured"}:
                cacheable = False
                break
            templates.append(
                {
                    "source_id": v.get("source_id", k),
                    "source_type": stype,
                    "sql": v.get("sql", ""),
                    "query_spec": v.get("query_spec", {}),
                }
            )
        if cacheable and templates:
            try:
                q_vecs, _ = embed_texts([question])
                if q_vecs:
                    save_semantic_cache_entry(
                        question=question,
                        schema_fingerprint=schema_fp,
                        embedding=q_vecs[0],
                        route=str(final_state.get("route", "data")),
                        target_hint=target_hint,
                        templates=templates,
                    )
            except Exception:
                pass

    return _format_data_result(
        final_state,
        question=question,
        target_hint=target_hint,
        llm_info=llm_info,
        session_id=session_id,
        memory_turns=turns,
        cache_hit=False,
    )
