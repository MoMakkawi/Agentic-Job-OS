"""Secret redaction utilities for logs, error messages, and API responses."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "passwd",
    "authorization",
    "cookie",
    "set-cookie",
    "private_key",
    "client_secret",
    "session_id",
    "msal",
    "credential",
)

_STRING_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(Basic\s+)[A-Za-z0-9+/=]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), REDACTED),
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|api_key|apikey|access_token|refresh_token|token|cookie)"
            r"(\s*[:=]\s*)([\"']?)([^\s\"',;&}]+)(\3)"
        ),
        r"\1\2\3[REDACTED]\5",
    ),
)


def _is_sensitive_key(key_hint: str) -> bool:
    if not key_hint:
        return False
    low = key_hint.strip().lower()
    return any(part in low for part in _SENSITIVE_KEY_PARTS)


def redact_string(text: str) -> str:
    """Scrub known secret patterns (Bearer, API keys, JWTs, passwords, cookies) from text."""
    if not text:
        return text
    out = text
    for pattern, repl in _STRING_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def redact_value(value: Any, key_hint: str = "") -> Any:
    """Recursively redact sensitive keys and secret substrings in structured values."""
    if _is_sensitive_key(key_hint):
        return REDACTED if value not in (None, "", [], {}) else value
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, dict):
        return {str(k): redact_value(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    return value
