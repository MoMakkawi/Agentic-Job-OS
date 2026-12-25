"""Shared LLM provider resolution, cached SDK clients, retry logic, and JSON extraction."""

from __future__ import annotations

import json
import os
import re
import threading
import time

from shared.control import (
    RunCancelledError,
    check_stop,
    interruptible_sleep,
    is_stop_requested,
)
from shared.models import SearchConfig

_LLM_CLIENT_LOCK = threading.Lock()
_LLM_CLIENTS: dict[tuple[str, str], object] = {}


def resolve_llm_provider(config: SearchConfig) -> str:
    """Resolve active LLM provider from env/config: gemini | openai | anthropic | ollama | heuristic."""
    requested = (os.getenv("LLM_PROVIDER") or config.llm.provider or "auto").strip().lower()
    if requested != "auto":
        return requested

    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "gemini"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    if os.getenv("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.getenv("OLLAMA_HOST"):
        return "ollama"
    return "heuristic"


def get_llm_client(provider: str, api_key: str) -> object:
    """Return a cached, reusable LLM SDK client per (provider, api_key)."""
    key = (provider, api_key)
    with _LLM_CLIENT_LOCK:
        cached = _LLM_CLIENTS.get(key)
        if cached is not None:
            return cached
        if provider == "gemini":
            from google import genai

            client = genai.Client(api_key=api_key)
        elif provider == "openai":
            from openai import OpenAI

            client = OpenAI(api_key=api_key)
        elif provider == "anthropic":
            import anthropic

            client = anthropic.Anthropic(api_key=api_key)
        else:
            raise RuntimeError(f"Unsupported cached client provider: {provider}")
        _LLM_CLIENTS[key] = client
        return client


def is_retryable_llm_error(exc: Exception) -> bool:
    name = exc.__class__.__name__.lower()
    msg = str(exc).lower()
    if any(tok in name for tok in ("ratelimit", "timeout", "connection", "apiconnection", "serviceunavailable")):
        return True
    return any(tok in msg for tok in ("429", "rate limit", "quota", "temporarily unavailable", "503", "502", "timeout"))


def call_llm(
    prompt: str,
    config: SearchConfig,
    system_prompt: str = "",
    json_mode: bool = False,
) -> str:
    provider = resolve_llm_provider(config)
    model_override = os.getenv("LLM_MODEL", "").strip()
    model = model_override or config.llm.models.get(provider, "")

    max_retries = 3
    for attempt in range(max_retries + 1):
        check_stop("llm.call")
        try:
            if provider == "gemini":
                api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
                if not api_key:
                    raise RuntimeError("GEMINI_API_KEY is not set.")
                from google.genai import types

                client = get_llm_client("gemini", api_key)
                cfg_kwargs = {}
                if system_prompt:
                    cfg_kwargs["system_instruction"] = system_prompt
                if json_mode:
                    cfg_kwargs["response_mime_type"] = "application/json"
                resp = client.models.generate_content(  # type: ignore[attr-defined]
                    model=model or "gemini-2.5-flash",
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg_kwargs) if cfg_kwargs else None,
                )
                return (resp.text or "").strip()

            if provider == "openai":
                api_key = os.getenv("OPENAI_API_KEY")
                if not api_key:
                    raise RuntimeError("OPENAI_API_KEY is not set.")
                client = get_llm_client("openai", api_key)
                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})
                kwargs = {"model": model or "gpt-4o-mini", "messages": messages, "temperature": 0.2}
                if json_mode:
                    kwargs["response_format"] = {"type": "json_object"}
                resp = client.chat.completions.create(**kwargs)  # type: ignore[attr-defined]
                return (resp.choices[0].message.content or "").strip()

            if provider == "anthropic":
                api_key = os.getenv("ANTHROPIC_API_KEY")
                if not api_key:
                    raise RuntimeError("ANTHROPIC_API_KEY is not set.")
                client = get_llm_client("anthropic", api_key)
                resp = client.messages.create(  # type: ignore[attr-defined]
                    model=model or "claude-3-5-sonnet-latest",
                    max_tokens=1200,
                    system=system_prompt or "You are a precise career assistant.",
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.2,
                )
                return "".join(block.text for block in resp.content if getattr(block, "text", None)).strip()

            if provider == "ollama":
                import ollama

                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})
                kwargs = {"model": model or "qwen3.8:27b", "messages": messages}
                if json_mode:
                    kwargs["format"] = "json"
                resp = ollama.chat(**kwargs)
                return (resp["message"]["content"] or "").strip()

            raise RuntimeError(
                "No LLM provider is configured. Copy .env.example to .env and set "
                "GEMINI_API_KEY, OPENAI_API_KEY, ANTHROPIC_API_KEY, or OLLAMA_HOST."
            )
        except RunCancelledError:
            raise
        except Exception as exc:
            if is_stop_requested():
                raise RunCancelledError("Stopped by user") from exc
            if attempt >= max_retries or not is_retryable_llm_error(exc):
                raise
            if interruptible_sleep(min(8.0, 1.0 * (2 ** attempt))):
                raise RunCancelledError("Stopped by user")
    raise RuntimeError("Unexpected LLM retry exit.")


def extract_json_object(raw_text: str) -> dict:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)
