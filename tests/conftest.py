"""Shared pytest fixtures: isolate tests from user's .env API keys and real audit DB."""

from pathlib import Path

import pytest

from datasentinel.config import get_settings
from datasentinel.db.manager import get_connection_manager
from datasentinel.llm.client import get_llm_manager


@pytest.fixture(autouse=True)
def _isolate_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUDIT_DB_PATH", str(tmp_path / "test_audit.db"))
    monkeypatch.setenv("STRUCTURED_URI", "")
    monkeypatch.setenv("SEMI_STRUCTURED_URI", "")
    monkeypatch.setenv("VECTOR_DB_URI", "")
    monkeypatch.setenv("VECTOR_RO_URI", "")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("REQUIRE_AUTH", "false")
    monkeypatch.setenv("REQUIRE_EMAIL_OTP", "false")
    monkeypatch.setenv("SMTP_USER", "")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "")
    monkeypatch.setenv("SMTP_FROM_EMAIL", "")
    monkeypatch.setenv("EMAIL_WEBHOOK_URL", "")
    monkeypatch.setenv("EMAIL_WEBHOOK_SECRET", "")
    monkeypatch.setenv("BREVO_API_KEY", "")
    get_settings.cache_clear()

    # Reset singleton managers to clean defaults for every test
    llm_mgr = get_llm_manager()
    with llm_mgr._lock:
        for k in llm_mgr._provider_keys:
            llm_mgr._provider_keys[k] = ""
        llm_mgr._auto_failover = False
    llm_mgr.configure(provider="openai", model="gpt-4o-mini", api_key="", base_url="", auto_failover=False)
    llm_mgr._config.api_key = ""

    conn_mgr = get_connection_manager()
    conn_mgr.clear_all()
