"""Supervisor Agent: agentic LLM/deterministic routing, completeness check-and-loop, and synthesis."""

import json
import re
from typing import Any

from datasentinel.agents.memory import format_conversation_context, is_followup_question
from datasentinel.agents.state import AgentState, add_trace
from datasentinel.agents.trust import verify_answer_evidence
from datasentinel.db.audit import format_glossary_context
from datasentinel.db.manager import SourceConfig, get_connection_manager
from datasentinel.llm.client import get_llm_manager
from datasentinel.semi_structured.pipeline import UNSAFE_SEMI_HINT_PATTERN
from datasentinel.sql.pipeline import UNSAFE_SQL_HINT_PATTERN

ADMIN_QUESTION_PATTERN = re.compile(
    r"\b(health|status|connection|connections|schema|schemas|tables|collections|query logs|audit logs|system)\b",
    flags=re.IGNORECASE,
)

_GENERIC_SOURCE_WORDS = {
    "source",
    "sources",
    "external",
    "custom",
    "store",
    "database",
    "db",
    "mysql",
    "postgres",
    "postgresql",
    "sqlite",
    "mongodb",
    "pgvector",
    "vector",
    "json",
    "structured",
    "semi",
    "unstructured",
    "the",
    "and",
    "for",
}


def _to_task(src: SourceConfig) -> dict[str, str]:
    return {
        "task_key": src.id,
        "source_type": src.source_type,
        "source_id": src.id,
        "source_name": src.name,
        "department": src.department,
        "display_name": src.display_name,
    }


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _describe_sources_for_llm(sources: list[SourceConfig], manager: Any) -> list[dict[str, Any]]:
    """Build credential-free metadata summaries for LLM routing and completeness checks."""
    catalog: list[dict[str, Any]] = []
    for src in sources:
        entities: list[str] = []
        try:
            if src.source_type == "structured":
                sch = manager.structured_schema(source_id=src.id)
                entities = list((sch.get("tables") or {}).keys())[:10]
            elif src.source_type == "semi_structured":
                sch = manager.semi_structured_schema(source_id=src.id)
                entities = list((sch.get("entities") or {}).keys())[:10]
            elif src.source_type == "unstructured":
                entities = [src.table_name or "datasentinel_embeddings"]
        except Exception:
            entities = []
        catalog.append(
            {
                "id": src.id,
                "name": src.name,
                "source_type": src.source_type,
                "department": src.department,
                "entities": entities,
            }
        )
    return catalog


def _llm_choose_route(
    question: str,
    all_included: list[SourceConfig],
    manager: Any,
    conversation_context: str = "",
    glossary_context: str = "",
) -> tuple[str, list[SourceConfig], str] | None:
    """Use the active LLM to route ambiguous questions across connected sources."""
    llm_mgr = get_llm_manager()
    if not llm_mgr.is_configured():
        return None

    catalog = _describe_sources_for_llm(all_included, manager)
    by_id = {s.id: s for s in all_included}
    system_prompt = (
        "You are the Supervisor Router for DataSentinel AI.\n"
        "Given a user question and the metadata of available read-only data sources, choose the best route.\n"
        "Return ONLY valid JSON with keys: route ('data' or 'admin'), source_ids (list of 1+ source ids when route='data'), and reason (short string).\n"
        "Do not invent source ids not in the catalog."
    )
    if glossary_context:
        system_prompt += f"\n\n{glossary_context}"
    user_prompt = (
        f"{conversation_context + chr(10) + chr(10) if conversation_context else ''}"
        f"Question: {question}\n\n"
        f"Available Sources:\n{json.dumps(catalog, indent=2)}"
    )
    try:
        raw = llm_mgr.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt)
    except Exception:
        return None

    parsed = _parse_json_object(raw)
    if not parsed:
        return None

    route = str(parsed.get("route", "data")).strip().lower()
    reason = str(parsed.get("reason", "LLM router selected best matching source(s).")).strip()
    if route == "admin":
        return "admin", [], reason

    raw_ids = parsed.get("source_ids") or []
    if not isinstance(raw_ids, list):
        return None
    chosen = [by_id[str(sid)] for sid in raw_ids if str(sid) in by_id]
    if not chosen:
        return None
    # Deduplicate preserving order
    unique: list[SourceConfig] = []
    seen: set[str] = set()
    for src in chosen:
        if src.id not in seen:
            seen.add(src.id)
            unique.append(src)
    return "data", unique, reason


