"""Plug-and-play connector for structured (SQL / relational) data sources."""

import hashlib
import os
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, make_url

from datasentinel.config import resolve_container_uri
from datasentinel.db.bridge import get_bridge_registry, is_bridge_uri
from datasentinel.db.net_security import normalize_github_blob_url, validate_public_https_url
from datasentinel.db.uploads import is_uploaded_uri, mask_uploaded_uri, resolve_uploaded_sqlite_uri

SYSTEM_SCHEMAS = {"pg_catalog", "information_schema", "mysql", "performance_schema", "sys"}
_ENGINE_CACHE: dict[str, Engine] = {}
_ENGINE_LOCK = Lock()
_REMOTE_SQLITE_LOCK = Lock()
_REMOTE_SQLITE_MAGIC = b"SQLite format 3\x00"
_REMOTE_SQLITE_TTL_SECONDS = 900.0
_REMOTE_SQLITE_MAX_BYTES = 50 * 1024 * 1024


def clear_engine_cache() -> None:
    """Dispose and clear all cached SQLAlchemy engines."""
    with _ENGINE_LOCK:
        engines = list(_ENGINE_CACHE.values())
        _ENGINE_CACHE.clear()
    for engine in engines:
        try:
            engine.dispose()
        except Exception:
            pass


def _is_remote_sqlite_uri(uri: str) -> bool:
    return uri.strip().lower().startswith(("http://", "https://"))


def _to_raw_download_url(uri: str) -> str:
    return normalize_github_blob_url(uri)


def _ro_sqlite_uri(cache_path: Path) -> str:
    return f"sqlite:///file:{quote(cache_path.resolve().as_posix())}?mode=ro&uri=true"


def _resolve_remote_sqlite_uri(uri: str) -> str:
    """Download and cache a remote read-only SQLite file over SSRF-validated HTTPS."""
    raw_url = validate_public_https_url(_to_raw_download_url(uri))

    cache_dir = Path(tempfile.gettempdir()) / "datasentinel_remote_sqlite"
    digest = hashlib.sha256(raw_url.encode("utf-8")).hexdigest()[:24]
    cache_path = cache_dir / f"{digest}.db"
    now = time.time()

    with _REMOTE_SQLITE_LOCK:
        if cache_path.exists() and cache_path.stat().st_size >= 100:
            if (now - cache_path.stat().st_mtime) < _REMOTE_SQLITE_TTL_SECONDS:
                return _ro_sqlite_uri(cache_path)

        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_dir / f"{digest}.tmp"
        try:
            current_url = raw_url
            for hop in range(4):
                validate_public_https_url(current_url)
                with httpx.stream("GET", current_url, follow_redirects=False, timeout=20.0) as resp:
                    status = getattr(resp, "status_code", 200)
                    if status in {301, 302, 303, 307, 308}:
                        loc = getattr(resp, "headers", {}).get("location") or ""
                        if not loc or hop >= 3:
                            raise ValueError("Remote SQLite URL exceeded maximum allowed redirects.")
                        current_url = validate_public_https_url(urljoin(current_url, loc))
                        continue
                    resp.raise_for_status()
                    total = 0
                    header = b""
                    with tmp_path.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if not chunk:
                                continue
                            if len(header) < len(_REMOTE_SQLITE_MAGIC):
                                need = len(_REMOTE_SQLITE_MAGIC) - len(header)
                                header += chunk[:need]
                                if len(header) == len(_REMOTE_SQLITE_MAGIC) and header != _REMOTE_SQLITE_MAGIC:
                                    raise ValueError(
                                        "Remote URL did not return a valid SQLite database file "
                                        "(for GitHub files, link directly to the .db/.sqlite file)."
                                    )
                            total += len(chunk)
                            if total > _REMOTE_SQLITE_MAX_BYTES:
                                raise ValueError(
                                    f"Remote SQLite database exceeds {_REMOTE_SQLITE_MAX_BYTES // (1024 * 1024)} MB limit."
                                )
                            fh.write(chunk)
                    if len(header) < len(_REMOTE_SQLITE_MAGIC) or header != _REMOTE_SQLITE_MAGIC:
                        raise ValueError("Remote URL did not return a valid SQLite database file.")
                    os.replace(tmp_path, cache_path)
                    break
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    return _ro_sqlite_uri(cache_path)


