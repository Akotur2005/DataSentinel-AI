"""Plug-and-play LLM client and runtime provider manager (Windows-native SDKs, no blocked .pyd deps)."""

import socket
from dataclasses import dataclass
from threading import Lock
from typing import Any
from urllib.parse import urlparse

import httpx

from datasentinel.config import get_settings, resolve_container_uri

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
        raw = self.base_url.strip() or DEFAULT_BASE_URLS.get(provider, "")
        return resolve_container_uri(raw) if raw else ""

    def is_configured(self) -> bool:
        provider = self.provider.strip().lower()
        if provider not in SUPPORTED_PROVIDERS:
            return False
        if provider == "ollama":
            return True
        return bool(self.api_key.strip())


_CLIENT_CACHE: dict[tuple[Any, ...], Any] = {}
_CLIENT_CACHE_LOCK = Lock()


def clear_llm_client_cache() -> None:
    """Clear cached SDK clients (used when configuration changes or in tests)."""
    with _CLIENT_CACHE_LOCK:
        _CLIENT_CACHE.clear()


def _get_gemini_client(api_key: str) -> Any:
    """Return a cached google.genai Client for HTTP keep-alive connection reuse."""
    key = ("gemini", api_key)
    with _CLIENT_CACHE_LOCK:
        client = _CLIENT_CACHE.get(key)
        if client is None:
            from google import genai

            client = genai.Client(api_key=api_key)
            _CLIENT_CACHE[key] = client
        return client


def _get_openai_client(provider: str, api_key: str, base_url: str) -> Any:
    """Return a cached OpenAI/Groq/Ollama SDK client for HTTP keep-alive reuse."""
    key = ("openai_sdk", provider, api_key, base_url)
    with _CLIENT_CACHE_LOCK:
        client = _CLIENT_CACHE.get(key)
        if client is None:
            from openai import OpenAI

            timeout: Any = httpx.Timeout(8.0, connect=2.5) if provider == "ollama" else 30.0
            client_kwargs: dict[str, Any] = {
                "api_key": api_key,
                "timeout": timeout,
                "max_retries": 0 if provider == "ollama" else 1,
            }
            if base_url:
                client_kwargs["base_url"] = base_url
            client = OpenAI(**client_kwargs)
            _CLIENT_CACHE[key] = client
        return client


