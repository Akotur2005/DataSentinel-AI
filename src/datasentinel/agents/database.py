"""Database Agent (prepare + run) and Security Gate node for Multi-Source workflow."""

import contextvars
import inspect
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from datasentinel.agents.memory import format_conversation_context
from datasentinel.agents.security import (
    sanitize_untrusted_text,
    validate_semi_structured_query,
    validate_sql,
    validate_vector_query,
)
from datasentinel.agents.state import AgentState, add_trace
from datasentinel.db.audit import log_query_event
from datasentinel.db.manager import get_connection_manager
from datasentinel.embeddings.search import semantic_search
from datasentinel.semi_structured.pipeline import generate_semi_query
from datasentinel.sql.pipeline import generate_sql

_CONNECTION_FAILURE_MARKERS = (
    "timed out",
    "timeout",
    "can't connect",
    "connection refused",
    "could not connect",
    "server closed the connection",
    "lost connection",
    "network is unreachable",
)


def _is_connection_failure(err_msg: str) -> bool:
    lowered = err_msg.lower()
    return any(marker in lowered for marker in _CONNECTION_FAILURE_MARKERS)


def _normalize_task(raw_task: Any) -> dict[str, str]:
    if isinstance(raw_task, dict):
        return {
            "task_key": str(raw_task.get("task_key") or raw_task.get("source_id") or raw_task.get("source_type") or ""),
            "source_type": str(raw_task.get("source_type") or ""),
            "source_id": str(raw_task.get("source_id") or ""),
            "source_name": str(raw_task.get("source_name") or ""),
            "department": str(raw_task.get("department") or ""),
            "display_name": str(raw_task.get("display_name") or raw_task.get("source_name") or ""),
        }
    stype = str(raw_task or "")
    return {
        "task_key": stype,
        "source_type": stype,
        "source_id": "",
        "source_name": stype,
        "department": "",
        "display_name": stype,
    }


def _skip_unreachable_task(
    state: AgentState,
    task: dict[str, str],
    reason: str,
) -> dict[str, Any]:
    """Safely skip an offline/timed-out source so healthy sources still finish cleanly."""
    task_key = task["task_key"]
    src_id = task["source_id"] or task_key
    stype = task["source_type"] or "unknown"
    display_name = task["display_name"] or task["source_name"] or stype

    log_query_event(
        source_type=stype,
        source_name=display_name,
        query_text="(schema/connect timeout)",
        status="failed",
        blocked_reason=reason,
    )

    pending = _remove_task_from_pending(list(state.get("pending_tasks", [])), task_key)
    completed = list(state.get("completed_tasks", []))
    if task_key and task_key not in completed:
        completed.append(task_key)

    included = list(state.get("included_sources", []))
    excluded = list(state.get("excluded_sources", []))
    remaining_inc: list[dict[str, Any]] = []
    short_reason = "unreachable (timeout)" if "time" in reason.lower() else "unreachable"
    moved_entry: dict[str, Any] | None = None
    for s in included:
        if str(s.get("id")) == src_id:
            moved_entry = {**s, "exclude_reason": short_reason}
        else:
            remaining_inc.append(s)
    if moved_entry is not None and not any(str(e.get("id")) == src_id for e in excluded):
        excluded.append(moved_entry)

    return {
        "current_task": "",
        "pending_tasks": pending,
        "completed_tasks": completed,
        "included_sources": remaining_inc,
        "excluded_sources": excluded,
        "last_error": "",
        "retry_count": 0,
        "step_count": state.get("step_count", 0) + 1,
        "agent_trace": add_trace(
            state,
            agent="Database",
            action=f"skip_unreachable_{stype}",
            status="failed",
            detail=f"[{display_name}] Skipped offline/timed-out source: {reason[:160]}",
        ),
    }


