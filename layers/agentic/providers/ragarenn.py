"""RAGaRenn LLM provider (Université de Rennes Open WebUI OpenAI-compatible API).

Features:
- Dynamic model discovery via `GET /models` with TTL caching (models may appear/disappear).
- Ordered preference matching + automatic cascade to the next live chat model on failure.
- Safe parallel execution: non-blocking request-start staggering (`min_delay_sec`) releases
  its lock before the HTTP call so concurrent workers run genuinely in parallel.
- Graceful fallback when a proxied model rejects `response_format={"type": "json_object"}`.
- Fast fail on auth (401/403) or network/DNS errors so FailoverProvider can alert immediately.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Optional

from layers.agentic.config import (
    DEFAULT_RAGARENN_EXCLUDE_PATTERNS,
    DEFAULT_RAGARENN_PREFERRED_MODELS,
)
from layers.agentic.providers.base import BaseLLMProvider, LLMMessage, LLMResponse, ProviderError
from shared.control import (
    RunCancelledError,
    check_stop,
    interruptible_sleep,
    is_stop_requested,
    register_cancel_hook,
)
from shared.logging import get_logger

logger = get_logger("agentic")


def _extract_model_ids(raw: Any) -> list[str]:
    """Defensively extract model IDs from OpenAI SyncPage, dict, or list responses."""
    items: Any = raw
    if isinstance(raw, dict):
        items = raw.get("data") or raw.get("models") or []
    elif hasattr(raw, "data"):
        items = getattr(raw, "data")
    if not isinstance(items, (list, tuple)):
        try:
            items = list(items)
        except TypeError:
            return []

    ids: list[str] = []
    seen: set[str] = set()
    for entry in items:
        mid = ""
        if isinstance(entry, str):
            mid = entry.strip()
        elif isinstance(entry, dict):
            mid = str(entry.get("id") or entry.get("name") or entry.get("model") or "").strip()
        else:
            mid = str(getattr(entry, "id", "") or getattr(entry, "name", "") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            ids.append(mid)
    return ids


def _status_code_of(exc: Exception) -> Optional[int]:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    resp = getattr(exc, "response", None)
    rc = getattr(resp, "status_code", None)
    return rc if isinstance(rc, int) else None


def _is_fatal_provider_error(exc: Exception) -> bool:
    """Errors where trying another model on the same server won't help (auth / unreachable)."""
    name = exc.__class__.__name__.lower()
    msg = str(exc).lower()
    code = _status_code_of(exc)
    if code in (401, 403):
        return True
    if any(tok in name for tok in ("authenticationerror", "permissiondeniederror", "apiconnectionerror", "connecterror")):
        return True
    if any(tok in msg for tok in ("401", "unauthorized", "invalid api key", "forbidden", "connection refused", "name or service not known", "nodename nor servname")):
        return True
    return False


def _is_json_format_error(exc: Exception) -> bool:
    code = _status_code_of(exc)
    msg = str(exc).lower()
    if code in (400, 422) and ("response_format" in msg or "json_object" in msg or "json mode" in msg):
        return True
    if "response_format" in msg and ("unsupported" in msg or "not supported" in msg or "unknown" in msg):
        return True
    return False


