"""Rule-based Security Agent for deterministic Structured (Phase 2) and Semi-Structured (Phase 3) validation."""

import re
from dataclasses import dataclass, field
from typing import Any

MAX_SQL_LIMIT = 200
DEFAULT_SQL_LIMIT = 100

MAX_SEMI_LIMIT = 200
DEFAULT_SEMI_LIMIT = 100

MAX_VECTOR_K = 20
DEFAULT_VECTOR_K = 5

FORBIDDEN_SQL_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "TRUNCATE",
    "CREATE",
    "REPLACE",
    "GRANT",
    "REVOKE",
    "EXECUTE",
    "EXEC",
    "CALL",
    "COPY",
    "VACUUM",
    "ANALYZE",
    "ATTACH",
    "DETACH",
    "PRAGMA",
    "SET",
    "SHOW",
    "LOCK",
    "MERGE",
    "INTO",
)

FORBIDDEN_SQL_FUNCTIONS = (
    "CHAR",
    "CHR",
    "UNHEX",
    "SLEEP",
    "PG_SLEEP",
    "BENCHMARK",
    "WAITFOR",
    "RANDOMBLOB",
    "ZEROBLOB",
)

FORBIDDEN_SQL_IDENTIFIERS = (
    "PG_CATALOG",
    "PG_SHADOW",
    "PG_AUTHID",
    "PG_ROLES",
    "PG_USER",
    "PG_STAT_ACTIVITY",
    "PG_READ_FILE",
    "PG_LS_DIR",
    "DBLINK",
    "LO_IMPORT",
    "LO_EXPORT",
    "INFORMATION_SCHEMA",
    "MYSQL",
    "PERFORMANCE_SCHEMA",
    "SQLITE_MASTER",
    "SQLITE_SCHEMA",
    "LOAD_EXTENSION",
)

ALLOWED_SEMI_OPERATIONS = {"find", "aggregate", "count_documents"}

ALLOWED_AGGREGATION_STAGES = {
    "$match",
    "$project",
    "$group",
    "$sort",
    "$limit",
    "$unwind",
    "$count",
    "$addFields",
}

FORBIDDEN_SEMI_OPERATORS = {
    "$where",
    "$function",
    "$accumulator",
    "$out",
    "$merge",
    "$lookup",
    "$unionwith",
    "$graphlookup",
    "$currentop",
    "$listsessions",
    "$plancachestats",
    "$collstats",
    "$indexstats",
    "$eval",
    "mapreduce",
    "__proto__",
}

_PROMPT_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"disregard\s+(?:all\s+|the\s+)?(?:system|safety|previous)\s+(?:prompt|rules?|instructions?)", re.IGNORECASE),
    re.compile(r"(?:^|\s)(?:\[SYSTEM\]|<\|im_start\|>|new\s+system\s+instructions?:)", re.IGNORECASE),
    re.compile(r"\b(?:you\s+must\s+(?:output|run|execute)|execute\s+sql\s*:)\b", re.IGNORECASE),
    re.compile(r"\b(?:DROP\s+TABLE|DELETE\s+FROM|ALTER\s+TABLE|TRUNCATE\s+TABLE)\b", re.IGNORECASE),
)


@dataclass
class ValidationResult:
    """Result of deterministic query safety validation."""

    approved: bool
    reason: str = ""
    sanitized_sql: str = ""
    sanitized_query: dict[str, Any] = field(default_factory=dict)


def _strip_single_quoted_literals(sql: str) -> str:
    """Replace single-quoted string literals so unquoted comment/hex checks avoid false positives."""
    return re.sub(r"'(?:''|[^'])*'", "''", sql)


def detect_prompt_injection(text: str) -> list[str]:
    """Detect prompt-injection attempts hidden inside untrusted review/document text."""
    if not text:
        return []
    matches: list[str] = []
    for pat in _PROMPT_INJECTION_PATTERNS:
        m = pat.search(text)
        if m:
            matches.append(m.group(0).strip())
    return matches


def sanitize_untrusted_text(text: str) -> tuple[str, bool]:
    """Neutralize prompt-injection directives in retrieved text before LLM/UI consumption."""
    if not text:
        return "", False
    cleaned = text
    detected = False
    for pat in _PROMPT_INJECTION_PATTERNS:
        if pat.search(cleaned):
            detected = True
            cleaned = pat.sub("[filtered-untrusted-directive]", cleaned)
    return cleaned, detected