def database_prepare_node(state: AgentState) -> dict[str, Any]:
    """Prepare a query candidate for the next pending data source task."""
    manager = get_connection_manager()
    question = state["question"]
    pending = list(state.get("pending_tasks", []))
    raw_task = state.get("current_task") or (pending[0] if pending else "")
    task = _normalize_task(raw_task)
    stype = task["source_type"]
    source_id = task["source_id"] or None
    last_error = state.get("last_error") or None

    if not stype:
        return {
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Database",
                action="prepare_skipped",
                status="skipped",
                detail="No pending data source task.",
            ),
        }

    if stype == "structured":
        try:
            schema_info = manager.structured_schema(source_id=source_id)
        except Exception as exc:
            return _skip_unreachable_task(state, task, str(exc))
        conv_ctx = format_conversation_context(state.get("conversation_history", []))
        gloss_ctx = state.get("glossary_context", "")
        sql_candidate, mode = generate_sql(
            question=question,
            schema_info=schema_info,
            previous_sql=state.get("sql_candidate") or None,
            error_feedback=last_error,
            glossary_context=gloss_ctx,
            conversation_context=conv_ctx,
        )
        return {
            "current_task": task,
            "sql_candidate": sql_candidate,
            "generator_mode": mode,
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Database",
                action="prepare_structured_sql",
                detail=f"[{task['display_name'] or schema_info.get('name', 'SQL')}] Prepared SQL via {mode}.",
            ),
        }

    if stype == "semi_structured":
        try:
            schema_info = manager.semi_structured_schema(source_id=source_id)
        except Exception as exc:
            return _skip_unreachable_task(state, task, str(exc))
        conv_ctx = format_conversation_context(state.get("conversation_history", []))
        gloss_ctx = state.get("glossary_context", "")
        parse_err = last_error
        for _ in range(3):
            try:
                spec, mode = generate_semi_query(
                    question=question,
                    schema_info=schema_info,
                    previous_query=state.get("semi_candidate") or None,
                    error_feedback=parse_err,
                    glossary_context=gloss_ctx,
                    conversation_context=conv_ctx,
                )
                return {
                    "current_task": task,
                    "semi_candidate": spec,
                    "generator_mode": mode,
                    "last_error": "",
                    "step_count": state.get("step_count", 0) + 1,
                    "agent_trace": add_trace(
                        state,
                        agent="Database",
                        action="prepare_semi_structured_query",
                        detail=f"[{task['display_name'] or schema_info.get('name', 'Doc')}] Prepared {spec.get('operation', 'query')} via {mode}.",
                    ),
                }
            except Exception as exc:
                parse_err = str(exc)

        return {
            "current_task": task,
            "semi_candidate": {},
            "generator_mode": "error",
            "last_error": parse_err or "Failed to generate semi-structured query.",
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Database",
                action="prepare_semi_structured_query",
                status="failed",
                detail=parse_err or "JSON parse failed.",
            ),
        }

    if stype == "unstructured":
        return {
            "current_task": task,
            "vector_query": question,
            "generator_mode": "semantic_search",
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Database",
                action="prepare_vector_search",
                detail=f"[{task['display_name'] or 'Vector DB'}] Prepared similarity search (k=5).",
            ),
        }

    return {"step_count": state.get("step_count", 0) + 1}


