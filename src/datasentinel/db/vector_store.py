"""Plug-and-play connector for PostgreSQL pgvector (Windows-native psycopg + pgvector)."""

from typing import Any

from sqlalchemy import inspect, text

from datasentinel.config import resolve_container_uri
from datasentinel.db.structured import create_structured_engine, detect_dialect, mask_uri

DEFAULT_VECTOR_SIZE = 384


def normalize_pg_psycopg_uri(uri: str) -> str:
    """Normalize PostgreSQL URI to standard postgresql:// for psycopg.connect()."""
    cleaned = resolve_container_uri(uri)
    if cleaned.startswith("postgresql+psycopg://"):
        return "postgresql://" + cleaned[len("postgresql+psycopg://") :]
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned[len("postgres://") :]
    return cleaned


def normalize_pg_sqlalchemy_uri(uri: str) -> str:
    """Normalize PostgreSQL URI to postgresql+psycopg:// for SQLAlchemy."""
    cleaned = resolve_container_uri(uri)
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    return cleaned


def test_vector_connection(
    uri: str,
    table_name: str = "datasentinel_embeddings",
) -> dict[str, Any]:
    """Verify PostgreSQL connectivity, pgvector extension, and optional vector table count."""
    norm_uri = normalize_pg_sqlalchemy_uri(uri)
    dialect = detect_dialect(norm_uri)
    if dialect != "postgresql":
        return {
            "connected": False,
            "pgvector_enabled": False,
            "pgvector_version": None,
            "table_exists": False,
            "chunk_count": 0,
            "masked_uri": mask_uri(norm_uri),
            "error": f"Vector DB requires PostgreSQL with pgvector, got '{dialect}'.",
        }

    engine = create_structured_engine(norm_uri)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            vec_version = conn.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ).scalar_one_or_none()
            if not vec_version:
                return {
                    "connected": False,
                    "pgvector_enabled": False,
                    "pgvector_version": None,
                    "table_exists": False,
                    "chunk_count": 0,
                    "masked_uri": mask_uri(norm_uri),
                    "error": "PostgreSQL is reachable, but the 'vector' (pgvector) extension is not enabled.",
                }

            inspector = inspect(engine)
            table_exists = inspector.has_table(table_name)
            chunk_count = 0
            if table_exists:
                quoted = engine.dialect.identifier_preparer.quote(table_name)
                chunk_count = int(conn.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar_one())

            return {
                "connected": True,
                "pgvector_enabled": True,
                "pgvector_version": str(vec_version),
                "table_exists": table_exists,
                "table_name": table_name,
                "chunk_count": chunk_count,
                "masked_uri": mask_uri(norm_uri),
                "error": None,
            }
    except Exception as exc:
        return {
            "connected": False,
            "pgvector_enabled": False,
            "pgvector_version": None,
            "table_exists": False,
            "chunk_count": 0,
            "masked_uri": mask_uri(norm_uri),
            "error": str(exc),
        }
    finally:
        engine.dispose()


def get_vector_summary(
    uri: str,
    table_name: str = "datasentinel_embeddings",
) -> dict[str, Any]:
    """Return current pgvector chunk count and extension health."""
    return test_vector_connection(uri=uri, table_name=table_name)


def preview_vector_chunks(
    uri: str,
    table_name: str = "datasentinel_embeddings",
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Preview indexed text chunks from a pgvector table."""
    import psycopg
    from psycopg import sql

    safe_limit = max(1, min(limit, 50))
    conn_str = normalize_pg_psycopg_uri(uri)
    with psycopg.connect(conn_str, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            stmt = sql.SQL(
                """
                SELECT source_entity, source_doc_id, LEFT(content, 240) AS content, langchain_metadata
                FROM {table}
                LIMIT %s
                """
            ).format(table=sql.Identifier(table_name))
            cur.execute(stmt, (safe_limit,))
            rows = cur.fetchall()
    return [
        {
            "source_entity": r[0],
            "source_doc_id": r[1],
            "content": r[2],
            "metadata": r[3] if isinstance(r[3], dict) else {},
        }
        for r in rows
    ]


def init_pgvector_table(
    write_uri: str,
    table_name: str,
    vector_size: int = DEFAULT_VECTOR_SIZE,
) -> None:
    """Create the pgvector embeddings table idempotently using psycopg."""
    import psycopg
    from psycopg import sql

    conn_str = normalize_pg_psycopg_uri(write_uri)
    with psycopg.connect(conn_str, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            try:
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            except Exception:
                conn.rollback()
            cur.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {table} (
                        langchain_id UUID PRIMARY KEY,
                        content TEXT NOT NULL,
                        embedding vector({dim}) NOT NULL,
                        source_entity TEXT NOT NULL,
                        source_doc_id TEXT NOT NULL,
                        langchain_metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb
                    )
                    """
                ).format(
                    table=sql.Identifier(table_name),
                    dim=sql.SQL(str(int(vector_size))),
                )
            )
        conn.commit()
