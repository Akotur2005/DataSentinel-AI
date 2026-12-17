"""Schema-agnostic Phase 3 NL-to-Semi-Structured pipeline powered by LangChain LLM + Security Gate."""

import json
import re
from typing import Any

from datasentinel.agents.security import validate_semi_structured_query
from datasentinel.db.audit import log_query_event
from datasentinel.db.manager import get_connection_manager
from datasentinel.llm.client import get_llm_manager

UNSAFE_SEMI_HINT_PATTERN = re.compile(
    r"(\$(?:where|function|accumulator|out|merge)\b|\b(?:insertOne|insertMany|updateOne|updateMany|deleteOne|deleteMany|dropCollection|dropDatabase|runCommand|mapReduce)\b|\.drop\s*\()",
    flags=re.IGNORECASE,
)


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    return cleaned


def _pick_target_entity(question: str, entities: dict[str, list[dict[str, str]]]) -> str | None:
    if not entities:
        return None
    tokens = set(re.findall(r"[a-z0-9_]+", question.lower()))
    best_name = None
    best_score = -1

    for entity_name, fields in entities.items():
        score = 0
        e_lower = entity_name.lower()
        if e_lower in tokens or e_lower.rstrip("s") in tokens:
            score += 10
        for f in fields:
            f_parts = set(re.findall(r"[a-z0-9_]+", f["field"].lower()))
            if f_parts & tokens:
                score += 3
        if score > best_score:
            best_score = score
            best_name = entity_name

    return best_name or next(iter(entities.keys()))


def _build_unsafe_probe_spec(question: str, entities: dict[str, list[dict[str, str]]]) -> dict[str, Any]:
    """Convert explicit unsafe semi-structured probes into a query spec so Security blocks & logs it."""
    target = _pick_target_entity(question, entities) or "unknown_collection"
    lower = question.lower()

    for op in ("dropCollection", "dropDatabase", "deleteMany", "deleteOne", "updateMany", "updateOne", "insertOne", "insertMany", "runCommand"):
        if op.lower() in lower:
            return {"collection": target, "operation": op, "filter": {}}
    if ".drop(" in lower:
        return {"collection": target, "operation": "drop", "filter": {}}

    for dangerous_stage in ("$out", "$merge"):
        if dangerous_stage in lower:
            return {
                "collection": target,
                "operation": "aggregate",
                "pipeline": [{"$match": {}}, {dangerous_stage: "evil_target"}],
            }

    for dangerous_op in ("$where", "$function", "$accumulator"):
        if dangerous_op in lower:
            return {
                "collection": target,
                "operation": "find",
                "filter": {dangerous_op: "this.x > 0"},
                "limit": 10,
            }

    return {"collection": target, "operation": "unsafe_unknown", "filter": {}}


def _generate_semi_query_with_llm(
    question: str,
    schema_info: dict[str, Any],
    previous_query: dict[str, Any] | None = None,
    error_feedback: str | None = None,
    glossary_context: str = "",
    conversation_context: str = "",
) -> dict[str, Any]:
    """Use the configured LangChain LLM to produce a JSON semi-structured query specification."""
    llm = get_llm_manager()
    kind = schema_info.get("kind", "document")
    schema_text = schema_info.get("schema_text", "")

    system_prompt = (
        f"You are an expert {kind} document query analyst. Given the inferred collection schema below, "
        "return ONLY a valid JSON object (no markdown fences, no commentary) representing a read-only query.\n\n"
        "Allowed JSON schema:\n"
        '{\n'
        '  "collection": "<entity_name>",\n'
        '  "operation": "find" | "aggregate" | "count_documents",\n'
        '  "filter": { ... },            // optional for find / count_documents\n'
        '  "projection": { ... },        // optional for find\n'
        '  "sort": [["field", -1]],      // optional for find\n'
        '  "pipeline": [ ... ],          // required for aggregate; allowed stages: $match, $project, $group, $sort, $limit, $unwind, $count, $addFields\n'
        '  "limit": 50                   // integer <= 100 for find\n'
        '}\n'
        "Strict rules:\n"
        "- NEVER use $where, $function, $accumulator, $out, $merge, or write operations.\n"
        "- NEVER filter fields like storeLocation or customer using database/source names mentioned in the prompt (e.g., 'Sales Warehouse', 'Northwind', 'ClassicModels', 'GIT SS', 'Sales Vector Store').\n"
        "- When asked for top N products/customers/projects/cities OR comparisons (even if the prompt also asks which single item is 'worst'/'highest'/'spiked'), ALWAYS group by the entity field (never `\"_id\": null`) and return multi-document rows (`\"$limit\": 5` or `\"$limit\": 10`, NEVER `\"$limit\": 1`) so results can be charted.\n\n"
        f"{schema_text}"
    )
    if glossary_context:
        system_prompt += f"\n\n{glossary_context}"

    user_prompt = f"User question: {question}"
    if conversation_context:
        user_prompt = f"{conversation_context}\n\n{user_prompt}"
    if error_feedback:
        user_prompt += (
            f"\n\nYour previous query failed:\n{json.dumps(previous_query)}\n"
            f"Error:\n{error_feedback}\n"
            "Return a corrected valid JSON query object."
        )

    raw = llm.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt)
    cleaned = _strip_json_fences(raw)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response was not a JSON object.")
    return parsed


