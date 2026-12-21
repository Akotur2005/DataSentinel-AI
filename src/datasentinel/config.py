"""Centralized application settings loaded from environment / .env."""

import os
from functools import lru_cache
from urllib.parse import urlparse, urlunparse

from pydantic_settings import BaseSettings, SettingsConfigDict


def running_in_container() -> bool:
    """Return True when executing inside a Linux/Docker container."""
    return os.path.exists("/.dockerenv") or (
        os.environ.get("DOCKER_CONTAINER", "").strip().lower() in {"1", "true", "yes"}
    )


def resolve_container_uri(uri: str) -> str:
    """Rewrite localhost hosts to host.docker.internal when running inside Docker."""
    cleaned = uri.strip()
    if not cleaned or not running_in_container():
        return cleaned
    try:
        parsed = urlparse(cleaned)
    except Exception:
        return cleaned
    scheme = parsed.scheme.lower()
    if not scheme or scheme.startswith("sqlite") or scheme in {"json", "file"}:
        return cleaned
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        return cleaned
    auth = ""
    if parsed.username is not None:
        auth = parsed.username
        if parsed.password is not None:
            auth = f"{auth}:{parsed.password}"
        auth = f"{auth}@"
    port = f":{parsed.port}" if parsed.port is not None else ""
    return urlunparse(parsed._replace(netloc=f"{auth}host.docker.internal{port}"))


class Settings(BaseSettings):
    """Configuration for DataSentinel AI external sources, vector store, LLM, and services."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_base_url: str = "http://127.0.0.1:8000"
    audit_db_path: str = "data/audit_logs.db"
    cors_origins: str = ""
    auto_seed_demo: bool = False
    require_auth: bool = False
    require_email_otp: bool = False
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_app_password: str = ""
    smtp_from_email: str = ""
    email_webhook_url: str = ""
    email_webhook_secret: str = ""
    brevo_api_key: str = ""

    # Optional pre-configured external data sources (blank = connect via UI/API)
    structured_name: str = ""
    structured_uri: str = ""
    semi_structured_name: str = ""
    semi_structured_uri: str = ""

    # LLM & Embeddings
    llm_provider: str = "openai"
    llm_model: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_temperature: float = 0.0
    openai_api_key: str = ""
    gemini_api_key: str = ""
    groq_api_key: str = ""
    ollama_base_url: str = "http://localhost:11434/v1"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    def resolve_llm_api_key(self) -> str:
        """Resolve API key from LLM_API_KEY or the active provider's dedicated key."""
        if self.llm_api_key.strip():
            return self.llm_api_key.strip()
        provider = self.llm_provider.strip().lower()
        if provider == "gemini":
            return self.gemini_api_key.strip()
        if provider == "groq":
            return self.groq_api_key.strip()
        if provider == "ollama":
            return ""
        if self.openai_api_key.strip():
            return self.openai_api_key.strip()
        if self.groq_api_key.strip():
            return self.groq_api_key.strip()
        if self.gemini_api_key.strip():
            return self.gemini_api_key.strip()
        return ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