class RAGaRennProvider(BaseLLMProvider):
    """OpenAI-compatible RAGaRenn provider with live model discovery and thread-safe failover."""

    name: str = "ragarenn"

    def __init__(
        self,
        model: str = "auto",
        *,
        base_url: str = "https://sso-chat.ragarenn.univ-rennes.fr/api",
        api_key_env: str = "RAGARENN_API_KEY",
        preferred_models: Optional[list[str]] = None,
        exclude_model_patterns: Optional[list[str]] = None,
        min_delay_sec: float = 0.3,
        model_cache_ttl_sec: float = 300.0,
        temperature: float = 0.3,
        timeout_sec: float = 180.0,
        max_retries: int = 2,
        client: Any = None,
    ) -> None:
        self.requested_model = (model or "auto").strip()
        super().__init__(
            model=self.requested_model,
            temperature=temperature,
            timeout_sec=timeout_sec,
            max_retries=max_retries,
        )
        self.base_url = (base_url or "https://sso-chat.ragarenn.univ-rennes.fr/api").strip().rstrip("/")
        self.api_key_env = (api_key_env or "RAGARENN_API_KEY").strip()
        self.preferred_models = list(
            preferred_models if preferred_models is not None else DEFAULT_RAGARENN_PREFERRED_MODELS
        )
        self.exclude_model_patterns = [
            p.strip().lower()
            for p in (
                exclude_model_patterns
                if exclude_model_patterns is not None
                else DEFAULT_RAGARENN_EXCLUDE_PATTERNS
            )
            if str(p or "").strip()
        ]
        self.min_delay_sec = max(0.0, float(min_delay_sec))
        self.model_cache_ttl_sec = max(0.0, float(model_cache_ttl_sec))
        self._client = client
        self._owns_client = client is None
        self._cancel_hook_registered = False

        self._state_lock = threading.RLock()
        self._cached_models: list[str] = []
        self._cache_ts: float = 0.0
        self._dead_models: set[str] = set()
        self._no_json_format_models: set[str] = set()
        self._warned_missing_requested: bool = False

        # Non-blocking staggered start limiter (released before HTTP I/O for true parallelism).
        self._pace_lock = threading.Lock()
        self._last_start_ts: float = 0.0

    def close_active_client(self) -> None:
        if not self._owns_client:
            return
        with self._state_lock:
            client = self._client
            self._client = None
        if client is None:
            return
        close_fn = getattr(client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    def _get_client(self) -> Any:
        check_stop("ragarenn.get_client")
        with self._state_lock:
            if self._client is not None:
                return self._client
            api_key = os.getenv(self.api_key_env, "").strip()
            if not api_key:
                raise ProviderError(
                    f"Environment variable '{self.api_key_env}' is not set. "
                    "Generate a key in RAGaRenn (Paramètres -> Compte -> Clés d'API) and add it to .env."
                )
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise ProviderError("The 'openai' package is not installed. Run: pip install openai") from exc
            self._client = OpenAI(api_key=api_key, base_url=self.base_url, timeout=self.timeout_sec)
            if self._owns_client and not self._cancel_hook_registered:
                register_cancel_hook(self.close_active_client)
                self._cancel_hook_registered = True
            return self._client

    def _pace_request(self) -> None:
        check_stop("ragarenn.pace")
        if self.min_delay_sec <= 0:
            return
        with self._pace_lock:
            now = time.monotonic()
            target = max(now, self._last_start_ts + self.min_delay_sec)
            wait = target - now
            self._last_start_ts = target
        if wait > 0:
            if interruptible_sleep(wait):
                raise RunCancelledError("Stopped by user")
            check_stop("ragarenn.pace")

    def _is_chat_model(self, model_id: str) -> bool:
        low = model_id.lower()
        return not any(pat in low for pat in self.exclude_model_patterns)

    def list_models(self, *, force_refresh: bool = False) -> list[str]:
        """Return live chat-capable model IDs from RAGaRenn (TTL-cached)."""
        now = time.monotonic()
        with self._state_lock:
            if (
                not force_refresh
                and self._cached_models
                and (now - self._cache_ts) < self.model_cache_ttl_sec
            ):
                return list(self._cached_models)

        client = self._get_client()
        raw = client.models.list()
        all_ids = _extract_model_ids(raw)
        chat_ids = [mid for mid in all_ids if self._is_chat_model(mid)]

        with self._state_lock:
            self._cached_models = chat_ids
            self._cache_ts = time.monotonic()
        return list(chat_ids)

    def resolve_model_candidates(self, *, force_refresh: bool = False) -> list[str]:
        """Order live non-dead chat models: explicit -> preferred patterns -> remaining."""
        live = self.list_models(force_refresh=force_refresh)
        with self._state_lock:
            dead = set(self._dead_models)
        available = [m for m in live if m not in dead]
        if not available:
            return []

        ordered: list[str] = []
        seen: set[str] = set()

        def _add(mid: str) -> None:
            if mid not in seen:
                seen.add(mid)
                ordered.append(mid)

        # 1. Explicit requested model
        if self.requested_model and self.requested_model.lower() != "auto":
            req_low = self.requested_model.lower()
            exact = [m for m in available if m.lower() == req_low]
            if exact:
                for m in exact:
                    _add(m)
            else:
                with self._state_lock:
                    should_warn = not self._warned_missing_requested
                    self._warned_missing_requested = True
                if should_warn:
                    logger.warning(
                        "Requested RAGaRenn model '%s' is unavailable right now; selecting next live model.",
                        self.requested_model,
                    )

        # 2. Preferred patterns (exact -> prefix -> substring)
        for pat in self.preferred_models:
            plow = pat.strip().lower()
            if not plow:
                continue
            for m in available:
                if m.lower() == plow:
                    _add(m)
            for m in available:
                if m.lower().startswith(plow):
                    _add(m)
            for m in available:
                if plow in m.lower():
                    _add(m)

        # 3. Remaining live chat models as last-resort RAGaRenn fallback
        for m in available:
            _add(m)

        return ordered

    def _complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float,
        json_mode: bool,
        max_tokens: Optional[int],
    ) -> LLMResponse:
        check_stop("ragarenn.complete")
        client = self._get_client()
        try:
            candidates = self.resolve_model_candidates()
        except (ProviderError, RunCancelledError):
            raise
        except Exception as exc:
            if is_stop_requested():
                raise RunCancelledError("Stopped by user") from exc
            raise ProviderError(f"Failed to query RAGaRenn model list at {self.base_url}: {exc}") from exc

        if not candidates:
            raise ProviderError(f"No available chat models found on RAGaRenn ({self.base_url}).")

        payload_msgs = [{"role": m.role, "content": m.content} for m in messages]
        last_exc: Optional[Exception] = None

        for cand in candidates:
            check_stop(f"ragarenn.{cand}")
            with self._state_lock:
                if cand in self._dead_models:
                    continue
                use_json_format = json_mode and (cand not in self._no_json_format_models)

            kwargs: dict[str, Any] = {
                "model": cand,
                "messages": payload_msgs,
                "temperature": temperature,
            }
            if use_json_format:
                kwargs["response_format"] = {"type": "json_object"}
            if max_tokens:
                kwargs["max_tokens"] = int(max_tokens)

            try:
                self._pace_request()
                resp = client.chat.completions.create(**kwargs)
            except RunCancelledError:
                raise
            except Exception as exc:
                if is_stop_requested():
                    raise RunCancelledError("Stopped by user") from exc
                if use_json_format and _is_json_format_error(exc):
                    with self._state_lock:
                        self._no_json_format_models.add(cand)
                    logger.info(
                        "RAGaRenn model '%s' rejected response_format=json_object; retrying prompt-only JSON.",
                        cand,
                    )
                    kwargs.pop("response_format", None)
                    try:
                        self._pace_request()
                        resp = client.chat.completions.create(**kwargs)
                    except RunCancelledError:
                        raise
                    except Exception as retry_exc:
                        if is_stop_requested():
                            raise RunCancelledError("Stopped by user") from retry_exc
                        exc = retry_exc
                    else:
                        return self._parse_response(cand, resp)

                if _is_fatal_provider_error(exc):
                    raise ProviderError(f"RAGaRenn authentication/connection failed: {exc}") from exc

                last_exc = exc
                with self._state_lock:
                    self._dead_models.add(cand)
                logger.warning(
                    "RAGaRenn model '%s' failed (%s); switching to next live model.",
                    cand,
                    exc,
                )
                continue

            return self._parse_response(cand, resp)

        raise ProviderError(f"All RAGaRenn models failed. Last error: {last_exc}")

    def _parse_response(self, model_id: str, resp: Any) -> LLMResponse:
        choices = getattr(resp, "choices", None)
        content = ""
        if choices:
            msg = getattr(choices[0], "message", None)
            content = str(getattr(msg, "content", "") or "")
        elif isinstance(resp, dict):
            ch = resp.get("choices") or []
            if ch:
                content = str((ch[0].get("message") or {}).get("content") or "")

        usage = getattr(resp, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0) if usage is not None else 0
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0) if usage is not None else 0

        with self._state_lock:
            self.model = model_id
        return LLMResponse(
            content=content,
            provider=self.name,
            model=model_id,
            input_tokens=in_tok,
            output_tokens=out_tok,
        )

    def health_check(self) -> tuple[bool, str]:
        if self._client is None and not os.getenv(self.api_key_env, "").strip():
            return (
                False,
                f"Missing API key env var '{self.api_key_env}'. "
                "Create one in RAGaRenn (Paramètres -> Compte -> Clés d'API) and add it to .env.",
            )
        try:
            live = self.list_models(force_refresh=True)
            cands = self.resolve_model_candidates(force_refresh=False)
        except Exception as exc:
            return False, f"Cannot reach RAGaRenn at {self.base_url}: {exc}"
        if not live or not cands:
            return False, f"RAGaRenn reachable at {self.base_url}, but 0 live chat models available."
        others = ", ".join(cands[1:4]) if len(cands) > 1 else "none"
        return True, f"RAGaRenn OK ({len(live)} live models) | selected: '{cands[0]}' | backups: {others}"