def normalize_structured_uri(uri: str) -> str:
    """Normalize postgres://, postgresql://, mysql://, upload://, and remote HTTP(S) SQLite URIs."""
    cleaned = resolve_container_uri(uri)
    if is_uploaded_uri(cleaned):
        return resolve_uploaded_sqlite_uri(cleaned)
    if _is_remote_sqlite_uri(cleaned):
        return _resolve_remote_sqlite_uri(cleaned)
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    if cleaned.startswith("mysql://"):
        return "mysql+pymysql://" + cleaned[len("mysql://") :]
    return cleaned


def _serialize_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def mask_uri(uri: str) -> str:
    """Return a display-safe connection string with password masked."""
    if is_uploaded_uri(uri):
        return mask_uploaded_uri(uri)
    if is_bridge_uri(uri):
        meta = get_bridge_registry().get_source_meta(uri)
        return str(meta.get("masked_uri") or uri) if meta else uri
    if _is_remote_sqlite_uri(uri):
        parsed = urlparse(uri.strip())
        if parsed.password:
            netloc = parsed.netloc.replace(f":{parsed.password}@", ":****@")
            return parsed._replace(netloc=netloc).geturl()
        return uri.strip()
    try:
        url = make_url(normalize_structured_uri(uri))
        return url.render_as_string(hide_password=True)
    except Exception:
        return uri


def detect_dialect(uri: str) -> str:
    """Identify the SQL dialect name from a SQLAlchemy URI."""
    if is_uploaded_uri(uri) or _is_remote_sqlite_uri(uri):
        return "sqlite"
    if is_bridge_uri(uri):
        meta = get_bridge_registry().get_source_meta(uri)
        return str(meta.get("dialect") or "sqlite") if meta else "sqlite"
    try:
        return make_url(normalize_structured_uri(uri)).get_backend_name()
    except Exception:
        return "unknown"


def create_structured_engine(uri: str, use_pool: bool = True) -> Engine:
    """Build or reuse a pooled SQLAlchemy engine for any supported structured SQL URI."""
    norm_uri = normalize_structured_uri(uri)
    dialect = detect_dialect(norm_uri)
    # Keep SQLite uncached so local file handles close immediately on Windows.
    if use_pool and dialect != "sqlite":
        with _ENGINE_LOCK:
            cached = _ENGINE_CACHE.get(norm_uri)
            if cached is not None:
                return cached
            connect_args: dict[str, Any] = {}
            if dialect in {"postgresql", "mysql"}:
                connect_args["connect_timeout"] = 4
            engine = create_engine(
                norm_uri,
                pool_pre_ping=True,
                pool_size=4,
                max_overflow=6,
                pool_recycle=300,
                connect_args=connect_args,
            )
            _ENGINE_CACHE[norm_uri] = engine
            return engine

    connect_args = {}
    if dialect in {"postgresql", "mysql"}:
        connect_args["connect_timeout"] = 4
    elif dialect == "sqlite":
        connect_args["timeout"] = 5
    return create_engine(norm_uri, pool_pre_ping=True, connect_args=connect_args)


def _dispose_if_uncached(engine: Engine, uri: str) -> None:
    """Dispose temporary/SQLite engines while keeping shared network pools alive."""
    if detect_dialect(uri) == "sqlite":
        engine.dispose()
        return
    with _ENGINE_LOCK:
        if _ENGINE_CACHE.get(normalize_structured_uri(uri)) is not engine:
            engine.dispose()


