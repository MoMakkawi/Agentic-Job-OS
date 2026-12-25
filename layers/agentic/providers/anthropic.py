"""Anthropic Claude LLM provider."""

from __future__ import annotations

import os
from typing import Any, Optional

from layers.agentic.providers.base import BaseLLMProvider, LLMMessage, LLMResponse, ProviderError
from shared.control import (
    RunCancelledError,
    check_stop,
    is_stop_requested,
    register_cancel_hook,
)


class AnthropicProvider(BaseLLMProvider):
    """Provider backed by the `anthropic` SDK."""

    name: str = "anthropic"

    def __init__(
        self,
        model: str = "claude-3-5-sonnet-latest",
        *,
        api_key_env: str = "ANTHROPIC_API_KEY",
        max_tokens: int = 1600,
        temperature: float = 0.3,
        timeout_sec: float = 180.0,
        max_retries: int = 2,
        client: Any = None,
    ) -> None:
        super().__init__(
            model=model,
            temperature=temperature,
            timeout_sec=timeout_sec,
            max_retries=max_retries,
        )
        self.api_key_env = (api_key_env or "ANTHROPIC_API_KEY").strip()
        self.default_max_tokens = int(max_tokens or 1600)
        self._client = client
        self._owns_client = client is None
        self._cancel_hook_registered = False

    def close_active_client(self) -> None:
        if not self._owns_client:
            return
        client = self._client
        self._client = None
        if client is not None and callable(getattr(client, "close", None)):
            try:
                client.close()
            except Exception:
                pass

    def _get_client(self) -> Any:
        check_stop("anthropic.get_client")
        if self._client is not None:
            return self._client
        api_key = os.getenv(self.api_key_env, "").strip()
        if not api_key:
            raise ProviderError(f"Environment variable '{self.api_key_env}' is not set.")
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderError("The 'anthropic' package is not installed. Run: pip install anthropic") from exc
        self._client = anthropic.Anthropic(api_key=api_key, timeout=self.timeout_sec)
        if self._owns_client and not self._cancel_hook_registered:
            register_cancel_hook(self.close_active_client)
            self._cancel_hook_registered = True
        return self._client

    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
    ) -> LLMResponse:
        client = self._get_client()
        sys_parts = [m.content for m in messages if m.role == "system"]
        chat_msgs = [{"role": m.role, "content": m.content} for m in messages if m.role != "system"]
        check_stop("anthropic.complete")
        try:
            resp = client.messages.create(
                model=self.model,
                max_tokens=int(max_tokens or self.default_max_tokens),
                system="\n\n".join(sys_parts) if sys_parts else "You are a precise career writing assistant.",
                messages=chat_msgs,
                temperature=temperature,
            )
        except RunCancelledError:
            raise
        except Exception as exc:
            if is_stop_requested():
                raise RunCancelledError("Stopped by user") from exc
            raise
        content = "".join(block.text for block in resp.content if getattr(block, "text", None))
        usage = getattr(resp, "usage", None)
        return LLMResponse(
            content=content,
            provider=self.name,
            model=self.model,
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        )

    def health_check(self) -> tuple[bool, str]:
        if not os.getenv(self.api_key_env, "").strip():
            return False, f"Missing API key env var '{self.api_key_env}' for Anthropic."
        return True, f"Anthropic provider configured ({self.model})"