def security_node(state: AgentState) -> dict[str, Any]:
    """Rule-based Security Agent gate run before any database execution."""
    manager = get_connection_manager()
    task = _normalize_task(state.get("current_task", ""))
    stype = task["source_type"]
    source_id = task["source_id"] or None
    src = manager.get_source(stype, source_id=source_id) if stype in {"structured", "semi_structured", "unstructured"} else None
    src_label = (src.display_name if src else "") or task["display_name"] or stype

    if stype == "structured":
        sql_candidate = state.get("sql_candidate", "")
        res = validate_sql(sql_candidate)
        if not res.approved:
            log_query_event(
                source_type="structured",
                source_name=src_label,
                query_text=sql_candidate,
                status="blocked",
                blocked_reason=res.reason,
            )
            return {
                "blocked": True,
                "validation": {
                    "approved": False,
                    "reason": res.reason,
                    "target": "structured",
                    "source_name": src_label,
                },
                "answer": f"Query blocked by Security Agent ({src_label}): {res.reason}",
                "step_count": state.get("step_count", 0) + 1,
                "agent_trace": add_trace(
                    state,
                    agent="Security",
                    action="validate_sql",
                    status="blocked",
                    detail=f"[{src_label}] {res.reason}",
                ),
            }
        return {
            "blocked": False,
            "sql_candidate": res.sanitized_sql,
            "validation": {
                "approved": True,
                "reason": res.reason,
                "target": "structured",
                "source_name": src_label,
            },
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Security",
                action="validate_sql",
                status="approved",
                detail=f"[{src_label}] {res.reason}",
            ),
        }

    if stype == "semi_structured":
        spec = state.get("semi_candidate", {})
        allowed_entities = list(
            manager.semi_structured_schema(source_id=source_id).get("entities", {}).keys()
        )
        res = validate_semi_structured_query(spec, allowed_entities=allowed_entities)
        if not res.approved:
            log_query_event(
                source_type="semi_structured",
                source_name=src_label,
                query_text=json.dumps(spec),
                status="blocked",
                blocked_reason=res.reason,
            )
            return {
                "blocked": True,
                "validation": {
                    "approved": False,
                    "reason": res.reason,
                    "target": "semi_structured",
                    "source_name": src_label,
                },
                "answer": f"Query blocked by Security Agent ({src_label}): {res.reason}",
                "step_count": state.get("step_count", 0) + 1,
                "agent_trace": add_trace(
                    state,
                    agent="Security",
                    action="validate_semi_structured",
                    status="blocked",
                    detail=f"[{src_label}] {res.reason}",
                ),
            }
        return {
            "blocked": False,
            "semi_candidate": res.sanitized_query,
            "validation": {
                "approved": True,
                "reason": res.reason,
                "target": "semi_structured",
                "source_name": src_label,
            },
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Security",
                action="validate_semi_structured",
                status="approved",
                detail=f"[{src_label}] {res.reason}",
            ),
        }

    if stype == "unstructured":
        v_query = state.get("vector_query", "")
        res = validate_vector_query(v_query, k=5)
        if not res.approved:
            log_query_event(
                source_type="unstructured",
                source_name=src_label,
                query_text=v_query,
                status="blocked",
                blocked_reason=res.reason,
            )
            return {
                "blocked": True,
                "validation": {
                    "approved": False,
                    "reason": res.reason,
                    "target": "unstructured",
                    "source_name": src_label,
                },
                "answer": f"Query blocked by Security Agent ({src_label}): {res.reason}",
                "step_count": state.get("step_count", 0) + 1,
                "agent_trace": add_trace(
                    state,
                    agent="Security",
                    action="validate_vector_query",
                    status="blocked",
                    detail=f"[{src_label}] {res.reason}",
                ),
            }
        return {
            "blocked": False,
            "validation": {
                "approved": True,
                "reason": res.reason,
                "target": "unstructured",
                "source_name": src_label,
            },
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Security",
                action="validate_vector_query",
                status="approved",
                detail=f"[{src_label}] {res.reason}",
            ),
        }

    return {
        "blocked": True,
        "validation": {"approved": False, "reason": "Unknown target task."},
        "step_count": state.get("step_count", 0) + 1,
    }


def _call_semantic_search(query: str, source_id: str | None) -> tuple[list[dict[str, Any]], float]:
    params = inspect.signature(semantic_search).parameters
    if "source_id" in params and source_id and source_id != "vec-active":
        return semantic_search(query=query, k=5, source_id=source_id)  # type: ignore[call-arg]
    return semantic_search(query=query, k=5)


def _sanitize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            sanitized.append(row)
            continue
        clean_row: dict[str, Any] = {}
        for k, v in row.items():
            if isinstance(v, str):
                clean_txt, _ = sanitize_untrusted_text(v)
                clean_row[k] = clean_txt
            else:
                clean_row[k] = v
        sanitized.append(clean_row)
    return sanitized


def _remove_task_from_pending(pending: list[Any], task_key: str) -> list[Any]:
    return [
        t for t in pending
        if _normalize_task(t)["task_key"] != task_key
    ]


