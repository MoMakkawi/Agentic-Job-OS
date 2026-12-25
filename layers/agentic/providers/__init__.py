"""Pluggable LLM provider registry and factory."""

from __future__ import annotations

from typing import Optional, Type

from layers.agentic.config import AgenticLLMConfig
from layers.agentic.providers.anthropic import AnthropicProvider
from layers.agentic.providers.base import BaseLLMProvider, LLMMessage, LLMResponse, ProviderError
from layers.agentic.providers.failover import FailoverProvider
from layers.agentic.providers.gemini import GeminiProvider
from layers.agentic.providers.ollama import OllamaProvider
from layers.agentic.providers.openai_compat import OpenAIProvider
from layers.agentic.providers.ragarenn import RAGaRennProvider

PROVIDER_REGISTRY: dict[str, Type[BaseLLMProvider]] = {
    "ragarenn": RAGaRennProvider,
    "ollama": OllamaProvider,
    "openai": OpenAIProvider,
    "gemini": GeminiProvider,
    "anthropic": AnthropicProvider,
}


def register_provider(name: str, provider_cls: Type[BaseLLMProvider]) -> None:
    """Register a custom LLM provider class for future extensibility."""
    key = (name or "").strip().lower()
    if not key:
        raise ValueError("Provider name cannot be empty.")
    PROVIDER_REGISTRY[key] = provider_cls


def list_providers() -> list[str]:
    return sorted(PROVIDER_REGISTRY.keys())


def create_provider(
    llm_cfg: AgenticLLMConfig,
    *,
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
) -> BaseLLMProvider:
    """Instantiate the configured LLM provider using `AgenticLLMConfig`."""
    name = (provider_override or llm_cfg.provider or "ollama").strip().lower()
    cls = PROVIDER_REGISTRY.get(name)
    if cls is None:
        supported = ", ".join(list_providers())
        raise ProviderError(f"Unsupported LLM provider '{name}'. Registered providers: {supported}")

    ep = llm_cfg.endpoint_for(name)
    model = (model_override or ep.model or "").strip()
    common = {
        "temperature": llm_cfg.temperature,
        "timeout_sec": llm_cfg.timeout_sec,
        "max_retries": llm_cfg.max_retries,
    }

    if cls is RAGaRennProvider:
        return RAGaRennProvider(
            model=model or "auto",
            base_url=ep.base_url or "https://sso-chat.ragarenn.univ-rennes.fr/api",
            api_key_env=ep.api_key_env or "RAGARENN_API_KEY",
            preferred_models=ep.preferred_models or None,
            exclude_model_patterns=ep.exclude_model_patterns or None,
            min_delay_sec=ep.min_delay_sec,
            model_cache_ttl_sec=ep.model_cache_ttl_sec,
            **common,
        )
    if cls is OllamaProvider:
        return OllamaProvider(
            model=model or "qwen3.8:27b",
            host=ep.host,
            keep_alive=ep.keep_alive,
            think=ep.think,
            num_ctx=ep.num_ctx,
            **common,
        )
    if cls is OpenAIProvider:
        return OpenAIProvider(
            model=model or "gpt-4o-mini",
            api_key_env=ep.api_key_env or "OPENAI_API_KEY",
            base_url=ep.base_url,
            **common,
        )
    if cls is GeminiProvider:
        return GeminiProvider(
            model=model or "gemini-2.5-flash",
            api_key_env=ep.api_key_env or "GEMINI_API_KEY",
            **common,
        )
    if cls is AnthropicProvider:
        return AnthropicProvider(
            model=model or "claude-3-5-sonnet-latest",
            api_key_env=ep.api_key_env or "ANTHROPIC_API_KEY",
            max_tokens=ep.max_tokens or 1600,
            **common,
        )
    return cls(model=model, **common)


def create_provider_with_fallback(
    llm_cfg: AgenticLLMConfig,
    *,
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
    fallback_mode_override: Optional[str] = None,
) -> BaseLLMProvider:
    """Create primary provider, wrapped in `FailoverProvider` when fallback is enabled."""
    primary = create_provider(
        llm_cfg,
        provider_override=provider_override,
        model_override=model_override,
    )
    mode = (fallback_mode_override or llm_cfg.fallback_mode or "auto").strip().lower()
    fb_name = (llm_cfg.fallback_provider or "").strip().lower()
    if mode not in ("auto", "notify_only") or not fb_name or fb_name == primary.name:
        return primary
    if fb_name not in PROVIDER_REGISTRY:
        return primary
    fallback = create_provider(llm_cfg, provider_override=fb_name)
    return FailoverProvider(primary, fallback, mode=mode)


__all__ = [
    "AnthropicProvider",
    "BaseLLMProvider",
    "FailoverProvider",
    "GeminiProvider",
    "LLMMessage",
    "LLMResponse",
    "OllamaProvider",
    "OpenAIProvider",
    "PROVIDER_REGISTRY",
    "ProviderError",
    "RAGaRennProvider",
    "create_provider",
    "create_provider_with_fallback",
    "list_providers",
    "register_provider",
]