def _llm_check_completeness(
    question: str,
    db_results: dict[str, Any],
    analytics: dict[str, Any],
    remaining_sources: list[SourceConfig],
    manager: Any,
) -> tuple[bool, list[SourceConfig], str] | None:
    """Ask the active LLM whether retrieved results answer the question or need another source."""
    llm_mgr = get_llm_manager()
    if not llm_mgr.is_configured() or not remaining_sources:
        return None

    by_id = {s.id: s for s in remaining_sources}
    evidence_summary: list[dict[str, Any]] = []
    for key, payload in db_results.items():
        rows = payload.get("rows", [])
        sample = [
            {str(k): str(v)[:100] for k, v in r.items()}
            for r in rows[:3]
            if isinstance(r, dict)
        ]
        evidence_summary.append(
            {
                "source_id": payload.get("source_id") or key,
                "source_name": payload.get("display_name") or payload.get("source_name") or key,
                "source_type": payload.get("source_type", ""),
                "row_count": len(rows),
                "sample_rows": sample,
            }
        )

    remaining_catalog = _describe_sources_for_llm(remaining_sources, manager)
    patterns_brief = [
        {"title": p.get("title"), "detail": p.get("detail")}
        for p in (analytics or {}).get("patterns", [])[:5]
    ]

    system_prompt = (
        "You are the Supervisor Completeness Judge for DataSentinel AI.\n"
        "Inspect the evidence collected so far and decide if the user's question can already be answered completely, "
        "or if querying 1-2 remaining unqueried sources is needed for missing evidence.\n"
        "Return ONLY valid JSON: {\"complete\": true/false, \"next_source_ids\": [\"...\"], \"reason\": \"short explanation\"}."
    )
    user_prompt = (
        f"Question: {question}\n\n"
        f"Collected Evidence:\n{json.dumps(evidence_summary, indent=2)}\n\n"
        f"Detected Patterns:\n{json.dumps(patterns_brief, indent=2)}\n\n"
        f"Unqueried Available Sources:\n{json.dumps(remaining_catalog, indent=2)}"
    )
    try:
        raw = llm_mgr.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt)
    except Exception:
        return None

    parsed = _parse_json_object(raw)
    if not parsed or "complete" not in parsed:
        return None

    is_complete = bool(parsed.get("complete"))
    reason = str(parsed.get("reason", "")).strip() or (
        "Collected evidence answers the question." if is_complete else "Additional source context needed."
    )
    if is_complete:
        return True, [], reason

    raw_next = parsed.get("next_source_ids") or []
    if not isinstance(raw_next, list):
        return None
    chosen = [by_id[str(sid)] for sid in raw_next if str(sid) in by_id]
    if not chosen:
        return None
    return False, chosen[:2], reason


def _source_matches_tokens(src: SourceConfig, tokens: set[str]) -> bool:
    dept_tokens = {
        w for w in re.findall(r"[a-z0-9_]+", src.department.lower())
        if len(w) >= 2 and w not in _GENERIC_SOURCE_WORDS
    }
    if dept_tokens and (dept_tokens & tokens):
        return True
    name_tokens = {
        w for w in re.findall(r"[a-z0-9_]+", src.name.lower())
        if len(w) >= 3 and w not in _GENERIC_SOURCE_WORDS
    }
    return bool(name_tokens and (name_tokens & tokens))


