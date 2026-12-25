"""Thread-safe failover wrapper between a primary LLM provider and a fallback (e.g. Ollama)."""

from __future__ import annotations

import logging
import threading
from typing import Optional

from layers.agentic.providers.base import BaseLLMProvider, LLMMessage, LLMResponse, ProviderError
from shared.control import RunCancelledError, check_stop, is_stop_requested
from shared.logging import get_logger, log_event

logger = get_logger("agentic")


class FailoverProvider(BaseLLMProvider):
    """Wraps a primary provider with loud notification and optional automatic fallback."""

    def __init__(
        self,
        primary: BaseLLMProvider,
        fallback: BaseLLMProvider,
        *,
        mode: str = "auto",
    ) -> None:
        super().__init__(
            model=primary.model,
            temperature=primary.temperature,
            timeout_sec=primary.timeout_sec,
            max_retries=0,  # Primary & fallback handle their own retries
        )
        self.primary = primary
        self.fallback = fallback
        self.mode = mode if mode in ("auto", "notify_only") else "auto"
        self.name = primary.name

        self._lock = threading.RLock()
        self._switched = False
        self._alerted = False
        self._switch_reason = ""

    @property
    def switched(self) -> bool:
        with self._lock:
            return self._switched

    @property
    def switch_reason(self) -> str:
        with self._lock:
            return self._switch_reason

    def _emit_alert(self, reason: str) -> None:
        with self._lock:
            if self._alerted:
                return
            self._alerted = True
            self._switch_reason = reason

        if self.mode == "auto":
            action_line = f"Automatically switching to fallback provider: {self.fallback.name} ({self.fallback.model})"
        else:
            action_line = (
                f"All '{self.primary.name}' models/service failed — please switch to '{self.fallback.name}': "
                f"python main.py agent letter --provider {self.fallback.name}"
            )
        banner = (
            "\n"
            "========================================================================\n"
            f"  [PROVIDER ALERT] '{self.primary.name}' is unavailable!\n"
            f"  Reason: {reason}\n"
            f"  Action: {action_line}\n"
            "========================================================================\n"
        )
        print(banner)
        log_event(
            logger,
            logging.WARNING,
            f"Provider '{self.primary.name}' failed: {reason} | {action_line}",
            primary=self.primary.name,
            fallback=self.fallback.name,
            mode=self.mode,
        )

    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
    ) -> LLMResponse:
        # Not called directly because generate() delegates end-to-end to primary/fallback.
        raise RuntimeError("FailoverProvider delegates through generate().")

    def generate(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        temperature: Optional[float] = None,
        json_mode: bool = False,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        check_stop("failover.generate")
        with self._lock:
            already_switched = self._switched

        if not already_switched:
            try:
                resp = self.primary.generate(
                    prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    json_mode=json_mode,
                    max_tokens=max_tokens,
                )
                with self._lock:
                    self.model = resp.model or self.primary.model
                return resp
            except RunCancelledError:
                raise
            except Exception as exc:
                if is_stop_requested():
                    raise RunCancelledError("Stopped by user") from exc
                reason = str(exc)
                self._emit_alert(reason)
                if self.mode == "notify_only":
                    raise ProviderError(
                        f"Primary provider '{self.primary.name}' failed ({reason}). "
                        f"Switch manually with `--provider {self.fallback.name}`."
                    ) from exc
                with self._lock:
                    self._switched = True
                    self.name = self.fallback.name
                    self.model = self.fallback.model

        check_stop("failover.fallback")
        resp = self.fallback.generate(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            json_mode=json_mode,
            max_tokens=max_tokens,
        )
        resp.fallback_from = self.primary.name
        with self._lock:
            self.name = resp.provider
            self.model = resp.model
        return resp

    def list_models(self) -> list[str]:
        with self._lock:
            target = self.fallback if self._switched else self.primary
        return target.list_models()

    def health_check(self) -> tuple[bool, str]:
        p_ok, p_msg = self.primary.health_check()
        f_ok, f_msg = self.fallback.health_check()
        status = (
            f"Primary [{self.primary.name}]: {'OK' if p_ok else 'FAIL'} — {p_msg}\n"
            f"               Fallback [{self.fallback.name}, mode={self.mode}]: {'OK' if f_ok else 'FAIL'} — {f_msg}"
        )
        return (p_ok or (self.mode == "auto" and f_ok)), status
