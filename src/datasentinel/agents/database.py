"""Database Agent (prepare + run) and Security Gate node for Multi-Source workflow."""

import inspect
import json
from typing import Any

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
        schema_info = manager.structured_schema(source_id=source_id)
        sql_candidate, mode = generate_sql(
            question=question,
            schema_info=schema_info,
            previous_sql=state.get("sql_candidate") or None,
            error_feedback=last_error,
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
        schema_info = manager.semi_structured_schema(source_id=source_id)
        parse_err = last_error
        for _ in range(3):
            try:
                spec, mode = generate_semi_query(
                    question=question,
                    schema_info=schema_info,
                    previous_query=state.get("semi_candidate") or None,
                    error_feedback=parse_err,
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
            manager.semi_structured_summary(source_id=source_id).get("entities", {}).keys()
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