def _rank_matched_sources(
    question: str,
    matched_sources: list[SourceConfig],
    manager: Any,
) -> list[SourceConfig]:
    """Narrow ambiguous department+entity collisions (e.g. 'Retail sales') unless multi-source is implied."""
    if len(matched_sources) <= 1:
        return matched_sources

    lower = question.lower()
    tokens = set(re.findall(r"[a-z0-9_]+", lower))
    multi_cues = {"and", "both", "across", "compare", "all", "overall", "why", "departments", "intra", "vs"}
    if tokens & multi_cues:
        return matched_sources

    scored: list[tuple[int, SourceConfig]] = []
    for src in matched_sources:
        score = 0
        dept_tokens = {
            w for w in re.findall(r"[a-z0-9_]+", src.department.lower())
            if len(w) >= 2 and w not in _GENERIC_SOURCE_WORDS
        }
        if dept_tokens & tokens:
            score += 3
        name_tokens = {
            w for w in re.findall(r"[a-z0-9_]+", src.name.lower())
            if len(w) >= 3 and w not in _GENERIC_SOURCE_WORDS
        }
        if name_tokens & tokens:
            score += 2
        try:
            entities: dict[str, Any] = {}
            if src.source_type == "structured":
                entities = manager.structured_schema(source_id=src.id).get("entities", {})
            elif src.source_type == "semi_structured":
                entities = manager.semi_structured_schema(source_id=src.id).get("entities", {})
            for ent_name, cols in entities.items():
                if ent_name.lower() in tokens or ent_name.lower().rstrip("s") in tokens:
                    score += 3
                if isinstance(cols, list):
                    for c in cols:
                        col_name = (c.get("column") or c.get("field") or "").lower()
                        if col_name and col_name in tokens:
                            score += 4
        except Exception:
            pass
        scored.append((score, src))

    max_score = max(sc for sc, _ in scored)
    return [src for sc, src in scored if sc >= max_score]


def matches_section(source_dept: str, section_filter: str) -> bool:
    """Case-insensitive match between a source department tag and an active UI section filter."""
    clean_filter = (section_filter or "").strip().lower()
    if not clean_filter or clean_filter == "all":
        return True
    actual = (source_dept or "").strip().lower()
    if clean_filter == "general":
        return actual in {"", "general"}
    return actual == clean_filter