def _discover_tables_pg(conn: Any) -> list[str]:
    """Discover PostgreSQL tables/views selectable by the active user without touching pg_collation."""
    rows = conn.execute(
        text(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_type IN ('BASE TABLE', 'VIEW')
              AND has_table_privilege(format('%I.%I', table_schema, table_name), 'SELECT')
            ORDER BY table_name
            """
        )
    )
    return [str(r[0]) for r in rows]


def _discover_tables(engine: Engine) -> list[str]:
    """Discover user tables dynamically without hardcoding table names."""
    if engine.dialect.name == "postgresql":
        with engine.connect() as conn:
            return _discover_tables_pg(conn)

    inspector = inspect(engine)
    tables: list[str] = []
    for table_name in inspector.get_table_names():
        if table_name.startswith("sqlite_"):
            continue
        tables.append(table_name)
    return sorted(tables)


def test_structured_connection(uri: str) -> dict[str, Any]:
    """Validate connectivity and return basic metadata for a structured SQL source."""
    dialect = detect_dialect(uri)
    if is_bridge_uri(uri):
        try:
            res = get_bridge_registry().call(uri, "structured_test")
            return {
                "connected": bool(res.get("connected", True)),
                "dialect": str(res.get("dialect") or dialect),
                "masked_uri": mask_uri(uri),
                "table_count": int(res.get("table_count", len(res.get("tables") or []))),
                "tables": list(res.get("tables") or []),
                "error": res.get("error"),
            }
        except Exception as exc:
            return {
                "connected": False,
                "dialect": dialect,
                "masked_uri": mask_uri(uri),
                "table_count": 0,
                "tables": [],
                "error": str(exc),
            }
    engine: Engine | None = None
    try:
        engine = create_structured_engine(uri, use_pool=False)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        tables = _discover_tables(engine)
        return {
            "connected": True,
            "dialect": dialect,
            "masked_uri": mask_uri(uri),
            "table_count": len(tables),
            "tables": tables,
            "error": None,
        }
    except Exception as exc:
        return {
            "connected": False,
            "dialect": dialect,
            "masked_uri": mask_uri(uri),
            "table_count": 0,
            "tables": [],
            "error": str(exc),
        }
    finally:
        if engine is not None:
            engine.dispose()


def get_structured_summary(uri: str) -> dict[str, Any]:
    """Discover all tables and row counts (fast metadata estimates for large PostgreSQL DBs)."""
    dialect = detect_dialect(uri)
    if is_bridge_uri(uri):
        try:
            res = get_bridge_registry().call(uri, "structured_summary")
            return {
                "connected": bool(res.get("connected", True)),
                "dialect": str(res.get("dialect") or dialect),
                "masked_uri": mask_uri(uri),
                "entities": dict(res.get("entities") or {}),
                "error": res.get("error"),
            }
        except Exception as exc:
            return {
                "connected": False,
                "dialect": dialect,
                "masked_uri": mask_uri(uri),
                "entities": {},
                "error": str(exc),
            }
    engine: Engine | None = None
    counts: dict[str, int] = {}
    try:
        engine = create_structured_engine(uri)
        tables = _discover_tables(engine)
        if dialect == "postgresql" and len(tables) > 15:
            # Avoid running slow exact COUNT(*) sequentially across dozens of large external tables
            counts = {t: 0 for t in tables}
            try:
                with engine.connect() as conn:
                    est_rows = conn.execute(
                        text(
                            """
                            SELECT c.relname, GREATEST(c.reltuples::bigint, 0) AS est_rows
                            FROM pg_class c
                            JOIN pg_namespace n ON n.oid = c.relnamespace
                            WHERE n.nspname = current_schema()
                              AND c.relkind IN ('r', 'p', 'v', 'm')
                            """
                        )
                    )
                    for name, est in est_rows:
                        if str(name) in counts:
                            counts[str(name)] = int(est or 0)
            except Exception:
                pass
        elif dialect == "mysql":
            # Avoid slow full-table COUNT(*) scans across multi-million-row remote MySQL tables
            counts = {t: 0 for t in tables}
            try:
                with engine.connect() as conn:
                    est_rows = conn.execute(
                        text(
                            """
                            SELECT TABLE_NAME, COALESCE(TABLE_ROWS, 0) AS est_rows
                            FROM information_schema.tables
                            WHERE TABLE_SCHEMA = DATABASE()
                            """
                        )
                    )
                    for name, est in est_rows:
                        if str(name) in counts:
                            counts[str(name)] = int(est or 0)
            except Exception:
                pass
        else:
            preparer = engine.dialect.identifier_preparer
            with engine.connect() as conn:
                for table in tables:
                    quoted = preparer.quote(table)
                    try:
                        if dialect == "postgresql":
                            with conn.begin():
                                conn.execute(text("SET LOCAL statement_timeout = 1500"))
                                counts[table] = int(
                                    conn.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar_one()
                                )
                        else:
                            counts[table] = int(
                                conn.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar_one()
                            )
                    except Exception:
                        counts[table] = 0

        return {
            "connected": True,
            "dialect": dialect,
            "masked_uri": mask_uri(uri),
            "entities": counts,
            "error": None,
        }
    except Exception as exc:
        return {
            "connected": False,
            "dialect": dialect,
            "masked_uri": mask_uri(uri),
            "entities": {},
            "error": str(exc),
        }
    finally:
        if engine is not None:
            _dispose_if_uncached(engine, uri)


def get_structured_schema(uri: str) -> dict[str, Any]:
    """Introspect tables, columns, types, and foreign keys dynamically."""
    if is_bridge_uri(uri):
        res = get_bridge_registry().call(uri, "structured_schema")
        return {
            "dialect": str(res.get("dialect") or detect_dialect(uri)),
            "entities": dict(res.get("entities") or {}),
            "relationships": list(res.get("relationships") or []),
            "schema_text": str(res.get("schema_text") or ""),
        }
    dialect = detect_dialect(uri)
    engine = create_structured_engine(uri)
    tables: dict[str, list[dict[str, Any]]] = {}
    foreign_keys: list[str] = []
    try:
        discovered = _discover_tables(engine)
        if dialect == "postgresql":
            # Query information_schema directly so restricted roles (no pg_collation access) still succeed
            tables = {t: [] for t in discovered}
            with engine.connect() as conn:
                col_rows = conn.execute(
                    text(
                        """
                        SELECT table_name, column_name, data_type, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = current_schema()
                          AND table_name = ANY(:tables)
                        ORDER BY table_name, ordinal_position
                        """
                    ),
                    {"tables": discovered},
                )
                for row in col_rows:
                    tables[str(row.table_name)].append(
                        {
                            "column": str(row.column_name),
                            "type": str(row.data_type),
                            "nullable": str(row.is_nullable).upper() == "YES",
                        }
                    )
                try:
                    fk_rows = conn.execute(
                        text(
                            """
                            SELECT
                                tc.table_name AS source_table,
                                kcu.column_name AS source_column,
                                ccu.table_name AS target_table,
                                ccu.column_name AS target_column
                            FROM information_schema.table_constraints AS tc
                            JOIN information_schema.key_column_usage AS kcu
                              ON tc.constraint_name = kcu.constraint_name
                             AND tc.table_schema = kcu.table_schema
                            JOIN information_schema.constraint_column_usage AS ccu
                              ON ccu.constraint_name = tc.constraint_name
                             AND ccu.table_schema = tc.table_schema
                            WHERE tc.constraint_type = 'FOREIGN KEY'
                              AND tc.table_schema = current_schema()
                            ORDER BY tc.table_name, kcu.column_name
                            """
                        )
                    )
                    for fk in fk_rows:
                        foreign_keys.append(
                            f"{fk.source_table}.{fk.source_column} -> {fk.target_table}.{fk.target_column}"
                        )
                except Exception:
                    pass
        else:
            inspector = inspect(engine)
            for table_name in discovered:
                cols = []
                try:
                    for col in inspector.get_columns(table_name):
                        cols.append(
                            {
                                "column": col["name"],
                                "type": str(col["type"]),
                                "nullable": col.get("nullable", True),
                            }
                        )
                except Exception:
                    pass
                tables[table_name] = cols

                try:
                    for fk in inspector.get_foreign_keys(table_name):
                        referred_table = fk.get("referred_table")
                        constrained = fk.get("constrained_columns") or []
                        referred_cols = fk.get("referred_columns") or []
                        for src_col, tgt_col in zip(constrained, referred_cols):
                            foreign_keys.append(
                                f"{table_name}.{src_col} -> {referred_table}.{tgt_col}"
                            )
                except Exception:
                    pass
    finally:
        _dispose_if_uncached(engine, uri)

    lines = [f"Structured Source Schema ({dialect}):"]
    for table_name, cols in list(tables.items())[:50]:
        col_str = ", ".join(f"{c['column']} ({c['type']})" for c in cols)
        lines.append(f"- {table_name}: {col_str}")
    if len(tables) > 50:
        lines.append(f"... and {len(tables) - 50} more tables.")
    if foreign_keys:
        lines.append("\nRelationships:")
        lines.extend(f"- {fk}" for fk in foreign_keys[:50])

    return {
        "dialect": dialect,
        "entities": tables,
        "relationships": foreign_keys,
        "schema_text": "\n".join(lines),
    }


def preview_structured_entity(uri: str, entity: str, limit: int = 15) -> list[dict[str, Any]]:
    """Preview rows from any discovered table in the connected structured source."""
    safe_limit = max(1, min(limit, 50))
    if is_bridge_uri(uri):
        res = get_bridge_registry().call(
            uri,
            "structured_preview",
            {"entity": entity, "limit": safe_limit},
        )
        return list(res.get("rows") or [])
    engine = create_structured_engine(uri)
    try:
        available = _discover_tables(engine)
        if entity not in available:
            raise ValueError(f"Entity '{entity}' was not found. Available: {available[:30]}")
        quoted = engine.dialect.identifier_preparer.quote(entity)
        with engine.connect() as conn:
            with conn.begin():
                if engine.dialect.name == "postgresql":
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                    conn.execute(text("SET LOCAL statement_timeout = 5000"))
                elif engine.dialect.name == "mysql":
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                elif engine.dialect.name == "sqlite":
                    conn.execute(text("PRAGMA query_only = ON"))
                rows = conn.execute(text(f"SELECT * FROM {quoted} LIMIT :limit"), {"limit": safe_limit})
                return [{str(k): _serialize_value(v) for k, v in row._mapping.items()} for row in rows]
    finally:
        _dispose_if_uncached(engine, uri)


def execute_readonly_sql(
    uri: str,
    sql: str,
    timeout_ms: int = 5000,
) -> tuple[list[str], list[dict[str, Any]], float]:
    """Execute a validated SELECT query in read-only mode with dialect-appropriate timeout."""
    if is_bridge_uri(uri):
        res = get_bridge_registry().call(
            uri,
            "structured_execute",
            {"sql": sql, "timeout_ms": timeout_ms},
        )
        return (
            [str(c) for c in (res.get("columns") or [])],
            list(res.get("rows") or []),
            float(res.get("elapsed_ms") or 0.0),
        )
    dialect = detect_dialect(uri)
    engine = create_structured_engine(uri)
    start = time.perf_counter()
    try:
        with engine.connect() as conn:
            with conn.begin():
                if dialect == "postgresql":
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                    conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
                elif dialect == "mysql":
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                elif dialect == "sqlite":
                    conn.execute(text("PRAGMA query_only = ON"))

                result = conn.execute(text(sql))
                columns = [str(k) for k in result.keys()]
                rows = [
                    {str(k): _serialize_value(v) for k, v in row._mapping.items()}
                    for row in result.fetchall()
                ]
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return columns, rows, elapsed_ms
    finally:
        _dispose_if_uncached(engine, uri)