def database_run_node(state: AgentState) -> dict[str, Any]:
    """Execute the Security-approved query against the target read-only source."""
    manager = get_connection_manager()
    task = _normalize_task(state.get("current_task", ""))
    task_key = task["task_key"]
    stype = task["source_type"]
    source_id = task["source_id"] or None
    src = manager.get_source(stype, source_id=source_id) if stype in {"structured", "semi_structured", "unstructured"} else None
    src_name = (src.name if src else "") or task["source_name"] or stype
    dept = (src.department if src else "") or task["department"]
    display_name = (src.display_name if src else "") or task["display_name"] or src_name

    db_results = dict(state.get("db_results", {}))
    sources = list(state.get("sources", []))
    pending = list(state.get("pending_tasks", []))
    completed = list(state.get("completed_tasks", []))
    retry_count = state.get("retry_count", 0)
    max_retries = state.get("max_retries", 2)

    try:
        if stype == "structured":
            sql = state["sql_candidate"]
            columns, raw_rows, elapsed_ms = manager.execute_sql(sql, source_id=source_id)
            rows = _sanitize_rows(raw_rows)
            log_query_event(
                source_type="structured",
                source_name=display_name,
                query_text=sql,
                status="executed",
                row_count=len(rows),
                execution_ms=elapsed_ms,
            )
            db_results[task_key] = {
                "source_id": task["source_id"],
                "source_type": "structured",
                "source_name": src_name,
                "department": dept,
                "display_name": display_name,
                "sql": sql,
                "columns": columns,
                "rows": rows,
                "execution_ms": elapsed_ms,
                "generator_mode": state.get("generator_mode", ""),
            }
            sources.append(
                {
                    "source_id": task["source_id"],
                    "source_type": "structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "row_count": len(rows),
                }
            )

        elif stype == "semi_structured":
            spec = state["semi_candidate"]
            raw_docs, elapsed_ms = manager.execute_semi_structured(spec, source_id=source_id)
            docs = _sanitize_rows(raw_docs)
            log_query_event(
                source_type="semi_structured",
                source_name=display_name,
                query_text=json.dumps(spec),
                status="executed",
                row_count=len(docs),
                execution_ms=elapsed_ms,
            )
            columns = list(docs[0].keys()) if docs else []
            db_results[task_key] = {
                "source_id": task["source_id"],
                "source_type": "semi_structured",
                "source_name": src_name,
                "department": dept,
                "display_name": display_name,
                "query_spec": spec,
                "columns": columns,
                "rows": docs,
                "execution_ms": elapsed_ms,
                "generator_mode": state.get("generator_mode", ""),
            }
            sources.append(
                {
                    "source_id": task["source_id"],
                    "source_type": "semi_structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "collection": spec.get("collection"),
                    "row_count": len(docs),
                }
            )

        elif stype == "unstructured":
            v_query = state.get("vector_query", state["question"])
            raw_hits, elapsed_ms = _call_semantic_search(v_query, source_id=source_id)
            hits: list[dict[str, Any]] = []
            for h in raw_hits:
                safe_txt, _ = sanitize_untrusted_text(str(h.get("text", "")))
                hits.append({**h, "text": safe_txt})
            log_query_event(
                source_type="unstructured",
                source_name=display_name,
                query_text=json.dumps({"query": v_query, "k": 5}),
                status="executed",
                row_count=len(hits),
                execution_ms=elapsed_ms,
            )
            db_results[task_key] = {
                "source_id": task["source_id"],
                "source_type": "unstructured",
                "source_name": src_name,
                "department": dept,
                "display_name": display_name,
                "query_spec": {"operation": "similarity_search", "k": 5, "query": v_query},
                "columns": ["source_entity", "source_doc_id", "title", "score", "text"],
                "rows": [
                    {
                        "source_entity": h["source_entity"],
                        "source_doc_id": h["source_doc_id"],
                        "title": h["title"],
                        "score": h["score"],
                        "text": h["text"],
                    }
                    for h in hits
                ],
                "hits": hits,
                "execution_ms": elapsed_ms,
                "generator_mode": "semantic_search",
            }
            for h in hits:
                sources.append(
                    {
                        "source_id": task["source_id"],
                        "source_type": "unstructured",
                        "source_name": src_name,
                        "department": dept,
                        "source_entity": h["source_entity"],
                        "source_doc_id": h["source_doc_id"],
                        "title": h["title"],
                        "score": h["score"],
                    }
                )

        pending = _remove_task_from_pending(pending, task_key)
        if task_key and task_key not in completed:
            completed.append(task_key)

        return {
            "db_results": db_results,
            "sources": sources,
            "pending_tasks": pending,
            "completed_tasks": completed,
            "current_task": "",
            "retry_count": 0,
            "last_error": "",
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Database",
                action=f"run_{stype}",
                status="ok",
                detail=f"[{display_name}] Returned {len(db_results[task_key]['rows'])} record(s).",
            ),
        }

    except Exception as exc:
        err_msg = str(exc)
        log_query_event(
            source_type=stype or "unknown",
            source_name=display_name,
            query_text=state.get("sql_candidate")
            or json.dumps(state.get("semi_candidate", {}))
            or state.get("vector_query", ""),
            status="failed",
            blocked_reason=err_msg,
        )
        if _is_connection_failure(err_msg):
            return _skip_unreachable_task(state, task, err_msg)

        next_retry = retry_count + 1
        exhausted = next_retry > max_retries
        if exhausted:
            pending = _remove_task_from_pending(pending, task_key)
        return {
            "retry_count": 0 if exhausted else next_retry,
            "last_error": err_msg,
            "pending_tasks": pending,
            "current_task": "" if exhausted else task,
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Database",
                action=f"run_{stype}",
                status="failed",
                detail=f"[{display_name}] Attempt {next_retry} failed: {err_msg}",
            ),
        }