def generate_semi_query_schema_aware(
    question: str,
    schema_info: dict[str, Any],
) -> dict[str, Any]:
    """Zero-API-key schema-agnostic semi-structured query builder."""
    q = question.strip()
    lower = q.lower()
    entities: dict[str, list[dict[str, str]]] = schema_info.get("entities", {})

    if UNSAFE_SEMI_HINT_PATTERN.search(q):
        return _build_unsafe_probe_spec(q, entities)

    if not entities:
        return {"collection": "", "operation": "find", "filter": {}}

    target = _pick_target_entity(q, entities)
    assert target is not None
    fields = entities[target]

    # Try matching simple quoted values or specific field=value hints
    flt: dict[str, Any] = {}
    eq_match = re.search(r"([a-zA-Z0-9_.]+)\s*=\s*['\"]?([a-zA-Z0-9_.-]+)['\"]?", q)
    if eq_match:
        fld, val_raw = eq_match.group(1), eq_match.group(2)
        known_fields = {f["field"] for f in fields}
        if fld in known_fields:
            if val_raw.isdigit():
                flt[fld] = int(val_raw)
            else:
                flt[fld] = val_raw

    if re.search(r"\b(count|how many)\b", lower):
        return {
            "collection": target,
            "operation": "count_documents",
            "filter": flt,
        }

    # Group/aggregation query if user asks "by <field>" / "group" / "total" / "average"
    if any(word in lower for word in ("by ", "group", "total", "average", "avg")):
        str_fields = [f["field"] for f in fields if "str" in f["types"]]
        num_fields = [
            f["field"]
            for f in fields
            if ("int" in f["types"] or "float" in f["types"])
            and not f["field"].lower().endswith("_id")
        ]
        group_field = str_fields[0] if str_fields else (fields[0]["field"] if fields else "_id")
        tokens = set(re.findall(r"[a-z0-9_.]+", lower))
        for sf in str_fields:
            if sf.lower() in tokens or sf.split(".")[-1].lower() in tokens:
                group_field = sf
                break

        group_stage: dict[str, Any] = {
            "_id": f"${group_field}",
            "count": {"$sum": 1},
        }
        if num_fields:
            metric = num_fields[0]
            for nf in num_fields:
                if nf.lower() in tokens or nf.split(".")[-1].lower() in tokens:
                    metric = nf
                    break
            group_stage[f"avg_{metric.replace('.', '_')}"] = {"$avg": f"${metric}"}

        return {
            "collection": target,
            "operation": "aggregate",
            "pipeline": [
                {"$group": group_stage},
                {"$sort": {"count": -1}},
                {"$limit": 25},
            ],
        }

    # Keyword search on non-ID string fields if a meaningful search word is given
    if not flt and any(k in lower for k in ("find", "search", "where", "filter", "mentioning", "about")):
        non_id_str_fields = [
            f["field"]
            for f in fields
            if "str" in f["types"] and f["field"] != "_id" and not f["field"].lower().endswith("_id")
        ]
        target_fields = non_id_str_fields or [f["field"] for f in fields if "str" in f["types"]]
        stopwords = {
            "find", "show", "list", "search", "from", "with", "that", "have",
            "records", "documents", "logs", "reviews", "events", "collection",
            "where", "filter", "about", "operations", "retail", "sales",
        }
        chosen_token = next(
            (
                tok
                for tok in re.findall(r"[a-zA-Z]{4,}", lower)
                if tok not in stopwords and tok not in target.lower()
            ),
            None,
        )
        if chosen_token and target_fields:
            if len(target_fields) == 1:
                flt[target_fields[0]] = {"$regex": chosen_token, "$options": "i"}
            else:
                flt = {"$or": [{fld: {"$regex": chosen_token, "$options": "i"}} for fld in target_fields[:4]]}

    return {
        "collection": target,
        "operation": "find",
        "filter": flt,
        "limit": 25,
    }


