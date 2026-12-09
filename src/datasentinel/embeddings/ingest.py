"""Phase 4 text chunking, embeddings, and pgvector ingestion (Windows-native psycopg + pgvector)."""

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from typing import Any

from datasentinel.db.manager import get_connection_manager
from datasentinel.db.vector_store import (
    DEFAULT_VECTOR_SIZE,
    init_pgvector_table,
    normalize_pg_psycopg_uri,
)
from datasentinel.llm.client import get_llm_manager


@dataclass
class TextChunk:
    """Chunked text record with citation metadata."""

    page_content: str
    metadata: dict[str, Any]


def split_text_chunks(
    text: str,
    chunk_size: int = 500,
    chunk_overlap: int = 80,
) -> list[str]:
    """Pure-Python recursive text splitter with overlap."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    chunks: list[str] = []
    step = max(1, chunk_size - max(0, min(chunk_overlap, chunk_size - 1)))
    start = 0
    while start < len(cleaned):
        end = min(len(cleaned), start + chunk_size)
        if end < len(cleaned):
            # Prefer breaking at sentence or whitespace boundary near end
            boundary = max(
                cleaned.rfind("\n", start, end),
                cleaned.rfind(". ", start, end),
                cleaned.rfind(" ", start, end),
            )
            if boundary > start + (chunk_size // 3):
                end = boundary + 1
        part = cleaned[start:end].strip()
        if part:
            chunks.append(part)
        if end >= len(cleaned):
            break
        start += step
    return chunks


def _hash_embed(text: str, dim: int = DEFAULT_VECTOR_SIZE) -> list[float]:
    """Deterministic pure-Python normalized embedding vector (zero external DLL deps)."""
    vec = [0.0] * dim
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    if not tokens:
        return vec

    features = list(tokens)
    for i in range(len(tokens) - 1):
        features.append(f"{tokens[i]}_{tokens[i + 1]}")

    for feat in features:
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def embed_texts(texts: list[str]) -> tuple[list[list[float]], str]:
    """Generate embeddings using OpenAI/Gemini when configured, else local hashing embeddings."""
    if not texts:
        return [], "none"

    cfg = get_llm_manager().get_config()
    if cfg.is_configured():
        try:
            if cfg.provider == "openai" and cfg.api_key.strip():
                from openai import OpenAI

                client = OpenAI(api_key=cfg.api_key.strip(), timeout=20.0)
                resp = client.embeddings.create(model="text-embedding-3-small", input=texts)
                return [item.embedding for item in resp.data], "openai:text-embedding-3-small"
            if cfg.provider == "gemini" and cfg.api_key.strip():
                from google import genai
                from google.genai import types

                client = genai.Client(api_key=cfg.api_key.strip())
                for g_model in ("gemini-embedding-001", "text-embedding-004"):
                    try:
                        vectors: list[list[float]] = []
                        for t in texts:
                            resp = client.models.embed_content(
                                model=g_model,
                                contents=t,
                                config=types.EmbedContentConfig(output_dimensionality=DEFAULT_VECTOR_SIZE),
                            )
                            embs = resp.embeddings
                            vals = embs[0].values if embs else None
                            if vals is None:
                                vectors = []
                                break
                            vectors.append(list(vals))
                        if vectors and len(vectors[0]) == DEFAULT_VECTOR_SIZE:
                            return vectors, f"gemini:{g_model}"
                    except Exception:
                        continue
        except Exception:
            pass

    return [_hash_embed(t, dim=DEFAULT_VECTOR_SIZE) for t in texts], "local_hash_384"


def _flatten_record_text(rec: dict[str, Any]) -> str:
    """Convert semi-structured records (nested dicts/lists) into meaningful searchable prose."""
    date_parts: list[str] = []
    main_parts: list[str] = []

    for k, v in rec.items():
        if k in {"_id", "id"} or v is None or v == "":
            continue
        k_low = k.lower()
        if isinstance(v, dict):
            sub_items = [
                f"{sk}: {sv}"
                for sk, sv in v.items()
                if sv is not None and sv != "" and not isinstance(sv, (dict, list))
            ]
            if sub_items:
                main_parts.append(f"{k} ({', '.join(sub_items[:6])})")
        elif isinstance(v, list):
            rendered: list[str] = []
            for item in v[:8]:
                if isinstance(item, dict):
                    item_bits = [
                        f"{ik}={iv}"
                        for ik, iv in list(item.items())[:5]
                        if iv is not None and not isinstance(iv, (dict, list))
                    ]
                    if item_bits:
                        rendered.append(" ".join(item_bits))
                elif item is not None:
                    rendered.append(str(item))
            if rendered:
                main_parts.append(f"{k}: " + "; ".join(rendered))
        else:
            sval = str(v).strip()
            if not sval:
                continue
            entry = f"{k}: {sval}"
            if any(dt in k_low for dt in ("date", "timestamp", "time", "created_at", "updated_at")):
                date_parts.append(entry)
            else:
                main_parts.append(entry)

    combined = main_parts + date_parts
    return " | ".join(combined)


def chunk_documents(
    records: list[dict[str, Any]],
    source_entity: str = "custom_text",
    text_fields: list[str] | None = None,
    chunk_size: int = 500,
    chunk_overlap: int = 80,
) -> list[TextChunk]:
    """Split unstructured or semi-structured records into TextChunks with citation metadata."""
    preferred_fields = text_fields or ["text", "body", "content", "description", "summary", "title"]

    docs: list[TextChunk] = []
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            continue
        doc_id = str(
            rec.get("_id")
            or rec.get("id")
            or rec.get("review_id")
            or rec.get("report_id")
            or rec.get("doc_id")
            or f"{source_entity}-{idx + 1}"
        )
        title = str(rec.get("title") or rec.get("subject") or "")

        text_parts: list[str] = []
        for field in preferred_fields:
            val = rec.get(field)
            if isinstance(val, str) and val.strip():
                if field == "title" and val.strip() in text_parts:
                    continue
                text_parts.append(val.strip())

        if not text_parts:
            flattened = _flatten_record_text(rec)
            if flattened:
                text_parts.append(flattened)

        full_text = "\n".join(text_parts).strip()
        if not full_text:
            continue

        chunks = split_text_chunks(full_text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        for chunk_idx, chunk_text in enumerate(chunks):
            metadata: dict[str, Any] = {
                "source_entity": source_entity,
                "source_doc_id": doc_id,
                "chunk_index": chunk_idx,
                "total_chunks": len(chunks),
                "title": title,
            }
            for extra_key in ("region", "category", "author", "period", "rating", "created_at"):
                if extra_key in rec and rec[extra_key] is not None:
                    metadata[extra_key] = str(rec[extra_key])
            docs.append(TextChunk(page_content=chunk_text, metadata=metadata))

    return docs


def store_chunks_in_pgvector(
    write_uri: str,
    table_name: str,
    docs: list[TextChunk],
    vectors: list[list[float]],
) -> None:
    """Persist chunked documents and embeddings directly via psycopg + pgvector."""
    import psycopg
    from pgvector.psycopg import register_vector
    from psycopg import sql

    dim = len(vectors[0])
    init_pgvector_table(write_uri=write_uri, table_name=table_name, vector_size=dim)

    conn_str = normalize_pg_psycopg_uri(write_uri)
    doc_ids = sorted({d.metadata["source_doc_id"] for d in docs})
    entities = sorted({d.metadata["source_entity"] for d in docs})
    with psycopg.connect(conn_str, connect_timeout=5) as conn:
        register_vector(conn)
        with conn.cursor() as cur:
            if doc_ids and entities:
                delete_stmt = sql.SQL(
                    "DELETE FROM {table} WHERE source_entity = ANY(%s) AND source_doc_id = ANY(%s)"
                ).format(table=sql.Identifier(table_name))
                cur.execute(delete_stmt, (entities, doc_ids))
            insert_stmt = sql.SQL(
                """
                INSERT INTO {table} (
                    langchain_id, content, embedding, source_entity, source_doc_id, langchain_metadata
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                """
            ).format(table=sql.Identifier(table_name))
            for doc, vec in zip(docs, vectors):
                cur.execute(
                    insert_stmt,
                    (
                        uuid.uuid4(),
                        doc.page_content,
                        vec,
                        doc.metadata["source_entity"],
                        doc.metadata["source_doc_id"],
                        json.dumps(doc.metadata),
                    ),
                )
        conn.commit()


def ingest_documents_to_vector_store(
    records: list[dict[str, Any]],
    source_entity: str = "custom_text",
    text_fields: list[str] | None = None,
    chunk_size: int = 500,
    chunk_overlap: int = 80,
    vector_source_id: str | None = None,
) -> dict[str, Any]:
    """Chunk, embed, and store documents into the connected pgvector store."""
    manager = get_connection_manager()
    src = manager.get_source("unstructured", source_id=vector_source_id)
    if not src or not src.uri:
        raise ValueError(
            "No PostgreSQL pgvector database is connected. Connect a Vector DB first."
        )

    docs = chunk_documents(
        records=records,
        source_entity=source_entity,
        text_fields=text_fields,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    if not docs:
        return {
            "status": "no_text_found",
            "source_entity": source_entity,
            "documents_processed": len(records),
            "chunks_indexed": 0,
        }

    vectors, embed_mode = embed_texts([d.page_content for d in docs])
    store_chunks_in_pgvector(
        write_uri=src.uri,
        table_name=src.table_name,
        docs=docs,
        vectors=vectors,
    )

    return {
        "status": "indexed",
        "source_id": src.id,
        "source_name": src.display_name,
        "source_entity": source_entity,
        "table_name": src.table_name,
        "embedding_mode": embed_mode,
        "documents_processed": len(records),
        "chunks_indexed": len(docs),
    }


def ingest_from_semi_structured(
    entity: str,
    text_fields: list[str] | None = None,
    limit: int = 200,
    semi_source_id: str | None = None,
    vector_source_id: str | None = None,
) -> dict[str, Any]:
    """Pull records from a connected Semi-Structured entity and index their text into pgvector."""
    manager = get_connection_manager()
    docs, _ = manager.execute_semi_structured(
        {"collection": entity, "operation": "find", "filter": {}, "limit": min(limit, 200)},
        source_id=semi_source_id,
    )
    return ingest_documents_to_vector_store(
        records=docs,
        source_entity=entity,
        text_fields=text_fields,
        vector_source_id=vector_source_id,
    )