def _plan_tasks(
    question: str,
    target_hint: str,
    conversation_history: list[dict[str, Any]] | None = None,
    conversation_context: str = "",
    glossary_context: str = "",
    department: str = "",
) -> tuple[str, list[SourceConfig], str, str]:
    """Determine route, sources, routing_mode, and reason (LLM-assisted + follow-up memory)."""
    if target_hint == "admin" or (
        target_hint == "auto"
        and ADMIN_QUESTION_PATTERN.search(question)
        and not re.search(r"\b(select|drop|delete|sales|revenue|count|total|why|find|group)\b", question, re.I)
    ):
        return "admin", [], "deterministic", "Matched system inspection intent."

    manager = get_connection_manager()
    struct_sources = [
        s for s in manager.list_sources("structured", included_only=True) if matches_section(s.department, department)
    ]
    semi_sources = [
        s for s in manager.list_sources("semi_structured", included_only=True) if matches_section(s.department, department)
    ]
    vec_sources = [
        s for s in manager.list_sources("unstructured", included_only=True) if matches_section(s.department, department)
    ]

    if target_hint == "structured":
        return "data", struct_sources, "deterministic", "Explicit structured target."
    if target_hint == "semi_structured":
        return "data", semi_sources, "deterministic", "Explicit semi_structured target."
    if target_hint == "unstructured":
        return "data", vec_sources, "deterministic", "Explicit unstructured target."

    all_included = struct_sources + semi_sources + vec_sources
    if not all_included:
        return "data", [], "deterministic", "No included sources."

    # Route explicit security probes straight to the intended primary source
    if UNSAFE_SQL_HINT_PATTERN.search(question) and struct_sources:
        return "data", [struct_sources[0]], "deterministic", "SQL security probe check."
    if UNSAFE_SEMI_HINT_PATTERN.search(question) and semi_sources:
        return "data", [semi_sources[0]], "deterministic", "Semi-structured security probe check."

    lower = question.lower()
    tokens = set(re.findall(r"[a-z0-9_]+", lower))

    if conversation_history and is_followup_question(question, conversation_history):
        last_ids = set(conversation_history[-1].get("source_ids", []))
        prev_sources = [s for s in all_included if s.id in last_ids]
        extra = [
            s
            for s in all_included
            if _source_matches_tokens(s, tokens) and s.id not in last_ids
        ]
        if prev_sources:
            return (
                "data",
                prev_sources + extra,
                "follow_up_memory",
                "Continued from previous conversation turn.",
            )

    matched_sources = [s for s in all_included if _source_matches_tokens(s, tokens)]
    explicit_all = bool(
        re.search(
            r"\b(all\s+sources|all\s+databases|all\s+dbs?|every\s+source|every\s+database|across\s+all)\b",
            lower,
        )
    )

    # Cross-source / multi-department questions query all relevant (or all included) sources
    if explicit_all or any(
        w in tokens
        for w in ("why", "reason", "cause", "explain", "across", "overall", "both", "all", "compare", "departments", "intra")
    ):
        if not explicit_all and len(matched_sources) >= 2:
            return "data", matched_sources, "deterministic", "Multi-department comparison keywords."
        return "data", all_included, "deterministic", "Cross-source analysis keywords."

    if matched_sources:
        narrowed = _rank_matched_sources(question, matched_sources, manager)
        return "data", narrowed, "deterministic", "Matched source name or department."

    if vec_sources and (
        tokens & {"review", "reviews", "report", "reports", "feedback", "semantic", "meaning", "similar", "unstructured", "policy", "policies", "ticket", "tickets", "note", "notes"}
    ):
        tasks = list(vec_sources)
        if struct_sources and (tokens & {"sales", "revenue", "drop", "trend", "metrics"}):
            tasks = list(struct_sources) + tasks
        return "data", tasks, "deterministic", "Matched semantic/document keywords."

    if semi_sources:
        matching_semi: list[SourceConfig] = []
        semi_summary = manager.semi_structured_summary()
        for src_info in semi_summary.get("sources", []):
            if not src_info.get("included"):
                continue
            ent_names = src_info.get("entities", {}).keys()
            if any(e.lower() in tokens or e.lower().rstrip("s") in tokens for e in ent_names):
                src_obj = next((s for s in semi_sources if s.id == src_info.get("id")), None)
                if src_obj:
                    matching_semi.append(src_obj)
        if matching_semi:
            return "data", matching_semi, "deterministic", "Matched semi-structured entity names."
        if tokens & {"json", "document", "documents", "collection", "collections", "mongodb"}:
            return "data", semi_sources, "deterministic", "Matched semi-structured layer keywords."

    # Ambiguous auto question fallback: ask the LLM router when configured, otherwise deterministic default
    llm_choice = _llm_choose_route(
        question,
        all_included,
        manager,
        conversation_context=conversation_context,
        glossary_context=glossary_context,
    )
    if llm_choice is not None:
        llm_route, llm_sources, llm_reason = llm_choice
        return llm_route, llm_sources, "llm_router", llm_reason

    if struct_sources:
        return "data", struct_sources, "deterministic", "Default fallback to structured source(s)."
    if semi_sources:
        return "data", semi_sources, "deterministic", "Default fallback to semi-structured source(s)."
    return "data", vec_sources, "deterministic", "Default fallback to unstructured source(s)."


