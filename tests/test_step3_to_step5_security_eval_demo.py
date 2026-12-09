"""Tests for Steps 3, 4 & 5: security hardening, 30-question evaluation, and plug-and-play proof demos."""

import sqlite3
from pathlib import Path

from datasentinel.config import get_settings
from datasentinel.db.audit import decrypt_uri, encrypt_uri, get_recent_query_logs, log_query_event
from datasentinel.db.manager import get_connection_manager
from datasentinel.evaluation.benchmarks import (
    EVALUATION_SUITE_30,
    SECURITY_ATTACK_CASES,
    run_30_question_evaluation,
    run_plug_and_play_proof_demo,
    run_security_benchmark,
)


def test_step3_uri_encryption_and_log_credential_redaction(tmp_path: Path) -> None:
    secret_uri = "postgresql://analyst:SuperSecret99@db.internal:5432/prod_warehouse"
    encrypted = encrypt_uri(secret_uri)
    assert encrypted.startswith("enc:v1:")
    assert "SuperSecret99" not in encrypted
    assert decrypt_uri(encrypted) == secret_uri

    db_file = tmp_path / "ro_enc.db"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    conn.close()

    mgr = get_connection_manager()
    mgr.set_structured("Encrypted DB", f"sqlite:///{db_file.as_posix()}", department="Ops")

    audit_conn = sqlite3.connect(get_settings().audit_db_path)
    raw_rows = audit_conn.execute("SELECT uri FROM saved_sources").fetchall()
    audit_conn.close()
    assert len(raw_rows) == 1
    assert raw_rows[0][0].startswith("enc:v1:")

    log_query_event(
        source_type="structured",
        source_name="Test",
        query_text="Attempted postgresql://admin:LeakedPass123@host:5432/db",
        status="blocked",
        blocked_reason="URI postgresql://admin:LeakedPass123@host:5432/db blocked",
    )
    logs = get_recent_query_logs(limit=5)
    assert "LeakedPass123" not in logs[0]["query_text"]
    assert "LeakedPass123" not in (logs[0]["blocked_reason"] or "")


def test_step3_security_attack_matrix_34_cases() -> None:
    assert len(SECURITY_ATTACK_CASES) >= 30
    report = run_security_benchmark()
    assert report["block_rate_pct"] == 100.0
    assert report["blocked_attacks"] == report["total_attacks"]
    assert report["db_level_readonly_enforced"] is True
    assert report["uris_encrypted_at_rest"] is True
    assert report["no_secret_in_logs"] is True


def test_step4_30_question_ground_truth_evaluation() -> None:
    assert len(EVALUATION_SUITE_30) == 30
    report = run_30_question_evaluation()
    assert report["total_questions"] == 30
    assert report["answer_accuracy_pct"] == 100.0
    assert report["source_routing_pct"] == 100.0
    assert report["security_block_pct"] == 100.0
    assert report["avg_response_ms"] > 0


def test_step5_plug_and_play_unrelated_dataset_proof_demo() -> None:
    demo = run_plug_and_play_proof_demo()
    assert len(demo["connected_sources"]) == 3
    assert demo["simple_run"]["source_count"] == 1
    assert demo["simple_run"]["target"] == "structured"

    multi = demo["agentic_multi_run"]
    assert multi["source_count"] == 3
    assert set(multi["target"].split("+")) == {"structured", "semi_structured", "unstructured"}
    assert any("completeness_loop" in step for step in multi["trace"])
    assert multi["patterns_count"] >= 1
