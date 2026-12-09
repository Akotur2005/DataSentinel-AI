"""Centralized application settings loaded from environment / .env."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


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
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    def resolve_llm_api_key(self) -> str:
        """Resolve API key from LLM_API_KEY or provider-specific keys."""
        if self.llm_api_key.strip():
            return self.llm_api_key.strip()
        provider = self.llm_provider.strip().lower()
        if provider == "gemini" and self.gemini_api_key.strip():
            return self.gemini_api_key.strip()
        if self.openai_api_key.strip():
            return self.openai_api_key.strip()
        if self.gemini_api_key.strip():
            return self.gemini_api_key.strip()
        return ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
