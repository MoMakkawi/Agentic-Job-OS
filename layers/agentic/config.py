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
class OutreachAccountConfig:
    alias: str
    address: str = ""
    provider: str = "graph"
    client_id_env: str = "MS_CLIENT_ID"
    token_cache: str = "data/runtime/ms_token_cache.bin"
    authority: str = "https://login.microsoftonline.com/consumers"
    scopes: list[str] = field(default_factory=lambda: ["Mail.ReadWrite"])
    imap_host: str = ""
    imap_port: int = 993
    username_env: str = "IMAP_USERNAME"
    password_env: str = "IMAP_PASSWORD"
    drafts_folder: str = "Drafts"
    output_dir: str = "data/drafts"


def _default_outreach_accounts() -> dict[str, OutreachAccountConfig]:
    return {
        "hotmail": OutreachAccountConfig(
            alias="hotmail",
            address="momakkawi@hotmail.com",
            provider="graph",
            client_id_env="MS_CLIENT_ID",
            token_cache="data/runtime/ms_token_cache.bin",
        )
    }


def _default_outreach_cv_files() -> dict[str, str]:
    return {
        "fr": "data/latex CVs/fr/MAKKAWI_Mohamad_CV.pdf",
        "en": "data/latex CVs/en/MAKKAWI_Mohamad_CV.pdf",
        "default": "data/latex CVs/en/MAKKAWI_Mohamad_CV.pdf",
    }


@dataclass
class OutreachAttachmentsConfig:
    attach_cv: bool = True
    cv_files: dict[str, str] = field(default_factory=_default_outreach_cv_files)
    attach_motivation_letter: bool = True
    letter_output_dir: str = "data/letters/outreach"

    def resolve_cv_path(
        self,
        language: str = "",
        override: Optional[str | Path] = None,
    ) -> Optional[Path]:
        if override is not None and str(override).strip():
            return Path(override)
        lang_key = (language or "").strip().lower()
        for candidate_key in (lang_key, "default"):
            val = (self.cv_files.get(candidate_key) or "").strip() if candidate_key else ""
            if val:
                return Path(val)
        for val in self.cv_files.values():
            clean = (val or "").strip()
            if clean:
                return Path(clean)
        return None


@dataclass
class OutreachConfig:
    enabled: bool = True
    weekly_limit: int = 10
    limit_window_days: int = 7
    lookback_days: int = 30
    word_count_range: tuple[int, int] = (80, 120)
    languages: list[str] = field(default_factory=lambda: ["fr", "en"])
    default_provider: str = "graph"
    default_account: str = "hotmail"
    output_json: str = "data/runtime/swarm_outreach.json"
    eml_output_dir: str = "data/drafts"
    agy_command: str = "agy"
    agy_timeout_sec: float = 900.0
    prompt_template: str = "config/outreach_prompt.md"
    extra_instructions: str = ""
    attachments: OutreachAttachmentsConfig = field(default_factory=OutreachAttachmentsConfig)
    accounts: dict[str, OutreachAccountConfig] = field(default_factory=_default_outreach_accounts)

    @property
    def daily_limit(self) -> int:
        """Backward-compatible alias for `weekly_limit`."""
        return self.weekly_limit

    def resolve_account(self, alias: Optional[str] = None) -> OutreachAccountConfig:
        target = (alias or self.default_account or "").strip().lower()
        if target in self.accounts:
            return self.accounts[target]
        available = ", ".join(sorted(self.accounts)) or "(none)"
        raise ValueError(
            f"Unknown outreach account alias '{target}'. Configured accounts: {available}."
        )


