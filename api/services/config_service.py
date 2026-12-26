"""Service for reading and writing YAML config files and local `.env` secrets."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

import yaml

from api.exceptions.errors import BadRequestError, NotFoundError

_CONFIG_MAP: dict[str, tuple[str, str]] = {
    "filters": ("config/filters.yaml", "YAML valid · filters"),
    "scoring": ("config/scoring.yaml", "YAML valid · scoring"),
    "agentic": ("config/agentic.yaml", "YAML valid · agentic"),
    "cv_profile": ("config/cv_profile.yaml", "YAML valid · EN + FR"),
}

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _strip_quotes(val: str) -> str:
    txt = val.strip()
    if len(txt) >= 2 and ((txt[0] == '"' and txt[-1] == '"') or (txt[0] == "'" and txt[-1] == "'")):
        return txt[1:-1]
    return txt


def _format_env_value(val: str) -> str:
    if any(ch in val for ch in (" ", "\t", "#", '"', "'", "\n")):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return val


class ConfigManagementService:
    """Manages allowlisted YAML configs and single-owner `.env` secrets."""

    def __init__(
        self,
        *,
        config_paths: Optional[dict[str, str | Path]] = None,
        env_path: str | Path = ".env",
    ) -> None:
        self._config_paths: dict[str, Path] = {}
        self._labels: dict[str, str] = {}
        for name, (default_path, label) in _CONFIG_MAP.items():
            override = (config_paths or {}).get(name)
            self._config_paths[name] = Path(override) if override else Path(default_path)
            self._labels[name] = label
        self.env_path = Path(env_path)

    def _resolve_config(self, config_name: str) -> tuple[Path, str]:
        key = (config_name or "").strip().lower()
        if key not in self._config_paths:
            raise NotFoundError(
                "CONFIG_NOT_FOUND",
                f"Config '{config_name}' is not managed. Allowed: {', '.join(sorted(self._config_paths))}.",
            )
        return self._config_paths[key], self._labels[key]

    def get_config(self, config_name: str) -> dict[str, Any]:
        path, label = self._resolve_config(config_name)
        if not path.is_file():
            return {
                "name": config_name,
                "path": str(path).replace("\\", "/"),
                "raw_yaml": "",
                "parsed": {},
                "valid": True,
                "status_label": "File not created yet",
            }
        raw = path.read_text(encoding="utf-8")
        try:
            parsed = yaml.safe_load(raw)
            if parsed is None:
                parsed = {}
            valid = isinstance(parsed, dict)
            if not valid:
                parsed = {}
        except yaml.YAMLError as exc:
            return {
                "name": config_name,
                "path": str(path).replace("\\", "/"),
                "raw_yaml": raw,
                "parsed": {},
                "valid": False,
                "status_label": f"YAML error: {exc}",
            }
        return {
            "name": config_name,
            "path": str(path).replace("\\", "/"),
            "raw_yaml": raw,
            "parsed": parsed,
            "valid": True,
            "status_label": label,
        }

    def update_config(
        self,
        config_name: str,
        *,
        raw_yaml: Optional[str] = None,
        parsed: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        path, label = self._resolve_config(config_name)
        if raw_yaml is None and parsed is None:
            raise BadRequestError("EMPTY_CONFIG_UPDATE", "Provide 'raw_yaml' or 'parsed'.")

        if raw_yaml is not None:
            try:
                loaded = yaml.safe_load(raw_yaml)
            except yaml.YAMLError as exc:
                raise BadRequestError("INVALID_YAML", f"Invalid YAML syntax: {exc}", status_code=422) from exc
            if loaded is None:
                loaded = {}
            if not isinstance(loaded, dict):
                raise BadRequestError(
                    "INVALID_YAML_ROOT", "Top-level YAML document must be a mapping (dict).", status_code=422
                )
            text_to_write = raw_yaml if raw_yaml.endswith("\n") else raw_yaml + "\n"
            parsed_out = loaded
        else:
            assert parsed is not None
            text_to_write = yaml.safe_dump(parsed, allow_unicode=True, sort_keys=False)
            parsed_out = parsed

        _atomic_write_text(path, text_to_write)
        return {
            "name": config_name,
            "path": str(path).replace("\\", "/"),
            "raw_yaml": text_to_write,
            "parsed": parsed_out,
            "valid": True,
            "status_label": label,
        }

    def get_secrets(self) -> dict[str, Any]:
        items: list[dict[str, str]] = []
        if self.env_path.is_file():
            for raw_line in self.env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                key = k.strip()
                if _ENV_KEY_RE.match(key):
                    items.append({"key": key, "value": _strip_quotes(v)})
        return {"count": len(items), "items": items}

    def update_secrets(self, items: list[dict[str, str]]) -> dict[str, Any]:
        cleaned: list[tuple[str, str]] = []
        seen: set[str] = set()
        for entry in items:
            key = str(entry.get("key") or "").strip()
            val = str(entry.get("value") if entry.get("value") is not None else "")
            if not _ENV_KEY_RE.match(key):
                raise BadRequestError(
                    "INVALID_ENV_KEY",
                    f"Invalid environment variable name '{key}'.",
                    status_code=422,
                )
            if key in seen:
                continue
            seen.add(key)
            cleaned.append((key, val))

        lines = [f"{k}={_format_env_value(v)}" for k, v in cleaned]
        _atomic_write_text(self.env_path, "\n".join(lines) + ("\n" if lines else ""))

        for k, v in cleaned:
            os.environ[k] = v

        out_items = [{"key": k, "value": v} for k, v in cleaned]
        return {"count": len(out_items), "items": out_items}