def supervisor_plan_node(state: AgentState) -> dict[str, Any]:
    """Initial Supervisor step: classify question and build per-source execution plan."""
    question = state["question"]
    target_hint = state.get("target_hint", "auto")
    department = state.get("department", "")
    history = list(state.get("conversation_history", []))
    conv_ctx = format_conversation_context(history)
    glossary_ctx, glossary_terms = format_glossary_context(question)
    manager = get_connection_manager()

    route, selected_sources, routing_mode, route_reason = _plan_tasks(
        question,
        target_hint,
        conversation_history=history,
        conversation_context=conv_ctx,
        glossary_context=glossary_ctx,
        department=department,
    )

    section_sources = [s for s in manager.list_sources() if matches_section(s.department, department)]

    if route == "data" and not selected_sources:
        hint = (
            "All connected sources in this section are currently unchecked/excluded. Enable at least one source to query."
            if section_sources
            else "No External Structured, Semi-Structured, or Vector DB source is connected in this section yet. Connect at least one source in Connect Sources."
        )
        return {
            "route": "no_sources",
            "routing_mode": routing_mode,
            "glossary_context": glossary_ctx,
            "glossary_terms": glossary_terms,
            "followup_used": routing_mode == "follow_up_memory",
            "pending_tasks": [],
            "included_sources": [],
            "excluded_sources": [manager._serialize_source(s) for s in section_sources],
            "answer": hint,
            "step_count": state.get("step_count", 0) + 1,
            "agent_trace": add_trace(
                state,
                agent="Supervisor",
                action="plan_route",
                status="blocked",
                detail=hint,
            ),
        }

    tasks = [_to_task(src) for src in selected_sources]
    selected_ids = {s.id for s in selected_sources}
    included_serialized = [manager._serialize_source(s) for s in selected_sources]
    excluded_serialized = [
        {
            **manager._serialize_source(s),
            "exclude_reason": "paused" if not s.included else "not_targeted",
        }
        for s in section_sources
        if s.id not in selected_ids
    ]

    all_included_count = sum(1 for s in section_sources if s.included)
    max_steps = max(state.get("max_steps", 25), (all_included_count + 2) * 6 + 6)
    included_names = ", ".join(s["display_name"] for s in included_serialized) or "none"
    mode_tag = (
        "LLM Router"
        if routing_mode == "llm_router"
        else "Follow-Up Memory"
        if routing_mode == "follow_up_memory"
        else "Deterministic"
    )
    return {
        "route": route,
        "routing_mode": routing_mode,
        "glossary_context": glossary_ctx,
        "glossary_terms": glossary_terms,
        "followup_used": routing_mode == "follow_up_memory",
        "pending_tasks": tasks,
        "current_task": tasks[0] if tasks else "",
        "completed_tasks": [],
        "included_sources": included_serialized,
        "excluded_sources": excluded_serialized,
        "db_results": {},
        "sources": [],
        "retry_count": 0,
        "max_retries": 2,
        "followup_count": 0,
        "max_followups": state.get("max_followups", 2),
        "max_steps": max_steps,
        "blocked": False,
        "step_count": state.get("step_count", 0) + 1,
        "agent_trace": add_trace(
            state,
            agent="Supervisor",
            action="plan_route",
            detail=f"[{mode_tag}] Route='{route}', included={len(tasks)} source(s) [{included_names}]. {route_reason}",
        ),
    }


