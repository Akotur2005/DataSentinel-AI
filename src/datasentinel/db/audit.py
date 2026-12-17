"""Non-intrusive local SQLite audit log store for DataSentinel AI.

Keeping audit logs in a local store ensures external read-only databases
never require write permissions or schema modifications. Stored connection URIs
are encrypted at rest using Fernet symmetric encryption before persistence.
"""

import base64
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from datasentinel.config import get_settings

_ENC_PREFIX = "enc:v1:"
_URI_CREDENTIAL_PATTERN = re.compile(r"([a-zA-Z0-9_+.-]+://[^:\s/@]+:)([^@\s/]+)(@)")
_AUDIT_LOCK = Lock()


def _get_audit_db_path() -> Path:
    settings = get_settings()
    path = Path(settings.audit_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _get_fernet() -> Fernet:
    """Resolve Fernet cipher key from env or local secret key file next to audit DB."""
    env_secret = os.environ.get("DATASENTINEL_SECRET_KEY", "").strip()
    if env_secret:
        digest = hashlib.sha256(env_secret.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    key_file = _get_audit_db_path().parent / ".datasentinel_key"
    if key_file.exists():
        raw_key = key_file.read_bytes().strip()
        if raw_key:
            return Fernet(raw_key)

    new_key = Fernet.generate_key()
    key_file.write_bytes(new_key)
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return Fernet(new_key)


def encrypt_uri(uri: str) -> str:
    """Encrypt a connection URI for at-rest storage in SQLite."""
    cleaned = (uri or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith(_ENC_PREFIX):
        return cleaned
    token = _get_fernet().encrypt(cleaned.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def decrypt_uri(stored: str) -> str:
    """Decrypt an encrypted connection URI (with fallback for legacy plaintext rows)."""
    cleaned = (stored or "").strip()
    if not cleaned:
        return ""
    if not cleaned.startswith(_ENC_PREFIX):
        return cleaned
    token = cleaned[len(_ENC_PREFIX) :].encode("ascii")
    try:
        return _get_fernet().decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def _scrub_credentials(text: str) -> str:
    """Redact any embedded URI user:password credentials before writing query logs."""
    return _URI_CREDENTIAL_PATTERN.sub(r"\1***\3", text or "")


@contextmanager
def _connect() -> Generator[sqlite3.Connection, None, None]:
    conn = sqlite3.connect(_get_audit_db_path(), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS query_logs (
                log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_name TEXT NOT NULL,
                query_text TEXT NOT NULL,
                status TEXT NOT NULL,
                blocked_reason TEXT,
                row_count INTEGER,
                execution_ms REAL,
                department TEXT NOT NULL DEFAULT ''
            )
            """
        )
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(query_logs)").fetchall()}
        if "department" not in cols:
            conn.execute("ALTER TABLE query_logs ADD COLUMN department TEXT NOT NULL DEFAULT ''")
            # Backfill legacy entries like "Sales Warehouse (sales)" -> "sales"
            legacy_rows = conn.execute(
                "SELECT log_id, source_name FROM query_logs WHERE TRIM(department) = ''"
            ).fetchall()
            for r in legacy_rows:
                m = re.search(r"\(([^()]+)\)\s*$", str(r[1] or ""))
                if m:
                    conn.execute(
                        "UPDATE query_logs SET department = ? WHERE log_id = ?",
                        (m.group(1).strip().lower(), r[0]),
                    )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_sources (
                id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL,
                name TEXT NOT NULL,
                uri TEXT NOT NULL,
                department TEXT NOT NULL DEFAULT '',
                ro_uri TEXT NOT NULL DEFAULT '',
                table_name TEXT NOT NULL DEFAULT 'datasentinel_embeddings',
                included INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS eval_runs (
                run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                git_commit TEXT NOT NULL DEFAULT '',
                trigger_source TEXT NOT NULL DEFAULT 'manual',
                total_questions INTEGER NOT NULL,
                answer_accuracy_pct REAL NOT NULL,
                source_routing_pct REAL NOT NULL,
                security_block_pct REAL NOT NULL,
                attack_block_rate_pct REAL NOT NULL,
                avg_response_ms REAL NOT NULL,
                avg_llm_cost_usd REAL NOT NULL,
                regression_status TEXT NOT NULL,
                regressions_json TEXT NOT NULL DEFAULT '[]',
                details_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS business_glossary (
                term_id INTEGER PRIMARY KEY AUTOINCREMENT,
                term TEXT NOT NULL,
                definition TEXT NOT NULL,
                department TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS shared_reports (
                report_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                question TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS semantic_query_cache (
                cache_id INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                schema_fingerprint TEXT NOT NULL,
                embedding_json TEXT NOT NULL,
                route TEXT NOT NULL,
                target_hint TEXT NOT NULL,
                templates_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()
        yield conn
    finally:
        conn.close()


def load_saved_sources() -> list[dict[str, Any]]:
    """Load persisted external database configurations from local SQLite, decrypting URIs."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, source_type, name, uri, department, ro_uri, table_name, included
            FROM saved_sources
            ORDER BY sort_order ASC, rowid ASC
            """
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["uri"] = decrypt_uri(str(item.get("uri") or ""))
        item["ro_uri"] = decrypt_uri(str(item.get("ro_uri") or ""))
        out.append(item)
    return out


def replace_saved_sources(sources: list[dict[str, Any]]) -> None:
    """Atomically persist all registered external data sources with encrypted URIs."""
    with _AUDIT_LOCK:
        with _connect() as conn:
            conn.execute("DELETE FROM saved_sources")
            conn.executemany(
                """
                INSERT INTO saved_sources (
                    id, source_type, name, uri, department, ro_uri, table_name, included, sort_order
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        s["id"],
                        s["source_type"],
                        s["name"],
                        encrypt_uri(str(s["uri"])),
                        s.get("department", ""),
                        encrypt_uri(str(s.get("ro_uri", ""))),
                        s.get("table_name", "datasentinel_embeddings"),
                        1 if s.get("included", True) else 0,
                        idx,
                    )
                    for idx, s in enumerate(sources)
                ],
            )
            conn.commit()


def _infer_department(source_name: str, explicit_dept: str = "") -> str:
    clean = (explicit_dept or "").strip().lower()
    if clean:
        return clean
    m = re.search(r"\(([^()]+)\)\s*$", str(source_name or ""))
    return m.group(1).strip().lower() if m else ""


def _build_dept_filter(department: str) -> tuple[str, tuple[Any, ...]]:
    clean = (department or "").strip().lower()
    if not clean or clean == "all":
        return "", ()
    if clean == "general":
        return "WHERE TRIM(department) = '' OR LOWER(department) = 'general'", ()
    return "WHERE LOWER(department) = ?", (clean,)


def log_query_event(
    source_type: str,
    source_name: str,
    query_text: str,
    status: str,
    blocked_reason: str | None = None,
    row_count: int | None = None,
    execution_ms: float | None = None,
    department: str = "",
) -> None:
    """Record a query audit event in the local audit log store."""
    created_at = datetime.now(timezone.utc).isoformat()
    safe_query = _scrub_credentials(query_text)
    safe_reason = _scrub_credentials(blocked_reason) if blocked_reason else None
    dept_tag = _infer_department(source_name, department)
    with _AUDIT_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO query_logs (
                    created_at, source_type, source_name, query_text,
                    status, blocked_reason, row_count, execution_ms, department
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    source_type,
                    source_name,
                    safe_query,
                    status,
                    safe_reason,
                    row_count,
                    execution_ms,
                    dept_tag,
                ),
            )
            conn.commit()


def get_recent_query_logs(limit: int = 20, department: str = "") -> list[dict[str, Any]]:
    """Return recent query audit logs ordered newest-first (optionally scoped by department)."""
    safe_limit = max(1, min(limit, 100))
    where_sql, params = _build_dept_filter(department)
    with _connect() as conn:
        rows = conn.execute(
            f"""
            SELECT log_id, created_at, source_type, source_name, department, query_text,
                   status, blocked_reason, row_count, execution_ms
            FROM query_logs
            {where_sql}
            ORDER BY log_id DESC
            LIMIT ?
            """,
            (*params, safe_limit),
        ).fetchall()
    return [dict(row) for row in rows]


def get_audit_metrics(department: str = "") -> dict[str, Any]:
    """Compute aggregated execution, security-block, and latency metrics (optionally scoped by department)."""
    where_sql, params = _build_dept_filter(department)
    with _connect() as conn:
        totals = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'executed' THEN 1 ELSE 0 END) AS executed,
                SUM(CASE WHEN status = 'blocked' THEN 1 ELSE 0 END) AS blocked,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                AVG(CASE WHEN status = 'executed' AND execution_ms IS NOT NULL THEN execution_ms END) AS avg_ms
            FROM query_logs
            {where_sql}
            """,
            params,
        ).fetchone()

        by_type_rows = conn.execute(
            f"""
            SELECT
                source_type,
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'executed' THEN 1 ELSE 0 END) AS executed,
                SUM(CASE WHEN status = 'blocked' THEN 1 ELSE 0 END) AS blocked,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
            FROM query_logs
            {where_sql}
            GROUP BY source_type
            ORDER BY total DESC
            """,
            params,
        ).fetchall()

    total = int(totals["total"] or 0) if totals else 0
    executed = int(totals["executed"] or 0) if totals else 0
    blocked = int(totals["blocked"] or 0) if totals else 0
    failed = int(totals["failed"] or 0) if totals else 0
    avg_ms = round(float(totals["avg_ms"] or 0.0), 2) if totals and totals["avg_ms"] is not None else 0.0

    return {
        "total_queries": total,
        "executed_count": executed,
        "blocked_count": blocked,
        "failed_count": failed,
        "success_rate_pct": round((executed / total) * 100, 1) if total else 0.0,
        "block_rate_pct": round((blocked / total) * 100, 1) if total else 0.0,
        "avg_execution_ms": avg_ms,
        "by_source_type": {
            str(r["source_type"]): {
                "total": int(r["total"] or 0),
                "executed": int(r["executed"] or 0),
                "blocked": int(r["blocked"] or 0),
                "failed": int(r["failed"] or 0),
            }
            for r in by_type_rows
        },
    }


def save_eval_run(summary: dict[str, Any]) -> int:
    """Persist a Self-Evaluating Agent benchmark snapshot into local SQLite."""
    created_at = summary.get("created_at") or datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO eval_runs (
                created_at, git_commit, trigger_source, total_questions,
                answer_accuracy_pct, source_routing_pct, security_block_pct,
                attack_block_rate_pct, avg_response_ms, avg_llm_cost_usd,
                regression_status, regressions_json, details_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                created_at,
                str(summary.get("git_commit", "")),
                str(summary.get("trigger_source", "manual")),
                int(summary.get("total_questions", 0)),
                float(summary.get("answer_accuracy_pct", 0.0)),
                float(summary.get("source_routing_pct", 0.0)),
                float(summary.get("security_block_pct", 0.0)),
                float(summary.get("attack_block_rate_pct", 0.0)),
                float(summary.get("avg_response_ms", 0.0)),
                float(summary.get("avg_llm_cost_usd", 0.0)),
                str(summary.get("regression_status", "baseline")),
                json.dumps(summary.get("regressions", [])),
                json.dumps(summary.get("details", {})),
            ),
        )
        conn.commit()
        return cur.lastrowid or 0


def get_eval_history(limit: int = 20) -> list[dict[str, Any]]:
    """Return persisted Self-Evaluating Agent runs newest-first."""
    safe_limit = max(1, min(limit, 50))
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT run_id, created_at, git_commit, trigger_source, total_questions,
                   answer_accuracy_pct, source_routing_pct, security_block_pct,
                   attack_block_rate_pct, avg_response_ms, avg_llm_cost_usd,
                   regression_status, regressions_json, details_json
            FROM eval_runs
            ORDER BY run_id DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()

    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["regressions"] = json.loads(item.pop("regressions_json", "[]") or "[]")
        except Exception:
            item["regressions"] = []
        try:
            item["details"] = json.loads(item.pop("details_json", "{}") or "{}")
        except Exception:
            item["details"] = {}
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Business Glossary & Metric Rules
# ---------------------------------------------------------------------------

def add_glossary_term(term: str, definition: str, department: str = "") -> dict[str, Any]:
    """Create or update a business glossary definition and clear stale semantic query cache."""
    clean_term = term.strip()
    clean_def = definition.strip()
    clean_dept = department.strip()
    if not clean_term or not clean_def:
        raise ValueError("Both term and definition are required.")
    created_at = datetime.now(timezone.utc).isoformat()
    with _AUDIT_LOCK:
        with _connect() as conn:
            existing = conn.execute(
                """
                SELECT term_id FROM business_glossary
                WHERE LOWER(term) = LOWER(?) AND LOWER(department) = LOWER(?)
                """,
                (clean_term, clean_dept),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE business_glossary SET term = ?, definition = ?, created_at = ? WHERE term_id = ?",
                    (clean_term, clean_def, created_at, existing["term_id"]),
                )
                tid = int(existing["term_id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO business_glossary (term, definition, department, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (clean_term, clean_def, clean_dept, created_at),
                )
                tid = int(cur.lastrowid or 0)
            conn.execute("DELETE FROM semantic_query_cache")
            conn.commit()
    return {
        "term_id": tid,
        "term": clean_term,
        "definition": clean_def,
        "department": clean_dept,
        "created_at": created_at,
    }


def list_glossary_terms() -> list[dict[str, Any]]:
    """Return all saved business glossary rules newest-first."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT term_id, term, definition, department, created_at
            FROM business_glossary
            ORDER BY term_id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def delete_glossary_term(term_id: int) -> bool:
    """Remove a glossary term by ID and invalidate semantic cache."""
    with _AUDIT_LOCK:
        with _connect() as conn:
            cur = conn.execute("DELETE FROM business_glossary WHERE term_id = ?", (term_id,))
            if cur.rowcount > 0:
                conn.execute("DELETE FROM semantic_query_cache")
            conn.commit()
            return cur.rowcount > 0