def _is_ollama_reachable(base_url: str) -> bool:
    """Fast TCP probe (150ms) to check if local/Docker Ollama server is listening."""
    try:
        parsed = urlparse(resolve_container_uri(base_url or DEFAULT_BASE_URLS["ollama"]))
        host = parsed.hostname or "localhost"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=0.15):
            return True
    except OSError:
        return False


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
        from google.genai import types

        client = _get_gemini_client(cfg.api_key.strip())
        candidates = [model_name] + [m for m in GEMINI_FALLBACK_MODELS if m != model_name]
        last_exc: Exception | None = None
        for candidate_model in candidates:
            lower_model = candidate_model.lower()
            use_no_think = "2.5-flash" in lower_model and hasattr(types, "ThinkingConfig")
            gen_config_kwargs: dict[str, Any] = {
                "system_instruction": system_prompt,
                "temperature": cfg.temperature,
            }
            if use_no_think:
                gen_config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)

            try:
                resp = client.models.generate_content(
                    model=candidate_model,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(**gen_config_kwargs),
                )
                return (resp.text or "").strip()
            except Exception as exc:
                err_str = str(exc)
                # If a model rejects thinking_config, retry it once without thinking_config
                if use_no_think and "thinking" in err_str.lower():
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
                    except Exception as inner_exc:
                        exc = inner_exc
                        err_str = str(inner_exc)
                if any(code in err_str for code in ("503", "429", "404", "UNAVAILABLE", "NOT_FOUND")):
                    last_exc = exc
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    api_key = cfg.api_key.strip()
    if provider == "ollama":
        api_key = api_key or "ollama"
    elif not api_key:
        raise ValueError(f"API key is required for provider '{provider}'.")

    client = _get_openai_client(provider, api_key, base_url)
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
    """Thread-safe runtime manager for the active LLM provider with multi-provider failover."""

    _FAILOVER_ORDER: tuple[str, ...] = ("groq", "gemini", "ollama", "openai", "openai_compatible")

    def __init__(self) -> None:
        settings = get_settings()
        provider = settings.llm_provider.strip().lower() or "openai"
        if (
            provider == "openai"
            and not settings.llm_api_key.strip()
            and not settings.openai_api_key.strip()
        ):
            if settings.groq_api_key.strip():
                provider = "groq"
            elif settings.gemini_api_key.strip():
                provider = "gemini"
        if provider not in SUPPORTED_PROVIDERS:
            provider = "openai"

        self._lock = Lock()
        self._provider_keys: dict[str, str] = {
            "openai": settings.openai_api_key.strip(),
            "gemini": settings.gemini_api_key.strip(),
            "groq": settings.groq_api_key.strip(),
            "ollama": "",
            "openai_compatible": "",
        }
        resolved_active_key = settings.resolve_llm_api_key()
        if resolved_active_key and provider in self._provider_keys and not self._provider_keys[provider]:
            self._provider_keys[provider] = resolved_active_key

        self._provider_models: dict[str, str] = dict(DEFAULT_MODELS)
        if settings.llm_model.strip():
            self._provider_models[provider] = settings.llm_model.strip()

        self._ollama_base_url = settings.ollama_base_url.strip() or DEFAULT_BASE_URLS["ollama"]
        base_url = settings.llm_base_url.strip()
        if provider == "ollama" and not base_url:
            base_url = self._ollama_base_url

        self._auto_failover = True
        self._config = LLMConfig(
            provider=provider,
            model=self._provider_models.get(provider, DEFAULT_MODELS.get(provider, "gpt-4o-mini")),
            api_key=resolved_active_key,
            base_url=base_url,
            temperature=settings.llm_temperature,
        )
        self._last_used_provider = provider
        self._last_used_model = self._config.resolved_model()
        self._last_failover_note = ""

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
        with self._lock:
            cfg = LLMConfig(
                provider=self._config.provider,
                model=self._config.model,
                api_key=self._config.api_key,
                base_url=self._config.base_url,
                temperature=self._config.temperature,
            )
            keys_copy = dict(self._provider_keys)
            models_copy = dict(self._provider_models)
            ollama_url = self._ollama_base_url
            auto_failover = self._auto_failover
            last_used_provider = self._last_used_provider
            last_used_model = self._last_used_model
            last_failover_note = self._last_failover_note

        available: list[dict[str, Any]] = []
        for prov in SUPPORTED_PROVIDERS:
            pkey = keys_copy.get(prov, "")
            is_ready = _is_ollama_reachable(ollama_url) if prov == "ollama" else bool(pkey.strip())
            available.append(
                {
                    "provider": prov,
                    "configured": is_ready,
                    "default_model": models_copy.get(prov, DEFAULT_MODELS.get(prov, "")),
                    "masked_api_key": mask_secret(pkey),
                    "base_url": ollama_url if prov == "ollama" else DEFAULT_BASE_URLS.get(prov, ""),
                }
            )

        return {
            "configured": cfg.is_configured(),
            "provider": cfg.provider,
            "model": cfg.resolved_model(),
            "base_url": cfg.resolved_base_url(),
            "masked_api_key": mask_secret(cfg.api_key),
            "auto_failover": auto_failover,
            "last_used_provider": last_used_provider,
            "last_used_model": last_used_model,
            "last_failover_note": last_failover_note,
            "supported_providers": list(SUPPORTED_PROVIDERS),
            "default_models": DEFAULT_MODELS,
            "available_providers": available,
        }

    def configure(
        self,
        provider: str,
        model: str = "",
        api_key: str = "",
        base_url: str = "",
        temperature: float = 0.0,
        auto_failover: bool | None = None,
    ) -> dict[str, Any]:
        norm_provider = provider.strip().lower()
        if norm_provider not in SUPPORTED_PROVIDERS:
            raise ValueError(
                f"Unsupported provider '{provider}'. Supported: {SUPPORTED_PROVIDERS}"
            )
        with self._lock:
            clean_key = api_key.strip()
            if clean_key:
                self._provider_keys[norm_provider] = clean_key
            resolved_key = clean_key or self._provider_keys.get(norm_provider, "")
            if model.strip():
                self._provider_models[norm_provider] = model.strip()
            resolved_model = (
                model.strip()
                or self._provider_models.get(norm_provider)
                or DEFAULT_MODELS.get(norm_provider, "gpt-4o-mini")
            )
            clean_base = base_url.strip()
            if norm_provider == "ollama":
                if clean_base:
                    self._ollama_base_url = clean_base
                else:
                    clean_base = self._ollama_base_url
            if auto_failover is not None:
                self._auto_failover = bool(auto_failover)

            self._config = LLMConfig(
                provider=norm_provider,
                model=resolved_model,
                api_key=resolved_key,
                base_url=clean_base,
                temperature=temperature,
            )
            self._last_used_provider = norm_provider
            self._last_used_model = self._config.resolved_model()
            self._last_failover_note = ""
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
        with self._lock:
            current = LLMConfig(
                provider=self._config.provider,
                model=self._config.model,
                api_key=self._config.api_key,
                base_url=self._config.base_url,
                temperature=self._config.temperature,
            )
            keys_copy = dict(self._provider_keys)
            models_copy = dict(self._provider_models)
            ollama_url = self._ollama_base_url

        if provider is None:
            cfg = current
        else:
            norm = provider.strip().lower()
            if norm not in SUPPORTED_PROVIDERS:
                raise ValueError(
                    f"Unsupported provider '{provider}'. Supported: {SUPPORTED_PROVIDERS}"
                )
            resolved_base = base_url.strip() or (ollama_url if norm == "ollama" else DEFAULT_BASE_URLS.get(norm, ""))
            cfg = LLMConfig(
                provider=norm,
                model=model.strip() or models_copy.get(norm) or DEFAULT_MODELS.get(norm, "gpt-4o-mini"),
                api_key=api_key.strip() or keys_copy.get(norm, ""),
                base_url=resolved_base,
                temperature=0.0,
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

    def _build_failover_candidates(self, primary: LLMConfig) -> list[LLMConfig]:
        with self._lock:
            auto_failover = self._auto_failover
            keys_copy = dict(self._provider_keys)
            models_copy = dict(self._provider_models)
            ollama_url = self._ollama_base_url

        candidates: list[LLMConfig] = [primary]
        if not auto_failover or not primary.is_configured():
            return candidates

        for prov in self._FAILOVER_ORDER:
            if prov == primary.provider:
                continue
            if prov == "ollama":
                if not _is_ollama_reachable(ollama_url):
                    continue
                candidates.append(
                    LLMConfig(
                        provider="ollama",
                        model=models_copy.get("ollama") or DEFAULT_MODELS["ollama"],
                        api_key="",
                        base_url=ollama_url,
                        temperature=primary.temperature,
                    )
                )
            else:
                pkey = keys_copy.get(prov, "").strip()
                if not pkey:
                    continue
                candidates.append(
                    LLMConfig(
                        provider=prov,
                        model=models_copy.get(prov) or DEFAULT_MODELS.get(prov, "gpt-4o-mini"),
                        api_key=pkey,
                        base_url=DEFAULT_BASE_URLS.get(prov, ""),
                        temperature=primary.temperature,
                    )
                )
        return candidates

    def invoke_text(self, system_prompt: str, user_prompt: str) -> str:
        """Invoke the configured LLM with automatic failover across ready providers."""
        primary = self.get_config()
        candidates = self._build_failover_candidates(primary)
        last_exc: Exception | None = None
        first_err: str = ""

        for idx, cfg in enumerate(candidates):
            try:
                out = _invoke_with_config(cfg, system_prompt=system_prompt, user_prompt=user_prompt)
                with self._lock:
                    self._last_used_provider = cfg.provider
                    self._last_used_model = cfg.resolved_model()
                    if idx == 0:
                        self._last_failover_note = ""
                    else:
                        self._last_failover_note = (
                            f"{primary.provider} failed ({first_err}); failed over to {cfg.provider}"
                        )
                return out
            except Exception as exc:
                last_exc = exc
                if idx == 0:
                    first_err = type(exc).__name__
                continue

        assert last_exc is not None
        raise last_exc


_LLM_MANAGER = LLMManager()


def get_llm_manager() -> LLMManager:
    """Return the singleton LLMManager instance."""
    return _LLM_MANAGER
