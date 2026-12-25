"""OpenAI and OpenAI-compatible LLM provider (OpenAI, Groq, Mistral, OpenRouter, vLLM, etc.)."""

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


class OpenAIProvider(BaseLLMProvider):
    """Provider backed by the OpenAI SDK (supports custom `base_url`)."""

    name: str = "openai"

    def __init__(
        self,
        model: str = "gpt-4o-mini",
        *,
        api_key_env: str = "OPENAI_API_KEY",
        base_url: str = "",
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
        self.api_key_env = (api_key_env or "OPENAI_API_KEY").strip()
        self.base_url = (base_url or "").strip()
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
        check_stop("openai.get_client")
        if self._client is not None:
            return self._client
        api_key = os.getenv(self.api_key_env, "").strip()
        if not api_key:
            raise ProviderError(f"Environment variable '{self.api_key_env}' is not set.")
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise ProviderError("The 'openai' package is not installed. Run: pip install openai") from exc
        kwargs: dict[str, Any] = {"api_key": api_key, "timeout": self.timeout_sec}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        self._client = OpenAI(**kwargs)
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
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": temperature,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if max_tokens:
            kwargs["max_tokens"] = int(max_tokens)
        check_stop("openai.complete")
        try:
            resp = client.chat.completions.create(**kwargs)
        except RunCancelledError:
            raise
        except Exception as exc:
            if is_stop_requested():
                raise RunCancelledError("Stopped by user") from exc
            raise
        content = (resp.choices[0].message.content or "") if resp.choices else ""
        usage = getattr(resp, "usage", None)
        return LLMResponse(
            content=content,
            provider=self.name,
            model=self.model,
            input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        )

    def health_check(self) -> tuple[bool, str]:
        if not os.getenv(self.api_key_env, "").strip():
            return False, f"Missing API key env var '{self.api_key_env}' for provider '{self.name}'."
        endpoint = f" via {self.base_url}" if self.base_url else ""
        return True, f"OpenAI provider configured ({self.model}{endpoint})"
