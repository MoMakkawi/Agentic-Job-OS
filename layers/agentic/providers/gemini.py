"""Google Gemini LLM provider."""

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


class GeminiProvider(BaseLLMProvider):
    """Provider backed by the `google-genai` SDK."""

    name: str = "gemini"

    def __init__(
        self,
        model: str = "gemini-2.5-flash",
        *,
        api_key_env: str = "GEMINI_API_KEY",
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
        self.api_key_env = (api_key_env or "GEMINI_API_KEY").strip()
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

    def _resolve_key(self) -> str:
        return (os.getenv(self.api_key_env) or os.getenv("GOOGLE_API_KEY") or "").strip()

    def _get_client(self) -> Any:
        check_stop("gemini.get_client")
        if self._client is not None:
            return self._client
        api_key = self._resolve_key()
        if not api_key:
            raise ProviderError(f"Environment variable '{self.api_key_env}' (or GOOGLE_API_KEY) is not set.")
        try:
            from google import genai
        except ImportError as exc:
            raise ProviderError("The 'google-genai' package is not installed. Run: pip install google-genai") from exc
        self._client = genai.Client(api_key=api_key)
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
        from google.genai import types

        client = self._get_client()
        sys_parts = [m.content for m in messages if m.role == "system"]
        user_parts = [m.content for m in messages if m.role != "system"]
        cfg_kwargs: dict[str, Any] = {"temperature": temperature}
        if sys_parts:
            cfg_kwargs["system_instruction"] = "\n\n".join(sys_parts)
        if json_mode:
            cfg_kwargs["response_mime_type"] = "application/json"
        if max_tokens:
            cfg_kwargs["max_output_tokens"] = int(max_tokens)

        check_stop("gemini.complete")
        try:
            resp = client.models.generate_content(
                model=self.model,
                contents="\n\n".join(user_parts),
                config=types.GenerateContentConfig(**cfg_kwargs),
            )
        except RunCancelledError:
            raise
        except Exception as exc:
            if is_stop_requested():
                raise RunCancelledError("Stopped by user") from exc
            raise
        usage = getattr(resp, "usage_metadata", None)
        return LLMResponse(
            content=str(getattr(resp, "text", "") or ""),
            provider=self.name,
            model=self.model,
            input_tokens=int(getattr(usage, "prompt_token_count", 0) or 0),
            output_tokens=int(getattr(usage, "candidates_token_count", 0) or 0),
        )

    def health_check(self) -> tuple[bool, str]:
        if not self._resolve_key():
            return False, f"Missing API key env var '{self.api_key_env}' (or GOOGLE_API_KEY) for Gemini."
        return True, f"Gemini provider configured ({self.model})"
