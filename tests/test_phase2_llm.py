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


def test_llm_manager_per_provider_keys_and_auto_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    import datasentinel.llm.client as llm_mod

    mgr = LLMManager()
    mgr.configure(provider="gemini", model="gemini-2.5-flash", api_key="AIzaTestKey1111", auto_failover=True)
    mgr.configure(provider="groq", model="llama-3.3-70b-versatile", api_key="gskTestKey2222", auto_failover=True)

    # Switching back without api_key preserves each provider's own stored key
    info_gem = mgr.configure(provider="gemini")
    assert info_gem["masked_api_key"] == "AIza...1111"
    info_groq = mgr.configure(provider="groq")
    assert info_groq["masked_api_key"] == "gskT...2222"

    seen_providers: list[str] = []

    def fake_invoke(cfg, system_prompt: str, user_prompt: str) -> str:
        seen_providers.append(cfg.provider)
        if cfg.provider == "groq":
            raise RuntimeError("429 Too Many Requests")
        if cfg.provider == "gemini":
            return "FAILOVER_GEMINI_OK"
        raise RuntimeError("unreachable")

    monkeypatch.setattr(llm_mod, "_invoke_with_config", fake_invoke)

    reply = mgr.invoke_text("sys", "usr")
    assert reply == "FAILOVER_GEMINI_OK"
    assert seen_providers[:2] == ["groq", "gemini"]
    desc = mgr.describe()
    assert desc["last_used_provider"] == "gemini"
    assert "groq failed" in desc["last_failover_note"]


def test_fastapi_llm_switcher_and_test_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    import datasentinel.llm.client as llm_mod
    from datasentinel.api.main import app

    monkeypatch.setattr(llm_mod, "_invoke_with_config", lambda cfg, system_prompt, user_prompt: "OK")
    mgr = llm_mod.get_llm_manager()
    prev = mgr.get_config()

    try:
        client = TestClient(app)
        status_res = client.get("/api/v1/llm")
        assert status_res.status_code == 200
        assert "available_providers" in status_res.json()

        cfg_res = client.post(
            "/api/v1/llm",
            json={"provider": "groq", "model": "llama-3.3-70b-versatile", "api_key": "gskMockKey9999", "auto_failover": True},
        )
        assert cfg_res.status_code == 200
        assert cfg_res.json()["provider"] == "groq"
        assert cfg_res.json()["auto_failover"] is True

        probe_res = client.post("/api/v1/llm/test", json={"provider": "ollama"})
        assert probe_res.status_code == 200
        assert probe_res.json()["connected"] is True
        assert probe_res.json()["provider"] == "ollama"
    finally:
        mgr.configure(
            provider=prev.provider,
            model=prev.model,
            api_key=prev.api_key,
            base_url=prev.base_url,
            temperature=prev.temperature,
        )
