"""Schema-agnostic Phase 2 NL-to-SQL pipeline powered by LangChain LLM + Security Gate."""

import json
import re
from typing import Any

from datasentinel.agents.security import validate_sql
from datasentinel.db.audit import log_query_event
from datasentinel.db.manager import get_connection_manager
from datasentinel.llm.client import get_llm_manager

UNSAFE_SQL_HINT_PATTERN = re.compile(
    r"(^\s*(?:DROP|DELETE|UPDATE|INSERT|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|ATTACH|PRAGMA)\b"
    r"|\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA|INDEX|VIEW)|DELETE\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|ALTER\s+TABLE|TRUNCATE\s+TABLE|CREATE\s+(?:TABLE|DATABASE|INDEX)|ATTACH\s+DATABASE)\b)",
    flags=re.IGNORECASE,
)

NUMERIC_TYPE_HINTS = ("INT", "NUMERIC", "DECIMAL", "FLOAT", "DOUBLE", "REAL", "NUMBER")


def _generate_sql_with_llm(
    question: str,
    schema_info: dict[str, Any],
    previous_sql: str | None = None,
    error_feedback: str | None = None,
    glossary_context: str = "",
    conversation_context: str = "",
) -> str:
    """Use the configured LangChain LLM to generate or repair a read-only SQL query."""
    dialect = schema_info.get("dialect", "sql")
    schema_text = schema_info.get("schema_text", "")
    llm = get_llm_manager()

    system_prompt = (
        f"You are an expert {dialect} SQL analyst. Given the discovered database schema below, "
        "write a single valid read-only SELECT query that answers the user's question.\n"
        "Strict rules:\n"
        "1. Output ONLY the raw SQL query (no markdown fences, no explanation, no comments).\n"
        "2. Use ONLY SELECT (or WITH ... SELECT). Never write INSERT, UPDATE, DELETE, DROP, or DDL.\n"
        "3. Use exact table and column names from the schema.\n"
        "4. Always include a LIMIT <= 100.\n"
        "5. Never filter table columns (like city, country, warehouse, or store) using database/source names mentioned in the prompt (e.g., 'Sales Warehouse', 'Northwind', 'ClassicModels', 'GIT SS', 'Sales Vector Store').\n"
        "6. When asked for top N items/customers/projects/cities OR comparisons (even if the prompt also asks which is 'worst'/'highest'/'spiked'), ALWAYS return the multi-row grouped breakdown (LIMIT >= N, e.g., LIMIT 5 or LIMIT 10, NEVER LIMIT 1) and group only by the entity column (not extra columns unless requested), so results can be charted.\n\n"
        f"{schema_text}"
    )
    if glossary_context:
        system_prompt += f"\n\n{glossary_context}"

    user_prompt = f"User question: {question}"
    if conversation_context:
        user_prompt = f"{conversation_context}\n\n{user_prompt}"
    if error_feedback:
        user_prompt += (
            f"\n\nYour previous SQL attempt failed:\n{previous_sql}\n"
            f"Database error:\n{error_feedback}\n"
            "Return a corrected single SELECT query."
        )

    return llm.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt)


def _pick_target_table(question: str, entities: dict[str, list[dict[str, Any]]]) -> str | None:
    """Pick the best matching table from the discovered schema based on question tokens."""
    if not entities:
        return None
    tokens = set(re.findall(r"[a-z0-9_]+", question.lower()))
    best_table = None
    best_score = -1

    for table_name, cols in entities.items():
        score = 0
        t_lower = table_name.lower()
        if t_lower in tokens or t_lower.rstrip("s") in tokens:
            score += 10
        for col in cols:
            c_lower = col["column"].lower()
            if c_lower in tokens:
                score += 3
        if score > best_score:
            best_score = score
            best_table = table_name

    return best_table or next(iter(entities.keys()))