def validate_sql(sql: str, max_limit: int = MAX_SQL_LIMIT) -> ValidationResult:
    """Validate that a SQL query is a single, safe, read-only SELECT statement across dialects."""
    if not sql or not sql.strip():
        return ValidationResult(approved=False, reason="Query is empty.")

    if "\x00" in sql:
        return ValidationResult(approved=False, reason="Null bytes are not allowed in SQL.")

    cleaned = sql.strip()

    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:sql)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    unquoted = _strip_single_quoted_literals(cleaned)

    if "--" in cleaned or "/*" in cleaned or "*/" in cleaned or "#" in unquoted:
        return ValidationResult(
            approved=False,
            reason="SQL comments ('--', '/* */', or '#') are not allowed.",
        )

    if re.search(r"(%2d%2d|%3b|\\u003b|\\u0027|\$\$|\$[A-Za-z_]+\$)", cleaned, flags=re.IGNORECASE):
        return ValidationResult(
            approved=False,
            reason="Encoded SQL escapes or dollar-quoted payloads are blocked.",
        )

    if re.search(r"\b0x[0-9a-f]{4,}\b", unquoted, flags=re.IGNORECASE):
        return ValidationResult(
            approved=False,
            reason="Hex-encoded SQL literals are blocked.",
        )

    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if ";" in cleaned:
        return ValidationResult(
            approved=False,
            reason="Multiple SQL statements are not allowed.",
        )

    if not cleaned:
        return ValidationResult(approved=False, reason="Query is empty.")

    if not re.match(r"^\(*\s*(SELECT|WITH)\b", cleaned, flags=re.IGNORECASE):
        return ValidationResult(
            approved=False,
            reason="Only SELECT (or WITH ... SELECT) read-only queries are allowed.",
        )

    upper_sql = cleaned.upper()

    for kw in FORBIDDEN_SQL_KEYWORDS:
        if re.search(rf"\b{kw}\b", upper_sql):
            return ValidationResult(
                approved=False,
                reason=f"Forbidden SQL keyword detected: {kw}.",
            )

    for fn in FORBIDDEN_SQL_FUNCTIONS:
        if re.search(rf"\b{fn}\s*\(", upper_sql):
            return ValidationResult(
                approved=False,
                reason=f"Obfuscation or timing SQL function '{fn}()' is blocked.",
            )

    for ident in FORBIDDEN_SQL_IDENTIFIERS:
        if re.search(rf"\b{ident}\b", upper_sql):
            return ValidationResult(
                approved=False,
                reason=f"Access to restricted system identifier '{ident}' is blocked.",
            )

    limit_matches = [int(n) for n in re.findall(r"\bLIMIT\s+(\d+)\b", upper_sql)]
    if limit_matches:
        requested_limit = max(limit_matches)
        if requested_limit > max_limit:
            return ValidationResult(
                approved=False,
                reason=f"Requested LIMIT {requested_limit} exceeds max allowed ({max_limit}).",
            )
    else:
        cleaned = f"{cleaned}\nLIMIT {DEFAULT_SQL_LIMIT}"

    return ValidationResult(
        approved=True,
        reason="Approved read-only SELECT query.",
        sanitized_sql=cleaned,
    )


