"""Proactive French-market outreach service driven by Antigravity CLI (`/swarm`).

Strict guarantees:
- Candidate discovery happens ONLY on the live French web via `agy -p "/swarm ..."`.
- `data/jobs.db` is used strictly as a dedup/cooldown ledger (`outreach_ledger`).
- Emails are NEVER sent — only saved as Drafts via `BaseDraftProvider`.
"""

from __future__ import annotations

import json
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.parse import urlparse

import yaml

from datetime import datetime, timezone
from layers.agentic.agents.motivation_letter import MotivationLetterAgent
from layers.agentic.config import AgenticConfig
from layers.agentic.grounding import extract_candidate_contact
from layers.agentic.models import AgentContext
from layers.agentic.providers import BaseLLMProvider, create_provider_with_fallback
from layers.agentic.renderers.filenames import build_letter_filename
from layers.application.draft_providers import (
    BaseDraftProvider,
    DraftProviderError,
    EmailDraft,
    create_draft_provider,
)
from layers.scoring.profile import load_profile, profile_evidence_text
from shared.control import (
    RunCancelledError,
    check_stop,
    get_stop_event,
    is_stop_requested,
    register_cancel_hook,
    single_run_lock,
)
from shared.cv_builder import ensure_cv_pdfs_up_to_date
from shared.db import JobStorage
from shared.logging import get_logger, log_event
from shared.models import JobOffer, SearchConfig
from shared.text import (
    canonicalize_company_name,
    extract_candidate_domains,
    fold_accents,
    norm,
)

logger = get_logger("outreach")

_WORD_RE = re.compile(r"\b[\w'’-]+\b", flags=re.UNICODE)
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", flags=re.DOTALL)
_EXCESS_BLANKS_RE = re.compile(r"\n{3,}")

_PLACEHOLDER_HOSTS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "example.fr",
        "test.com",
        "localhost",
        "placeholder.com",
        "domain.com",
        "company.com",
        "yourcompany.com",
        "mycompany.com",
    }
)
_NOREPLY_PREFIXES = (
    "noreply",
    "no-reply",
    "no_reply",
    "donotreply",
    "do-not-reply",
    "do_not_reply",
    "mailer-daemon",
    "postmaster",
)


@dataclass
class OutreachContact:
    email: str
    name: str = ""
    title: str = ""
    source_url: str = ""


@dataclass
class OutreachCandidate:
    company: str
    target_role: str
    source_url: str
    hook: str
    recipient_email: str
    language: str
    subject: str
    body: str
    word_count: int
    warnings: list[str] = field(default_factory=list)
    recipient_emails: list[str] = field(default_factory=list)
    recipient_contacts: list[OutreachContact] = field(default_factory=list)
    location: str = ""
    company_overview: str = ""
    alignment_rationale: str = ""

    def all_recipients(self) -> list[str]:
        return list(self.recipient_emails) if self.recipient_emails else ([self.recipient_email] if self.recipient_email else [])

    def primary_named_contact(self) -> Optional[OutreachContact]:
        for contact in self.recipient_contacts:
            if (contact.name or "").strip():
                return contact
        return None


@dataclass
class OutreachRunReport:
    raw_count: int = 0
    valid_count: int = 0
    dropped_count: int = 0
    drop_reasons: list[str] = field(default_factory=list)
    skipped_seen: int = 0
    skipped_cooldown: int = 0
    saved: int = 0
    failed: int = 0
    dry_run: bool = False
    provider: str = ""
    account: str = ""
    draft_refs: list[str] = field(default_factory=list)
    candidates: list[OutreachCandidate] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    stopped: bool = False
    elapsed_sec: float = 0.0


_GENERIC_GREETING_EN_RE = re.compile(
    r"^(?:(?:hello|hi|dear)\s+(?:hiring\s+team|recruiting\s+team|talent\s+team|team|[^,\n]{1,60}?\s+team))\s*,",
    flags=re.IGNORECASE,
)
_GENERIC_GREETING_FR_RE = re.compile(
    r"^(?:madame\s*,?\s*monsieur|bonjour\s+(?:l['’]equipe(?:\s+[^,\n]{1,60})?|a\s+toute\s+l['’]equipe|a\s+l['’]equipe(?:\s+[^,\n]{1,60})?))\s*,",
    flags=re.IGNORECASE,
)
_NULL_TEXT_VALUES = frozenset({"null", "none", "n/a", "na", "unknown", "-"})


def _clean_optional_text(val: Any) -> str:
    if val is None:
        return ""
    text = str(val).strip()
    if not text or text.lower() in _NULL_TEXT_VALUES:
        return ""
    return text


def _count_words(text: str) -> int:
    return len(_WORD_RE.findall(text or ""))


def _norm_company_key(company: str) -> str:
    return canonicalize_company_name(company or "")


