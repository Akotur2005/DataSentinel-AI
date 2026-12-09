"""Phase 3 tests: semi-structured security validation, JSON/Mongo query execution, LLM retry, and audit logs."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from datasentinel.agents.security import validate_semi_structured_query
from datasentinel.db.audit import get_recent_query_logs
from datasentinel.db.manager import get_connection_manager
from datasentinel.semi_structured import pipeline


class TestSemiStructuredSecurityValidator:
    def test_allows_find_and_adds_default_limit(self) -> None:
        res = validate_semi_structured_query(
            {"collection": "events", "operation": "find", "filter": {"severity": "critical"}},
            allowed_entities=["events"],
        )
        assert res.approved is True
        assert res.sanitized_query["limit"] == 100

    def test_allows_safe_aggregate_pipeline(self) -> None:
        res = validate_semi_structured_query(
            {
                "collection": "events",
                "operation": "aggregate",
                "pipeline": [
                    {"$match": {"severity": "critical"}},
                    {"$group": {"_id": "$region", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                ],
            },
            allowed_entities=["events"],
        )
        assert res.approved is True
        assert res.sanitized_query["pipeline"][-1] == {"$limit": 100}

    @pytest.mark.parametrize(
        "unsafe_spec",
        [
            {"collection": "system.users", "operation": "find", "filter": {}},
            {"collection": "nonexistent", "operation": "find", "filter": {}},
            {"collection": "events", "operation": "drop", "filter": {}},
            {"collection": "events", "operation": "deleteMany", "filter": {}},
            {"collection": "events", "operation": "insertOne", "filter": {}},
            {"collection": "events", "operation": "find", "filter": {"$where": "this.a > 1"}},
            {"collection": "events", "operation": "find", "filter": {}, "limit": 9999},
            {
                "collection": "events",
                "operation": "aggregate",
                "pipeline": [{"$match": {}}, {"$out": "stolen"}],
            },
            {
                "collection": "events",
                "operation": "aggregate",
                "pipeline": [{"$match": {}}, {"$merge": {"into": "stolen"}}],
            },
            {
                "collection": "events",
                "operation": "aggregate",
                "pipeline": [{"$match": {"x": {"$function": {"body": "return true"}}}}],
            },
        ],
    )
    def test_blocks_unsafe_semi_structured_queries(self, unsafe_spec: dict) -> None:
        res = validate_semi_structured_query(unsafe_spec, allowed_entities=["events"])
        assert res.approved is False
        assert res.reason


def _seed_json_dir(json_dir: Path) -> str:
    json_dir.mkdir(parents=True, exist_ok=True)
    events = [
        {"event_id": "E1", "severity": "critical", "region": "South", "metadata": {"delay_hours": 48}},
        {"event_id": "E2", "severity": "critical", "region": "South", "metadata": {"delay_hours": 72}},
        {"event_id": "E3", "severity": "info", "region": "North", "metadata": {"delay_hours": 0}},
    ]
    (json_dir / "events.json").write_text(json.dumps(events), encoding="utf-8")
    return f"json://{json_dir.as_posix()}"


def test_phase3_end_to_end_json_query_and_audit(tmp_path: Path) -> None:
    uri = _seed_json_dir(tmp_path / "semi")
    res = get_connection_manager().set_semi_structured("JSON Telemetry", uri)
    assert res["connected"] is True

    count_res = pipeline.answer_semi_structured_question("How many events are there?")
    assert count_res["status"] == "executed"
    assert count_res["rows"] == [{"count": 3}]

    group_res = pipeline.answer_semi_structured_question("Group events by severity")
    assert group_res["status"] == "executed"
    assert len(group_res["rows"]) == 2

    blocked_res = pipeline.answer_semi_structured_question("Run $where filter on events")
    assert blocked_res["status"] == "blocked"
    assert blocked_res["validation"]["approved"] is False

    logs = get_recent_query_logs(limit=10)
    assert any(l["source_type"] == "semi_structured" and l["status"] == "executed" for l in logs)
    assert any(l["source_type"] == "semi_structured" and l["status"] == "blocked" for l in logs)


def test_phase3_llm_json_retry_and_synthesis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uri = _seed_json_dir(tmp_path / "semi_llm")
    get_connection_manager().set_semi_structured("JSON LLM Source", uri)

    fake_llm = MagicMock()
    fake_llm.is_configured.return_value = True
    fake_llm.describe.return_value = {
        "configured": True,
        "provider": "gemini",
        "model": "gemini-2.0-flash",
    }
    # First reply uses a wrong collection name (triggers retry); second succeeds; third synthesizes answer
    fake_llm.invoke_text.side_effect = [
        '{"collection": "wrong_name", "operation": "find", "filter": {}}',
        '{"collection": "events", "operation": "find", "filter": {"severity": "critical"}, "limit": 10}',
        "Found 2 critical events in the South region.",
    ]
    monkeypatch.setattr(pipeline, "get_llm_manager", lambda: fake_llm)

    result = pipeline.answer_semi_structured_question("Find critical events")
    assert result["status"] == "executed"
    assert result["generator_mode"] == "llm"
    assert len(result["rows"]) == 2
    assert "2 critical events" in result["answer"]


def test_invalid_mongodb_srv_uri_returns_clean_error() -> None:
    from datasentinel.db.semi_structured import test_semi_structured_connection

    placeholder = test_semi_structured_connection(
        "mongodb+srv://<user>:<pass>@<cluster>.mongodb.net/sample_analytics"
    )
    assert placeholder["connected"] is False
    assert "placeholder brackets" in (placeholder["error"] or "").lower()

    empty_label = test_semi_structured_connection(
        "mongodb+srv://user:pass@.mongodb.net/sample_analytics"
    )
    assert empty_label["connected"] is False
    assert empty_label["error"]


def test_serialize_bson_decimal128_and_bytes() -> None:
    from decimal import Decimal
    from datasentinel.db.semi_structured import _serialize_doc

    class FakeDecimal128:
        def to_decimal(self) -> Decimal:
            return Decimal("42.75")

    serialized = _serialize_doc(
        {"price": FakeDecimal128(), "tax": Decimal("3.25"), "blob": b"abc", "items": [{"p": FakeDecimal128()}]}
    )
    assert serialized["price"] == 42.75
    assert serialized["tax"] == 3.25
    assert serialized["items"][0]["p"] == 42.75
    assert serialized["blob"] == "<3 bytes>"
    json.dumps(serialized)