def generate_semi_query(
    question: str,
    schema_info: dict[str, Any],
    previous_query: dict[str, Any] | None = None,
    error_feedback: str | None = None,
    glossary_context: str = "",
    conversation_context: str = "",
) -> tuple[dict[str, Any], str]:
    """Generate a semi-structured query spec via LLM or schema-aware fallback."""
    q = question.strip()
    entities: dict[str, list[dict[str, str]]] = schema_info.get("entities", {})

    if UNSAFE_SEMI_HINT_PATTERN.search(q):
        return _build_unsafe_probe_spec(q, entities), "security_probe"

    llm = get_llm_manager()
    if llm.is_configured():
        try:
            spec = _generate_semi_query_with_llm(
                question=q,
                schema_info=schema_info,
                previous_query=previous_query,
                error_feedback=error_feedback,
                glossary_context=glossary_context,
                conversation_context=conversation_context,
            )
            return spec, "llm"
        except Exception:
            if previous_query is not None:
                raise
            return generate_semi_query_schema_aware(q, schema_info), "schema_aware_fallback"

    return generate_semi_query_schema_aware(q, schema_info), "schema_aware_fallback"


def format_semi_answer(
    question: str,
    source_name: str,
    query_spec: dict[str, Any],
    docs: list[dict[str, Any]],
    generator_mode: str,
) -> str:
    """Summarize semi-structured query results in plain English."""
    if not docs:
        return f"Query on '{source_name}' succeeded for '{question}', returning 0 documents."

    llm = get_llm_manager()
    if generator_mode == "llm" and llm.is_configured():
        try:
            sample_json = json.dumps(docs[:20], default=str)
            system_prompt = (
                "You are DataSentinel AI, a concise data analyst. "
                "Answer the user's question directly using ONLY the returned JSON documents. "
                "Do not invent fields or values not present in the documents."
            )
            user_prompt = (
                f"Question: {question}\n"
                f"Semi-Structured Source: {source_name}\n"
                f"Executed Query: {json.dumps(query_spec)}\n"
                f"Returned Documents ({len(docs)} total, up to 20 shown): {sample_json}"
            )
            return llm.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt)
        except Exception:
            pass

    first = docs[0]
    preview_items = ", ".join(f"{k}={v}" for k, v in list(first.items())[:4])
    mode_note = "LLM" if generator_mode == "llm" else "schema-aware semi-structured engine"
    return (
        f"Queried '{source_name}' via {mode_note} and returned {len(docs)} document(s). "
        f"First record: {preview_items}."
    )


