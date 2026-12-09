"""Tests for LangChain LLM manager and Phase 2 LLM-powered SQL pipeline."""

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from datasentinel.db.manager import get_connection_manager
from datasentinel.llm.client import LLMManager
from datasentinel.sql import pipeline


def test_llm_manager_configure_and_masking() -> None:
    mgr = LLMManager()
    info = mgr.configure(provider="gemini", model="gemini-2.0-flash", api_key="AIzaSyTestSecretKey9876")
    assert info["configured"] is True
    assert info["provider"] == "gemini"
    assert info["model"] == "gemini-2.0-flash"
    assert info["masked_api_key"] == "AIza...9876"


def test_llm_manager_rejects_unknown_provider() -> None:
    mgr = LLMManager()
    with pytest.raises(ValueError):
        mgr.configure(provider="unknown_provider", api_key="key")


def test_phase2_llm_sql_generation_retry_and_synthesis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "llm_test.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE sales_data (id INTEGER PRIMARY KEY, region TEXT, amount REAL)")
    conn.executemany(
        "INSERT INTO sales_data (region, amount) VALUES (?, ?)",
        [("South", 120.0), ("North", 540.0)],
    )
    conn.commit()
    conn.close()

    get_connection_manager().set_structured("LLM Test DB", f"sqlite:///{db_path.as_posix()}")

    fake_llm = MagicMock()
    fake_llm.is_configured.return_value = True
    fake_llm.describe.return_value = {
        "configured": True,
        "provider": "openai",
        "model": "gpt-4o-mini",
    }
    # First SQL references a nonexistent column to trigger retry; second succeeds; third call synthesizes answer.
    fake_llm.invoke_text.side_effect = [
        "SELECT region, SUM(bad_col) AS total FROM sales_data GROUP BY region LIMIT 10",
        "SELECT region, SUM(amount) AS total FROM sales_data GROUP BY region ORDER BY total DESC LIMIT 10",
        "North led total sales with 540.0 compared to South at 120.0.",
    ]

    monkeypatch.setattr(pipeline, "get_llm_manager", lambda: fake_llm)

    result = pipeline.answer_sql_question("Compare total sales by region")
    assert result["status"] == "executed"
    assert result["generator_mode"] == "llm"
    assert result["attempts"] == 2
    assert "North led total sales" in result["answer"]
    assert len(result["rows"]) == 2


def test_phase2_llm_unsafe_output_still_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "llm_block_test.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.commit()
    conn.close()

    get_connection_manager().set_structured("LLM Block DB", f"sqlite:///{db_path.as_posix()}")

    fake_llm = MagicMock()
    fake_llm.is_configured.return_value = True
    fake_llm.describe.return_value = {
        "configured": True,
        "provider": "openai",
        "model": "gpt-4o-mini",
    }
    fake_llm.invoke_text.return_value = "DELETE FROM items;"
    monkeypatch.setattr(pipeline, "get_llm_manager", lambda: fake_llm)

    result = pipeline.answer_sql_question("Clear out old items")
    assert result["status"] == "blocked"
    assert result["validation"]["approved"] is False
