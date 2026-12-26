"""Drafts-only email provider registry and factory."""

from __future__ import annotations

from layers.agentic.config import OutreachAccountConfig
from layers.application.draft_providers.base import (
    BaseDraftProvider,
    DraftProviderError,
    EmailDraft,
)
from layers.application.draft_providers.eml import EmlDraftProvider
from layers.application.draft_providers.graph import AUTHORITY, GraphDraftProvider
from layers.application.draft_providers.imap import ImapDraftProvider

__all__ = [
    "AUTHORITY",
    "BaseDraftProvider",
    "DraftProviderError",
    "EmailDraft",
    "EmlDraftProvider",
    "GraphDraftProvider",
    "ImapDraftProvider",
    "create_draft_provider",
]


def create_draft_provider(
    provider_name: str,
    account: OutreachAccountConfig,
    *,
    default_eml_dir: str = "data/drafts",
    allow_device_flow: bool = False,
) -> BaseDraftProvider:
    """Instantiate a configured drafts-only email provider by name."""
    key = (provider_name or account.provider or "graph").strip().lower()
    if key == "graph":
        return GraphDraftProvider(
            client_id_env=account.client_id_env,
            token_cache_path=account.token_cache,
            authority=account.authority or AUTHORITY,
            scopes=account.scopes,
            account_address=account.address,
            allow_device_flow=allow_device_flow,
        )
    if key == "eml":
        return EmlDraftProvider(
            output_dir=account.output_dir or default_eml_dir,
            from_address=account.address,
        )
    if key == "imap":
        return ImapDraftProvider(
            host=account.imap_host,
            port=account.imap_port,
            username_env=account.username_env,
            password_env=account.password_env,
            drafts_folder=account.drafts_folder,
            from_address=account.address,
        )
    raise ValueError(
        f"Unsupported draft provider '{key}'. Supported providers: graph, eml, imap."
    )
