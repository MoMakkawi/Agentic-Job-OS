"""Schemas for the Outreach workbench, Antigravity swarm topology, and email sending."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class SwarmAgentNode(BaseModel):
    id: str
    role: str
    state: Literal["DONE", "RUNNING", "RETRY", "QUEUED"]
    duration: str
    task: str


class SwarmStage(BaseModel):
    title: str
    agents: list[SwarmAgentNode] = Field(default_factory=list)


class SwarmTopology(BaseModel):
    is_live: bool = False
    mode: Literal["active", "scaled", "idle"] = "idle"
    summary: str = "0 active agents · Swarm standby"
    orchestrator: str = "antigravity_ide"
    run_label: str = ""
    stages: list[SwarmStage] = Field(default_factory=list)


class OutreachAttachment(BaseModel):
    kind: Literal["PDF", "DOCX", "FILE"]
    filename: str
    path: str
    size_kb: int = 0


class OutreachTarget(BaseModel):
    target_key: str
    company: str
    target_role: str = ""
    recipient_email: str
    to_addresses: list[str] = Field(default_factory=list)
    language: str = "fr"
    subject: str = ""
    body: str = ""
    source_url: str = ""
    hook: str = ""
    status: Literal["READY", "DRAFTED", "SENT"] = "READY"
    attachments: list[OutreachAttachment] = Field(default_factory=list)
    updated_at: str = ""


class CooldownLedgerEntry(BaseModel):
    id: int
    company: str
    recipient_email: str
    days_left: int
    drafted_at: str = ""


class OutreachOverviewResponse(BaseModel):
    from_email: str = ""
    provider_label: str = "Outlook · Graph API"
    lookback_days: int = 30
    swarm: SwarmTopology
    targets: list[OutreachTarget] = Field(default_factory=list)
    cooldown_ledger: list[CooldownLedgerEntry] = Field(default_factory=list)


class OutreachSendRequest(BaseModel):
    company: str = Field(min_length=1, max_length=200)
    target_role: str = ""
    recipient_email: str = Field(min_length=3, max_length=320)
    to_addresses: list[str] = Field(default_factory=list)
    subject: str = Field(min_length=1, max_length=400)
    body: str = Field(min_length=1, max_length=20000)
    language: str = "fr"
    source_url: str = ""
    hook: str = ""
    attachment_paths: list[str] = Field(default_factory=list)


class OutreachSendResponse(BaseModel):
    status: Literal["sent"] = "sent"
    message_id: str
    provider: str
    company: str
    recipient_email: str


class OutreachDiscardRequest(BaseModel):
    company: str = Field(min_length=1, max_length=200)
    recipient_email: str = ""


class OutreachDiscardResponse(BaseModel):
    status: Literal["discarded"] = "discarded"
    target_key: str


class OutreachLoadJsonRequest(BaseModel):
    drafts: Optional[list[dict]] = None
    clear_discarded: bool = True