def _execute_single_task(
    question: str,
    raw_task: Any,
    max_retries: int = 2,
    glossary_context: str = "",
    conversation_context: str = "",
) -> dict[str, Any]:
    """Run prepare -> security validate -> execute for one source independently (thread-safe)."""
    manager = get_connection_manager()
    task = _normalize_task(raw_task)
    task_key = task["task_key"]
    stype = task["source_type"]
    source_id = task["source_id"] or None
    src = (
        manager.get_source(stype, source_id=source_id)
        if stype in {"structured", "semi_structured", "unstructured"}
        else None
    )
    src_name = (src.name if src else "") or task["source_name"] or stype
    dept = (src.department if src else "") or task["department"]
    display_name = (src.display_name if src else "") or task["display_name"] or src_name
    traces: list[dict[str, Any]] = []

    def _trace(agent: str, action: str, detail: str, status: str = "ok") -> None:
        traces.append({"agent": agent, "action": action, "status": status, "detail": detail})

    def _skip(reason: str) -> dict[str, Any]:
        log_query_event(
            source_type=stype or "unknown",
            source_name=display_name,
            query_text="(schema/connect timeout)",
            status="failed",
            blocked_reason=reason,
        )
        _trace(
            "Database",
            f"skip_unreachable_{stype}",
            f"[{display_name}] Skipped offline/timed-out source: {reason[:160]}",
            status="failed",
        )
        return {"outcome": "skipped", "task": task, "task_key": task_key, "reason": reason, "traces": traces}

    prev_sql: str | None = None
    prev_semi: dict[str, Any] | None = None
    last_error: str | None = None

    for attempt in range(max_retries + 1):
        sql_candidate = ""
        semi_candidate: dict[str, Any] = {}
        vector_query = question
        mode = ""

        if stype == "structured":
            try:
                schema_info = manager.structured_schema(source_id=source_id)
            except Exception as exc:
                return _skip(str(exc))
            sql_candidate, mode = generate_sql(
                question=question,
                schema_info=schema_info,
                previous_sql=prev_sql,
                error_feedback=last_error,
                glossary_context=glossary_context,
                conversation_context=conversation_context,
            )
            prev_sql = sql_candidate
            _trace("Database", "prepare_structured_sql", f"[{display_name}] Prepared SQL via {mode}.")
            sec = validate_sql(sql_candidate)
            if not sec.approved:
                log_query_event(
                    source_type="structured",
                    source_name=display_name,
                    query_text=sql_candidate,
                    status="blocked",
                    blocked_reason=sec.reason,
                )
                _trace("Security", "validate_sql", f"[{display_name}] {sec.reason}", status="blocked")
                return {
                    "outcome": "blocked",
                    "task": task,
                    "task_key": task_key,
                    "sql_candidate": sql_candidate,
                    "validation": {"approved": False, "reason": sec.reason, "target": "structured", "source_name": display_name},
                    "answer": f"Query blocked by Security Agent ({display_name}): {sec.reason}",
                    "traces": traces,
                }
            sql_candidate = sec.sanitized_sql
            _trace("Security", "validate_sql", f"[{display_name}] {sec.reason}", status="approved")

        elif stype == "semi_structured":
            try:
                schema_info = manager.semi_structured_schema(source_id=source_id)
            except Exception as exc:
                return _skip(str(exc))
            parse_err = last_error
            parsed_ok = False
            for _ in range(3):
                try:
                    semi_candidate, mode = generate_semi_query(
                        question=question,
                        schema_info=schema_info,
                        previous_query=prev_semi,
                        error_feedback=parse_err,
                        glossary_context=glossary_context,
                        conversation_context=conversation_context,
                    )
                    parsed_ok = True
                    break
                except Exception as exc:
                    parse_err = str(exc)
            if not parsed_ok:
                _trace("Database", "prepare_semi_structured_query", parse_err or "JSON parse failed.", status="failed")
                return {"outcome": "failed", "task": task, "task_key": task_key, "error": parse_err or "JSON parse failed.", "traces": traces}
            prev_semi = semi_candidate
            _trace("Database", "prepare_semi_structured_query", f"[{display_name}] Prepared {semi_candidate.get('operation', 'query')} via {mode}.")
            allowed_entities = list(schema_info.get("entities", {}).keys())
            sec_semi = validate_semi_structured_query(semi_candidate, allowed_entities=allowed_entities)
            if not sec_semi.approved:
                log_query_event(
                    source_type="semi_structured",
                    source_name=display_name,
                    query_text=json.dumps(semi_candidate),
                    status="blocked",
                    blocked_reason=sec_semi.reason,
                )
                _trace("Security", "validate_semi_structured", f"[{display_name}] {sec_semi.reason}", status="blocked")
                return {
                    "outcome": "blocked",
                    "task": task,
                    "task_key": task_key,
                    "semi_candidate": semi_candidate,
                    "validation": {"approved": False, "reason": sec_semi.reason, "target": "semi_structured", "source_name": display_name},
                    "answer": f"Query blocked by Security Agent ({display_name}): {sec_semi.reason}",
                    "traces": traces,
                }
            semi_candidate = sec_semi.sanitized_query
            _trace("Security", "validate_semi_structured", f"[{display_name}] {sec_semi.reason}", status="approved")

        elif stype == "unstructured":
            mode = "semantic_search"
            _trace("Database", "prepare_vector_search", f"[{display_name}] Prepared similarity search (k=5).")
            sec_vec = validate_vector_query(vector_query, k=5)
            if not sec_vec.approved:
                log_query_event(
                    source_type="unstructured",
                    source_name=display_name,
                    query_text=vector_query,
                    status="blocked",
                    blocked_reason=sec_vec.reason,
                )
                _trace("Security", "validate_vector_query", f"[{display_name}] {sec_vec.reason}", status="blocked")
                return {
                    "outcome": "blocked",
                    "task": task,
                    "task_key": task_key,
                    "validation": {"approved": False, "reason": sec_vec.reason, "target": "unstructured", "source_name": display_name},
                    "answer": f"Query blocked by Security Agent ({display_name}): {sec_vec.reason}",
                    "traces": traces,
                }
            _trace("Security", "validate_vector_query", f"[{display_name}] {sec_vec.reason}", status="approved")

        else:
            return {"outcome": "failed", "task": task, "task_key": task_key, "error": "Unknown target task.", "traces": traces}

        try:
            db_entry: dict[str, Any]
            if stype == "structured":
                columns, raw_rows, elapsed_ms = manager.execute_sql(sql_candidate, source_id=source_id)
                rows = _sanitize_rows(raw_rows)
                log_query_event(
                    source_type="structured",
                    source_name=display_name,
                    query_text=sql_candidate,
                    status="executed",
                    row_count=len(rows),
                    execution_ms=elapsed_ms,
                )
                db_entry = {
                    "source_id": task["source_id"],
                    "source_type": "structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "sql": sql_candidate,
                    "columns": columns,
                    "rows": rows,
                    "execution_ms": elapsed_ms,
                    "generator_mode": mode,
                }
                row_count = len(rows)
                src_entries = [{
                    "source_id": task["source_id"],
                    "source_type": "structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "row_count": row_count,
                }]
            elif stype == "semi_structured":
                raw_docs, elapsed_ms = manager.execute_semi_structured(semi_candidate, source_id=source_id)
                docs = _sanitize_rows(raw_docs)
                log_query_event(
                    source_type="semi_structured",
                    source_name=display_name,
                    query_text=json.dumps(semi_candidate),
                    status="executed",
                    row_count=len(docs),
                    execution_ms=elapsed_ms,
                )
                columns = list(docs[0].keys()) if docs else []
                db_entry = {
                    "source_id": task["source_id"],
                    "source_type": "semi_structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "query_spec": semi_candidate,
                    "columns": columns,
                    "rows": docs,
                    "execution_ms": elapsed_ms,
                    "generator_mode": mode,
                }
                row_count = len(docs)
                src_entries = [{
                    "source_id": task["source_id"],
                    "source_type": "semi_structured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "collection": semi_candidate.get("collection"),
                    "row_count": row_count,
                }]
            else:
                raw_hits, elapsed_ms = _call_semantic_search(vector_query, source_id=source_id)
                hits: list[dict[str, Any]] = []
                for h in raw_hits:
                    safe_txt, _ = sanitize_untrusted_text(str(h.get("text", "")))
                    hits.append({**h, "text": safe_txt})
                log_query_event(
                    source_type="unstructured",
                    source_name=display_name,
                    query_text=json.dumps({"query": vector_query, "k": 5}),
                    status="executed",
                    row_count=len(hits),
                    execution_ms=elapsed_ms,
                )
                row_count = len(hits)
                db_entry = {
                    "source_id": task["source_id"],
                    "source_type": "unstructured",
                    "source_name": src_name,
                    "department": dept,
                    "display_name": display_name,
                    "query_spec": {"operation": "similarity_search", "k": 5, "query": vector_query},
                    "columns": ["source_entity", "source_doc_id", "title", "score", "text"],
                    "rows": [
                        {
                            "source_entity": h["source_entity"],
                            "source_doc_id": h["source_doc_id"],
                            "title": h["title"],
                            "score": h["score"],
                            "text": h["text"],
                        }
                        for h in hits
                    ],
                    "hits": hits,
                    "execution_ms": elapsed_ms,
                    "generator_mode": "semantic_search",
                }
                src_entries = [
                    {
                        "source_id": task["source_id"],
                        "source_type": "unstructured",
                        "source_name": src_name,
                        "department": dept,
                        "source_entity": h["source_entity"],
                        "source_doc_id": h["source_doc_id"],
                        "title": h["title"],
                        "score": h["score"],
                    }
                    for h in hits
                ]

            _trace("Database", f"run_{stype}", f"[{display_name}] Returned {row_count} record(s).")
            return {
                "outcome": "executed",
                "task": task,
                "task_key": task_key,
                "db_result": db_entry,
                "source_entries": src_entries,
                "validation": {"approved": True, "reason": "Approved", "target": stype, "source_name": display_name},
                "traces": traces,
            }
        except Exception as exc:
            err_msg = str(exc)
            log_query_event(
                source_type=stype or "unknown",
                source_name=display_name,
                query_text=sql_candidate or json.dumps(semi_candidate or {}) or vector_query,
                status="failed",
                blocked_reason=err_msg,
            )
            if _is_connection_failure(err_msg):
                return _skip(err_msg)
            last_error = err_msg
            _trace("Database", f"run_{stype}", f"[{display_name}] Attempt {attempt + 1} failed: {err_msg}", status="failed")

    return {"outcome": "failed", "task": task, "task_key": task_key, "error": last_error or "Execution failed.", "traces": traces}


