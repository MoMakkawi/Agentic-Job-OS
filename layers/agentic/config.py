"""Configuration dataclasses and YAML loader for the agentic layer (config/agentic.yaml)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from shared.models import SearchConfig
from shared.text import sha1_of


@dataclass
class ProviderEndpointConfig:
    model: str = ""
    host: str = ""
    base_url: str = ""
    api_key_env: str = ""
    keep_alive: str = "10m"
    think: Optional[bool] = False
    num_ctx: Optional[int] = 8192
    max_tokens: Optional[int] = None
    preferred_models: list[str] = field(default_factory=list)
    exclude_model_patterns: list[str] = field(default_factory=list)
    min_delay_sec: float = 0.0
    model_cache_ttl_sec: float = 300.0


DEFAULT_RAGARENN_PREFERRED_MODELS: tuple[str, ...] = (
    "mistral-small",
    "mistral-medium",
    "mistral",
    "qwen3",
    "qwen2.5",
    "llama-3.3",
    "llama3",
    "gemma",
    "deepseek",
)
DEFAULT_RAGARENN_EXCLUDE_PATTERNS: tuple[str, ...] = (
    "embed",
    "bge",
    "e5-",
    "rerank",
    "whisper",
    "tts",
    "flux",
    "sdxl",
    "moderation",
    "guard",
)


def _default_providers() -> dict[str, ProviderEndpointConfig]:
    return {
        "ragarenn": ProviderEndpointConfig(
            model="auto",
            base_url="https://sso-chat.ragarenn.univ-rennes.fr/api",
            api_key_env="RAGARENN_API_KEY",
            preferred_models=list(DEFAULT_RAGARENN_PREFERRED_MODELS),
            exclude_model_patterns=list(DEFAULT_RAGARENN_EXCLUDE_PATTERNS),
            min_delay_sec=0.3,
            model_cache_ttl_sec=300.0,
        ),
        "ollama": ProviderEndpointConfig(
            model="qwen3.8:27b",
            host="",
            keep_alive="10m",
            think=False,
            num_ctx=8192,
        ),
        "openai": ProviderEndpointConfig(
            model="gpt-4o-mini",
            base_url="",
            api_key_env="OPENAI_API_KEY",
        ),
        "gemini": ProviderEndpointConfig(
            model="gemini-2.5-flash",
            api_key_env="GEMINI_API_KEY",
        ),
        "anthropic": ProviderEndpointConfig(
            model="claude-3-5-sonnet-latest",
            api_key_env="ANTHROPIC_API_KEY",
            max_tokens=1600,
        ),
    }


@dataclass
class AgenticLLMConfig:
    provider: str = "ragarenn"
    fallback_provider: str = "ollama"
    fallback_mode: str = "notify_only"  # "notify_only" | "auto" | "none"
    temperature: float = 0.3
    timeout_sec: float = 180.0
    max_retries: int = 2
    providers: dict[str, ProviderEndpointConfig] = field(default_factory=_default_providers)

    def endpoint_for(self, provider_name: str) -> ProviderEndpointConfig:
        key = (provider_name or "").strip().lower()
        return self.providers.get(key, ProviderEndpointConfig())


@dataclass
class ContactOverrideConfig:
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    linkedin: str = ""
    github: str = ""


@dataclass
class LetterStylingConfig:
    page_size: str = "A4"
    font_family: str = "Cambria"
    primary_color: str = "#1A365D"
    text_color: str = "#1F2937"
    accent_color: str = "#2B6CB0"
    muted_color: str = "#4A5568"
    subject_bg_color: str = "#F4F7FA"
    body_font_pt: float = 10.5
    line_spacing: float = 1.18
    margin_top_mm: float = 22.0
    margin_bottom_mm: float = 22.0
    margin_left_mm: float = 24.0
    margin_right_mm: float = 24.0


@dataclass
class MotivationLetterConfig:
    output_dir: str = "data/letters"
    target_min_words: int = 230
    target_max_words: int = 300
    hard_max_words: int = 335
    max_body_paragraphs: int = 2
    max_revisions: int = 2
    critic_enabled: bool = True
    max_workers: int = 1
    contact: ContactOverrideConfig = field(default_factory=ContactOverrideConfig)
    styling: LetterStylingConfig = field(default_factory=LetterStylingConfig)


@dataclass
class CvTailoringConfig:
    enabled: bool = False
    output_dir: str = "data/tailored_cvs"


@dataclass
class AgenticConfig:
    version: str = "1.0"
    llm: AgenticLLMConfig = field(default_factory=AgenticLLMConfig)
    motivation_letter: MotivationLetterConfig = field(default_factory=MotivationLetterConfig)
    cv_tailoring: CvTailoringConfig = field(default_factory=CvTailoringConfig)
    source_path: str = ""
    config_hash: str = ""


def _as_opt_bool(val: Any, default: Optional[bool]) -> Optional[bool]:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    low = str(val).strip().lower()
    if low in ("true", "1", "yes"):
        return True
    if low in ("false", "0", "no"):
        return False
    return default


def _as_opt_int(val: Any, default: Optional[int]) -> Optional[int]:
    if val in (None, ""):
        return default
    return int(val)


def _merge_provider_endpoint(base: ProviderEndpointConfig, raw: dict[str, Any]) -> ProviderEndpointConfig:
    def _str_list(key: str, default: list[str]) -> list[str]:
        val = raw.get(key)
        if not isinstance(val, list):
            return list(default)
        return [str(x).strip() for x in val if str(x or "").strip()]

    return ProviderEndpointConfig(
        model=str(raw.get("model", base.model) or base.model).strip(),
        host=str(raw.get("host", base.host) or "").strip(),
        base_url=str(raw.get("base_url", base.base_url) or "").strip(),
        api_key_env=str(raw.get("api_key_env", base.api_key_env) or "").strip(),
        keep_alive=str(raw.get("keep_alive", base.keep_alive) or base.keep_alive).strip(),
        think=_as_opt_bool(raw.get("think"), base.think) if "think" in raw else base.think,
        num_ctx=_as_opt_int(raw.get("num_ctx"), base.num_ctx) if "num_ctx" in raw else base.num_ctx,
        max_tokens=_as_opt_int(raw.get("max_tokens"), base.max_tokens) if "max_tokens" in raw else base.max_tokens,
        preferred_models=_str_list("preferred_models", base.preferred_models),
        exclude_model_patterns=_str_list("exclude_model_patterns", base.exclude_model_patterns),
        min_delay_sec=max(0.0, float(raw.get("min_delay_sec", base.min_delay_sec) or 0.0)),
        model_cache_ttl_sec=max(0.0, float(raw.get("model_cache_ttl_sec", base.model_cache_ttl_sec) or 0.0)),
    )


def load_agentic_config(
    path: str | Path = "config/agentic.yaml",
    *,
    app_config: Optional[SearchConfig] = None,
) -> AgenticConfig:
    """Load config/agentic.yaml with clean defaults and environment overrides."""
    p = Path(path)
    raw: dict[str, Any] = {}
    cfg_hash = sha1_of(b"default-agentic-v1")
    if p.exists():
        raw_bytes = p.read_bytes()
        cfg_hash = sha1_of(raw_bytes)
        loaded = yaml.safe_load(raw_bytes.decode("utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Agentic config must be a YAML mapping: {p}")
        raw = loaded

    llm_raw = raw.get("llm") or {}
    providers = _default_providers()
    for name, ep_raw in (llm_raw.get("providers") or {}).items():
        if not isinstance(ep_raw, dict):
            continue
        key = str(name).strip().lower()
        base = providers.get(key, ProviderEndpointConfig())
        providers[key] = _merge_provider_endpoint(base, ep_raw)

    # Resolve active provider: env LLM_PROVIDER (if not auto) -> YAML -> app_config -> ollama
    env_provider = (os.getenv("LLM_PROVIDER") or "").strip().lower()
    if env_provider and env_provider != "auto":
        active_provider = env_provider
    elif llm_raw.get("provider"):
        active_provider = str(llm_raw["provider"]).strip().lower()
    elif app_config is not None and app_config.llm.provider and app_config.llm.provider != "auto":
        active_provider = app_config.llm.provider.strip().lower()
    else:
        active_provider = "ollama"

    # Environment overrides for active endpoint
    env_model = (os.getenv("LLM_MODEL") or "").strip()
    if env_model:
        ep = providers.get(active_provider, ProviderEndpointConfig())
        ep.model = env_model
        providers[active_provider] = ep

    env_ollama_host = (os.getenv("OLLAMA_HOST") or "").strip()
    if env_ollama_host and not providers["ollama"].host:
        providers["ollama"].host = env_ollama_host

    env_ragarenn_url = (os.getenv("RAGARENN_BASE_URL") or "").strip()
    if env_ragarenn_url:
        providers["ragarenn"].base_url = env_ragarenn_url

    fallback_provider = str(llm_raw.get("fallback_provider", "ollama") or "").strip().lower()
    raw_fb_mode = str(llm_raw.get("fallback_mode", "notify_only") or "notify_only").strip().lower()
    fallback_mode = raw_fb_mode if raw_fb_mode in ("auto", "notify_only", "none") else "notify_only"

    llm_cfg = AgenticLLMConfig(
        provider=active_provider,
        fallback_provider=fallback_provider,
        fallback_mode=fallback_mode,
        temperature=float(llm_raw.get("temperature", 0.3)),
        timeout_sec=float(llm_raw.get("timeout_sec", 180.0)),
        max_retries=max(0, int(llm_raw.get("max_retries", 2))),
        providers=providers,
    )

    ml_raw = raw.get("motivation_letter") or {}
    contact_raw = ml_raw.get("contact") or {}
    styling_raw = ml_raw.get("styling") or {}

    contact_cfg = ContactOverrideConfig(
        full_name=str(contact_raw.get("full_name", "") or "").strip(),
        email=str(contact_raw.get("email", "") or "").strip(),
        phone=str(contact_raw.get("phone", "") or "").strip(),
        location=str(contact_raw.get("location", "") or "").strip(),
        linkedin=str(contact_raw.get("linkedin", "") or "").strip(),
        github=str(contact_raw.get("github", "") or "").strip(),
    )

    styling_cfg = LetterStylingConfig(
        page_size=str(styling_raw.get("page_size", "A4") or "A4").strip().upper(),
        font_family=str(styling_raw.get("font_family", "Cambria") or "Cambria").strip(),
        primary_color=str(styling_raw.get("primary_color", "#1A365D") or "#1A365D").strip(),
        text_color=str(styling_raw.get("text_color", "#1F2937") or "#1F2937").strip(),
        accent_color=str(styling_raw.get("accent_color", "#2B6CB0") or "#2B6CB0").strip(),
        muted_color=str(styling_raw.get("muted_color", "#4A5568") or "#4A5568").strip(),
        subject_bg_color=str(styling_raw.get("subject_bg_color", "#F4F7FA") or "#F4F7FA").strip(),
        body_font_pt=float(styling_raw.get("body_font_pt", 10.5)),
        line_spacing=float(styling_raw.get("line_spacing", 1.18)),
        margin_top_mm=float(styling_raw.get("margin_top_mm", 22.0)),
        margin_bottom_mm=float(styling_raw.get("margin_bottom_mm", 22.0)),
        margin_left_mm=float(styling_raw.get("margin_left_mm", 24.0)),
        margin_right_mm=float(styling_raw.get("margin_right_mm", 24.0)),
    )

    default_out = app_config.storage.letters_dir if app_config is not None else "data/letters"
    ml_cfg = MotivationLetterConfig(
        output_dir=str(ml_raw.get("output_dir", default_out) or default_out).strip(),
        target_min_words=max(100, int(ml_raw.get("target_min_words", 230))),
        target_max_words=max(150, int(ml_raw.get("target_max_words", 300))),
        hard_max_words=max(180, int(ml_raw.get("hard_max_words", 335))),
        max_body_paragraphs=max(1, int(ml_raw.get("max_body_paragraphs", 2))),
        max_revisions=max(0, int(ml_raw.get("max_revisions", 2))),
        critic_enabled=bool(ml_raw.get("critic_enabled", True)),
        max_workers=max(1, int(ml_raw.get("max_workers", 1))),
        contact=contact_cfg,
        styling=styling_cfg,
    )

    cv_raw = raw.get("cv_tailoring") or {}
    cv_cfg = CvTailoringConfig(
        enabled=bool(cv_raw.get("enabled", False)),
        output_dir=str(cv_raw.get("output_dir", "data/tailored_cvs") or "data/tailored_cvs").strip(),
    )

    return AgenticConfig(
        version=str(raw.get("version", "1.0")),
        llm=llm_cfg,
        motivation_letter=ml_cfg,
        cv_tailoring=cv_cfg,
        source_path=str(p),
        config_hash=cfg_hash,
    )