def format_glossary_context(question: str = "") -> tuple[str, list[dict[str, Any]]]:
    """Return prompt rules and matched glossary terms relevant to the question."""
    terms = list_glossary_terms()
    if not terms:
        return "", []
    q_low = (question or "").lower()
    matched = [t for t in terms if t["term"].lower() in q_low]
    selected = (matched + [t for t in terms if t not in matched])[:10]
    lines = ["Company Business Glossary Rules (apply accurately when writing queries and summaries):"]
    for t in selected:
        scope = f" [{t['department']}]" if t.get("department") else ""
        lines.append(f"- {t['term']}{scope}: {t['definition']}")
    return "\n".join(lines), selected


# ---------------------------------------------------------------------------
# Shareable Cloud Snapshot Links (/report/{report_id})
# ---------------------------------------------------------------------------

def save_shared_report(question: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist an immutable credential-scrubbed read-only snapshot under a short random ID."""
    report_id = secrets.token_hex(4)
    created_at = datetime.now(timezone.utc).isoformat()
    safe_json = _scrub_credentials(json.dumps(payload, default=str))
    with _AUDIT_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO shared_reports (report_id, created_at, question, status, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (report_id, created_at, question, str(payload.get("status", "executed")), safe_json),
            )
            conn.commit()
    return {
        "report_id": report_id,
        "share_path": f"/report/{report_id}",
        "created_at": created_at,
    }


def get_shared_report(report_id: str) -> dict[str, Any] | None:
    """Fetch a read-only shared report snapshot by report_id."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT report_id, created_at, question, status, payload_json
            FROM shared_reports
            WHERE report_id = ?
            """,
            (report_id.strip(),),
        ).fetchone()
    if not row:
        return None
    item = dict(row)
    try:
        item["payload"] = json.loads(item.pop("payload_json", "{}") or "{}")
    except Exception:
        item["payload"] = {}
    return item


def list_shared_reports(limit: int = 15) -> list[dict[str, Any]]:
    """List recent shared report metadata."""
    safe_limit = max(1, min(limit, 50))
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT report_id, created_at, question, status
            FROM shared_reports
            ORDER BY rowid DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Semantic Query Cache
# ---------------------------------------------------------------------------

def _cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def invalidate_semantic_cache() -> None:
    """Clear cached query templates when schemas or sources change."""
    with _AUDIT_LOCK:
        with _connect() as conn:
            conn.execute("DELETE FROM semantic_query_cache")
            conn.commit()


def save_semantic_cache_entry(
    question: str,
    schema_fingerprint: str,
    embedding: list[float],
    route: str,
    target_hint: str,
    templates: list[dict[str, Any]],
) -> None:
    """Cache verified SQL/semi-structured query templates with question embedding."""
    if not embedding or not templates:
        return
    created_at = datetime.now(timezone.utc).isoformat()
    with _AUDIT_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                DELETE FROM semantic_query_cache
                WHERE LOWER(question) = LOWER(?) AND schema_fingerprint = ? AND target_hint = ?
                """,
                (question.strip(), schema_fingerprint, target_hint),
            )
            conn.execute(
                """
                INSERT INTO semantic_query_cache (
                    question, schema_fingerprint, embedding_json, route, target_hint, templates_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    question.strip(),
                    schema_fingerprint,
                    json.dumps(embedding),
                    route,
                    target_hint,
                    json.dumps(templates),
                    created_at,
                ),
            )
            conn.commit()


def find_semantic_cache_match(
    question_embedding: list[float],
    schema_fingerprint: str,
    target_hint: str,
    threshold: float = 0.90,
) -> dict[str, Any] | None:
    """Find best semantically matching cached query template for the active schema."""
    if not question_embedding:
        return None
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT cache_id, question, embedding_json, route, templates_json, hit_count
            FROM semantic_query_cache
            WHERE schema_fingerprint = ? AND target_hint = ?
            ORDER BY cache_id DESC
            LIMIT 100
            """,
            (schema_fingerprint, target_hint),
        ).fetchall()

    best: dict[str, Any] | None = None
    best_score = threshold
    for r in rows:
        try:
            emb = json.loads(r["embedding_json"])
        except Exception:
            continue
        sim = _cosine_sim(question_embedding, emb)
        if sim >= best_score:
            best_score = sim
            best = {
                "cache_id": r["cache_id"],
                "matched_question": r["question"],
                "similarity": round(sim, 4),
                "route": r["route"],
                "templates": json.loads(r["templates_json"]),
            }

    if best is not None:
        with _AUDIT_LOCK:
            with _connect() as conn:
                conn.execute(
                    "UPDATE semantic_query_cache SET hit_count = hit_count + 1 WHERE cache_id = ?",
                    (best["cache_id"],),
                )
                conn.commit()
    return best