def parallel_execute_node(state: AgentState) -> dict[str, Any]:
    """Prepare, security-validate, and execute multiple planned sources concurrently."""
    question = state["question"]
    tasks = list(state.get("pending_tasks", []))
    if not tasks and state.get("current_task"):
        tasks = [state["current_task"]]

    max_retries = state.get("max_retries", 2)
    gloss_ctx = state.get("glossary_context", "")
    conv_ctx = format_conversation_context(state.get("conversation_history", []))
    worker_count = max(1, min(6, len(tasks)))
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = [
            pool.submit(
                contextvars.copy_context().run,
                _execute_single_task,
                question,
                t,
                max_retries,
                gloss_ctx,
                conv_ctx,
            )
            for t in tasks
        ]
        outcomes = [f.result() for f in futures]

    db_results = dict(state.get("db_results", {}))
    sources = list(state.get("sources", []))
    completed = list(state.get("completed_tasks", []))
    included = list(state.get("included_sources", []))
    excluded = list(state.get("excluded_sources", []))
    trace = list(state.get("agent_trace", []))

    blocked_outcomes: list[dict[str, Any]] = []
    last_validation: dict[str, Any] = {}

    for res in outcomes:
        for ev in res.get("traces", []):
            trace.append(
                {
                    "step": len(trace) + 1,
                    "agent": ev["agent"],
                    "action": ev["action"],
                    "status": ev["status"],
                    "detail": ev["detail"],
                }
            )
        tkey = res.get("task_key", "")
        if tkey and tkey not in completed:
            completed.append(tkey)
        outcome = res.get("outcome")
        if outcome == "executed":
            db_results[tkey] = res["db_result"]
            sources.extend(res.get("source_entries", []))
            last_validation = res.get("validation", last_validation)
        elif outcome == "skipped":
            task = res["task"]
            src_id = task["source_id"] or tkey
            short_reason = "unreachable (timeout)" if "time" in str(res.get("reason", "")).lower() else "unreachable"
            remaining_inc: list[dict[str, Any]] = []
            moved_entry: dict[str, Any] | None = None
            for s in included:
                if str(s.get("id")) == src_id:
                    moved_entry = {**s, "exclude_reason": short_reason}
                else:
                    remaining_inc.append(s)
            included = remaining_inc
            if moved_entry is not None and not any(str(e.get("id")) == src_id for e in excluded):
                excluded.append(moved_entry)
        elif outcome == "blocked":
            blocked_outcomes.append(res)

    if not db_results and blocked_outcomes:
        first_blocked = blocked_outcomes[0]
        return {
            "blocked": True,
            "validation": first_blocked["validation"],
            "answer": first_blocked["answer"],
            "sql_candidate": first_blocked.get("sql_candidate", ""),
            "semi_candidate": first_blocked.get("semi_candidate", {}),
            "pending_tasks": [],
            "current_task": "",
            "completed_tasks": completed,
            "included_sources": included,
            "excluded_sources": excluded,
            "step_count": state.get("step_count", 0) + max(1, len(tasks)),
            "agent_trace": trace,
        }

    return {
        "blocked": False,
        "db_results": db_results,
        "sources": sources,
        "pending_tasks": [],
        "current_task": "",
        "completed_tasks": completed,
        "included_sources": included,
        "excluded_sources": excluded,
        "validation": last_validation or {"approved": True, "reason": "Approved across parallel sources"},
        "retry_count": 0,
        "last_error": "",
        "step_count": state.get("step_count", 0) + max(1, len(tasks)),
        "agent_trace": trace,
    }
