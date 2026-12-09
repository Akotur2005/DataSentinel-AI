"""Non-intrusive local SQLite audit log store for DataSentinel AI.

Keeping audit logs in a local store ensures external read-only databases
never require write permissions or schema modifications. Stored connection URIs
are encrypted at rest using Fernet symmetric encryption before persistence.
"""

import base64
import hashlib
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from cryptography.fernet import Fernet, InvalidToken

from datasentinel.config import get_settings

_ENC_PREFIX = "enc:v1:"
_URI_CREDENTIAL_PATTERN = re.compile(r"([a-zA-Z0-9_+.-]+://[^:\s/@]+:)([^@\s/]+)(@)")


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
def _connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(_get_audit_db_path(), timeout=5.0)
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
                execution_ms REAL
            )
            """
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


def log_query_event(
    source_type: str,
    source_name: str,
    query_text: str,
    status: str,
    blocked_reason: str | None = None,
    row_count: int | None = None,
    execution_ms: float | None = None,
) -> None:
    """Record a query audit event in the local audit log store."""
    created_at = datetime.now(timezone.utc).isoformat()
    safe_query = _scrub_credentials(query_text)
    safe_reason = _scrub_credentials(blocked_reason) if blocked_reason else None
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO query_logs (
                created_at, source_type, source_name, query_text,
                status, blocked_reason, row_count, execution_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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
            ),
        )
        conn.commit()


def get_recent_query_logs(limit: int = 20) -> list[dict[str, Any]]:
    """Return recent query audit logs ordered newest-first."""
    safe_limit = max(1, min(limit, 100))
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT log_id, created_at, source_type, source_name, query_text,
                   status, blocked_reason, row_count, execution_ms
            FROM query_logs
            ORDER BY log_id DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_audit_metrics() -> dict[str, Any]:
    """Compute aggregated execution, security-block, and latency metrics from audit logs."""
    with _connect() as conn:
        totals = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'executed' THEN 1 ELSE 0 END) AS executed,
                SUM(CASE WHEN status = 'blocked' THEN 1 ELSE 0 END) AS blocked,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                AVG(CASE WHEN status = 'executed' AND execution_ms IS NOT NULL THEN execution_ms END) AS avg_ms
            FROM query_logs
            """
        ).fetchone()

        by_type_rows = conn.execute(
            """
            SELECT
                source_type,
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'executed' THEN 1 ELSE 0 END) AS executed,
                SUM(CASE WHEN status = 'blocked' THEN 1 ELSE 0 END) AS blocked,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
            FROM query_logs
            GROUP BY source_type
            ORDER BY total DESC
            """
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
