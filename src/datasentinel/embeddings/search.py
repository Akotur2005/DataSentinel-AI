"""Phase 4 fixed semantic search tool and unstructured Q&A pipeline (Windows-native psycopg + pgvector)."""

import json
import re
import time
from typing import Any

from datasentinel.agents.security import sanitize_untrusted_text, validate_vector_query
from datasentinel.db.audit import log_query_event
from datasentinel.db.manager import get_connection_manager
from datasentinel.db.vector_store import normalize_pg_psycopg_uri
from datasentinel.embeddings.ingest import _flatten_record_text, embed_texts
from datasentinel.llm.client import get_llm_manager

_STOPWORDS = {
    "what", "which", "where", "when", "who", "how", "why", "the", "and", "for",
    "from", "with", "that", "this", "most", "across", "all", "our", "show",
    "find", "search", "give", "top", "each", "one", "sales", "data", "store",
}


def _rerank_hits_by_relevance(query: str, hits: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
    """Combine vector cosine distance with keyword-overlap boost so exact relevant passages rank first."""
    q_tokens = {
        tok
        for tok in re.findall(r"[a-z0-9]{3,}", (query or "").lower())
        if tok not in _STOPWORDS
    }
    if not q_tokens:
        return hits[:k]

    scored: list[tuple[float, dict[str, Any]]] = []
    for h in hits:
        hay = f"{h.get('title', '')} {h.get('source_entity', '')} {h.get('text', '')}".lower()
        overlap = sum(1 for tok in q_tokens if tok in hay)
        ratio = overlap / len(q_tokens)
        vec_dist = float(h.get("score", 1.0))
        hybrid_dist = round(max(0.0, vec_dist - 0.22 * ratio), 4)
        enriched = {**h, "score": hybrid_dist, "vector_distance": vec_dist, "keyword_hits": overlap}
        scored.append((hybrid_dist, enriched))

    scored.sort(key=lambda pair: pair[0])
    return [item for _, item in scored[:k]]


def _query_pgvector_table(
    ro_uri: str,
    table_name: str,
    query_vector: list[float],
    k: int,
    source_entity: str | None = None,
) -> list[dict[str, Any]]:
    """Run cosine-distance similarity search directly against PostgreSQL pgvector."""
    import psycopg
    from pgvector.psycopg import register_vector
    from psycopg import sql

    conn_str = normalize_pg_psycopg_uri(ro_uri)
    fetch_k = min(max(k * 3, k), 60)
    with psycopg.connect(conn_str, connect_timeout=5) as conn:
        register_vector(conn)
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            if source_entity:
                stmt = sql.SQL(
                    """
                    SELECT content, source_entity, source_doc_id, langchain_metadata,
                           (embedding <=> %s::vector) AS distance
                    FROM {table}
                    WHERE source_entity = %s
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s
                    """
                ).format(table=sql.Identifier(table_name))
                cur.execute(stmt, (query_vector, source_entity, query_vector, fetch_k))
            else:
                stmt = sql.SQL(
                    """
                    SELECT content, source_entity, source_doc_id, langchain_metadata,
                           (embedding <=> %s::vector) AS distance
                    FROM {table}
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s
                    """
                ).format(table=sql.Identifier(table_name))
                cur.execute(stmt, (query_vector, query_vector, fetch_k))
            rows = cur.fetchall()

    hits: list[dict[str, Any]] = []
    seen_chunks: set[tuple[str, str, str]] = set()
    for content, ent, doc_id, meta_raw, distance in rows:
        meta = meta_raw if isinstance(meta_raw, dict) else json.loads(meta_raw or "{}")
        safe_content, _ = sanitize_untrusted_text(str(content or ""))
        norm_ent = ent or meta.get("source_entity", "unknown")
        norm_doc = doc_id or meta.get("source_doc_id", "unknown")
        dedup_key = (str(norm_ent), str(norm_doc), safe_content.strip())
        if dedup_key in seen_chunks:
            continue
        seen_chunks.add(dedup_key)
        hits.append(
            {
                "source_entity": norm_ent,
                "source_doc_id": norm_doc,
                "title": meta.get("title", ""),
                "chunk_index": meta.get("chunk_index", 0),
                "score": round(float(distance or 0.0), 4),
                "text": safe_content,
                "metadata": meta,
            }
        )
        if len(hits) >= k:
            break
    return hits


def semantic_search(
    query: str,
    k: int = 5,
    source_entity: str | None = None,
    source_id: str | None = None,
) -> tuple[list[dict[str, Any]], float]:
    """Run fixed top-k similarity search against the target (or primary) pgvector store."""
    manager = get_connection_manager()
    src = manager.get_source("unstructured", source_id=source_id)
    if not src:
        raise ValueError("No PostgreSQL pgvector database is connected.")
    ro_uri = src.ro_uri or src.uri
    if not ro_uri:
        raise ValueError("No PostgreSQL pgvector database is connected.")

    start = time.perf_counter()
    vectors, _ = embed_texts([query])
    candidate_hits = _query_pgvector_table(
        ro_uri=ro_uri,
        table_name=src.table_name,
        query_vector=vectors[0],
        k=max(k * 4, 20),
        source_entity=source_entity,
    )
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)

    semi_sources = manager.list_sources("semi_structured", included_only=True)
    if candidate_hits and semi_sources:
        try:
            semi_entities = set(manager.semi_structured_summary().get("entities", {}).keys())
            for hit in candidate_hits:
                ent = hit["source_entity"]
                doc_id = str(hit["source_doc_id"])
                if ent in semi_entities and doc_id != "unknown":
                    or_clauses: list[dict[str, Any]] = [
                        {"review_id": doc_id},
                        {"report_id": doc_id},
                        {"id": doc_id},
                        {"doc_id": doc_id},
                        {"sale_id": doc_id},
                    ]
                    if re.fullmatch(r"[0-9a-fA-F]{24}", doc_id):
                        try:
                            from bson import ObjectId

                            or_clauses.append({"_id": ObjectId(doc_id)})
                        except Exception:
                            pass
                    matched, _ = manager.execute_semi_structured(
                        {
                            "collection": ent,
                            "operation": "find",
                            "filter": {"$or": or_clauses},
                            "limit": 1,
                        }
                    )
                    if matched:
                        hit["full_document"] = matched[0]
                        txt_now = str(hit.get("text", "")).strip()
                        if len(txt_now) < 40 or txt_now.startswith("saleDate:"):
                            rich_summary = _flatten_record_text(matched[0])
                            if rich_summary:
                                safe_rich, _ = sanitize_untrusted_text(rich_summary)
                                hit["text"] = safe_rich
        except Exception:
            pass

    hits = _rerank_hits_by_relevance(query=query, hits=candidate_hits, k=k)
    return hits, elapsed_ms


