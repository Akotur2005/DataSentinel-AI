"""Phase 4 tests: pgvector connection checks, chunking, psycopg/pgvector ingestion, and semantic search."""

from unittest.mock import MagicMock

import pytest

from datasentinel.agents.security import validate_vector_query
from datasentinel.db import vector_store
from datasentinel.db.manager import get_connection_manager
from datasentinel.embeddings import ingest, search


def test_vector_connection_rejects_non_postgres() -> None:
    res = vector_store.test_vector_connection("sqlite:///temp.db")
    assert res["connected"] is False
    assert "PostgreSQL" in res["error"]


def test_validate_vector_query_bounds() -> None:
    assert validate_vector_query("shipping delays", k=5).approved is True
    assert validate_vector_query("x", k=5).approved is False
    assert validate_vector_query("shipping delays", k=100).approved is False


def test_chunk_documents_splits_long_text_with_metadata() -> None:
    long_text = " ".join(["Shipping delay at Atlanta hub."] * 60)
    docs = ingest.chunk_documents(
        records=[
            {
                "review_id": "REV-1001",
                "title": "Delay report",
                "text": long_text,
                "region": "South",
            }
        ],
        source_entity="reviews",
        chunk_size=200,
        chunk_overlap=30,
    )
    assert len(docs) > 1
    assert docs[0].metadata["source_entity"] == "reviews"
    assert docs[0].metadata["source_doc_id"] == "REV-1001"
    assert docs[0].metadata["region"] == "South"


def test_ingest_and_search_with_mocked_pgvector(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = get_connection_manager()
    monkeypatch.setattr(
        mgr,
        "get_active",
        lambda: MagicMock(
            vector_name="Mock pgvector",
            vector_write_uri="postgresql+psycopg://u:p@localhost:5432/db",
            vector_ro_uri="postgresql+psycopg://ro:p@localhost:5432/db",
            vector_table_name="datasentinel_embeddings",
            semi_structured_uri="",
        ),
    )

    stored_calls: list[dict] = []
    monkeypatch.setattr(
        ingest,
        "store_chunks_in_pgvector",
        lambda **kwargs: stored_calls.append(kwargs),
    )

    ingest_res = ingest.ingest_documents_to_vector_store(
        records=[{"id": "DOC-1", "title": "Hub Outage", "text": "Conveyor outage delayed South orders."}],
        source_entity="reports",
    )
    assert ingest_res["status"] == "indexed"
    assert ingest_res["chunks_indexed"] == 1
    assert len(stored_calls) == 1

    monkeypatch.setattr(
        search,
        "_query_pgvector_table",
        lambda **kwargs: [
            {
                "source_entity": "reports",
                "source_doc_id": "DOC-1",
                "title": "Hub Outage",
                "chunk_index": 0,
                "score": 0.12,
                "text": "Conveyor outage delayed South orders.",
                "metadata": {},
            }
        ],
    )

    qa_res = search.answer_unstructured_question("Why were South orders delayed?", k=3)
    assert qa_res["status"] == "executed"
    assert len(qa_res["sources"]) == 1
    assert qa_res["sources"][0]["source_doc_id"] == "DOC-1"


def test_chunk_nested_mongo_sales_and_hybrid_reranking() -> None:
    nested_mongo_doc = {
        "_id": "5bd761dcae323e45a93cd020",
        "saleDate": "2016-04-01T13:28:23.480000",
        "storeLocation": "Denver",
        "purchaseMethod": "Online",
        "customer": {"email": "alex@example.com", "satisfaction": 5},
        "items": [
            {"name": "laptop", "price": 1200.0, "quantity": 1},
            {"name": "backpack", "price": 80.0, "quantity": 2},
        ],
    }
    chunks = ingest.chunk_documents([nested_mongo_doc], source_entity="sales")
    assert len(chunks) >= 1
    txt = chunks[0].page_content
    assert "Denver" in txt
    assert "Online" in txt
    assert "laptop" in txt
    assert "alex@example.com" in txt

    reranked = search._rerank_hits_by_relevance(
        query="Denver laptop customer satisfaction",
        hits=[
            {"source_entity": "sales", "source_doc_id": "1", "score": 0.40, "text": "saleDate: 2016-04-01"},
            {"source_entity": "sales", "source_doc_id": "2", "score": 0.45, "text": txt},
        ],
        k=2,
    )
    assert reranked[0]["source_doc_id"] == "2"