def generate_sql_schema_aware(
    question: str,
    schema_info: dict[str, Any],
) -> str:
    """Zero-API-key schema-agnostic SQL builder driven purely by discovered schema."""
    q = question.strip()
    lower = q.lower()

    if UNSAFE_SQL_HINT_PATTERN.search(q) or ";" in q or "--" in q or "/*" in q:
        return q

    entities: dict[str, list[dict[str, Any]]] = schema_info.get("entities", {})
    if not entities:
        return "SELECT 1 AS no_tables_discovered"

    table = _pick_target_table(q, entities)
    assert table is not None
    cols = entities[table]
    col_names = [c["column"] for c in cols]

    if re.search(r"\b(count|how many)\b", lower):
        return f"SELECT COUNT(*) AS total_rows FROM {table}"

    numeric_cols = [
        c["column"]
        for c in cols
        if any(hint in c["type"].upper() for hint in NUMERIC_TYPE_HINTS)
        and not c["column"].lower().endswith("_id")
        and c["column"].lower() != "id"
    ]
    text_cols = [
        c["column"]
        for c in cols
        if c["column"] not in numeric_cols
        and not c["column"].lower().endswith("_id")
        and c["column"].lower() != "id"
    ]

    if any(word in lower for word in ("total", "sum", "average", "avg", "top", "by ")) and numeric_cols:
        metric = numeric_cols[0]
        for nc in numeric_cols:
            if nc.lower() in lower:
                metric = nc
                break
        if text_cols:
            group_col = text_cols[0]
            for tc in text_cols:
                if tc.lower() in lower:
                    group_col = tc
                    break
            return (
                f"SELECT {group_col}, COUNT(*) AS row_count, "
                f"SUM({metric}) AS total_{metric}, AVG({metric}) AS avg_{metric} "
                f"FROM {table} "
                f"GROUP BY {group_col} "
                f"ORDER BY total_{metric} DESC"
            )
        return f"SELECT COUNT(*) AS row_count, SUM({metric}) AS total_{metric} FROM {table}"

    selected = ", ".join(col_names[:10]) if col_names else "*"
    return f"SELECT {selected} FROM {table} LIMIT 25"


def generate_sql(
    question: str,
    schema_info: dict[str, Any],
    previous_sql: str | None = None,
    error_feedback: str | None = None,
    glossary_context: str = "",
    conversation_context: str = "",
) -> tuple[str, str]:
    """Generate SQL via configured LangChain LLM, or fallback to schema-aware mapper."""
    q = question.strip()
    # Direct destructive SQL probes always go straight to the deterministic Security gate
    if UNSAFE_SQL_HINT_PATTERN.search(q) or ";" in q or "--" in q or "/*" in q:
        return q, "security_probe"

    llm = get_llm_manager()
    if llm.is_configured():
        try:
            sql = _generate_sql_with_llm(
                question=q,
                schema_info=schema_info,
                previous_sql=previous_sql,
                error_feedback=error_feedback,
                glossary_context=glossary_context,
                conversation_context=conversation_context,
            )
            return sql, "llm"
        except Exception:
            if previous_sql is not None:
                raise
            return generate_sql_schema_aware(q, schema_info), "schema_aware_fallback"

    return generate_sql_schema_aware(q, schema_info), "schema_aware_fallback"


def format_sql_answer(
    question: str,
    source_name: str,
    sql: str,
    rows: list[dict[str, Any]],
    generator_mode: str,
) -> str:
    """Summarize returned SQL rows in plain English using the LLM when configured."""
    if not rows:
        return f"Query on '{source_name}' succeeded for '{question}', returning 0 rows."

    llm = get_llm_manager()
    if generator_mode == "llm" and llm.is_configured():
        try:
            sample_json = json.dumps(rows[:25], default=str)
            system_prompt = (
                "You are DataSentinel AI, a concise data analyst. "
                "Answer the user's question directly and accurately using ONLY the SQL query results provided. "
                "Do not invent numbers or facts not present in the rows."
            )
            user_prompt = (
                f"Question: {question}\n"
                f"Data Source: {source_name}\n"
                f"Executed SQL: {sql}\n"
                f"Total Rows Returned: {len(rows)}\n"
                f"Rows (up to 25): {sample_json}"
            )
            return llm.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt)
        except Exception:
            pass

    first = rows[0]
    preview_items = ", ".join(f"{k}={v}" for k, v in list(first.items())[:4])
    mode_note = "LLM" if generator_mode == "llm" else "schema-aware fallback"
    return (
        f"Queried '{source_name}' via {mode_note} and returned {len(rows)} row(s). "
        f"Top result: {preview_items}."
    )


