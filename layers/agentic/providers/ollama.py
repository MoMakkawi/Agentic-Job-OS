"""Ollama local LLM provider (default backend for the agentic layer)."""

from __future__ import annotations

import os
import threading
from typing import Any, Optional

from layers.agentic.providers.base import BaseLLMProvider, LLMMessage, LLMResponse, ProviderError
from shared.control import (
    RunCancelledError,
    check_stop,
    is_stop_requested,
    register_cancel_hook,
)


def _get_attr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


class OllamaProvider(BaseLLMProvider):
    """Local Ollama provider with Qwen3 `think=False` support and automatic fallback."""

    name: str = "ollama"

    def __init__(
        self,
        model: str = "qwen3.8:27b",
        *,
        host: str = "",
        keep_alive: str = "10m",
        think: Optional[bool] = False,
        num_ctx: Optional[int] = 8192,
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
        self.host = (host or os.getenv("OLLAMA_HOST") or "http://localhost:11434").strip()
        self.keep_alive = keep_alive
        self.think = think
        self._supports_think = think is not None
        self.num_ctx = num_ctx
        self._client = client
        self._owns_client = client is None
        self._cancel_hook_registered = False
        # Serialize local Ollama inference so concurrent failover workers never thrash GPU VRAM.
        self._infer_lock = threading.Lock()

    def close_active_client(self) -> None:
        if not self._owns_client:
            return
        client = self._client
        self._client = None
        if client is None:
            return
        inner = getattr(client, "_client", None)
        for target in (inner, client):
            close_fn = getattr(target, "close", None) if target is not None else None
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def _get_client(self) -> Any:
        check_stop("ollama.get_client")
        if self._client is not None:
            return self._client
        try:
            import ollama
        except ImportError as exc:
            raise ProviderError("The 'ollama' package is not installed. Run: pip install ollama") from exc
        self._client = ollama.Client(host=self.host, timeout=self.timeout_sec)
        if self._owns_client and not self._cancel_hook_registered:
            register_cancel_hook(self.close_active_client)
            self._cancel_hook_registered = True
        return self._client

    def _build_kwargs(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
        include_think: bool,
    ) -> dict[str, Any]:
        options: dict[str, Any] = {"temperature": temperature}
        if self.num_ctx:
            options["num_ctx"] = int(self.num_ctx)
        if max_tokens:
            options["num_predict"] = int(max_tokens)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "options": options,
        }
        if self.keep_alive:
            kwargs["keep_alive"] = self.keep_alive
        if json_mode:
            kwargs["format"] = "json"
        if include_think and self.think is not None:
            kwargs["think"] = bool(self.think)
        return kwargs

    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
    ) -> LLMResponse:
        check_stop("ollama.complete")
        client = self._get_client()
        use_think = self._supports_think and self.think is not None
        kwargs = self._build_kwargs(
            messages,
            temperature=temperature,
            json_mode=json_mode,
            max_tokens=max_tokens,
            include_think=use_think,
        )
        with self._infer_lock:
            check_stop("ollama.complete")
            try:
                resp = client.chat(**kwargs)
            except RunCancelledError:
                raise
            except Exception as exc:
                if is_stop_requested():
                    raise RunCancelledError("Stopped by user") from exc
                # Older/non-thinking Ollama models reject the `think` parameter; retry once without it.
                if use_think and "think" in str(exc).lower():
                    self._supports_think = False
                    kwargs.pop("think", None)
                    try:
                        resp = client.chat(**kwargs)
                    except Exception as retry_exc:
                        if is_stop_requested():
                            raise RunCancelledError("Stopped by user") from retry_exc
                        raise
                else:
                    raise

        msg = _get_attr_or_key(resp, "message")
        content = str(_get_attr_or_key(msg, "content", "") or "")
        in_tok = int(_get_attr_or_key(resp, "prompt_eval_count", 0) or 0)
        out_tok = int(_get_attr_or_key(resp, "eval_count", 0) or 0)
        return LLMResponse(
            content=content,
            provider=self.name,
            model=self.model,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )

    def list_models(self) -> list[str]:
        client = self._get_client()
        listed = client.list()
        raw_models = _get_attr_or_key(listed, "models", []) or []
        installed: list[str] = []
        for entry in raw_models:
            name = _get_attr_or_key(entry, "model") or _get_attr_or_key(entry, "name") or ""
            if name:
                installed.append(str(name))
        return installed

    def health_check(self) -> tuple[bool, str]:
        try:
            installed = self.list_models()
        except Exception as exc:
            return False, f"Cannot reach Ollama at {self.host}: {exc}"
        target = self.model.strip()
        found = any(m == target or m.startswith(f"{target}:") or (":" not in target and m.split(":")[0] == target) for m in installed)
        if not found:
            sample = ", ".join(installed[:5]) if installed else "none"
            return (
                False,
                f"Ollama reachable at {self.host}, but model '{target}' is not installed "
                f"(available: {sample}). Run: ollama pull {target}",
            )
        return True, f"Ollama OK at {self.host} | model '{target}' ready"