@dataclass
class AgenticConfig:
    version: str = "1.0"
    llm: AgenticLLMConfig = field(default_factory=AgenticLLMConfig)
    motivation_letter: MotivationLetterConfig = field(default_factory=MotivationLetterConfig)
    cv_tailoring: CvTailoringConfig = field(default_factory=CvTailoringConfig)
    outreach: OutreachConfig = field(default_factory=OutreachConfig)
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

    out_raw = raw.get("outreach") or {}
    raw_wc = out_raw.get("word_count_range")
    if isinstance(raw_wc, (list, tuple)) and len(raw_wc) == 2:
        min_w = max(1, int(raw_wc[0]))
        max_w = max(min_w, int(raw_wc[1]))
        word_count_range = (min_w, max_w)
    else:
        word_count_range = (80, 120)

    raw_langs = out_raw.get("languages")
    if isinstance(raw_langs, list) and raw_langs:
        out_languages = [str(x).strip().lower() for x in raw_langs if str(x or "").strip()]
    else:
        out_languages = ["fr", "en"]

    out_accounts: dict[str, OutreachAccountConfig] = {}
    raw_accounts = out_raw.get("accounts")
    if isinstance(raw_accounts, dict) and raw_accounts:
        for alias_key, acc_raw in raw_accounts.items():
            if not isinstance(acc_raw, dict):
                continue
            alias_norm = str(alias_key).strip().lower()
            if not alias_norm:
                continue
            raw_scopes = acc_raw.get("scopes")
            scopes = (
                [str(s).strip() for s in raw_scopes if str(s or "").strip()]
                if isinstance(raw_scopes, list) and raw_scopes
                else ["Mail.ReadWrite"]
            )
            out_accounts[alias_norm] = OutreachAccountConfig(
                alias=alias_norm,
                address=str(acc_raw.get("address", "") or "").strip(),
                provider=str(acc_raw.get("provider", out_raw.get("default_provider", "graph")) or "graph").strip().lower(),
                client_id_env=str(acc_raw.get("client_id_env", "MS_CLIENT_ID") or "MS_CLIENT_ID").strip(),
                token_cache=str(acc_raw.get("token_cache", "data/runtime/ms_token_cache.bin") or "data/runtime/ms_token_cache.bin").strip(),
                authority=str(acc_raw.get("authority", "https://login.microsoftonline.com/consumers") or "https://login.microsoftonline.com/consumers").strip(),
                scopes=scopes,
                imap_host=str(acc_raw.get("imap_host", "") or "").strip(),
                imap_port=int(acc_raw.get("imap_port", 993) or 993),
                username_env=str(acc_raw.get("username_env", "IMAP_USERNAME") or "IMAP_USERNAME").strip(),
                password_env=str(acc_raw.get("password_env", "IMAP_PASSWORD") or "IMAP_PASSWORD").strip(),
                drafts_folder=str(acc_raw.get("drafts_folder", "Drafts") or "Drafts").strip(),
                output_dir=str(acc_raw.get("output_dir", out_raw.get("eml_output_dir", "data/drafts")) or "data/drafts").strip(),
            )
    if not out_accounts:
        out_accounts = _default_outreach_accounts()

    att_raw = out_raw.get("attachments") or {}
    cv_files: dict[str, str] = {}
    if isinstance(att_raw, dict) and isinstance(att_raw.get("cv_files"), dict):
        for k, v in att_raw["cv_files"].items():
            ck = str(k or "").strip().lower()
            cv = str(v or "").strip()
            if ck and cv:
                cv_files[ck] = cv
    if not cv_files:
        cv_files = _default_outreach_cv_files()
    att_cfg = OutreachAttachmentsConfig(
        attach_cv=_as_opt_bool(att_raw.get("attach_cv"), True) if isinstance(att_raw, dict) and "attach_cv" in att_raw else True,
        cv_files=cv_files,
        attach_motivation_letter=(
            _as_opt_bool(att_raw.get("attach_motivation_letter"), True)
            if isinstance(att_raw, dict) and "attach_motivation_letter" in att_raw
            else True
        ),
        letter_output_dir=str(
            (att_raw.get("letter_output_dir") if isinstance(att_raw, dict) else None)
            or "data/letters/outreach"
        ).strip(),
    )

    default_account = str(out_raw.get("default_account", "hotmail") or "hotmail").strip().lower()
    outreach_cfg = OutreachConfig(
        enabled=_as_opt_bool(out_raw.get("enabled"), True) if "enabled" in out_raw else True,
        weekly_limit=max(
            1,
            int(out_raw.get("weekly_limit", out_raw.get("daily_limit", out_raw.get("limit", 10)))),
        ),
        limit_window_days=max(0, int(out_raw.get("limit_window_days", 7))),
        lookback_days=max(0, int(out_raw.get("lookback_days", 30))),
        word_count_range=word_count_range,
        languages=out_languages,
        default_provider=str(out_raw.get("default_provider", "graph") or "graph").strip().lower(),
        default_account=default_account,
        output_json=str(out_raw.get("output_json", "data/runtime/swarm_outreach.json") or "data/runtime/swarm_outreach.json").strip(),
        eml_output_dir=str(out_raw.get("eml_output_dir", "data/drafts") or "data/drafts").strip(),
        agy_command=str(out_raw.get("agy_command", "agy") or "agy").strip(),
        agy_timeout_sec=(
            0.0
            if float(out_raw.get("agy_timeout_sec", 900.0)) <= 0
            else max(10.0, float(out_raw.get("agy_timeout_sec", 900.0)))
        ),
        prompt_template=str(out_raw.get("prompt_template", "config/outreach_prompt.md") or "").strip(),
        extra_instructions=str(out_raw.get("extra_instructions", "") or "").strip(),
        attachments=att_cfg,
        accounts=out_accounts,
    )

    return AgenticConfig(
        version=str(raw.get("version", "1.0")),
        llm=llm_cfg,
        motivation_letter=ml_cfg,
        cv_tailoring=cv_cfg,
        outreach=outreach_cfg,
        source_path=str(p),
        config_hash=cfg_hash,
    )
