"""Base LLM provider interface with retry logic, thinking-tag cleanup, and JSON repair."""

from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional

from shared.control import (
    RunCancelledError,
    check_stop,
    interruptible_sleep,
    is_stop_requested,
)
from shared.llm import extract_json_object, is_retryable_llm_error

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)


class ProviderError(RuntimeError):
    """Raised when an LLM provider fails or is misconfigured."""


@dataclass
class LLMMessage:
    role: str  # "system" | "user" | "assistant"
    content: str


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_sec: float = 0.0
    fallback_from: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def strip_thinking_tags(text: str) -> str:
    """Remove `<think>...</think>` blocks emitted by reasoning models."""
    cleaned = _THINK_BLOCK_RE.sub("", text or "")
    # Handle stray unclosed leading think tag if truncated.
    if "<think>" in cleaned.lower():
        cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.IGNORECASE | re.DOTALL)
    return cleaned.strip()


class BaseLLMProvider(ABC):
    """Abstract base class for pluggable LLM backends."""

    name: str = "base"

    def __init__(
        self,
        model: str,
        *,
        temperature: float = 0.3,
        timeout_sec: float = 180.0,
        max_retries: int = 2,
    ) -> None:
        self.model = model
        self.temperature = float(temperature)
        self.timeout_sec = float(timeout_sec)
        self.max_retries = max(0, int(max_retries))

    @abstractmethod
    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
    ) -> LLMResponse:
        """Execute a single completion request and return normalized LLMResponse."""

    def health_check(self) -> tuple[bool, str]:
        """Verify provider connectivity/configuration without running a full generation."""
        return True, f"{self.name} ({self.model}) configured"

    def list_models(self) -> list[str]:
        """Return model IDs available from this provider (override for dynamic catalogs)."""
        return [self.model] if self.model else []

    def close_active_client(self) -> None:
        """Optional hook to abort in-flight HTTP/SDK calls when stop is requested."""
        return None

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: Optional[float] = None,
        json_mode: bool = False,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        messages: list[LLMMessage] = []
        if system_prompt.strip():
            messages.append(LLMMessage(role="system", content=system_prompt.strip()))
        messages.append(LLMMessage(role="user", content=prompt))
        temp = self.temperature if temperature is None else float(temperature)

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            check_stop(f"{self.name}.generate")
            t0 = time.perf_counter()
            try:
                resp = self._complete(
                    messages,
                    temperature=temp,
                    json_mode=json_mode,
                    max_tokens=max_tokens,
                )
                resp.content = strip_thinking_tags(resp.content)
                if resp.latency_sec <= 0:
                    resp.latency_sec = round(time.perf_counter() - t0, 3)
                return resp
            except RunCancelledError:
                raise
            except Exception as exc:
                if is_stop_requested():
                    raise RunCancelledError("Stopped by user") from exc
                last_exc = exc
                if attempt >= self.max_retries or not is_retryable_llm_error(exc):
                    raise
                if interruptible_sleep(min(8.0, 1.0 * (2 ** attempt))):
                    raise RunCancelledError("Stopped by user")
        raise ProviderError(f"{self.name} failed after retries: {last_exc}")

    def generate_json(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> tuple[dict[str, Any], LLMResponse]:
        """Generate and parse a JSON object, retrying once with a repair prompt if needed."""
        resp = self.generate(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            json_mode=True,
            max_tokens=max_tokens,
        )
        try:
            data = extract_json_object(resp.content)
            if isinstance(data, dict):
                return data, resp
        except Exception:
            pass

        check_stop(f"{self.name}.generate_json.repair")
        repair_prompt = (
            "Convert the content below into ONE valid JSON object only. "
            "No markdown fences, no commentary, no trailing commas.\n\n"
            f"Raw content:\n\"\"\"\n{resp.content[:6000]}\n\"\"\""
        )
        repair_resp = self.generate(
            repair_prompt,
            system_prompt="You are a strict JSON formatter. Output only a valid JSON object.",
            temperature=0.0,
            json_mode=True,
            max_tokens=max_tokens,
        )
        try:
            data = extract_json_object(repair_resp.content)
        except Exception as exc:
            raise ProviderError(
                f"{self.name} returned invalid JSON even after repair: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError(f"{self.name} returned JSON of type {type(data).__name__}, expected object.")
        return data, repair_resp