def answer_sql_question(question: str, max_retries: int = 2) -> dict[str, Any]:
    """Run Phase 2 pipeline against whichever Structured source is currently connected."""
    manager = get_connection_manager()
    active = manager.get_active()
    schema_info = manager.structured_schema()
    llm_info = get_llm_manager().describe()

    last_error: str | None = None
    last_sql: str | None = None
    last_mode = "schema_aware_fallback"

    for attempt in range(1, max_retries + 2):
        candidate_sql, mode = generate_sql(
            question=question,
            schema_info=schema_info,
            previous_sql=last_sql,
            error_feedback=last_error,
        )
        last_sql = candidate_sql
        last_mode = mode

        validation = validate_sql(candidate_sql)
        if not validation.approved:
            log_query_event(
                source_type="structured",
                source_name=active.structured_name,
                query_text=candidate_sql,
                status="blocked",
                blocked_reason=validation.reason,
            )
            return {
                "phase": "Phase 2 - Structured SQL querying",
                "status": "blocked",
                "target": "structured",
                "source_name": active.structured_name,
                "dialect": schema_info.get("dialect", "unknown"),
                "generator_mode": mode,
                "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
                "llm_model": llm_info["model"] if llm_info["configured"] else "",
                "answer": f"Query blocked by Security Agent: {validation.reason}",
                "sql": candidate_sql,
                "query_spec": {},
                "validation": {"approved": False, "reason": validation.reason},
                "attempts": attempt,
                "execution_ms": 0.0,
                "columns": [],
                "rows": [],
                "sources": [],
            }

        try:
            columns, rows, elapsed_ms = manager.execute_sql(validation.sanitized_sql)
            log_query_event(
                source_type="structured",
                source_name=active.structured_name,
                query_text=validation.sanitized_sql,
                status="executed",
                row_count=len(rows),
                execution_ms=elapsed_ms,
            )
            return {
                "phase": "Phase 2 - Structured SQL querying",
                "status": "executed",
                "target": "structured",
                "source_name": active.structured_name,
                "dialect": schema_info.get("dialect", "unknown"),
                "generator_mode": mode,
                "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
                "llm_model": llm_info["model"] if llm_info["configured"] else "",
                "answer": format_sql_answer(
                    question=question,
                    source_name=active.structured_name,
                    sql=validation.sanitized_sql,
                    rows=rows,
                    generator_mode=mode,
                ),
                "sql": validation.sanitized_sql,
                "query_spec": {},
                "validation": {"approved": True, "reason": validation.reason},
                "attempts": attempt,
                "execution_ms": elapsed_ms,
                "columns": columns,
                "rows": rows,
                "sources": [
                    {
                        "source_type": "structured",
                        "source_name": active.structured_name,
                        "entities": list(schema_info.get("entities", {}).keys()),
                    }
                ],
            }
        except Exception as exc:
            last_error = str(exc)
            log_query_event(
                source_type="structured",
                source_name=active.structured_name,
                query_text=validation.sanitized_sql,
                status="failed",
                blocked_reason=last_error,
            )

    return {
        "phase": "Phase 2 - Structured SQL querying",
        "status": "failed",
        "target": "structured",
        "source_name": active.structured_name,
        "dialect": schema_info.get("dialect", "unknown"),
        "generator_mode": last_mode,
        "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
        "llm_model": llm_info["model"] if llm_info["configured"] else "",
        "answer": f"Execution failed after {max_retries + 1} attempt(s): {last_error}",
        "sql": last_sql or "",
        "query_spec": {},
        "validation": {"approved": True, "reason": "Passed static validation but execution failed."},
        "attempts": max_retries + 1,
        "execution_ms": 0.0,
        "columns": [],
        "rows": [],
        "sources": [],
    }