def supervisor_complete_node(state: AgentState) -> dict[str, Any]:
    """Advance queued tasks, run LLM completeness check-and-loop, or format final summary."""
    pending = list(state.get("pending_tasks", []))
    step_count = state.get("step_count", 0)
    max_steps = state.get("max_steps", 25)

    if pending and step_count < max_steps:
        next_task = pending[0]
        next_label = (
            next_task.get("display_name") or next_task.get("task_key")
            if isinstance(next_task, dict)
            else str(next_task)
        )
        return {
            "current_task": next_task,
            "step_count": step_count + 1,
            "agent_trace": add_trace(
                state,
                agent="Supervisor",
                action="continue_plan",
                detail=f"Routing next source: {next_label}",
            ),
        }

    question = state["question"]
    db_results = state.get("db_results", {})
    analytics = state.get("analytics_summary", {})
    included_sources = list(state.get("included_sources", []))
    excluded_sources = list(state.get("excluded_sources", []))
    followup_count = state.get("followup_count", 0)
    max_followups = state.get("max_followups", 2)

    # Agentic Supervisor check-and-loop: inspect retrieved findings & query follow-up source if incomplete
    manager = get_connection_manager()
    queried_ids = set(state.get("completed_tasks", [])) | {
        str(v.get("source_id") or k) for k, v in db_results.items()
    }
    department = state.get("department", "")
    remaining_sources = [
        s
        for s in manager.list_sources(included_only=True)
        if s.id not in queried_ids and matches_section(s.department, department)
    ]
    verdict_note = state.get("completeness_verdict", "")

    if (
        remaining_sources
        and followup_count < max_followups
        and step_count + 5 <= max_steps
        and get_llm_manager().is_configured()
    ):
        verdict = _llm_check_completeness(
            question=question,
            db_results=db_results,
            analytics=analytics,
            remaining_sources=remaining_sources,
            manager=manager,
        )
        if verdict is not None:
            is_complete, next_sources, reason = verdict
            verdict_note = reason
            if not is_complete and next_sources:
                next_tasks = [_to_task(s) for s in next_sources]
                added_ids = {s.id for s in next_sources}
                existing_inc_ids = {s.get("id") for s in included_sources}
                for s in next_sources:
                    if s.id not in existing_inc_ids:
                        included_sources.append(manager._serialize_source(s))
                excluded_sources = [s for s in excluded_sources if s.get("id") not in added_ids]
                next_labels = ", ".join(s.display_name for s in next_sources)
                return {
                    "pending_tasks": next_tasks,
                    "current_task": next_tasks[0],
                    "included_sources": included_sources,
                    "excluded_sources": excluded_sources,
                    "last_error": "",
                    "followup_count": followup_count + 1,
                    "completeness_verdict": reason,
                    "step_count": step_count + 1,
                    "agent_trace": add_trace(
                        state,
                        agent="Supervisor",
                        action="completeness_loop",
                        detail=f"Loop #{followup_count + 1}: {reason} Next source(s): [{next_labels}].",
                    ),
                }

    conv_ctx = format_conversation_context(state.get("conversation_history", []))
    gloss_ctx = state.get("glossary_context", "")
    direct_answer = (
        _synthesize_direct_answer(
            question,
            db_results,
            analytics,
            glossary_context=gloss_ctx,
            conversation_context=conv_ctx,
        )
        if db_results
        else ""
    )
    trust_report = verify_answer_evidence(
        direct_answer=direct_answer,
        db_results=db_results,
        analytics_summary=analytics,
        question=question,
    )
    answer = _format_combined_answer(
        question=question,
        db_results=db_results,
        analytics=analytics,
        included_sources=included_sources,
        excluded_sources=excluded_sources,
        precomputed_direct=direct_answer,
    )
    verdict_suffix = f" Verdict: {verdict_note}" if verdict_note else ""

    trace = add_trace(
        state,
        agent="Supervisor",
        action="verify_completeness",
        detail=f"Completed {len(db_results)} source(s); formatted combined answer.{verdict_suffix}",
    )
    trust_status = "ok" if trust_report.get("flagged_count", 0) == 0 else "failed"
    trace.append(
        {
            "step": len(trace) + 1,
            "agent": "Trust Verifier",
            "action": "verify_trust_evidence",
            "status": trust_status,
            "detail": (
                f"Trust score {trust_report.get('trust_score_pct', 100.0)}% — "
                f"{trust_report.get('verified_count', 0)}/{trust_report.get('total_claims', 0)} verified, "
                f"{trust_report.get('flagged_count', 0)} flagged."
            ),
        }
    )

    return {
        "current_task": "",
        "answer": answer,
        "trust_report": trust_report,
        "completeness_verdict": verdict_note,
        "step_count": step_count + 1,
        "agent_trace": trace,
    }


def _format_number(val: Any) -> str:
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, int):
        return f"{val:,}"
    if isinstance(val, float):
        if val.is_integer():
            return f"{int(val):,}"
        return f"{val:,.2f}"
    return str(val)


def _format_row_summary(row: dict[str, Any]) -> str:
    items = list(row.items())
    if not items:
        return "(empty row)"
    first_key, first_val = items[0]
    rest = items[1:5]
    if rest:
        metrics = ", ".join(f"{k}: {_format_number(v)}" for k, v in rest)
        return f"{first_val} — {metrics}" if isinstance(first_val, str) else ", ".join(
            f"{k}: {_format_number(v)}" for k, v in items[:5]
        )
    return f"{first_key}: {_format_number(first_val)}"


