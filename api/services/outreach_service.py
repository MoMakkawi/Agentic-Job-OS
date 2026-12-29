"""Service powering the Outreach workbench, swarm topology, and human-reviewed sending."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from api.exceptions.errors import BadRequestError
from api.persistence.store import APIStore
from layers.agentic.config import load_agentic_config
from layers.agentic.grounding import extract_candidate_contact
from layers.application.draft_providers.base import DraftProviderError, EmailDraft
from layers.application.draft_providers.graph import GraphDraftProvider, GraphMailSender
from layers.scoring.profile import load_profile
from shared.cv_builder import target_pdf_for_tex
from shared.db import JobStorage
from shared.models import SearchConfig
from shared.text import norm

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _company_key(company: str, email: str = "") -> str:
    c = _SLUG_RE.sub(" ", norm(company or "")).strip()
    e = (email or "").strip().lower()
    return f"{c}::{e}" if e else c


def _slugify(value: str) -> str:
    return _SLUG_RE.sub("_", norm(value or "")).strip("_")


def _parse_iso_dt(raw: str) -> Optional[datetime]:
    txt = (raw or "").strip()
    if not txt:
        return None
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _stage_index_for_agent(agent_name: str) -> int:
    low = (agent_name or "").lower()
    if any(tok in low for tok in ("research", "discover", "scout", "search")):
        return 0
    if any(tok in low for tok in ("contact", "enrich", "email", "mx", "org")):
        return 1
    if any(tok in low for tok in ("draft", "write", "compos", "letter")):
        return 2
    return 3


def _role_for_agent(agent_name: str) -> str:
    low = (agent_name or "").lower()
    if "research" in low:
        return "Signal Scraper"
    if "contact" in low or "mx" in low:
        return "MX Verifier"
    if "draft" in low:
        return "LLM Composer"
    if "verif" in low:
        return "Policy Gate"
    if "monitor" in low:
        return "Stall Monitor"
    return "Swarm Agent"


class OutreachDashboardService:
    """Reads swarm logs/JSON/ledger and handles human-reviewed outreach sending."""

    def __init__(
        self,
        *,
        app_config: SearchConfig,
        storage: JobStorage,
        store: APIStore,
        runtime_dir: Optional[str | Path] = None,
    ) -> None:
        self.app_config = app_config
        self.storage = storage
        self.store = store
        self.db_path = Path(app_config.storage.db_path)
        self.runtime_dir = Path(runtime_dir) if runtime_dir else Path("data/runtime")

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _agentic_cfg(self):
        return load_agentic_config(self.app_config.agentic_path, app_config=self.app_config)

    def _candidate_email(self) -> str:
        try:
            acfg = self._agentic_cfg()
            profile = load_profile(self.app_config.profile_path)
            cv_raw_paths = [
                p
                for p in [*(self.app_config.cv_paths or {}).values(), self.app_config.cv_path]
                if p
            ]
            contact = extract_candidate_contact(
                profile, cv_raw_paths, overrides=acfg.motivation_letter.contact
            )
            if contact.email:
                return contact.email
            acct = acfg.outreach.resolve_account()
            if acct and acct.address:
                return acct.address
        except Exception:
            pass
        return ""

    def _hydrate_graph_draft_bodies(self, draft_refs: list[str]) -> dict[str, str]:
        """Best-effort batch fetch of Graph draft bodies and cache them into SQLite."""
        if not draft_refs:
            return {}
        try:
            acfg = self._agentic_cfg()
            acct = acfg.outreach.resolve_account()
            from_email = self._candidate_email()
            provider = GraphDraftProvider(
                client_id_env=acct.client_id_env if acct else "MS_CLIENT_ID",
                token_cache_path=acct.token_cache if acct else "data/runtime/ms_token_cache.bin",
                account_address=acct.address if acct else from_email,
                allow_device_flow=False,
                timeout_sec=12.0,
            )
            fetched = provider.fetch_draft_bodies(draft_refs)
            if fetched:
                self.storage.backfill_outreach_bodies(fetched)
            return fetched
        except Exception:
            return {}

    def _parse_swarm_topology(self) -> dict[str, Any]:
        running_execs, _ = self.store.list_executions(
            kind="agent", target_id="outreach_swarm", status="running", limit=5, offset=0
        )
        running_wfs, _ = self.store.list_executions(
            kind="workflow", target_id="swarm_outreach", status="running", limit=5, offset=0
        )
        is_live = bool(running_execs or running_wfs)

        log_path = self.runtime_dir / "swarm_agy_last.log"
        if not log_path.is_file():
            return {
                "is_live": is_live,
                "mode": "idle",
                "summary": "0 active agents · Swarm standby",
                "orchestrator": "antigravity_ide",
                "run_label": "standby",
                "stages": [],
            }

        stages: list[dict[str, Any]] = [
            {"title": "1. Discovery", "agents": []},
            {"title": "2. Enrichment", "agents": []},
            {"title": "3. Drafting", "agents": []},
            {"title": "4. Guardrails", "agents": []},
        ]
        seen_agents: dict[str, dict[str, Any]] = {}
        run_id = ""
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []

        for raw in lines[-500:]:
            raw = raw.strip()
            if not raw:
                continue
            try:
                evt = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if evt.get("event") == "init":
                cid = str(evt.get("conversation_id") or "")
                if cid:
                    run_id = cid[:8]
                continue
            if evt.get("event") != "step_update":
                continue
            su = evt.get("step_update") or {}
            tool_name = str(su.get("tool_name") or "")
            tool_info = su.get("tool_info") or {}
            params = tool_info.get("parameters") or {}
            step_state = str(su.get("state") or "").upper()
            dur_val = su.get("duration_seconds")
            if tool_name == "swarm" and params.get("action") == "add":
                name = str(params.get("name") or "").strip()
                if not name:
                    continue
                brief = str(params.get("brief") or "").splitlines()[0][:80]
                duration = (
                    f"{float(dur_val):.1f}s"
                    if isinstance(dur_val, (int, float))
                    else ("live" if is_live else "done")
                )
                node_state = (
                    "DONE"
                    if (step_state == "DONE" and not is_live)
                    else ("RUNNING" if is_live else "DONE")
                )
                node = {
                    "id": name,
                    "role": _role_for_agent(name),
                    "state": node_state,
                    "duration": duration,
                    "task": brief or f"Spawned {name}",
                }
                seen_agents[name] = node
            elif tool_name == "send_message" and is_live:
                # Reflect active work visually if a subagent receives a task
                recipient = str(params.get("Recipient") or "")
                if recipient in seen_agents:
                    seen_agents[recipient]["state"] = "RUNNING"
                    seen_agents[recipient]["duration"] = "live"

        if not seen_agents:
            return {
                "is_live": is_live,
                "mode": "idle",
                "summary": "0 active agents · Swarm standby",
                "orchestrator": "antigravity_ide",
                "run_label": f"run {run_id}" if run_id else "standby",
                "stages": [],
            }

        for name, node in seen_agents.items():
            idx = _stage_index_for_agent(name)
            stages[idx]["agents"].append(node)

        total = len(seen_agents)
        done = sum(1 for a in seen_agents.values() if a["state"] == "DONE")
        running = sum(1 for a in seen_agents.values() if a["state"] == "RUNNING")
        retry = sum(1 for a in seen_agents.values() if a["state"] == "RETRY")
        queued = sum(1 for a in seen_agents.values() if a["state"] == "QUEUED")

        mode = "scaled" if total >= 6 else "active"
        summary_parts = [f"{total} spawned agents", f"{done} completed"]
        if running:
            summary_parts.append(f"{running} running")
        if queued:
            summary_parts.append(f"{queued} waiting")
        if retry:
            summary_parts.append(f"{retry} retry")

        return {
            "is_live": is_live,
            "mode": mode,
            "summary": " · ".join(summary_parts),
            "orchestrator": "antigravity_ide",
            "run_label": f"run #{run_id}" if run_id else "latest run",
            "stages": stages,
        }

    def _find_attachments(self, company: str, language: str) -> list[dict[str, Any]]:
        attachments: list[dict[str, Any]] = []
        lang_key = "fr" if (language or "").lower().startswith("fr") else "en"
        tex_path = (
            (self.app_config.cv_paths or {}).get(lang_key)
            or self.app_config.cv_path
            or ""
        )
        if tex_path:
            pdf_path = target_pdf_for_tex(tex_path, self.app_config.cv_pdf_filename)
            if pdf_path.is_file():
                attachments.append(
                    {
                        "kind": "PDF",
                        "filename": pdf_path.name,
                        "path": str(pdf_path),
                        "size_kb": max(1, round(pdf_path.stat().st_size / 1024)),
                    }
                )

        # Look up matching generated outreach .docx by company slug
        outreach_dir = Path("data/letters/outreach")
        slug = _slugify(company)
        if outreach_dir.is_dir() and slug:
            candidates = sorted(
                (p for p in outreach_dir.glob("*.docx") if slug in _slugify(p.stem)),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                best = candidates[0]
                attachments.append(
                    {
                        "kind": "DOCX",
                        "filename": best.name,
                        "path": str(best),
                        "size_kb": max(1, round(best.stat().st_size / 1024)),
                    }
                )
        return attachments

    def _load_json_drafts(self) -> list[dict[str, Any]]:
        acfg = self._agentic_cfg()
        json_path = Path(acfg.outreach.output_json or "data/runtime/swarm_outreach.json")
        if not json_path.is_file():
            return []
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if isinstance(payload, dict):
            drafts = payload.get("drafts") or []
            return [d for d in drafts if isinstance(d, dict)]
        if isinstance(payload, list):
            return [d for d in payload if isinstance(d, dict)]
        return []

    def get_overview(self) -> dict[str, Any]:
        acfg = self._agentic_cfg()
        lookback_days = int(acfg.outreach.lookback_days or 30)
        statuses = self.store.get_outreach_statuses()
        now = datetime.now(timezone.utc)

        with closing(self._open()) as conn:
            ledger_rows = conn.execute(
                "SELECT * FROM outreach_ledger ORDER BY drafted_at DESC, id DESC"
            ).fetchall()

        cooldown_ledger: list[dict[str, Any]] = []
        ledger_by_company: dict[str, sqlite3.Row] = {}
        for r in ledger_rows:
            comp_norm = str(r["company_norm"] or norm(str(r["company"] or "")))
            if comp_norm not in ledger_by_company:
                ledger_by_company[comp_norm] = r
            dt = _parse_iso_dt(str(r["drafted_at"] or ""))
            elapsed = (now - dt).days if dt else 0
            days_left = max(0, lookback_days - elapsed)
            if days_left > 0:
                cooldown_ledger.append(
                    {
                        "id": int(r["id"]),
                        "company": str(r["company"] or ""),
                        "recipient_email": str(r["recipient_email"] or ""),
                        "days_left": days_left,
                        "drafted_at": str(r["drafted_at"] or ""),
                    }
                )

        targets: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for d in self._load_json_drafts():
            company = str(d.get("company") or "").strip()
            if not company:
                continue
            emails_raw = d.get("recipient_emails") or []
            if isinstance(emails_raw, str):
                emails_raw = [emails_raw]
            emails = [str(e).strip() for e in emails_raw if str(e).strip()]
            primary_email = str(d.get("recipient_email") or (emails[0] if emails else "")).strip()
            if not emails and primary_email:
                emails = [primary_email]
            tkey = _company_key(company, primary_email)
            override = statuses.get(tkey) or statuses.get(_company_key(company))
            if override and override["status"] == "DISCARDED":
                continue

            status = "READY"
            if override and override["status"] in ("READY", "DRAFTED", "SENT"):
                status = override["status"]

            lang = str(d.get("language") or "fr").upper()
            targets.append(
                {
                    "target_key": tkey,
                    "company": company,
                    "target_role": str(d.get("target_role") or ""),
                    "recipient_email": primary_email,
                    "to_addresses": emails,
                    "language": lang,
                    "subject": str(d.get("subject") or ""),
                    "body": str(d.get("body") or ""),
                    "source_url": str(d.get("source_url") or ""),
                    "hook": str(d.get("hook") or ""),
                    "status": status,
                    "attachments": self._find_attachments(company, lang),
                    "updated_at": override["updated_at"] if override else "",
                }
            )
            seen_keys.add(_company_key(company))

        # Include ledger entries not already in JSON drafts so user sees drafted/sent history
        missing_refs: list[str] = []
        seen_missing_refs: set[str] = set()
        for r in ledger_rows:
            company = str(r["company"] or "").strip()
            ck = _company_key(company)
            if ck in seen_keys:
                continue
            r_keys = set(r.keys())
            local_body = str(r["body"] or "").strip() if "body" in r_keys else ""
            provider_name = str(r["provider"] or "").strip().lower() if "provider" in r_keys else ""
            draft_ref = str(r["draft_ref"] or "").strip() if "draft_ref" in r_keys else ""
            if not local_body and provider_name == "graph" and draft_ref and draft_ref not in seen_missing_refs:
                seen_missing_refs.add(draft_ref)
                missing_refs.append(draft_ref)

        fetched_bodies = self._hydrate_graph_draft_bodies(missing_refs) if missing_refs else {}

        for r in ledger_rows:
            company = str(r["company"] or "").strip()
            email = str(r["recipient_email"] or "").strip()
            ck = _company_key(company)
            tkey = _company_key(company, email)
            if ck in seen_keys:
                continue
            override = statuses.get(tkey) or statuses.get(ck)
            if override and override["status"] == "DISCARDED":
                continue
            status = "SENT" if (override and override["status"] == "SENT") else "DRAFTED"
            lang = str(r["language"] or "fr").upper()
            r_keys = set(r.keys())
            local_body = str(r["body"] or "").strip() if "body" in r_keys else ""
            draft_ref = str(r["draft_ref"] or "").strip() if "draft_ref" in r_keys else ""
            body_text = local_body or fetched_bodies.get(draft_ref, "") or str(r["hook"] or "")
            targets.append(
                {
                    "target_key": tkey,
                    "company": company,
                    "target_role": str(r["target_role"] or ""),
                    "recipient_email": email,
                    "to_addresses": [email] if email else [],
                    "language": lang,
                    "subject": str(r["subject"] or ""),
                    "body": body_text,
                    "source_url": str(r["source_url"] or ""),
                    "hook": str(r["hook"] or ""),
                    "status": status,
                    "attachments": self._find_attachments(company, lang),
                    "updated_at": str(r["drafted_at"] or ""),
                }
            )
            seen_keys.add(ck)

        return {
            "from_email": self._candidate_email(),
            "provider_label": "Outlook · Graph API",
            "lookback_days": lookback_days,
            "swarm": self._parse_swarm_topology(),
            "targets": targets,
            "cooldown_ledger": cooldown_ledger,
        }

    def send_email(self, payload: dict[str, Any]) -> dict[str, Any]:
        company = str(payload["company"]).strip()
        recipient = str(payload["recipient_email"]).strip()
        to_addresses = [str(x).strip() for x in (payload.get("to_addresses") or []) if str(x).strip()]
        if recipient and recipient not in to_addresses:
            to_addresses.insert(0, recipient)
        subject = str(payload["subject"]).strip()
        body = str(payload["body"]).strip()
        lang = str(payload.get("language") or "fr").lower()

        attachments: list[Path] = []
        for raw_p in (payload.get("attachment_paths") or []):
            p = Path(str(raw_p))
            if p.is_file():
                attachments.append(p)

        acfg = self._agentic_cfg()
        acct = acfg.outreach.resolve_account()
        from_email = self._candidate_email()

        draft = EmailDraft(
            to=recipient,
            to_addresses=to_addresses,
            from_address=from_email,
            subject=subject,
            body=body,
            language=lang,
            company=company,
            target_role=str(payload.get("target_role") or ""),
            source_url=str(payload.get("source_url") or ""),
            hook=str(payload.get("hook") or ""),
            attachments=attachments,
        )

        sender = GraphMailSender(
            client_id_env=acct.client_id_env if acct else "MS_CLIENT_ID",
            token_cache_path=acct.token_cache if acct else "data/runtime/ms_token_cache.bin",
            account_address=acct.address if acct else from_email,
        )
        try:
            provider_used, message_ref = sender.send_mail(draft)
        except DraftProviderError as exc:
            raise BadRequestError("EMAIL_SEND_FAILED", str(exc), status_code=502) from exc

        tkey = _company_key(company, recipient)
        with self.storage.session():
            self.storage.record_outreach_draft(
                company=company,
                recipient_email=recipient,
                target_role=draft.target_role,
                source_url=draft.source_url,
                hook=draft.hook,
                subject=subject,
                body=body,
                language=lang,
                provider=provider_used,
                account_alias=acct.alias if acct else "hotmail",
                draft_ref=message_ref,
                word_count=len(body.split()),
            )
            self.storage.record_seen_company(
                company=company,
                source_url=draft.source_url,
                recipient_emails=to_addresses,
                target_role=draft.target_role,
                status="sent",
            )
        self.store.upsert_outreach_status(
            target_key=tkey,
            company=company,
            recipient_email=recipient,
            status="SENT",
            sent_ref=message_ref,
        )
        self.store.record_audit(
            actor="owner",
            action="outreach.sent",
            resource_type="outreach",
            resource_id=tkey,
            outcome="ok",
            details={"provider": provider_used, "company": company, "recipient": recipient},
        )
        return {
            "status": "sent",
            "message_id": message_ref,
            "provider": provider_used,
            "company": company,
            "recipient_email": recipient,
        }

    def discard_target(self, company: str, recipient_email: str = "") -> str:
        tkey = _company_key(company, recipient_email)
        self.store.upsert_outreach_status(
            target_key=tkey,
            company=company,
            recipient_email=recipient_email,
            status="DISCARDED",
        )
        with self.storage.session():
            self.storage.record_seen_company(
                company=company,
                recipient_emails=[recipient_email] if recipient_email else (),
                status="skipped",
            )
        return tkey

    def load_json(self, drafts: Optional[list[dict[str, Any]]] = None, *, clear_discarded: bool = True) -> dict[str, Any]:
        acfg = self._agentic_cfg()
        json_path = Path(acfg.outreach.output_json or "data/runtime/swarm_outreach.json")
        if drafts is not None:
            json_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = json_path.with_suffix(".tmp")
            payload = {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "drafts": drafts,
            }
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(json_path)
        if clear_discarded:
            for d in self._load_json_drafts():
                company = str(d.get("company") or "").strip()
                emails = d.get("recipient_emails") or []
                email = str(d.get("recipient_email") or (emails[0] if emails else "")).strip()
                if company:
                    self.store.delete_outreach_status(_company_key(company, email))
        return self.get_overview()
