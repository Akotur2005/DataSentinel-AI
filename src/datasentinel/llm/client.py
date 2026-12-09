"""Plug-and-play LLM client and runtime provider manager (Windows-native SDKs, no blocked .pyd deps)."""

from dataclasses import dataclass
from threading import Lock
from typing import Any

import httpx

from datasentinel.config import get_settings

SUPPORTED_PROVIDERS = ("openai", "gemini", "groq", "ollama", "openai_compatible")

DEFAULT_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.5-flash",
    "groq": "llama-3.3-70b-versatile",
    "ollama": "llama3.1",
    "openai_compatible": "gpt-4o-mini",
}

GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3.5-flash",
)

DEFAULT_BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "ollama": "http://localhost:11434/v1",
}


def mask_secret(secret: str) -> str:
    """Return a masked secret string suitable for UI/API responses."""
    cleaned = secret.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "****"
    return f"{cleaned[:4]}...{cleaned[-4:]}"


@dataclass
class LLMConfig:
    """Active LLM connection configuration."""

    provider: str
    model: str
    api_key: str = ""
    base_url: str = ""
    temperature: float = 0.0

    def resolved_model(self) -> str:
        provider = self.provider.strip().lower()
        return self.model.strip() or DEFAULT_MODELS.get(provider, "gpt-4o-mini")

    def resolved_base_url(self) -> str:
        provider = self.provider.strip().lower()
        return self.base_url.strip() or DEFAULT_BASE_URLS.get(provider, "")

    def is_configured(self) -> bool:
        provider = self.provider.strip().lower()
        if provider not in SUPPORTED_PROVIDERS:
            return False
        if provider == "ollama":
            return True
        return bool(self.api_key.strip())


def _invoke_with_config(cfg: LLMConfig, system_prompt: str, user_prompt: str) -> str:
    """Invoke OpenAI, Gemini, Groq, Ollama, or OpenAI-compatible chat endpoint directly."""
    provider = cfg.provider.strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM provider '{cfg.provider}'. Supported: {SUPPORTED_PROVIDERS}"
        )

    model_name = cfg.resolved_model()
    base_url = cfg.resolved_base_url()

    if provider == "gemini":
        if not cfg.api_key.strip():
            raise ValueError("Gemini API key is required.")
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=cfg.api_key.strip())
        candidates = [model_name] + [m for m in GEMINI_FALLBACK_MODELS if m != model_name]
        last_exc: Exception | None = None
        for candidate_model in candidates:
            try:
                resp = client.models.generate_content(
                    model=candidate_model,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=cfg.temperature,
                    ),
                )
                return (resp.text or "").strip()
            except Exception as exc:
                err_str = str(exc)
                if any(code in err_str for code in ("503", "429", "404", "UNAVAILABLE", "NOT_FOUND")):
                    last_exc = exc
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    from openai import OpenAI

    api_key = cfg.api_key.strip()
    if provider == "ollama":
        api_key = api_key or "ollama"
    elif not api_key:
        raise ValueError(f"API key is required for provider '{provider}'.")

    client_kwargs: dict[str, Any] = {
        "api_key": api_key,
        "timeout": 30.0,
        "max_retries": 1,
    }
    if base_url:
        client_kwargs["base_url"] = base_url

    client = OpenAI(**client_kwargs)
    completion = client.chat.completions.create(
        model=model_name,
        temperature=cfg.temperature,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    content = completion.choices[0].message.content or ""
    return content.strip()


class LLMManager:
    """Thread-safe runtime manager for the active LLM provider."""

    def __init__(self) -> None:
        settings = get_settings()
        provider = settings.llm_provider.strip().lower() or "openai"
        if (
            provider == "openai"
            and not settings.llm_api_key.strip()
            and not settings.openai_api_key.strip()
            and settings.gemini_api_key.strip()
        ):
            provider = "gemini"
        if provider not in SUPPORTED_PROVIDERS:
            provider = "openai"
        self._lock = Lock()
        self._config = LLMConfig(
            provider=provider,
            model=settings.llm_model.strip() or DEFAULT_MODELS.get(provider, "gpt-4o-mini"),
            api_key=settings.resolve_llm_api_key(),
            base_url=settings.llm_base_url.strip(),
            temperature=settings.llm_temperature,
        )

    def get_config(self) -> LLMConfig:
        with self._lock:
            return LLMConfig(
                provider=self._config.provider,
                model=self._config.model,
                api_key=self._config.api_key,
                base_url=self._config.base_url,
                temperature=self._config.temperature,
            )

    def describe(self) -> dict[str, Any]:
        cfg = self.get_config()
        return {
            "configured": cfg.is_configured(),
            "provider": cfg.provider,
            "model": cfg.resolved_model(),
            "base_url": cfg.resolved_base_url(),
            "masked_api_key": mask_secret(cfg.api_key),
            "supported_providers": list(SUPPORTED_PROVIDERS),
            "default_models": DEFAULT_MODELS,
        }

    def configure(
        self,
        provider: str,
        model: str = "",
        api_key: str = "",
        base_url: str = "",
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        norm_provider = provider.strip().lower()
        if norm_provider not in SUPPORTED_PROVIDERS:
            raise ValueError(
                f"Unsupported provider '{provider}'. Supported: {SUPPORTED_PROVIDERS}"
            )
        with self._lock:
            resolved_key = api_key.strip() or self._config.api_key
            self._config = LLMConfig(
                provider=norm_provider,
                model=model.strip() or DEFAULT_MODELS.get(norm_provider, "gpt-4o-mini"),
                api_key=resolved_key,
                base_url=base_url.strip(),
                temperature=temperature,
            )
        return self.describe()

    def is_configured(self) -> bool:
        return self.get_config().is_configured()

    def test_connection(
        self,
        provider: str | None = None,
        model: str = "",
        api_key: str = "",
        base_url: str = "",
    ) -> dict[str, Any]:
        current = self.get_config()
        cfg = (
            current
            if provider is None
            else LLMConfig(
                provider=provider.strip().lower(),
                model=model.strip() or DEFAULT_MODELS.get(provider.strip().lower(), "gpt-4o-mini"),
                api_key=api_key.strip() or current.api_key,
                base_url=base_url.strip(),
                temperature=0.0,
            )
        )
        try:
            reply = _invoke_with_config(
                cfg,
                system_prompt="You are a connectivity probe.",
                user_prompt="Reply with exactly: OK",
            )
            return {
                "connected": True,
                "provider": cfg.provider,
                "model": cfg.resolved_model(),
                "reply": reply,
                "error": None,
            }
        except httpx.HTTPError as exc:
            return {
                "connected": False,
                "provider": cfg.provider,
                "model": cfg.resolved_model(),
                "reply": "",
                "error": str(exc),
            }
        except Exception as exc:
            return {
                "connected": False,
                "provider": cfg.provider,
                "model": cfg.resolved_model(),
                "reply": "",
                "error": str(exc),
            }

    def invoke_text(self, system_prompt: str, user_prompt: str) -> str:
        """Invoke the configured LLM and return plain text."""
        cfg = self.get_config()
        return _invoke_with_config(cfg, system_prompt=system_prompt, user_prompt=user_prompt)


_LLM_MANAGER = LLMManager()


def get_llm_manager() -> LLMManager:
    """Return the singleton LLMManager instance."""
    return _LLM_MANAGER