def _synthesize_direct_answer(
    question: str,
    db_results: dict[str, Any],
    analytics: dict[str, Any] | None = None,
    glossary_context: str = "",
    conversation_context: str = "",
) -> str:
    """Produce a concise executive Direct Answer using active LLM or deterministic KPIs."""
    layers_kpis = (analytics or {}).get("layers", {})
    patterns = (analytics or {}).get("patterns", [])

    # 1. Try LLM synthesis when configured (guard against JSON control replies in tests)
    llm_mgr = get_llm_manager()
    if llm_mgr.is_configured():
        try:
            brief_sources: list[dict[str, Any]] = []
            for key, payload in db_results.items():
                stype = payload.get("source_type") or key
                src_label = payload.get("display_name") or payload.get("source_name") or key
                if stype == "unstructured":
                    hits = payload.get("hits", [])
                    brief_sources.append(
                        {
                            "source": src_label,
                            "type": stype,
                            "matches": len(hits),
                            "snippets": [str(h.get("text", ""))[:140] for h in hits[:3]],
                        }
                    )
                else:
                    rows = payload.get("rows", [])
                    kpis = layers_kpis.get(key, {}).get("numeric_kpis", {})
                    brief_kpis = {
                        col: {
                            "sum": st.get("sum"),
                            "mean": st.get("mean"),
                            "top": st.get("top_item"),
                        }
                        for col, st in list(kpis.items())[:4]
                    }
                    brief_sources.append(
                        {
                            "source": src_label,
                            "type": stype,
                            "row_count": len(rows),
                            "kpis": brief_kpis,
                            "top_rows": rows[:6],
                        }
                    )
            pat_titles = [f"{p.get('source')}: {p.get('title')} — {p.get('detail')}" for p in patterns[:6]]
            system_prompt = (
                "You are DataSentinel AI's Lead Analyst explaining results to a non-technical business manager.\n"
                "Format your response cleanly in two parts:\n"
                "1) First, a brief 2-3 sentence plain-English summary answering the question overall.\n"
                "2) Second, a bullet list (- Source Name: ...) covering EVERY source in Queried Evidence (all of them, "
                "including unstructured vector stores). For each source, state the top results clearly (e.g. top 3 products/customers "
                "when asked, or clearly note what records/themes that source returned if it holds text/dates instead of rankings).\n"
                "Rules: Translate technical column names into everyday business English, avoid raw internal IDs unless needed, "
                "and DO NOT use Markdown headings (#) or bold asterisks (**)."
            )
            user_prompt = (
                f"{conversation_context + chr(10) + chr(10) if conversation_context else ''}"
                f"{glossary_context + chr(10) + chr(10) if glossary_context else ''}"
                f"Question: {question}\n\n"
                f"Queried Evidence ({len(brief_sources)} sources):\n{json.dumps(brief_sources, default=str)[:6500]}\n\n"
                f"Key Pattern Judgments:\n" + ("\n".join(pat_titles) if pat_titles else "None")
            )
            raw = llm_mgr.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt).strip()
            if raw and _parse_json_object(raw) is None:
                clean = re.sub(r"^#{1,4}\s*", "", raw, flags=re.MULTILINE).replace("**", "").strip()
                if clean:
                    return clean
        except Exception:
            pass

    # 2. Deterministic crisp takeaway fallback covering every queried source
    bullets: list[str] = []
    for key, payload in db_results.items():
        stype = payload.get("source_type") or key
        src_label = payload.get("display_name") or payload.get("source_name") or key
        if stype == "unstructured":
            hits = payload.get("hits", [])
            top_hit = str(hits[0].get("text", "")).replace("\n", " ").strip()[:100] if hits else "no matching documents"
            bullets.append(f"- {src_label}: {len(hits)} document match(es) (top match: {top_hit})")
            continue
        rows = payload.get("rows", [])
        kpis = layers_kpis.get(key, {}).get("numeric_kpis", {})
        top_preview = "; ".join(_format_row_summary(r) for r in rows[:3]) if rows else "no matching rows"
        if kpis:
            col, st = next(iter(kpis.items()))
            bullets.append(
                f"- {src_label} ({len(rows)} row(s)): {col} totals {_format_number(st['sum'])}. Top entries: {top_preview}"
            )
        else:
            bullets.append(f"- {src_label} ({len(rows)} row(s)): {top_preview}")

    summary = f"Analyzed all {len(db_results)} queried source(s) for '{question}':\n" + "\n".join(bullets)
    if patterns:
        top_pat = patterns[0]
        summary += f"\nKey pattern: {top_pat.get('title')} ({top_pat.get('source')})."
    return summary