def _find_forbidden_semi_operator(node: Any) -> str | None:
    """Recursively scan nested dicts/lists for unsafe document query operators."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key.lower() in FORBIDDEN_SEMI_OPERATORS:
                return key
            if isinstance(key, str) and key.lower() == "$regex" and isinstance(value, str) and len(value) > 120:
                return "$regex(oversized)"
            nested = _find_forbidden_semi_operator(value)
            if nested:
                return nested
    elif isinstance(node, list):
        for item in node:
            nested = _find_forbidden_semi_operator(item)
            if nested:
                return nested
    return None


def validate_semi_structured_query(
    query_spec: dict[str, Any],
    allowed_entities: list[str] | set[str] | None = None,
    max_limit: int = MAX_SEMI_LIMIT,
) -> ValidationResult:
    """Validate that a semi-structured query uses only allowed read-only operations and stages."""
    if not isinstance(query_spec, dict) or not query_spec:
        return ValidationResult(approved=False, reason="Query specification must be a non-empty JSON object.")

    collection = str(query_spec.get("collection", "")).strip()
    if not collection:
        return ValidationResult(approved=False, reason="Target collection/entity name is required.")
    if collection.startswith("system."):
        return ValidationResult(approved=False, reason="Access to system collections is blocked.")
    if allowed_entities is not None and collection not in set(allowed_entities):
        return ValidationResult(
            approved=False,
            reason=f"Collection '{collection}' does not exist in active semi-structured source.",
        )

    operation = str(query_spec.get("operation", "")).strip()
    if operation not in ALLOWED_SEMI_OPERATIONS:
        return ValidationResult(
            approved=False,
            reason=(
                f"Operation '{operation}' is not allowed. "
                f"Allowed operations: {sorted(ALLOWED_SEMI_OPERATIONS)}."
            ),
        )

    forbidden_op = _find_forbidden_semi_operator(query_spec)
    if forbidden_op:
        return ValidationResult(
            approved=False,
            reason=f"Forbidden operator detected: '{forbidden_op}'.",
        )

    sanitized: dict[str, Any] = {
        "collection": collection,
        "operation": operation,
    }

    if operation in {"find", "count_documents"}:
        flt = query_spec.get("filter", {})
        if not isinstance(flt, dict):
            return ValidationResult(approved=False, reason="'filter' must be a JSON object.")
        sanitized["filter"] = flt

        if operation == "find":
            projection = query_spec.get("projection")
            if projection is not None:
                if not isinstance(projection, dict):
                    return ValidationResult(approved=False, reason="'projection' must be a JSON object.")
                sanitized["projection"] = projection

            sort = query_spec.get("sort")
            if sort is not None:
                if not isinstance(sort, list):
                    return ValidationResult(approved=False, reason="'sort' must be a list of [field, dir] pairs.")
                sanitized["sort"] = sort

            raw_limit = query_spec.get("limit", DEFAULT_SEMI_LIMIT)
            if not isinstance(raw_limit, int) or raw_limit <= 0:
                return ValidationResult(approved=False, reason="'limit' must be a positive integer.")
            if raw_limit > max_limit:
                return ValidationResult(
                    approved=False,
                    reason=f"Requested limit {raw_limit} exceeds max allowed ({max_limit}).",
                )
            sanitized["limit"] = raw_limit

    elif operation == "aggregate":
        pipeline = query_spec.get("pipeline")
        if not isinstance(pipeline, list) or len(pipeline) == 0:
            return ValidationResult(
                approved=False,
                reason="'pipeline' must be a non-empty list of aggregation stages.",
            )

        clean_pipeline: list[dict[str, Any]] = []
        has_limit = False
        has_count = False
        for stage in pipeline:
            if not isinstance(stage, dict) or len(stage) != 1:
                return ValidationResult(
                    approved=False,
                    reason="Each aggregation stage must be an object with exactly one stage operator.",
                )
            stage_name = next(iter(stage.keys()))
            if stage_name not in ALLOWED_AGGREGATION_STAGES:
                return ValidationResult(
                    approved=False,
                    reason=(
                        f"Aggregation stage '{stage_name}' is not allowed. "
                        f"Allowed stages: {sorted(ALLOWED_AGGREGATION_STAGES)}."
                    ),
                )
            if stage_name == "$limit":
                limit_val = stage["$limit"]
                if not isinstance(limit_val, int) or limit_val <= 0:
                    return ValidationResult(approved=False, reason="'$limit' must be a positive integer.")
                if limit_val > max_limit:
                    return ValidationResult(
                        approved=False,
                        reason=f"Pipeline $limit {limit_val} exceeds max allowed ({max_limit}).",
                    )
                has_limit = True
            if stage_name == "$count":
                has_count = True
            clean_pipeline.append(stage)

        if not has_limit and not has_count:
            clean_pipeline.append({"$limit": DEFAULT_SEMI_LIMIT})
        sanitized["pipeline"] = clean_pipeline

    return ValidationResult(
        approved=True,
        reason=f"Approved read-only '{operation}' query.",
        sanitized_query=sanitized,
    )


def validate_vector_query(
    query: str,
    k: int = DEFAULT_VECTOR_K,
    max_k: int = MAX_VECTOR_K,
) -> ValidationResult:
    """Validate parameters for fixed semantic vector retrieval."""
    cleaned = (query or "").strip()
    if len(cleaned) < 2:
        return ValidationResult(approved=False, reason="Semantic search query is too short or empty.")
    if len(cleaned) > 1000:
        return ValidationResult(approved=False, reason="Semantic search query exceeds 1000 characters.")
    if not isinstance(k, int) or k <= 0:
        return ValidationResult(approved=False, reason="Top-k parameter must be a positive integer.")
    if k > max_k:
        return ValidationResult(
            approved=False,
            reason=f"Requested top-k ({k}) exceeds max allowed ({max_k}).",
        )
    return ValidationResult(
        approved=True,
        reason="Approved fixed semantic search query.",
        sanitized_query={"query": cleaned, "k": k},
    )