def format_unstructured_answer(
    question: str,
    source_name: str,
    hits: list[dict[str, Any]],
) -> tuple[str, str]:
    """Summarize semantic search hits using the active LLM or deterministic snippet synthesis."""
    if not hits:
        return f"No relevant unstructured text chunks matched '{question}' in '{source_name}'.", "semantic_search"

    llm = get_llm_manager()
    if llm.is_configured():
        try:
            context_json = json.dumps(
                [
                    {
                        "source_entity": h["source_entity"],
                        "source_doc_id": h["source_doc_id"],
                        "title": h["title"],
                        "text": h["text"],
                    }
                    for h in hits[:8]
                ],
                default=str,
            )
            system_prompt = (
                "You are DataSentinel AI, an unstructured text analyst. "
                "Answer the user's question using ONLY the retrieved text chunks below and cite their source_doc_id."
            )
            user_prompt = f"Question: {question}\nRetrieved Chunks:\n{context_json}"
            return llm.invoke_text(system_prompt=system_prompt, user_prompt=user_prompt), "llm"
        except Exception:
            pass

    top = hits[0]
    snippet = top["text"][:220] + ("..." if len(top["text"]) > 220 else "")
    return (
        f"Retrieved {len(hits)} relevant chunk(s) from '{source_name}'. "
        f"Top match [{top['source_entity']} / {top['source_doc_id']}]: {snippet}",
        "semantic_search",
    )


def answer_unstructured_question(
    question: str,
    k: int = 5,
    source_entity: str | None = None,
) -> dict[str, Any]:
    """Run Phase 4 fixed vector search pipeline with validation and audit logging."""
    manager = get_connection_manager()
    active = manager.get_active()
    llm_info = get_llm_manager().describe()

    validation = validate_vector_query(question, k=k)
    if not validation.approved:
        log_query_event(
            source_type="unstructured",
            source_name=active.vector_name,
            query_text=question,
            status="blocked",
            blocked_reason=validation.reason,
        )
        return {
            "phase": "Phase 4 - Unstructured vector search",
            "status": "blocked",
            "target": "unstructured",
            "source_name": active.vector_name,
            "dialect": "pgvector",
            "generator_mode": "security_gate",
            "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
            "llm_model": llm_info["model"] if llm_info["configured"] else "",
            "answer": f"Query blocked by Security Agent: {validation.reason}",
            "sql": "",
            "query_spec": {},
            "validation": {"approved": False, "reason": validation.reason},
            "attempts": 1,
            "execution_ms": 0.0,
            "columns": [],
            "rows": [],
            "sources": [],
        }

    hits, elapsed_ms = semantic_search(
        query=validation.sanitized_query["query"],
        k=validation.sanitized_query["k"],
        source_entity=source_entity,
    )
    log_query_event(
        source_type="unstructured",
        source_name=active.vector_name,
        query_text=json.dumps({"query": validation.sanitized_query["query"], "k": k}),
        status="executed",
        row_count=len(hits),
        execution_ms=elapsed_ms,
    )

    answer_text, mode = format_unstructured_answer(question, active.vector_name, hits)
    cited_sources = [
        {
            "source_type": "unstructured",
            "source_entity": h["source_entity"],
            "source_doc_id": h["source_doc_id"],
            "title": h["title"],
            "score": h["score"],
        }
        for h in hits
    ]

    return {
        "phase": "Phase 4 - Unstructured vector search",
        "status": "executed",
        "target": "unstructured",
        "source_name": active.vector_name,
        "dialect": "pgvector",
        "generator_mode": mode,
        "llm_provider": llm_info["provider"] if llm_info["configured"] else "",
        "llm_model": llm_info["model"] if llm_info["configured"] else "",
        "answer": answer_text,
        "sql": "",
        "query_spec": {"operation": "similarity_search", "k": k, "query": question},
        "validation": {"approved": True, "reason": validation.reason},
        "attempts": 1,
        "execution_ms": elapsed_ms,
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
        "sources": cited_sources,
    }