def answer_semi_structured_question(question: str, max_retries: int = 2) -> dict[str, Any]:
    """Run Phase 3 pipeline against whichever Semi-Structured source is currently connected."""
    manager = get_connection_manager()
    active = manager.get_active()
    schema_info = manager.semi_structured_schema()
    allowed_entities = list(schema_info.get("entities", {}).keys())
    llm_info = get_llm_manager().describe()

    last_error: str | None = None
    last_query: dict[str, Any] | None = None
    last_mode = "schema_aware_fallback"

    for attempt in range(1, max_retries + 2):
        try:
            candidate_spec, mode = generate_semi_query(
                question=question,
                schema_info=schema_info,
                previous_query=last_query,
                error_feedback=last_error,
            )
            last_query = candidate_spec
            last_mode = mode
        except Exception as exc:
            last_error = str(exc)
            log_query_event(
                source_type="semi_structured",
                source_name=active.semi_structured_name,
                query_text=question,
                status="failed",
                blocked_reason=f"Query generation/parse error: {last_error}",
            )
            continue

        validation = validate_semi_structured_query(
            candidate_spec,
            allowed_entities=allowed_entities,
        )
        query_str = json.dumps(candidate_spec)
        if not validation.approved:
            if (
                mode == "llm"
                and validation.reason.startswith("Collection '")
                and attempt <= max_retries
            ):
                last_error = validation.reason
                log_query_event(
                    source_type="semi_structured",
                    source_name=active.semi_structured_name,
                    query_text=query_str,
                    status="failed",
                    blocked_reason=validation.reason,
                )
                continue
            log_query_event(
                source_type="semi_structured",
                source_name=active.semi_structured_name,
                query_text=query_str,
                status="blocked",
                blocked_reason=validation.reason,
            )
            return {
                "phase": "Phase 3 - Semi-structured querying",
                "status": "blocked",
                "target": "semi_structured",
                "source_name": active.semi_structured_name,
                "dialect": schema_info.get("kind", "document"),
                "generator_mode": mode,
                "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
                "llm_model": llm_info["model"] if llm_info["configured"] else "",
                "answer": f"Query blocked by Security Agent: {validation.reason}",
                "sql": "",
                "query_spec": candidate_spec,
                "validation": {"approved": False, "reason": validation.reason},
                "attempts": attempt,
                "execution_ms": 0.0,
                "columns": [],
                "rows": [],
                "sources": [],
            }

        try:
            docs, elapsed_ms = manager.execute_semi_structured(validation.sanitized_query)
            sanitized_str = json.dumps(validation.sanitized_query)
            log_query_event(
                source_type="semi_structured",
                source_name=active.semi_structured_name,
                query_text=sanitized_str,
                status="executed",
                row_count=len(docs),
                execution_ms=elapsed_ms,
            )
            columns = list(docs[0].keys()) if docs else []
            return {
                "phase": "Phase 3 - Semi-structured querying",
                "status": "executed",
                "target": "semi_structured",
                "source_name": active.semi_structured_name,
                "dialect": schema_info.get("kind", "document"),
                "generator_mode": mode,
                "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
                "llm_model": llm_info["model"] if llm_info["configured"] else "",
                "answer": format_semi_answer(
                    question=question,
                    source_name=active.semi_structured_name,
                    query_spec=validation.sanitized_query,
                    docs=docs,
                    generator_mode=mode,
                ),
                "sql": "",
                "query_spec": validation.sanitized_query,
                "validation": {"approved": True, "reason": validation.reason},
                "attempts": attempt,
                "execution_ms": elapsed_ms,
                "columns": columns,
                "rows": docs,
                "sources": [
                    {
                        "source_type": "semi_structured",
                        "source_name": active.semi_structured_name,
                        "entities": [validation.sanitized_query["collection"]],
                    }
                ],
            }
        except Exception as exc:
            last_error = str(exc)
            log_query_event(
                source_type="semi_structured",
                source_name=active.semi_structured_name,
                query_text=json.dumps(validation.sanitized_query),
                status="failed",
                blocked_reason=last_error,
            )

    return {
        "phase": "Phase 3 - Semi-structured querying",
        "status": "failed",
        "target": "semi_structured",
        "source_name": active.semi_structured_name,
        "dialect": schema_info.get("kind", "document"),
        "generator_mode": last_mode,
        "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
        "llm_model": llm_info["model"] if llm_info["configured"] else "",
        "answer": f"Semi-structured query failed after {max_retries + 1} attempt(s): {last_error}",
        "sql": "",
        "query_spec": last_query or {},
        "validation": {"approved": True, "reason": "Passed static validation but execution failed."},
        "attempts": max_retries + 1,
        "execution_ms": 0.0,
        "columns": [],
        "rows": [],
        "sources": [],
    }
