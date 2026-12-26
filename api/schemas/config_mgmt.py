"""Schemas for YAML configuration and .env secrets management."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class ConfigDocumentResponse(BaseModel):
    name: str
    path: str
    raw_yaml: str
    parsed: dict[str, Any] = Field(default_factory=dict)
    valid: bool = True
    status_label: str = "YAML valid"


class ConfigUpdateRequest(BaseModel):
    raw_yaml: Optional[str] = None
    parsed: Optional[dict[str, Any]] = None


class SecretItem(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    value: str = ""


class SecretsResponse(BaseModel):
    count: int
    items: list[SecretItem] = Field(default_factory=list)


class SecretsUpdateRequest(BaseModel):
    items: list[SecretItem] = Field(default_factory=list)