def _format_combined_answer(
    question: str,
    db_results: dict[str, Any],
    analytics: dict[str, Any] | None = None,
    included_sources: list[dict[str, Any]] | None = None,
    excluded_sources: list[dict[str, Any]] | None = None,
    precomputed_direct: str | None = None,
) -> str:
    """Format Direct Answer plus multi-source database breakdown and KPIs without Markdown clutter."""
    if not db_results:
        if excluded_sources:
            skipped = ", ".join(
                f"{s.get('display_name', s.get('name'))} ({s.get('exclude_reason', 'skipped')})"
                for s in excluded_sources
            )
            return f"No reachable data sources returned results for '{question}'. Skipped sources: {skipped}."
        return f"No results were retrieved for '{question}'."

    type_titles = {
        "structured": "Structured Source (SQL)",
        "semi_structured": "Semi-Structured Source (Document / JSON)",
        "unstructured": "Unstructured Source (Vector DB)",
    }

    sections: list[str] = []
    direct_answer = precomputed_direct if precomputed_direct is not None else _synthesize_direct_answer(
        question, db_results, analytics
    )
    sections.append(f"Direct Answer\n{direct_answer}")

    if included_sources:
        inc_labels = [
            f"{s.get('display_name', s.get('name'))} [{s.get('source_type')}]"
            for s in included_sources
        ]
        header_lines = [f"Included Sources ({len(inc_labels)}): " + " · ".join(inc_labels)]
        if excluded_sources:
            exc_labels = [
                f"{s.get('display_name', s.get('name'))} ({s.get('exclude_reason', 'excluded')})"
                for s in excluded_sources
            ]
            header_lines.append("Not Included: " + " · ".join(exc_labels))
        sections.append("\n".join(header_lines))

    layers_kpis = (analytics or {}).get("layers", {})

    for key, payload in db_results.items():
        stype = payload.get("source_type") or key
        src_label = payload.get("display_name") or payload.get("source_name") or key
        title_prefix = type_titles.get(stype, stype)

        if stype == "unstructured":
            hits = payload.get("hits", [])
            lines = [f"{title_prefix}: {src_label} — {len(hits)} match(es)"]
            for idx, hit in enumerate(hits[:5], start=1):
                snippet = str(hit.get("text", "")).replace("\n", " ").strip()[:160]
                score = hit.get("score")
                score_txt = f" (distance {score})" if score is not None else ""
                lines.append(
                    f"{idx}. [{hit.get('source_entity', 'doc')}/{hit.get('source_doc_id', idx)}]{score_txt}: {snippet}"
                )
            if not hits:
                lines.append("No matching chunks returned.")
            sections.append("\n".join(lines))
            continue

        rows = payload.get("rows", [])
        lines = [f"{title_prefix}: {src_label} — {len(rows)} record(s)"]

        kpis = layers_kpis.get(key, {}).get("numeric_kpis", {})
        if kpis:
            kpi_parts = [
                f"{col}: total {_format_number(stats['sum'])} (avg {_format_number(stats['mean'])}, range {_format_number(stats['min'])}–{_format_number(stats['max'])})"
                for col, stats in list(kpis.items())[:4]
            ]
            lines.append("KPIs: " + " | ".join(kpi_parts))

        if rows:
            for idx, row in enumerate(rows[:5], start=1):
                lines.append(f"{idx}. {_format_row_summary(row)}")
            if len(rows) > 5:
                lines.append(f"... plus {len(rows) - 5} more record(s) in Data Tables & Queries.")
        else:
            lines.append("No matching records returned.")

        sections.append("\n".join(lines))

    patterns = (analytics or {}).get("patterns", [])
    if patterns:
        pat_lines = [f"Pattern Judgments ({len(patterns)} detected)"]
        for idx, pat in enumerate(patterns[:6], start=1):
            pat_lines.append(
                f"{idx}. [{pat.get('kind', 'insight').upper()} · {pat.get('source', '')}] {pat.get('title')}: {pat.get('detail')}"
            )
        sections.append("\n".join(pat_lines))

    return "\n\n".join(sections)