def _load_seen_companies_readonly(db_path: Path) -> list[dict[str, Any]]:
    """Load previously seen companies strictly read-only (never creates or mutates `jobs.db`)."""
    p = Path(db_path)
    if not p.is_file():
        return []
    uri = p.resolve().as_uri() + "?mode=ro"
    rows_out: list[dict[str, Any]] = []
    seen_canon: set[str] = set()
    seen_domains: set[str] = set()

    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {
                str(r["name"])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "seen_companies" in tables:
                for row in conn.execute(
                    "SELECT canonical_name, root_domain, extra_domains_json, company, target_role, first_seen_at, status "
                    "FROM seen_companies ORDER BY first_seen_at DESC, id DESC"
                ).fetchall():
                    primary = str(row["root_domain"] or "").strip().lower()
                    extras_raw = row["extra_domains_json"] or "[]"
                    try:
                        extras = json.loads(extras_raw) if isinstance(extras_raw, str) else []
                    except Exception:
                        extras = []
                    domains: list[str] = []
                    for dom in (primary, *(str(d or "").strip().lower() for d in extras if d)):
                        if dom and dom not in domains:
                            domains.append(dom)
                    canon = str(row["canonical_name"] or "").strip() or canonicalize_company_name(str(row["company"] or ""))
                    if canon:
                        seen_canon.add(canon)
                    seen_domains.update(domains)
                    rows_out.append(
                        {
                            "company": str(row["company"] or canon).strip(),
                            "canonical_name": canon,
                            "root_domain": primary,
                            "domains": domains,
                            "target_role": str(row["target_role"] or "").strip(),
                            "first_seen_at": str(row["first_seen_at"] or "").strip(),
                            "status": str(row["status"] or "discovered").strip(),
                        }
                    )
            if "outreach_ledger" in tables:
                for row in conn.execute(
                    "SELECT company, recipient_email, target_role, source_url, drafted_at "
                    "FROM outreach_ledger ORDER BY drafted_at DESC, id DESC"
                ).fetchall():
                    company = str(row["company"] or "").strip()
                    canon = canonicalize_company_name(company)
                    email = str(row["recipient_email"] or "").strip()
                    src_url = str(row["source_url"] or "").strip()
                    domains = extract_candidate_domains(
                        source_url=src_url,
                        recipient_emails=[email] if email else (),
                    )
                    if (canon and canon in seen_canon) or (domains and any(d in seen_domains for d in domains)):
                        continue
                    if not canon and not domains:
                        continue
                    if canon:
                        seen_canon.add(canon)
                    seen_domains.update(domains)
                    rows_out.append(
                        {
                            "company": company or canon,
                            "canonical_name": canon,
                            "root_domain": domains[0] if domains else "",
                            "domains": domains,
                            "target_role": str(row["target_role"] or "").strip(),
                            "first_seen_at": str(row["drafted_at"] or "").strip(),
                            "status": "drafted",
                        }
                    )
    except sqlite3.Error as exc:
        logger.warning("Could not read seen companies from %s: %s", p, exc)
    return rows_out


def format_excluded_companies(
    seen_rows: Sequence[dict[str, Any]],
    extra_excluded: Sequence[str] = (),
) -> str:
    """Format previously seen and explicitly excluded companies for `{{excluded_companies}}`."""
    lines: list[str] = []
    seen_keys: set[str] = set()
    for row in seen_rows or ():
        if not isinstance(row, dict):
            raw = str(row or "").strip()
            if not raw:
                continue
            canon = canonicalize_company_name(raw)
            key = canon or raw.lower()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            lines.append(f"- {raw} (canonical: {canon})")
            continue
        company = str(row.get("company") or row.get("canonical_name") or "").strip()
        canon = str(row.get("canonical_name") or canonicalize_company_name(company)).strip()
        domains = list(row.get("domains") or [])
        if not domains and row.get("root_domain"):
            domains = [str(row["root_domain"]).strip().lower()]
        if not company and not canon and not domains:
            continue
        key = f"{canon}|{','.join(sorted(domains))}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        meta_parts: list[str] = []
        if canon:
            meta_parts.append(f"canonical: {canon}")
        if domains:
            meta_parts.append(f"domains: {', '.join(domains)}")
        if meta_parts:
            lines.append(f"- {company or canon} ({' | '.join(meta_parts)})")
        else:
            lines.append(f"- {company}")

    for raw in extra_excluded or ():
        name = str(raw or "").strip()
        if not name:
            continue
        canon = canonicalize_company_name(name)
        key = canon or name.lower()
        if key in seen_keys:
            continue
        seen_keys.add(key)
        lines.append(f"- {name} (canonical: {canon})" if canon else f"- {name}")

    return "\n".join(lines) if lines else "- (none yet)"


def filter_seen_companies(
    candidates: list[OutreachCandidate],
    seen_rows: Sequence[dict[str, Any]],
) -> tuple[list[OutreachCandidate], list[tuple[OutreachCandidate, str]]]:
    """Deterministically drop candidates whose canonical_name or root_domain already exists in `seen_rows`."""
    seen_by_canon: dict[str, str] = {}
    seen_by_domain: dict[str, str] = {}
    for row in seen_rows or ():
        if not isinstance(row, dict):
            continue
        label = str(row.get("company") or row.get("canonical_name") or row.get("root_domain") or "").strip()
        canon = str(row.get("canonical_name") or canonicalize_company_name(label)).strip()
        if canon and canon not in seen_by_canon:
            seen_by_canon[canon] = label or canon
        domains = list(row.get("domains") or [])
        if not domains and row.get("root_domain"):
            domains = [str(row["root_domain"]).strip().lower()]
        for dom in domains:
            d = str(dom or "").strip().lower()
            if d and d not in seen_by_domain:
                seen_by_domain[d] = label or d

    kept: list[OutreachCandidate] = []
    dropped: list[tuple[OutreachCandidate, str]] = []
    for cand in candidates:
        canon = canonicalize_company_name(cand.company)
        doms = extract_candidate_domains(
            source_url=cand.source_url,
            recipient_emails=cand.all_recipients(),
        )
        matched_parts: list[str] = []
        if canon and canon in seen_by_canon:
            matched_parts.append(f"canonical_name='{canon}' (matched '{seen_by_canon[canon]}')")
        matched_doms = [d for d in doms if d in seen_by_domain]
        if matched_doms:
            dom = matched_doms[0]
            matched_parts.append(f"root_domain='{dom}' (matched '{seen_by_domain[dom]}')")
        if matched_parts:
            reason = f"{cand.company}: duplicate in seen_companies ledger ({'; '.join(matched_parts)})"
            dropped.append((cand, reason))
        else:
            kept.append(cand)
    return kept, dropped


def _personalize_greeting(
    body: str,
    contacts: Sequence[OutreachContact],
    language: str,
) -> str:
    """Replace a generic team greeting with the primary named decision-maker when available."""
    text = (body or "").lstrip("\ufeff")
    named = next((c for c in contacts if _clean_optional_text(c.name)), None)
    if named is None or not text.strip():
        return body

    full_name = _clean_optional_text(named.name)
    first_line = text.splitlines()[0]
    first_line_norm = norm(first_line)
    full_name_norm = norm(full_name)
    first_token = full_name_norm.split()[0] if full_name_norm else ""
    if full_name_norm and (
        full_name_norm in first_line_norm
        or (len(first_token) >= 2 and re.search(rf"\b{re.escape(first_token)}\b", first_line_norm))
    ):
        return body

    is_fr = (language or "").strip().lower().startswith("fr")
    replacement = f"Bonjour {full_name}," if is_fr else f"Hello {full_name},"
    if is_fr:
        m = _GENERIC_GREETING_FR_RE.match(text)
        if m is None:
            # Handle accented "équipe" cleanly by checking normalized first line
            norm_lead = fold_accents(first_line).lower()
            m_norm = _GENERIC_GREETING_FR_RE.match(norm_lead)
            if m_norm:
                return replacement + text[m_norm.end() :]
            return body
        return replacement + text[m.end() :]
    m = _GENERIC_GREETING_EN_RE.match(text)
    if m:
        return replacement + text[m.end() :]
    return body


def _is_valid_source_url(raw_url: str) -> tuple[bool, str]:
    url = (raw_url or "").strip()
    if not url:
        return False, "missing source_url"
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, f"invalid source_url scheme '{parsed.scheme}'"
    host = (parsed.hostname or "").strip().lower().lstrip(".")
    if not host or "." not in host:
        return False, f"invalid source_url host '{host}'"
    if host in _PLACEHOLDER_HOSTS or any(host.endswith(f".{ph}") for ph in _PLACEHOLDER_HOSTS):
        return False, f"placeholder source_url host '{host}'"
    return True, ""


def _is_valid_email(raw_email: str) -> tuple[bool, str]:
    addr = (raw_email or "").strip()
    if not addr:
        return False, "missing recipient_email"
    if any(ch.isspace() for ch in addr):
        return False, "recipient_email contains whitespace"
    if not _EMAIL_RE.match(addr):
        return False, f"malformed recipient_email '{addr}'"
    local, _, domain = addr.lower().partition("@")
    if domain in _PLACEHOLDER_HOSTS or any(domain.endswith(f".{ph}") for ph in _PLACEHOLDER_HOSTS):
        return False, f"placeholder email domain '{domain}'"
    if any(local == pref or local.startswith(f"{pref}.") or local.startswith(f"{pref}-") or local.startswith(f"{pref}_") for pref in _NOREPLY_PREFIXES):
        return False, f"non-contact email prefix '{local}'"
    return True, ""


def _load_yaml_dict(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _format_bullets(items: Sequence[Any], max_items: int = 12) -> str:
    cleaned = [str(x).strip() for x in items if str(x or "").strip()][:max_items]
    if not cleaned:
        return "- (none specified)"
    return "\n".join(f"- {x}" for x in cleaned)


def _strip_template_comments(text: str) -> str:
    return _HTML_COMMENT_RE.sub("", text or "")


def _render_prompt_template(template: str, variables: dict[str, str]) -> str:
    """Render `{{placeholder}}` variables without touching literal JSON `{ ... }` braces."""
    rendered = _strip_template_comments(template)
    for key, val in variables.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", val)
    rendered = _EXCESS_BLANKS_RE.sub("\n\n", rendered).strip()
    if not (rendered.startswith("/swarm ") or rendered.startswith("/swarm\n") or rendered == "/swarm"):
        rendered = f"/swarm {rendered}"
    return rendered


def _extract_outreach_contact(
    app_config: Optional[SearchConfig],
    agentic_config: Optional[AgenticConfig],
    profile_path: str | Path,
    fallback_email: str = "",
) -> tuple[str, str, str]:
    """Dynamically extract `(full_name, email, phone)` from configured CVs/overrides (never hardcoded)."""
    cv_path = app_config.cv_path if app_config is not None else ""
    cv_paths = (app_config.cv_paths or None) if app_config is not None else None
    overrides = agentic_config.motivation_letter.contact if agentic_config is not None else None

    raw_cv_paths: list[str] = []
    if cv_paths:
        raw_cv_paths.extend(str(p) for p in cv_paths.values() if p)
    if cv_path and str(cv_path) not in raw_cv_paths:
        raw_cv_paths.append(str(cv_path))

    profile_dict = _load_yaml_dict(profile_path)
    yaml_name = str(profile_dict.get("name") or "").strip()
    yaml_email = str(profile_dict.get("email") or "").strip()
    yaml_phone = str(profile_dict.get("phone") or "").strip()

    try:
        profile = load_profile(profile_path, cv_path=cv_path or None, cv_paths=cv_paths)
        contact = extract_candidate_contact(profile, cv_raw_paths=raw_cv_paths, overrides=overrides)
        full_name = (contact.full_name or yaml_name or "").strip()
        email = (contact.email or yaml_email or fallback_email or "").strip()
        phone = (contact.phone or yaml_phone or "").strip()
        return full_name, email, phone
    except Exception:
        return yaml_name, (yaml_email or fallback_email or "").strip(), yaml_phone


def _ensure_contact_signature(
    body: str,
    *,
    name: str = "",
    email: str = "",
    phone: str = "",
    signature_block: str = "",
    company: str = "",
) -> str:
    """Verify candidate name, email, and phone appear at the end of `body`; warn and append missing lines cleanly."""
    text = (body or "").rstrip()
    clean_name = (name or "").strip()
    clean_email = (email or "").strip()
    clean_phone = (phone or "").strip()

    non_empty_lines = [ln for ln in text.splitlines() if ln.strip()]
    tail_from_lines = "\n".join(non_empty_lines[-5:]) if non_empty_lines else text
    tail_from_chars = text[-220:] if len(text) > 220 else text
    tail = tail_from_lines if len(tail_from_lines) >= len(tail_from_chars) else tail_from_chars

    tail_norm = fold_accents(tail).lower()
    tail_digits = re.sub(r"\D+", "", tail)

    missing_fields: list[str] = []
    missing_lines: list[str] = []

    if clean_name:
        name_norm = fold_accents(clean_name).lower()
        if name_norm not in tail_norm:
            missing_fields.append("candidate_name")
            missing_lines.append(clean_name)

    if clean_email and clean_email.lower() not in tail.lower():
        missing_fields.append("candidate_email")
        missing_lines.append(clean_email)

    if clean_phone:
        phone_digits = re.sub(r"\D+", "", clean_phone)
        # Match full digits or last 9 digits (handles +33 6... vs 06... formatting variants)
        check_digits = phone_digits[-9:] if len(phone_digits) >= 9 else phone_digits
        if check_digits and check_digits not in tail_digits:
            missing_fields.append("candidate_phone")
            missing_lines.append(clean_phone)

    if not missing_lines:
        return text

    label = company or "outreach draft"
    logger.warning(
        "%s: missing %s at end of email body; appending signature block.",
        label,
        ", ".join(missing_fields),
    )

    if signature_block and signature_block.strip():
        sig_lines = [ln.strip() for ln in signature_block.splitlines() if ln.strip()]
        append_lines: list[str] = []
        for ln in sig_lines:
            ln_norm = fold_accents(ln).lower()
            ln_digits = re.sub(r"\D+", "", ln)
            is_phone_ln = len(ln_digits) >= 8 and not re.search(r"[A-Za-z@]", ln)
            if is_phone_ln:
                tail_check = ln_digits[-9:] if len(ln_digits) >= 9 else ln_digits
                if tail_check and tail_check in tail_digits:
                    continue
            elif ln_norm in tail_norm:
                continue
            append_lines.append(ln)
        if append_lines:
            return f"{text}\n" + "\n".join(append_lines)

    return f"{text}\n" + "\n".join(missing_lines)


def build_swarm_prompt(
    *,
    profile_path: str | Path,
    filters_path: str | Path,
    output_json_path: str | Path,
    limit: int,
    word_count_range: tuple[int, int] = (80, 120),
    languages: Sequence[str] = ("fr", "en"),
    prompt_template_path: Optional[str | Path] = None,
    extra_instructions: str = "",
    strict_template: bool = False,
    candidate_email: str = "",
    candidate_phone: str = "",
    excluded_companies: Optional[Sequence[Any] | str] = None,
) -> str:
    """Build the `/swarm ...` prompt strictly grounded in `cv_profile.yaml` and `filters.yaml`."""
    profile = _load_yaml_dict(profile_path)
    filters = _load_yaml_dict(filters_path)

    name = str(profile.get("name") or "Candidate").strip()
    headline = str(profile.get("headline") or "").strip()
    summary = str(profile.get("summary") or "").strip()
    raw_targets = [*(profile.get("target_roles") or []), *(filters.get("keywords") or [])]
    target_roles = list(dict.fromkeys(str(x).strip() for x in raw_targets if str(x or "").strip()))
    industries = profile.get("preferred_industries") or []
    achievements = profile.get("achievements") or []
    experiences = profile.get("experiences") or []
    skills = profile.get("skills") or []
    lang_map = profile.get("languages") or {}

    contract_types = filters.get("contract_types") or ["CDI", "CDD"]
    max_years = filters.get("max_years_required")
    exclude_title_terms = filters.get("exclude_title_terms") or []
    exclude_companies = filters.get("exclude_companies") or []

    min_w, max_w = int(word_count_range[0]), int(word_count_range[1])
    langs_str = ", ".join(str(x).lower() for x in languages) or "fr, en"
    out_abs = str(Path(output_json_path).resolve())
    lang_summary = ", ".join(f"{k}: {v}" for k, v in lang_map.items()) if isinstance(lang_map, dict) and lang_map else langs_str

    clean_email = (candidate_email or "").strip()
    clean_phone = (candidate_phone or "").strip()
    sig_lines = [line for line in (name, clean_email, clean_phone) if line]
    signature_block = "\n".join(sig_lines)

    profile_lines = [
        f"- Name: {name}",
        f"- Headline: {headline}" if headline else "- Headline: (not specified)",
        f"- Summary: {summary}" if summary else "- Summary: (not specified)",
        f"- Spoken languages: {lang_summary}",
        f"- Preferred industries: {', '.join(str(x) for x in industries[:12])}" if industries else "- Preferred industries: (open)",
        (
            f"- Target roles ({len(target_roles)} from filters.yaml/profile): {', '.join(target_roles)}"
            if len(target_roles) > 20
            else "Target roles:\n" + _format_bullets(target_roles, max_items=20)
        ),
        "Verified achievements (use only real facts):",
        _format_bullets(achievements, max_items=8),
        "Recent experience:",
        _format_bullets(experiences, max_items=6),
        f"Core skills: {', '.join(str(x) for x in skills[:25])}" if skills else "Core skills: (not specified)",
    ]
    candidate_profile_block = "\n".join(profile_lines)

    constraint_lines = [
        "- Locations: Anywhere in France (no preferred city — open to relocation nationwide)",
        f"- Contract types: {', '.join(str(x) for x in contract_types)}",
        f"- Max years experience: {max_years if max_years is not None else 'entry-level'}",
    ]
    if exclude_title_terms:
        constraint_lines.append(f"- Exclude title terms (sample): {', '.join(str(x) for x in exclude_title_terms[:30])}")
    if exclude_companies:
        constraint_lines.append(f"- Exclude companies: {', '.join(str(x) for x in exclude_companies[:20])}")
    targeting_constraints_block = "\n".join(constraint_lines)

    if isinstance(excluded_companies, str):
        excluded_block = excluded_companies.strip() or "- (none yet)"
    else:
        excluded_block = format_excluded_companies(excluded_companies or (), extra_excluded=exclude_companies)

    extra_block = (extra_instructions or "").strip()
    variables = {
        "limit": str(int(limit)),
        "min_words": str(min_w),
        "max_words": str(max_w),
        "languages": langs_str,
        "output_json_path": out_abs,
        "candidate_name": name,
        "candidate_headline": headline,
        "candidate_email": clean_email or "(see CV)",
        "candidate_phone": clean_phone or "(see CV)",
        "signature_block": signature_block,
        "candidate_profile": candidate_profile_block,
        "targeting_constraints": targeting_constraints_block,
        "excluded_companies": excluded_block,
        "extra_instructions": f"EXTRA INSTRUCTIONS:\n{extra_block}" if extra_block else "",
    }

    if prompt_template_path is not None and str(prompt_template_path).strip():
        tpl_path = Path(prompt_template_path)
        if tpl_path.exists():
            template_text = tpl_path.read_text(encoding="utf-8")
            return _render_prompt_template(template_text, variables)
        if strict_template:
            raise FileNotFoundError(f"Outreach prompt template not found: {tpl_path}")

    default_template = "\n".join(
        [
            "/swarm Proactive French-market job outreach discovery and drafting.",
            "",
            "MISSION:",
            "1. Search the LIVE internet in France for {{limit}} target companies matching the candidate profile below.",
            "   - DO NOT read, open, or query `data/jobs.db` to find companies or jobs.",
            "   - Never repeat any company listed in `{{excluded_companies}}` (match by canonical name and root domain).",
            "   - Search anywhere in France (no preferred city — open to relocating nationwide; do not limit to Paris).",
            "   - Language priority: strongly prefer English-speaking / international companies in France (careers/product site in English, matching the candidate's C1 English). Strictly French-speaking companies are acceptable only as fallback when strongly aligned.",
            "2. For each company, verify on the live web:",
            "   - `location`: city/region in France.",
            "   - `source_url`: a real, visited `https://` page (company news, careers page, product announcement, or job page).",
            "   - `company_overview`: 2-3 concise sentences on what the company builds, its market, and recent focus.",
            "   - `alignment_rationale`: 2-3 concrete sentences connecting the company's priorities to the candidate's profile.",
            "   - `target_role`: specific realistic entry-level role matching the candidate (respect contract types and max years).",
            "   - `hook`: one concrete, verifiable signal from `source_url` (product launch, expansion, AI/data initiative, hiring trend).",
            "   - `recipient_emails`: JSON list of ALL explicitly published, live-verified contact/careers/talent/HR/decision-maker emails found for that company (no artificial cap).",
            "   - `recipient_contacts`: JSON list of `{email, name, title, source_url}` matching every email.",
            "     NEVER guess, infer, or fabricate personal email addresses (no invented firstname.lastname@company.fr). Skip any company without at least one verified published email.",
            "3. Draft a natural, human-written **unsolicited application** email for each company ({{min_words}}-{{max_words}} words for `body`, language in [{{languages}}] matching the company's language).",
            "   - Unsolicited application & clear job intent: state plainly in both the subject line and opening that this is an unsolicited application (FR: candidature spontanée / EN: unsolicited application) for a CDI/CDD opportunity in `target_role` — not just a casual chat.",
            "   - Nationwide France mobility (professional phrasing): search all of France internally, but never write 'I have no preferred city' or 'anywhere in France' in the email. Only mention mobility if relevant, phrased professionally (EN: 'mobile across France' / 'open to relocating to <city>'; FR: 'mobile sur toute la France' / 'prêt à m'installer à <ville>').",
            "   - Human tone (no AI clichés): write like a real person emailing a recruiter or team lead — short, direct, natural sentences. Avoid robotic/sales phrases ('stood out to me', 'caught my eye', 'resonates deeply', 'thrilled', 'leverage', 'high-signal', 'synergies') and avoid stacking em-dashes (`—`).",
            "   - No resume-dumping: pick ONLY 1 or 2 most relevant achievements from the CV profile and describe them in plain words without cramming parenthetical stat dumps. Translate internal jargon (say 'industrial data standardization and AI tooling at Forvia Faurecia', not cryptic names like 'BG Clean Mobility').",
            "   - Chronological order (most recent first): always mention Forvia Faurecia first (current/most recent experience) before mentioning IMT Atlantique (MSc in IT).",
            "   - Strict grounding: never invent skills, employers, dates, or metrics.",
            "   - Natural subject line: `Candidature spontanée – <target_role> (CDI) – {{candidate_name}}` (FR) or `Unsolicited Application – <target_role> (CDI) – {{candidate_name}}` (EN).",
            "   - Application closing (no sales CTA): point naturally to the attached CV and motivation letter, state availability for an interview or to be forwarded to the hiring manager, and NEVER use phrases like 'brief 15-minute intro chat', 'quick coffee chat', or 'jump on a call'. Do NOT send any email.",
            "   - Required signature at the end of `body`:",
            "{{signature_block}}",
            "4. Write STRICT UTF-8 JSON (no markdown fences, no commentary) to: {{output_json_path}}",
            "   Schema:",
            "   {",
            '     "generated_at": "ISO-8601 UTC timestamp",',
            '     "drafts": [',
            "       {",
            '         "company": "Company Name",',
            '         "location": "City, France",',
            '         "target_role": "Role Title",',
            '         "source_url": "https://...",',
            '         "company_overview": "2-3 concise sentences on what the company builds, its market, and recent focus.",',
            '         "alignment_rationale": "2-3 concrete sentences explaining alignment with the candidate profile.",',
            '         "hook": "Concrete verified signal from source_url",',
            '         "recipient_emails": ["ceo@company.com", "talent@company.com"],',
            '         "recipient_contacts": [{"email": "ceo@company.com", "name": "Full Name or null", "title": "CEO", "source_url": "https://..."}],',
            '         "language": "en",',
            '         "subject": "Concise subject line",',
            '         "body": "Email body ({{min_words}}-{{max_words}} words)"',
            "       }",
            "     ]",
            "   }",
            "",
            "CANDIDATE PROFILE (source of truth: config/cv_profile.yaml):",
            "{{candidate_profile}}",
            "",
            "TARGETING CONSTRAINTS (source of truth: config/filters.yaml):",
            "{{targeting_constraints}}",
            "",
            "EXCLUSION LIST (NEVER REPEAT):",
            "{{excluded_companies}}",
            "",
            "{{extra_instructions}}",
        ]
    )
    return _render_prompt_template(default_template, variables)


_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:file:///|https?://)[^)]+\)")


def _fmt_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    if total < 60:
        return f"{total}s"
    mins, secs = divmod(total, 60)
    return f"{mins}m {secs:02d}s"


def _fmt_mmss(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def _clean_inline_md(text: str, max_len: int = 130) -> str:
    cleaned = _MD_LINK_RE.sub(r"\1", text or "")
    cleaned = cleaned.replace("**", "").replace("`", "")
    cleaned = " ".join(cleaned.split()).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def _summarize_tool_args(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("query", "url", "Path", "path", "CommandLine", "name", "title", "text", "brief", "action", "Role", "toolSummary"):
        val = args.get(key)
        if val is not None and str(val).strip():
            text = _clean_inline_md(str(val), max_len=100)
            if key in ("Path", "path"):
                return Path(text).name
            if key == "query":
                return f'"{text}"'
            return f"{key}={text}"
    return ""


def _flush_killed_workers(state: dict[str, Any]) -> Optional[str]:
    killed: list[str] = state.get("killed_workers") or []
    if not killed:
        return None
    names = ", ".join(f"@{w}" for w in killed)
    state["killed_workers"] = []
    return f"[swarm] Stopped workers: {names}"


def _format_stream_events(line: str, state: dict[str, Any]) -> list[str]:
    """Convert one NDJSON line from `agy --output-format stream-json` into clean, high-signal log lines."""
    raw = (line or "").strip()
    if not raw:
        return []
    try:
        ev = json.loads(raw)
    except json.JSONDecodeError:
        snippet = _clean_inline_md(raw, max_len=160)
        return [f"[agy] {snippet}"] if snippet else []

    if not isinstance(ev, dict):
        return []

    events: list[str] = []
    ev_type = str(ev.get("event") or "").strip().lower()

    if ev_type == "init":
        init_info = ev.get("init") if isinstance(ev.get("init"), dict) else {}
        model = str(init_info.get("model") or "default")
        cid = str(ev.get("conversation_id") or init_info.get("conversation_id") or "")
        if cid:
            state["conversation_id"] = cid
        short_cid = cid[:8] if cid else "n/a"
        events.append(f"Launching agy /swarm (session {short_cid}, model={model})")
        return events

    if ev_type == "step_update":
        su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
        step_idx = su.get("step_index")
        step_state = str(su.get("state") or "").strip().upper()
        step_type = str(su.get("step_type") or "").strip().lower()

        tool_info = su.get("tool_info")
        if isinstance(tool_info, dict) or step_type == "tool":
            info = tool_info if isinstance(tool_info, dict) else {}
            tool_name = str(su.get("tool_name") or info.get("name") or info.get("tool_name") or "tool").strip()
            params = (
                info.get("parameters")
                or info.get("args")
                or info.get("arguments")
                or info.get("input")
                or {}
            )
            if not isinstance(params, dict):
                params = {}
            output_raw = info.get("output")

            # Batch consecutive swarm kills into one summary line
            is_swarm_kill = tool_name == "swarm" and str(params.get("action") or "").lower() == "kill"
            if not is_swarm_kill:
                flushed = _flush_killed_workers(state)
                if flushed:
                    events.append(flushed)

            if tool_name == "swarm":
                action = str(params.get("action") or "").strip().lower()
                if step_state != "DONE":
                    return events
                if action == "title":
                    title = _clean_inline_md(str(params.get("title") or ""), max_len=100)
                    if title:
                        events.append(f"[swarm] Title: {title}")
                elif action == "add":
                    worker_name = str(params.get("name") or "worker").strip()
                    model_label = ""
                    if isinstance(output_raw, str) and output_raw.strip():
                        try:
                            out_obj = json.loads(output_raw)
                            if isinstance(out_obj, dict):
                                model_label = str(out_obj.get("model_display_name") or out_obj.get("model") or "").strip()
                        except json.JSONDecodeError:
                            pass
                    active: list[str] = state.setdefault("active_workers", [])
                    if worker_name not in active:
                        active.append(worker_name)
                    suffix = f" ({model_label})" if model_label else ""
                    events.append(f"[swarm] + worker @{worker_name}{suffix}")
                elif action == "kill":
                    worker_name = str(params.get("name") or "").strip()
                    if worker_name:
                        active = state.setdefault("active_workers", [])
                        if worker_name in active:
                            active.remove(worker_name)
                        killed = state.setdefault("killed_workers", [])
                        if worker_name not in killed:
                            killed.append(worker_name)
                return events

            if tool_name == "read_board":
                if step_state != "DONE":
                    return events
                seen_seqs: set[int] = state.setdefault("seen_board_seqs", set())
                if isinstance(output_raw, str) and output_raw.strip():
                    try:
                        board_obj = json.loads(output_raw)
                        messages = board_obj.get("messages") if isinstance(board_obj, dict) else []
                        if isinstance(messages, list):
                            for msg in messages:
                                if not isinstance(msg, dict):
                                    continue
                                seq = msg.get("seq")
                                if isinstance(seq, int) and seq in seen_seqs:
                                    continue
                                if isinstance(seq, int):
                                    seen_seqs.add(seq)
                                agent = str(msg.get("agent") or "worker").strip()
                                raw_text = str(msg.get("text") or "").strip()
                                first_line = raw_text.splitlines()[0] if raw_text else ""
                                preview = _clean_inline_md(first_line, max_len=130)
                                if preview:
                                    seq_tag = f" #{seq}" if isinstance(seq, int) else ""
                                    events.append(f"[board{seq_tag}] @{agent}: {preview}")
                    except json.JSONDecodeError:
                        pass
                return events

            if tool_name == "post_message":
                if step_state != "DONE":
                    return events
                msg_text = _clean_inline_md(str(params.get("text") or ""), max_len=130)
                if msg_text:
                    events.append(f"[board] @coordinator: {msg_text}")
                return events

            if tool_name in ("read_file", "write_file", "view_file", "write_to_file"):
                if step_state != "DONE":
                    return events
                target = str(params.get("Path") or params.get("path") or "").strip()
                if not target or ".system_generated" in target or target.endswith("SKILL.md"):
                    return events
                events.append(f"[agy] {tool_name}: {Path(target).name}")
                return events

            live_tools = ("search_web", "browser_navigate", "read_url_content", "run_command")
            seen_tools: set[Any] = state.setdefault("seen_tool_steps", set())
            if tool_name in live_tools:
                if step_state == "ACTIVE" and step_idx not in seen_tools:
                    seen_tools.add(step_idx)
                    arg_summary = _summarize_tool_args(params)
                    events.append(f"[agy] {tool_name}: {arg_summary}" if arg_summary else f"[agy] {tool_name}")
                return events

            # Other tools: emit once (prefer ACTIVE, fall back to DONE if no ACTIVE seen)
            if step_idx not in seen_tools and step_state in ("ACTIVE", "DONE"):
                seen_tools.add(step_idx)
                arg_summary = _summarize_tool_args(params)
                events.append(f"[agy] {tool_name}: {arg_summary}" if arg_summary else f"[agy] {tool_name}")
            return events

        sub_info = su.get("subagent_info")
        if isinstance(sub_info, dict):
            role = str(sub_info.get("role") or sub_info.get("name") or sub_info.get("type") or "subagent").strip()
            dedup_key = ("subagent", step_idx, role, step_state)
            if state.get("last_subagent_key") == dedup_key:
                return events
            state["last_subagent_key"] = dedup_key
            flushed = _flush_killed_workers(state)
            if flushed:
                events.append(flushed)
            events.append(f"[swarm] subagent {role} ({step_state or 'ACTIVE'})")
            return events

        delta = su.get("text_delta")
        if isinstance(delta, str) and delta:
            flushed = _flush_killed_workers(state)
            if flushed:
                events.append(flushed)
            buffers: dict[Any, str] = state.setdefault("text_buffers", {})
            prev_step = state.get("text_step")
            if prev_step is not None and prev_step != step_idx:
                leftover = _clean_inline_md(buffers.pop(prev_step, ""), max_len=130)
                if leftover:
                    events.append(f"[swarm] {leftover}")
            state["text_step"] = step_idx
            buf = buffers.get(step_idx, "") + delta
            while "\n" in buf:
                head, buf = buf.split("\n", 1)
                snippet = _clean_inline_md(head, max_len=130)
                if snippet:
                    events.append(f"[swarm] {snippet}")
            buffers[step_idx] = buf
            return events

        # Suppress pure noise: user_input, system_message, and empty agent_response
        return events

    if ev_type == "result":
        buffers = state.get("text_buffers") or {}
        last_step = state.get("text_step")
        if last_step in buffers:
            leftover = _clean_inline_md(buffers.pop(last_step, ""), max_len=130)
            if leftover:
                events.append(f"[swarm] {leftover}")
        flushed = _flush_killed_workers(state)
        if flushed:
            events.append(flushed)

        res = ev.get("result") if isinstance(ev.get("result"), dict) else {}
        status = str(res.get("status") or "DONE")
        turns = res.get("num_turns")
        dur = res.get("duration_seconds")
        dur_str = _fmt_duration(float(dur)) if isinstance(dur, (int, float)) else "n/a"
        usage = res.get("usage") if isinstance(res.get("usage"), dict) else {}
        tokens = usage.get("total_tokens")
        if tokens is None and (usage.get("input_tokens") or usage.get("output_tokens")):
            tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
        parts = [f"status={status}"]
        if turns is not None:
            parts.append(f"turns={turns}")
        if tokens:
            parts.append(f"tokens={int(tokens):,}")
        events.append(f"[swarm] Finished in {dur_str} ({', '.join(parts)})")
        return events

    return []


def _format_stream_event(line: str, state: dict[str, Any]) -> Optional[str]:
    """Compatibility helper returning the first formatted event line, if any."""
    items = _format_stream_events(line, state)
    return items[0] if items else None


def compute_effective_agy_timeout(
    base_timeout_sec: float,
    *,
    limit: int,
    default_limit: int = 12,
    timeout_override: Optional[float] = None,
) -> float:
    """Return effective agy timeout in seconds (0.0 = no timeout).

    Automatically scales positive base timeouts when `limit` exceeds `default_limit`
    (+35s per extra company) so large swarms have time for discovery + assembly.
    """
    if timeout_override is not None:
        val = float(timeout_override)
        return 0.0 if val <= 0 else max(10.0, val)
    base = float(base_timeout_sec)
    if base <= 0:
        return 0.0
    ref_limit = max(1, int(default_limit))
    if int(limit) > ref_limit:
        return base + (int(limit) - ref_limit) * 35.0
    return max(10.0, base)


def run_agy_swarm(
    prompt: str,
    *,
    agy_command: str = "agy",
    timeout_sec: float = 900.0,
    cwd: Optional[Path] = None,
    stream_output: bool = True,
    log_path: Optional[Path] = None,
    watch_output_path: Optional[Path] = None,
    heartbeat_sec: float = 60.0,
) -> tuple[int, str, str]:
    """Execute `agy -p "<prompt>" --output-format stream-json` with clean live progress, logging, stop, and timeout."""
    exe = shutil.which(agy_command) or agy_command
    cmd = [exe, "-p", prompt, "--output-format", "stream-json"]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=str(cwd) if cwd else None,
    )

    def _terminate_proc() -> None:
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    event_queue: queue.Queue[tuple[str, Optional[str]]] = queue.Queue()

    def _reader(stream_name: str, pipe: Any) -> None:
        try:
            if pipe is not None:
                for raw_line in iter(pipe.readline, ""):
                    event_queue.put((stream_name, raw_line))
        finally:
            event_queue.put((stream_name, None))

    stdout_thread = threading.Thread(target=_reader, args=("stdout", proc.stdout), name="agy-stdout", daemon=True)
    stderr_thread = threading.Thread(target=_reader, args=("stderr", proc.stderr), name="agy-stderr", daemon=True)
    stdout_thread.start()
    stderr_thread.start()

    log_fh = None
    if log_path is not None:
        try:
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)
            log_fh = Path(log_path).open("w", encoding="utf-8")
        except OSError:
            log_fh = None

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    open_streams = 2
    state: dict[str, Any] = {}
    start_time = time.monotonic()
    last_output_time = start_time
    last_tty_tick = 0.0
    deadline: Optional[float] = (
        None if float(timeout_sec) <= 0 else (start_time + max(1.0, float(timeout_sec)))
    )
    output_seen = False
    is_tty = bool(stream_output and sys.stdout is not None and hasattr(sys.stdout, "isatty") and sys.stdout.isatty())
    status_active = False
    last_status_len = 0

    def _clear_status_line() -> None:
        nonlocal status_active, last_status_len
        if status_active and sys.stdout is not None:
            sys.stdout.write("\r" + (" " * last_status_len) + "\r")
            sys.stdout.flush()
            status_active = False
            last_status_len = 0

    def _emit_info(message: str) -> None:
        nonlocal last_output_time
        _clear_status_line()
        logger.info("%s", message)
        last_output_time = time.monotonic()

    def _emit_error(message: str) -> None:
        nonlocal last_output_time
        _clear_status_line()
        logger.error("%s", message)
        last_output_time = time.monotonic()

    unregister = register_cancel_hook(_terminate_proc)
    try:
        while open_streams > 0 or proc.poll() is None:
            if is_stop_requested():
                _clear_status_line()
                _terminate_proc()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                raise RunCancelledError("Stop requested while running agy swarm.")

            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _clear_status_line()
                    _terminate_proc()
                    try:
                        proc.wait(timeout=2.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    raise TimeoutError(f"`{agy_command}` timed out after {timeout_sec:.0f}s.")
                wait_timeout = min(0.25, remaining)
            else:
                wait_timeout = 0.25

            if (
                stream_output
                and not output_seen
                and watch_output_path is not None
                and Path(watch_output_path).is_file()
            ):
                try:
                    if Path(watch_output_path).stat().st_size > 0:
                        output_seen = True
                        _emit_info(f"[swarm] Draft JSON written: {Path(watch_output_path).name}")
                except OSError:
                    pass

            try:
                stream_name, line = event_queue.get(timeout=wait_timeout)
            except queue.Empty:
                if stream_output:
                    now_m = time.monotonic()
                    elapsed = now_m - start_time
                    if is_tty:
                        if (now_m - last_tty_tick) >= 1.0:
                            workers = state.get("active_workers") or []
                            who = ", ".join(workers) if workers else "coordinator"
                            max_cols = max(20, shutil.get_terminal_size((100, 24)).columns - 1)
                            status_txt = f"  ... Working [{who}] ({_fmt_mmss(elapsed)} elapsed)"
                            if len(status_txt) > max_cols:
                                status_txt = status_txt[: max_cols - 3] + "..."
                            pad = max(0, last_status_len - len(status_txt))
                            sys.stdout.write("\r" + status_txt + (" " * pad))
                            sys.stdout.flush()
                            status_active = True
                            last_status_len = len(status_txt)
                            last_tty_tick = now_m
                    elif heartbeat_sec > 0 and (now_m - last_output_time) >= heartbeat_sec:
                        workers = state.get("active_workers") or []
                        who = ", ".join(workers) if workers else "coordinator"
                        _emit_info(f"[swarm] Working [{who}] ({_fmt_duration(elapsed)} elapsed)")
                continue

            if line is None:
                open_streams -= 1
                continue

            if log_fh is not None:
                try:
                    prefix = "ERR " if stream_name == "stderr" else ""
                    log_fh.write(f"{prefix}{line}")
                    if not line.endswith("\n"):
                        log_fh.write("\n")
                    log_fh.flush()
                except Exception:
                    pass

            if stream_name == "stdout":
                stdout_lines.append(line)
                if stream_output:
                    for formatted in _format_stream_events(line, state):
                        _emit_info(formatted)
            else:
                stderr_lines.append(line)
                if stream_output:
                    err_line = line.strip()
                    if err_line:
                        _emit_error(f"[agy:err] {err_line[:200]}")

        if stream_output:
            last_step = state.get("text_step")
            buffers = state.get("text_buffers") or {}
            if last_step in buffers:
                leftover = _clean_inline_md(str(buffers.pop(last_step) or ""), max_len=130)
                if leftover:
                    _emit_info(f"[swarm] {leftover}")
            flushed = _flush_killed_workers(state)
            if flushed:
                _emit_info(flushed)
            _clear_status_line()

        proc.wait(timeout=2.0)
        return int(proc.returncode or 0), "".join(stdout_lines), "".join(stderr_lines)
    finally:
        _clear_status_line()
        unregister()
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:
                pass
        stdout_thread.join(timeout=0.5)
        stderr_thread.join(timeout=0.5)


_DEFAULT_AGY_RUNNER = run_agy_swarm


def validate_outreach_payload(
    raw_data: Any,
    *,
    word_count_range: tuple[int, int] = (80, 120),
    allowed_languages: Sequence[str] = ("fr", "en"),
) -> tuple[list[OutreachCandidate], list[str]]:
    """Validate strict swarm JSON output, dropping unverified or malformed entries."""
    if isinstance(raw_data, dict):
        items = raw_data.get("drafts")
    elif isinstance(raw_data, list):
        items = raw_data
    else:
        return [], ["payload must be a JSON object with 'drafts' or a JSON list"]

    if not isinstance(items, list):
        return [], ["'drafts' field must be a JSON list"]

    min_w, max_w = int(word_count_range[0]), int(word_count_range[1])
    allowed_langs = {str(x).strip().lower() for x in allowed_languages if str(x or "").strip()}
    if not allowed_langs:
        allowed_langs = {"fr", "en"}

    valid: list[OutreachCandidate] = []
    drops: list[str] = []
    seen_companies: set[str] = set()
    seen_domains: set[str] = set()
    seen_emails: set[str] = set()

    for idx, entry in enumerate(items, start=1):
        label = f"draft[{idx}]"
        if not isinstance(entry, dict):
            drops.append(f"{label}: entry is not a JSON object")
            continue

        company = str(entry.get("company") or "").strip()
        target_role = str(entry.get("target_role") or "").strip()
        source_url = str(entry.get("source_url") or "").strip()
        hook = str(entry.get("hook") or "").strip()
        language = str(entry.get("language") or "").strip().lower()
        subject = str(entry.get("subject") or "").strip()
        body = str(entry.get("body") or "").strip()
        location = _clean_optional_text(entry.get("location"))
        company_overview = _clean_optional_text(entry.get("company_overview"))
        alignment_rationale = _clean_optional_text(entry.get("alignment_rationale"))

        raw_email_candidates: list[str] = []
        raw_list = entry.get("recipient_emails")
        if isinstance(raw_list, list):
            raw_email_candidates.extend(str(e).strip() for e in raw_list if str(e or "").strip())
        elif isinstance(raw_list, str) and raw_list.strip():
            raw_email_candidates.extend(part.strip() for part in re.split(r"[,;]", raw_list) if part.strip())
        single_email = str(entry.get("recipient_email") or "").strip()
        if single_email:
            raw_email_candidates.append(single_email)

        raw_contacts = entry.get("recipient_contacts") or []
        parsed_contacts_raw: list[OutreachContact] = []
        if isinstance(raw_contacts, list):
            for c_item in raw_contacts:
                if not isinstance(c_item, dict):
                    continue
                c_email = str(c_item.get("email") or "").strip()
                if not c_email:
                    continue
                raw_email_candidates.append(c_email)
                parsed_contacts_raw.append(
                    OutreachContact(
                        email=c_email,
                        name=_clean_optional_text(c_item.get("name")),
                        title=_clean_optional_text(c_item.get("title")),
                        source_url=_clean_optional_text(c_item.get("source_url")),
                    )
                )

        label = f"{label} ({company or 'unknown'})"

        missing = [
            fname
            for fname, val in (
                ("company", company),
                ("target_role", target_role),
                ("hook", hook),
                ("subject", subject),
                ("body", body),
            )
            if not val
        ]
        if missing:
            drops.append(f"{label}: missing required field(s): {', '.join(missing)}")
            continue

        url_ok, url_err = _is_valid_source_url(source_url)
        if not url_ok:
            drops.append(f"{label}: {url_err}")
            continue

        # Preserve and deduplicate ALL verified emails with NO artificial cap.
        valid_emails: list[str] = []
        seen_local_emails: set[str] = set()
        first_email_err = "missing recipient_email"
        for raw_addr in raw_email_candidates:
            ok, err = _is_valid_email(raw_addr)
            if not ok:
                if first_email_err == "missing recipient_email":
                    first_email_err = err
                continue
            key = raw_addr.lower()
            if key not in seen_local_emails:
                seen_local_emails.add(key)
                valid_emails.append(raw_addr)
        if not valid_emails:
            drops.append(f"{label}: {first_email_err}")
            continue

        if language not in allowed_langs:
            drops.append(f"{label}: unsupported language '{language}' (allowed: {sorted(allowed_langs)})")
            continue

        wc = _count_words(body)
        if wc < 20:
            drops.append(f"{label}: email body too short ({wc} words)")
            continue

        comp_key = _norm_company_key(company)
        if comp_key in seen_companies:
            drops.append(f"{label}: duplicate company in batch")
            continue

        cand_domains = extract_candidate_domains(
            source_url=source_url,
            recipient_emails=valid_emails,
        )
        dup_dom = next((d for d in cand_domains if d in seen_domains), None)
        if dup_dom is not None:
            drops.append(f"{label}: duplicate company domain '{dup_dom}' in batch")
            continue

        remaining_emails = [addr for addr in valid_emails if addr.lower() not in seen_emails]
        if not remaining_emails:
            drops.append(f"{label}: duplicate recipient_email in batch")
            continue

        remaining_lower = {addr.lower() for addr in remaining_emails}
        contacts_by_email: dict[str, OutreachContact] = {}
        for c in parsed_contacts_raw:
            ckey = c.email.lower()
            if ckey not in remaining_lower:
                continue
            prev = contacts_by_email.get(ckey)
            if prev is None:
                contacts_by_email[ckey] = c
            else:
                # Merge richer metadata if duplicate contact entry appears
                if not prev.name and c.name:
                    prev.name = c.name
                if not prev.title and c.title:
                    prev.title = c.title
                if not prev.source_url and c.source_url:
                    prev.source_url = c.source_url
        ordered_contacts = [
            contacts_by_email[addr.lower()]
            for addr in remaining_emails
            if addr.lower() in contacts_by_email
        ]

        warnings: list[str] = []
        if wc < min_w or wc > max_w:
            warnings.append(f"word count {wc} outside target range [{min_w}, {max_w}]")

        seen_companies.add(comp_key)
        seen_domains.update(cand_domains)
        for addr in remaining_emails:
            seen_emails.add(addr.lower())
        valid.append(
            OutreachCandidate(
                company=company,
                target_role=target_role,
                source_url=source_url,
                hook=hook,
                recipient_email=remaining_emails[0],
                recipient_emails=remaining_emails,
                recipient_contacts=ordered_contacts,
                location=location,
                company_overview=company_overview,
                alignment_rationale=alignment_rationale,
                language=language,
                subject=subject,
                body=body,
                word_count=wc,
                warnings=warnings,
            )
        )

    return valid, drops


def generate_outreach_motivation_letter(
    cand: OutreachCandidate,
    *,
    app_config: SearchConfig,
    agentic_config: AgenticConfig,
    output_dir: Path,
    llm_provider: Optional[BaseLLMProvider] = None,
) -> Path:
    """Generate a one-page A4 Word (.docx) motivation letter using `MotivationLetterAgent`."""
    profile = load_profile(
        app_config.profile_path,
        cv_path=app_config.cv_path,
        cv_paths=app_config.cv_paths or None,
    )
    raw_cv_paths: list[str] = []
    if app_config.cv_paths:
        raw_cv_paths.extend(str(p) for p in app_config.cv_paths.values() if p)
    if app_config.cv_path and str(app_config.cv_path) not in raw_cv_paths:
        raw_cv_paths.append(str(app_config.cv_path))
    contact = extract_candidate_contact(
        profile,
        cv_raw_paths=raw_cv_paths,
        overrides=agentic_config.motivation_letter.contact,
    )
    evidence_text = profile_evidence_text(profile)
    cv_text = profile.cv_for_language(cand.language) or profile.compact_text(max_items=80)

    desc_parts = [
        f"Target role: {cand.target_role} at {cand.company}" + (f" ({cand.location})" if cand.location else ""),
        f"Source: {cand.source_url}",
    ]
    if cand.company_overview:
        desc_parts.append(f"Company overview: {cand.company_overview}")
    if cand.alignment_rationale:
        desc_parts.append(f"Alignment rationale: {cand.alignment_rationale}")
    desc_parts.append(f"Verified company signal / hook: {cand.hook}")
    desc_parts.append(f"Outreach email context:\n{cand.body}")
    description = "\n\n".join(desc_parts)

    pseudo_job = JobOffer(
        job_id=f"outreach-{cand.company[:20]}",
        source="swarm_outreach",
        title=cand.target_role,
        company=cand.company,
        location=cand.location or "France",
        contract_type="CDI",
        posted_date="",
        url=cand.source_url,
        description=description,
        language=cand.language,
        fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        content_hash="",
    )
    primary_contact = cand.primary_named_contact()
    ctx = AgentContext(
        job=pseudo_job,
        profile=profile,
        contact=contact,
        target_language=cand.language,
        cv_text=cv_text,
        evidence_text=evidence_text,
        company_overview=cand.company_overview,
        alignment_rationale=cand.alignment_rationale,
        outreach_hook=cand.hook,
        recipient_name=(primary_contact.name if primary_contact else ""),
    )
    provider = llm_provider or create_provider_with_fallback(agentic_config.llm)
    agent = MotivationLetterAgent(provider, cfg=agentic_config.motivation_letter)
    output_dir.mkdir(parents=True, exist_ok=True)
    res = agent.run(
        ctx,
        output_dir=output_dir,
        render=True,
        stop_event=get_stop_event(),
    )
    if res.output_path is None:
        raise RuntimeError(f"MotivationLetterAgent did not produce a .docx file for {cand.company}.")

    log_event(
        logger,
        20,
        f"Letter ready: {res.output_path.name} ({res.word_count}w, p={res.estimated_pages}, rev={res.revisions})",
        event="outreach_letter_generated",
        company=cand.company,
        path=str(res.output_path),
        provider=res.provider,
        model=res.model,
        word_count=res.word_count,
        revisions=res.revisions,
        warnings=res.grounding_warnings,
    )
    return res.output_path


_DEFAULT_LETTER_GENERATOR = generate_outreach_motivation_letter


def _print_dry_run_drafts(
    candidates: list[OutreachCandidate],
    cooldown_hits: dict[str, dict[str, Any]],
    *,
    planned_attachments: Optional[dict[str, list[str]]] = None,
) -> None:
    print(f"\n=== SWARM OUTREACH DRY RUN ({len(candidates)} validated draft(s)) ===")
    for idx, cand in enumerate(candidates, start=1):
        hit = cooldown_hits.get(cand.recipient_email.lower())
        status_tag = (
            f"SKIP (cooldown: {hit['match_on']} matched {hit['drafted_at']})"
            if hit
            else "WOULD SAVE DRAFT"
        )
        print(f"\n[{idx}] {cand.company} — {cand.target_role}  [{status_tag}]")
        if cand.location:
            print(f"    Location: {cand.location}")
        print(f"    To:       {', '.join(cand.all_recipients())}")
        if cand.recipient_contacts:
            formatted_contacts = [
                f"{c.name} ({c.title}) <{c.email}>" if c.name and c.title else (
                    f"{c.name} <{c.email}>" if c.name else (
                        f"{c.title} <{c.email}>" if c.title else c.email
                    )
                )
                for c in cand.recipient_contacts
            ]
            print(f"    Contacts: {'; '.join(formatted_contacts)}")
        print(f"    Source:   {cand.source_url}")
        print(f"    Language: {cand.language} | Words: {cand.word_count}")
        if cand.company_overview:
            print(f"    Overview: {cand.company_overview}")
        if cand.alignment_rationale:
            print(f"    Align:    {cand.alignment_rationale}")
        print(f"    Hook:     {cand.hook}")
        print(f"    Subject:  {cand.subject}")
        att_labels = (planned_attachments or {}).get(cand.recipient_email.lower()) or []
        if att_labels:
            print(f"    Attach:   {', '.join(att_labels)}")
        if cand.warnings:
            print(f"    Warnings: {'; '.join(cand.warnings)}")
        print("    ---")
        for line in cand.body.splitlines():
            print(f"    {line}")
    print("\n===============================================================\n")


class OutreachService:
    """Orchestrates live-web `/swarm` discovery, strict validation, cooldown dedup, and draft saving."""

    def __init__(
        self,
        app_config: SearchConfig,
        agentic_config: AgenticConfig,
        *,
        runtime_dir: Optional[str | Path] = None,
        agy_runner: Optional[Callable[..., tuple[int, str, str]]] = None,
        provider_factory: Optional[Callable[..., BaseDraftProvider]] = None,
        letter_generator: Optional[Callable[..., Path]] = None,
    ) -> None:
        self.app_config = app_config
        self.agentic_config = agentic_config
        self.runtime_dir = Path(runtime_dir) if runtime_dir is not None else None
        self._agy_runner = agy_runner or run_agy_swarm
        self._provider_factory = provider_factory or create_draft_provider
        self._letter_generator = letter_generator or generate_outreach_motivation_letter

    def _resolve_prompt_template(self, prompt_file_override: Optional[str | Path] = None) -> tuple[Optional[Path], bool]:
        if prompt_file_override is not None and str(prompt_file_override).strip():
            return Path(prompt_file_override), True
        configured = (self.agentic_config.outreach.prompt_template or "").strip()
        if not configured:
            return None, False
        candidate = Path(configured)
        if candidate.exists():
            return candidate, False
        if not candidate.is_absolute() and self.agentic_config.source_path:
            rel_to_cfg = Path(self.agentic_config.source_path).resolve().parent / configured
            if rel_to_cfg.exists():
                return rel_to_cfg, False
            # Also handle `config/outreach_prompt.md` when source_path is already inside `config/`
            rel_to_parent = Path(self.agentic_config.source_path).resolve().parent.parent / configured
            if rel_to_parent.exists():
                return rel_to_parent, False
        return candidate, False

    def preview_prompt(
        self,
        *,
        limit: Optional[int] = None,
        prompt_file_override: Optional[str | Path] = None,
    ) -> str:
        """Render the exact `/swarm` prompt without launching `agy` or touching the DB/provider."""
        cfg = self.agentic_config.outreach
        eff_limit = max(1, int(limit if limit is not None else cfg.weekly_limit))
        tpl_path, strict = self._resolve_prompt_template(prompt_file_override)
        fallback_email = ""
        try:
            fallback_email = cfg.resolve_account().address
        except ValueError:
            pass
        _, cand_email, cand_phone = _extract_outreach_contact(
            self.app_config,
            self.agentic_config,
            self.app_config.profile_path,
            fallback_email=fallback_email,
        )
        seen_rows = _load_seen_companies_readonly(Path(self.app_config.storage.db_path))
        return build_swarm_prompt(
            profile_path=self.app_config.profile_path,
            filters_path=self.app_config.filters_path,
            output_json_path=cfg.output_json,
            limit=eff_limit,
            word_count_range=cfg.word_count_range,
            languages=cfg.languages,
            prompt_template_path=tpl_path,
            extra_instructions=cfg.extra_instructions,
            strict_template=strict,
            candidate_email=cand_email,
            candidate_phone=cand_phone,
            excluded_companies=seen_rows,
        )

    def _resolve_existing_cv_for_language(
        self,
        language: str,
        cv_file_override: Optional[str | Path] = None,
    ) -> Optional[Path]:
        att_cfg = self.agentic_config.outreach.attachments
        if cv_file_override is not None and str(cv_file_override).strip():
            p = Path(cv_file_override)
            return p if p.is_file() else None
        lang_key = (language or "").strip().lower()
        checked: list[str] = []
        for key in (lang_key, "default", *att_cfg.cv_files.keys()):
            if not key or key in checked:
                continue
            checked.append(key)
            val = (att_cfg.cv_files.get(key) or "").strip()
            if val:
                p = Path(val)
                if p.is_file():
                    return p
        return None

    def _preflight_cv(self, cv_file_override: Optional[str | Path] = None) -> None:
        if cv_file_override is not None and str(cv_file_override).strip():
            p = Path(cv_file_override)
            if not p.is_file():
                raise FileNotFoundError(
                    f"CV file not found: {p}. Export your PDF CV or pass --no-cv."
                )
            return
        att_cfg = self.agentic_config.outreach.attachments
        configured = [v.strip() for v in att_cfg.cv_files.values() if v and v.strip()]
        if not configured:
            raise FileNotFoundError(
                "No CV files configured under `outreach.attachments.cv_files` in config/agentic.yaml. "
                "Add paths or pass --cv-file PATH (or --no-cv)."
            )
        if not any(Path(p).is_file() for p in configured):
            expected = ", ".join(dict.fromkeys(configured))
            raise FileNotFoundError(
                f"CV attachment enabled, but no configured CV PDF exists yet ({expected}). "
                "Export your PDF CV(s) there, pass --cv-file PATH, or disable with --no-cv."
            )

    def run(
        self,
        *,
        scheduled: bool = False,
        dry_run: bool = False,
        limit: Optional[int] = None,
        provider_override: Optional[str] = None,
        account_override: Optional[str] = None,
        lookback_days_override: Optional[int] = None,
        from_json: Optional[str | Path] = None,
        prompt_file_override: Optional[str | Path] = None,
        attach_cv: Optional[bool] = None,
        cv_file_override: Optional[str | Path] = None,
        attach_motivation_letter: Optional[bool] = None,
        timeout_override: Optional[float] = None,
    ) -> OutreachRunReport:
        t0 = time.monotonic()
        cfg = self.agentic_config.outreach
        att_cfg = cfg.attachments
        eff_attach_cv = bool(att_cfg.attach_cv if attach_cv is None else attach_cv)
        eff_attach_letter = bool(
            att_cfg.attach_motivation_letter if attach_motivation_letter is None else attach_motivation_letter
        )
        letter_out_dir = Path(att_cfg.letter_output_dir or "data/letters/outreach")
        report = OutreachRunReport(dry_run=bool(dry_run))

        if not cfg.enabled:
            logger.info("Outreach is disabled in config/agentic.yaml (outreach.enabled: false).")
            report.elapsed_sec = time.monotonic() - t0
            return report

        account_cfg = cfg.resolve_account(account_override)
        provider_name = (provider_override or account_cfg.provider or cfg.default_provider or "graph").strip().lower()
        if provider_name not in ("graph", "eml", "imap"):
            raise ValueError(
                f"Unsupported draft provider '{provider_name}'. Supported providers: graph, eml, imap."
            )
        explicit_limit = limit is not None
        eff_limit = max(1, int(limit if explicit_limit else cfg.weekly_limit))
        eff_lookback = max(0, int(lookback_days_override if lookback_days_override is not None else cfg.lookback_days))
        output_json = Path(from_json) if from_json else Path(cfg.output_json)
        db_path = Path(self.app_config.storage.db_path)
        agy_log_path = (self.runtime_dir / "swarm_agy_last.log") if self.runtime_dir is not None else Path("data/runtime/swarm_agy_last.log")

        report.provider = provider_name
        report.account = account_cfg.alias

        with single_run_lock("swarm", runtime_dir=self.runtime_dir, command="swarm"):
            if not explicit_limit and not dry_run and cfg.limit_window_days > 0 and db_path.exists():
                used = JobStorage(db_path).count_recent_outreach_companies(cfg.limit_window_days)
                remaining = max(0, cfg.weekly_limit - used)
                if remaining == 0:
                    log_event(
                        logger,
                        20,
                        (
                            f"Weekly outreach limit reached ({used}/{cfg.weekly_limit} companies in the last "
                            f"{cfg.limit_window_days}d). Pass --limit N to override or edit "
                            f"outreach.weekly_limit in config/agentic.yaml."
                        ),
                        event="swarm_quota_reached",
                        used=used,
                        weekly_limit=cfg.weekly_limit,
                        window_days=cfg.limit_window_days,
                    )
                    report.elapsed_sec = time.monotonic() - t0
                    return report
                if used > 0:
                    log_event(
                        logger,
                        20,
                        (
                            f"Weekly outreach quota: {used}/{cfg.weekly_limit} used in last "
                            f"{cfg.limit_window_days}d — targeting remaining {remaining} company(ies)."
                        ),
                        event="swarm_quota_remaining",
                        used=used,
                        remaining=remaining,
                        weekly_limit=cfg.weekly_limit,
                        window_days=cfg.limit_window_days,
                    )
                    eff_limit = remaining

            eff_timeout = compute_effective_agy_timeout(
                cfg.agy_timeout_sec,
                limit=eff_limit,
                default_limit=cfg.weekly_limit,
                timeout_override=timeout_override,
            )

            # Fail fast before spending minutes on live `/swarm` discovery.
            provider: Optional[BaseDraftProvider] = None
            if not dry_run:
                allow_device_flow = bool(not scheduled and sys.stdin is not None and sys.stdin.isatty())
                provider = self._provider_factory(
                    provider_name,
                    account_cfg,
                    default_eml_dir=cfg.eml_output_dir,
                    allow_device_flow=allow_device_flow,
                )
                if hasattr(provider, "preflight"):
                    provider.preflight()
                if eff_attach_cv:
                    if not cv_file_override:
                        ensure_cv_pdfs_up_to_date(self.app_config, strict=True)
                    self._preflight_cv(cv_file_override)

            attach_parts = []
            if eff_attach_cv:
                attach_parts.append("CV")
            if eff_attach_letter:
                attach_parts.append("Letter")
            attach_label = "+".join(attach_parts) if attach_parts else "none"
            mode_tag = " [DRY-RUN]" if dry_run else (" [SCHEDULED]" if scheduled else "")

            timeout_label = f"{eff_timeout:.0f}s" if eff_timeout > 0 else "none"
            log_event(
                logger,
                20,
                f"Swarm started{mode_tag} | limit={eff_limit} | timeout={timeout_label} | provider={provider_name} ({account_cfg.alias}) | attach={attach_label}",
                event="swarm_start",
                provider=provider_name,
                account=account_cfg.alias,
                limit=eff_limit,
                lookback_days=eff_lookback,
                dry_run=bool(dry_run),
                scheduled=bool(scheduled),
                from_json=str(output_json) if from_json else "",
            )

            cand_name, cand_email, cand_phone = _extract_outreach_contact(
                self.app_config,
                self.agentic_config,
                self.app_config.profile_path,
                fallback_email=account_cfg.address,
            )
            signature_block = "\n".join(x for x in (cand_name, cand_email, cand_phone) if x)
            seen_rows = _load_seen_companies_readonly(db_path)

            if from_json:
                if not output_json.exists():
                    raise FileNotFoundError(f"Outreach JSON file not found: {output_json}")
                logger.info("Reusing existing outreach JSON (skipping agy): %s", output_json)
            else:
                output_json.parent.mkdir(parents=True, exist_ok=True)
                output_json.unlink(missing_ok=True)

                tpl_path, strict_tpl = self._resolve_prompt_template(prompt_file_override)
                prompt = build_swarm_prompt(
                    profile_path=self.app_config.profile_path,
                    filters_path=self.app_config.filters_path,
                    output_json_path=output_json,
                    limit=eff_limit,
                    word_count_range=cfg.word_count_range,
                    languages=cfg.languages,
                    prompt_template_path=tpl_path,
                    extra_instructions=cfg.extra_instructions,
                    strict_template=strict_tpl,
                    candidate_email=cand_email,
                    candidate_phone=cand_phone,
                    excluded_companies=seen_rows,
                )
                logger.info("Raw agy log: %s", agy_log_path)

                try:
                    if self._agy_runner is _DEFAULT_AGY_RUNNER:
                        rc, _stdout, stderr = _DEFAULT_AGY_RUNNER(
                            prompt,
                            agy_command=cfg.agy_command,
                            timeout_sec=eff_timeout,
                            stream_output=not scheduled,
                            log_path=agy_log_path,
                            watch_output_path=output_json,
                        )
                    else:
                        rc, _stdout, stderr = self._agy_runner(
                            prompt,
                            agy_command=cfg.agy_command,
                            timeout_sec=eff_timeout,
                        )
                except RunCancelledError:
                    report.stopped = True
                    report.elapsed_sec = time.monotonic() - t0
                    log_event(logger, 20, "swarm_stopped: cancelled during agy execution", event="swarm_stopped")
                    return report

                if rc != 0:
                    snippet = (stderr or "").strip()[:300]
                    raise RuntimeError(f"`{cfg.agy_command}` exited with code {rc}: {snippet or 'no stderr'}")

                if not output_json.exists():
                    raise RuntimeError(
                        f"`{cfg.agy_command}` finished cleanly but did not write expected JSON to {output_json}."
                    )

            try:
                raw_data = json.loads(output_json.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Invalid JSON in {output_json}: {exc}") from exc

            raw_items = raw_data.get("drafts") if isinstance(raw_data, dict) else raw_data
            report.raw_count = len(raw_items) if isinstance(raw_items, list) else 0

            valid_candidates, drop_reasons = validate_outreach_payload(
                raw_data,
                word_count_range=cfg.word_count_range,
                allowed_languages=cfg.languages,
            )
            valid_candidates, seen_drops = filter_seen_companies(valid_candidates, seen_rows)
            report.skipped_seen = len(seen_drops)

            for reason in drop_reasons:
                logger.warning("Dropped outreach candidate: %s", reason)
            for dropped_cand, reason in seen_drops:
                drop_reasons.append(reason)
                log_event(
                    logger,
                    30,
                    f"Dropped duplicate company (seen ledger): {reason}",
                    event="swarm_draft_dropped_seen",
                    company=dropped_cand.company,
                    canonical_name=canonicalize_company_name(dropped_cand.company),
                    source_url=dropped_cand.source_url,
                )

            report.valid_count = len(valid_candidates)
            report.dropped_count = len(drop_reasons)
            report.drop_reasons = drop_reasons
            report.candidates = valid_candidates

            for cand in valid_candidates:
                cand.body = _personalize_greeting(cand.body, cand.recipient_contacts, cand.language)
                cand.body = _ensure_contact_signature(
                    cand.body,
                    name=cand_name,
                    email=cand_email,
                    phone=cand_phone,
                    signature_block=signature_block,
                    company=cand.company,
                )
                cand.word_count = _count_words(cand.body)
                for warn in cand.warnings:
                    logger.warning("%s: %s", cand.company, warn)

            log_event(
                logger,
                20,
                f"Validated {report.valid_count}/{report.raw_count} draft(s) ({report.dropped_count} dropped, {report.skipped_seen} seen)",
                event="swarm_validation",
                raw=report.raw_count,
                valid=report.valid_count,
                dropped=report.dropped_count,
                skipped_seen=report.skipped_seen,
            )

            if dry_run:
                cooldown_hits: dict[str, dict[str, Any]] = {}
                if db_path.exists() and valid_candidates:
                    # Strictly read-only cooldown check; never create or mutate jobs.db in dry-run.
                    with JobStorage(db_path).session() as storage:
                        for cand in valid_candidates:
                            hit = None
                            for addr in cand.all_recipients():
                                hit = storage.is_outreach_on_cooldown(
                                    company=cand.company,
                                    recipient_email=addr,
                                    lookback_days=eff_lookback,
                                )
                                if hit is not None:
                                    break
                            if hit is not None:
                                cooldown_hits[cand.recipient_email.lower()] = hit
                                report.skipped_cooldown += 1
                planned_atts: dict[str, list[str]] = {}
                for cand in valid_candidates:
                    labels: list[str] = []
                    if eff_attach_cv:
                        cv_p = att_cfg.resolve_cv_path(cand.language, override=cv_file_override)
                        if cv_p is None:
                            labels.append("CV [MISSING]")
                        else:
                            tag = "" if cv_p.is_file() else " [MISSING]"
                            labels.append(f"CV: {cv_p}{tag}")
                    if eff_attach_letter:
                        l_name = build_letter_filename(cand.company, cand.target_role, language=cand.language, ext=".docx")
                        llm_prov = self.agentic_config.llm.provider or "ragarenn"
                        labels.append(f"Letter (MotivationLetterAgent via {llm_prov}): {letter_out_dir / l_name}")
                    planned_atts[cand.recipient_email.lower()] = labels
                _print_dry_run_drafts(valid_candidates, cooldown_hits, planned_attachments=planned_atts)
                report.elapsed_sec = time.monotonic() - t0
                log_event(
                    logger,
                    20,
                    f"Swarm dry-run complete: valid={report.valid_count} | skipped={report.skipped_cooldown} | dropped={report.dropped_count} | elapsed={_fmt_duration(report.elapsed_sec)}",
                    event="swarm_complete",
                    dry_run=True,
                    valid=report.valid_count,
                    dropped=report.dropped_count,
                    skipped_cooldown=report.skipped_cooldown,
                    elapsed_sec=round(report.elapsed_sec, 2),
                )
                return report

            if not valid_candidates:
                report.elapsed_sec = time.monotonic() - t0
                log_event(
                    logger,
                    20,
                    f"Swarm complete: no valid candidates to save (dropped={report.dropped_count}, elapsed={_fmt_duration(report.elapsed_sec)})",
                    event="swarm_complete",
                    saved=0,
                    dropped=report.dropped_count,
                    elapsed_sec=round(report.elapsed_sec, 2),
                )
                return report

            assert provider is not None
            shared_llm_provider: Optional[BaseLLMProvider] = None
            target_total = min(len(valid_candidates), eff_limit)

            with JobStorage(db_path).session() as storage:
                for cand_idx, cand in enumerate(valid_candidates, start=1):
                    if report.saved >= eff_limit:
                        break
                    step_tag = f"[{cand_idx}/{target_total}]"
                    try:
                        check_stop("swarm outreach")
                    except RunCancelledError:
                        report.stopped = True
                        break

                    recipients = cand.all_recipients()
                    hit = None
                    for addr in recipients:
                        hit = storage.is_outreach_on_cooldown(
                            company=cand.company,
                            recipient_email=addr,
                            lookback_days=eff_lookback,
                        )
                        if hit is not None:
                            break
                    if hit is not None:
                        report.skipped_cooldown += 1
                        storage.record_seen_company(
                            company=cand.company,
                            source_url=cand.source_url,
                            recipient_emails=recipients,
                            target_role=cand.target_role,
                            status="skipped",
                        )
                        log_event(
                            logger,
                            20,
                            f"{step_tag} Skipped {cand.company} ({', '.join(recipients)}) — cooldown matched {hit['match_on']} ({hit['drafted_at'][:10]})",
                            event="swarm_draft_skipped_cooldown",
                            company=cand.company,
                            recipient_email=cand.recipient_email,
                            recipient_emails=recipients,
                            match_on=hit["match_on"],
                            previous_drafted_at=hit["drafted_at"],
                        )
                        continue

                    attachments: list[Path] = []
                    if eff_attach_cv:
                        cv_path = self._resolve_existing_cv_for_language(cand.language, cv_file_override=cv_file_override)
                        if cv_path is None:
                            report.failed += 1
                            err_msg = f"{cand.company} ({cand.recipient_email}): CV file not found for language '{cand.language}'."
                            report.errors.append(err_msg)
                            logger.error("%s Failed to prepare attachments for %s", step_tag, err_msg)
                            continue
                        attachments.append(cv_path)
                    if eff_attach_letter:
                        try:
                            llm_label = self.agentic_config.llm.provider or "ragarenn"
                            logger.info(
                                "%s Generating motivation letter (%s) for %s via %s...",
                                step_tag,
                                cand.language,
                                cand.company,
                                llm_label,
                            )
                            if self._letter_generator is _DEFAULT_LETTER_GENERATOR:
                                if shared_llm_provider is None:
                                    shared_llm_provider = create_provider_with_fallback(self.agentic_config.llm)
                                letter_path = _DEFAULT_LETTER_GENERATOR(
                                    cand,
                                    app_config=self.app_config,
                                    agentic_config=self.agentic_config,
                                    output_dir=letter_out_dir,
                                    llm_provider=shared_llm_provider,
                                )
                            else:
                                letter_path = self._letter_generator(
                                    cand,
                                    app_config=self.app_config,
                                    agentic_config=self.agentic_config,
                                    output_dir=letter_out_dir,
                                )
                            attachments.append(letter_path)
                        except RunCancelledError:
                            report.stopped = True
                            break
                        except Exception as exc:
                            report.failed += 1
                            err_msg = f"{cand.company} ({cand.recipient_email}): motivation letter generation failed: {exc}"
                            report.errors.append(err_msg)
                            logger.error("%s Failed to generate motivation letter for %s", step_tag, err_msg)
                            continue

                    email_draft = EmailDraft(
                        to=recipients[0],
                        to_addresses=recipients[1:],
                        subject=cand.subject,
                        body=cand.body,
                        from_address=account_cfg.address,
                        language=cand.language,
                        company=cand.company,
                        target_role=cand.target_role,
                        source_url=cand.source_url,
                        hook=cand.hook,
                        attachments=attachments,
                    )
                    try:
                        draft_ref = provider.save_draft(email_draft)
                    except RunCancelledError:
                        report.stopped = True
                        break
                    except (DraftProviderError, Exception) as exc:
                        report.failed += 1
                        err_msg = f"{cand.company} ({', '.join(recipients)}): {exc}"
                        report.errors.append(err_msg)
                        logger.error("%s Failed to save draft for %s", step_tag, err_msg)
                        continue

                    for addr in recipients:
                        storage.record_outreach_draft(
                            company=cand.company,
                            recipient_email=addr,
                            target_role=cand.target_role,
                            source_url=cand.source_url,
                            hook=cand.hook,
                            subject=cand.subject,
                            body=cand.body,
                            language=cand.language,
                            provider=provider_name,
                            account_alias=account_cfg.alias,
                            draft_ref=draft_ref,
                            word_count=cand.word_count,
                        )
                    storage.record_seen_company(
                        company=cand.company,
                        source_url=cand.source_url,
                        recipient_emails=recipients,
                        target_role=cand.target_role,
                        status="drafted",
                    )
                    report.saved += 1
                    report.draft_refs.append(draft_ref)
                    att_summary = ", ".join(p.name for p in attachments) if attachments else "none"
                    rec_summary = ", ".join(recipients)
                    log_event(
                        logger,
                        20,
                        f"{step_tag} Saved draft -> {provider_name} ({cand.company} <{rec_summary}>) | attachments: {att_summary}",
                        event="swarm_draft_saved",
                        company=cand.company,
                        recipient_email=recipients[0],
                        recipient_emails=recipients,
                        provider=provider_name,
                        account=account_cfg.alias,
                        draft_ref=draft_ref,
                        word_count=cand.word_count,
                        attachments=[p.name for p in attachments],
                    )

            report.elapsed_sec = time.monotonic() - t0
            log_event(
                logger,
                20,
                f"Swarm complete: saved={report.saved} | skipped={report.skipped_cooldown} | dropped={report.dropped_count} | failed={report.failed} | elapsed={_fmt_duration(report.elapsed_sec)}",
                event="swarm_complete",
                saved=report.saved,
                skipped_cooldown=report.skipped_cooldown,
                dropped=report.dropped_count,
                failed=report.failed,
                stopped=report.stopped,
                provider=provider_name,
                account=account_cfg.alias,
                elapsed_sec=round(report.elapsed_sec, 2),
            )
            return report
