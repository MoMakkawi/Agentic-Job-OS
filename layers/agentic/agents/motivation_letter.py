"""Multi-step agent for strictly grounded, one-page A4 Word motivation letters."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional

from layers.agentic.agents.base import BaseAgent
from layers.agentic.config import MotivationLetterConfig
from layers.agentic.grounding import verify_letter_draft
from layers.agentic.models import (
    AgentArtifactResult,
    AgentContext,
    AgentTaskType,
    GroundingReport,
    LayoutMetrics,
    LetterDraft,
    LetterPlan,
)
from layers.agentic.providers.base import BaseLLMProvider, LLMResponse
from layers.agentic.renderers.filenames import build_letter_filename
from layers.agentic.renderers.word_letter import WordLetterRenderer
from shared.control import check_stop
from shared.logging import get_logger

logger = get_logger("agentic")


def _lang_label(code: str) -> str:
    return "French" if (code or "").lower() == "fr" else "English"


def _clean_str(val: Any) -> str:
    return str(val or "").strip()


def _clean_paragraphs(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if isinstance(raw, str) and raw.strip():
        return [p.strip() for p in raw.split("\n\n") if p.strip()]
    return []


def _format_eval_context(ctx: AgentContext) -> str:
    ev = ctx.evaluation or {}
    if not ev:
        return "(No prior scoring record available.)"
    lines: list[str] = []
    if ev.get("final_score") is not None:
        lines.append(f"- Score: {ev.get('final_score')}/100 (Tier {ev.get('tier') or '-'}, {ev.get('recommendation') or ''})")
    strengths = ev.get("strengths") or []
    if strengths:
        lines.append("- Key strengths: " + "; ".join(str(x) for x in strengths[:5]))
    gaps = ev.get("gaps") or []
    if gaps:
        lines.append("- Gaps to be honest about (never invent these): " + "; ".join(str(x) for x in gaps[:4]))
    missing = ev.get("missing_keywords") or []
    if missing:
        lines.append("- Missing keywords (do NOT claim them): " + ", ".join(str(x) for x in missing[:6]))
    return "\n".join(lines) if lines else "(No prior scoring record available.)"


def _format_company_context(ctx: AgentContext) -> str:
    ev = ctx.evaluation or {}
    overview = _clean_str(ctx.company_overview or ev.get("company_overview"))
    rationale = _clean_str(ctx.alignment_rationale or ev.get("alignment_rationale"))
    hook = _clean_str(ctx.outreach_hook or ev.get("hook"))
    if not overview and not rationale:
        return ""
    lines = ["Company Intelligence & Alignment Context (use directly; do not guess from a one-line hook):"]
    if overview:
        lines.append(f"- Company overview: {overview}")
    if rationale:
        lines.append(f"- Alignment rationale: {rationale}")
    if hook:
        lines.append(f"- Verified company signal: {hook}")
    return "\n".join(lines)


def _parse_plan(data: dict[str, Any], job_title: str, lang: str) -> LetterPlan:
    priorities = [str(x).strip() for x in (data.get("role_priorities") or []) if str(x or "").strip()][:4]
    evidence: list[dict[str, str]] = []
    for item in data.get("selected_evidence") or []:
        if isinstance(item, dict):
            cv_fact = _clean_str(item.get("cv_fact"))
            relevance = _clean_str(item.get("relevance"))
            if cv_fact:
                evidence.append({"cv_fact": cv_fact, "relevance": relevance})
    default_subj = f"Candidature – {job_title}" if lang == "fr" else f"Application for {job_title}"
    return LetterPlan(
        role_priorities=priorities,
        selected_evidence=evidence[:3],
        positioning_angle=_clean_str(data.get("positioning_angle")),
        subject_suggestion=_clean_str(data.get("subject_suggestion")) or default_subj,
    )


def _parse_draft(data: dict[str, Any], fallback_subject: str, lang: str) -> LetterDraft:
    default_sal = "Madame, Monsieur," if lang == "fr" else "Dear Hiring Team,"
    default_sign = "Cordialement," if lang == "fr" else "Best regards,"
    body_paras = _clean_paragraphs(data.get("body_paragraphs"))
    return LetterDraft(
        subject=_clean_str(data.get("subject")) or fallback_subject,
        salutation=_clean_str(data.get("salutation")) or default_sal,
        opening=_clean_str(data.get("opening")),
        body_paragraphs=body_paras,
        closing=_clean_str(data.get("closing")),
        sign_off=_clean_str(data.get("sign_off")) or default_sign,
    )


def _system_guardrail(lang: str) -> str:
    label = _lang_label(lang)
    return (
        f"You are an expert career strategist writing strictly in {label}. "
        "ABSOLUTE GROUNDING RULE: Never invent, exaggerate, extrapolate, or assume ANY skill, "
        "tool, certification, degree, spoken language, employer, job title, project, or numeric metric "
        "that is not explicitly present in the candidate's CV or profile. "
        "If a job requirement is absent from the CV, do NOT claim to have it. "
        "Never use markdown formatting (**bold**, ## headings, code fences) or bracket placeholders. "
        "Always respond with ONE valid JSON object only."
    )


class MotivationLetterAgent(BaseAgent):
    """Plan -> Draft -> Verify/Critic/Revise -> Render one-page A4 Word motivation letter."""

    task_type = AgentTaskType.MOTIVATION_LETTER

    def __init__(
        self,
        provider: BaseLLMProvider,
        cfg: Optional[MotivationLetterConfig] = None,
        renderer: Optional[WordLetterRenderer] = None,
    ) -> None:
        self.provider = provider
        self.cfg = cfg or MotivationLetterConfig()
        self.renderer = renderer or WordLetterRenderer(self.cfg.styling)

    def _plan(self, ctx: AgentContext) -> tuple[LetterPlan, LLMResponse]:
        lang_label = _lang_label(ctx.target_language)
        company_ctx = _format_company_context(ctx)
        company_ctx_block = f"\n{company_ctx}\n" if company_ctx else ""
        company_ctx_note = (
            "\nGround `role_priorities`, `selected_evidence`, and `positioning_angle` directly in the "
            "`Company overview` and `Alignment rationale` above instead of guessing from a one-line hook."
            if company_ctx
            else ""
        )
        prompt = f"""Analyze the job offer and candidate CV to plan a crisp, one-page motivation letter in {lang_label}.

Job Offer:
- Title: {ctx.job.title}
- Company: {ctx.job.company}
- Location: {ctx.job.location}
- Contract: {ctx.job.contract_type}
- Description:
\"\"\"
{(ctx.job.description or '')[:7000]}
\"\"\"
{company_ctx_block}
Prior Scoring Insights:
{_format_eval_context(ctx)}

Candidate CV ({lang_label}):
\"\"\"
{ctx.cv_text[:8000]}
\"\"\"

Return a JSON object with this exact schema:
{{
  "role_priorities": ["priority 1", "priority 2", "priority 3"],
  "selected_evidence": [
    {{"cv_fact": "exact concrete project/achievement from CV", "relevance": "how it maps to the role"}},
    {{"cv_fact": "exact concrete project/achievement from CV", "relevance": "how it maps to the role"}}
  ],
  "positioning_angle": "1 sentence explaining why this candidate fits this company/role",
  "subject_suggestion": "concise letter subject line in {lang_label}"
}}
Select 2 to 3 concrete CV facts only. Copy any numbers exactly as written in the CV.{company_ctx_note}"""
        data, resp = self.provider.generate_json(
            prompt,
            system_prompt=_system_guardrail(ctx.target_language),
            temperature=0.1,
        )
        plan = _parse_plan(data, ctx.job.title, ctx.target_language)
        return plan, resp

    def _draft(self, ctx: AgentContext, plan: LetterPlan) -> tuple[LetterDraft, LLMResponse]:
        lang_label = _lang_label(ctx.target_language)
        evidence_lines = "\n".join(
            f"- {item['cv_fact']} -> {item['relevance']}" for item in plan.selected_evidence
        ) or "- Use only verified facts from the CV."
        priorities_text = ", ".join(plan.role_priorities) or ctx.job.title
        company_ctx = _format_company_context(ctx)
        company_ctx_block = f"\n{company_ctx}\n" if company_ctx else ""
        company_ctx_rule = (
            "\n- Explicitly ground your tailoring in the `Company overview` and `Alignment rationale` provided above: "
            "reference what the company builds/focuses on and connect those priorities directly to the candidate's real CV experience."
            if company_ctx
            else ""
        )
        recipient_name = _clean_str(ctx.recipient_name)
        if ctx.target_language == "fr":
            salutation_hint = (
                f"'Bonjour {recipient_name},' (or 'Madame, Monsieur,' if formal fits better)"
                if recipient_name
                else "'Madame, Monsieur,'"
            )
        else:
            salutation_hint = (
                f"'Dear {recipient_name},' — NEVER French, even if the company is in France"
                if recipient_name
                else "'Dear Hiring Team,' (or 'Dear " + ctx.job.company + " Hiring Team,') — NEVER French, even if the company is in France"
            )

        prompt = f"""Write a concise, tailored, natural-sounding motivation letter in **{lang_label}** that fits comfortably on **one A4 page**.

Strict requirements:
- Language: 100% **{lang_label}**.
- Total body length (opening + body_paragraphs + closing): strictly **{self.cfg.target_min_words} to {self.cfg.target_max_words} words** (hard max: {self.cfg.hard_max_words}).
- Structure:
  - `subject`: crisp, concise subject line (under 85 characters).
  - `salutation`: {salutation_hint}.
  - `opening`: 2 crisp sentences expressing interest in the specific role at {ctx.job.company} (mention {ctx.job.company} explicitly; avoid clichés).
  - `body_paragraphs`: EXACTLY {self.cfg.max_body_paragraphs} concise, scannable paragraphs (3–4 sentences, ~65–85 words each — NO dense walls of text) mapping the selected CV evidence directly to the role priorities.
  - `closing`: 2 crisp sentences inviting discussion and thanking the reader.
  - `sign_off`: {"'Cordialement,' or 'Bien cordialement,'" if ctx.target_language == "fr" else "'Best regards,' or 'Sincerely,' — NEVER French"} (do NOT repeat the candidate's name).{company_ctx_rule}
- Copy any numeric metrics EXACTLY as written in the CV. Do NOT invent or round metrics.
- Idiomatic business tone: if writing in French, use natural French phrasing (e.g., "division" or "branche" instead of "la business group").
- Plain prose only: no markdown (`**`, `##`), no bullet lists, no bracket placeholders like `[Your Name]`.

Role: {ctx.job.title} at {ctx.job.company} ({ctx.job.location}, {ctx.job.contract_type})
Role priorities: {priorities_text}
Positioning angle: {plan.positioning_angle}
Suggested subject: {plan.subject_suggestion}
{company_ctx_block}
Selected CV Evidence to highlight:
{evidence_lines}

Candidate CV:
\"\"\"
{ctx.cv_text[:8000]}
\"\"\"

Return a JSON object with this exact schema:
{{
  "subject": "...",
  "salutation": "...",
  "opening": "...",
  "body_paragraphs": ["paragraph 1", "paragraph 2"],
  "closing": "...",
  "sign_off": "..."
}}"""
        data, resp = self.provider.generate_json(
            prompt,
            system_prompt=_system_guardrail(ctx.target_language),
            temperature=self.provider.temperature,
        )
        draft = _parse_draft(data, plan.subject_suggestion, ctx.target_language)
        return draft, resp

    def _critic(self, ctx: AgentContext, draft: LetterDraft) -> tuple[bool, list[str], LLMResponse]:
        lang_label = _lang_label(ctx.target_language)
        company_ctx = _format_company_context(ctx)
        company_ctx_block = f"\n{company_ctx}\n" if company_ctx else ""
        prompt = f"""Review the motivation letter draft strictly against the candidate CV and job description.

Check for:
1. Any skill, tool, degree, language, employer, or metric NOT explicitly supported by the CV.
2. Generic filler or weak tailoring to {ctx.job.company} — {ctx.job.title}.
3. Tone, clarity, natural {lang_label} phrasing.
4. Conciseness for a single A4 page (current word count: {draft.word_count()}, target {self.cfg.target_min_words}-{self.cfg.target_max_words}).

Candidate CV:
\"\"\"
{ctx.cv_text[:7000]}
\"\"\"

Job Description:
\"\"\"
{(ctx.job.description or '')[:4000]}
\"\"\"
{company_ctx_block}
Draft to review:
\"\"\"
{draft.to_plain_text()}
\"\"\"

Return a JSON object with this exact schema:
{{
  "approved": true,
  "issues": ["specific actionable fix if needed"]
}}
Only set `approved` to false if there is a concrete factual grounding issue, severe tailoring gap, or clear awkwardness."""
        data, resp = self.provider.generate_json(
            prompt,
            system_prompt=_system_guardrail(ctx.target_language),
            temperature=0.0,
        )
        approved = bool(data.get("approved", True))
        issues = [str(x).strip() for x in (data.get("issues") or []) if str(x or "").strip()][:5]
        return approved, issues, resp

    def _revise(
        self,
        ctx: AgentContext,
        draft: LetterDraft,
        issues: list[str],
    ) -> tuple[LetterDraft, LLMResponse]:
        lang_label = _lang_label(ctx.target_language)
        issue_lines = "\n".join(f"- {iss}" for iss in issues)
        company_ctx = _format_company_context(ctx)
        company_ctx_block = f"\n{company_ctx}\n" if company_ctx else ""
        prompt = f"""Revise this {lang_label} motivation letter to fix EVERY issue listed below while keeping every claim 100% grounded in the candidate CV.

Issues to fix:
{issue_lines}

Requirements:
- Language: 100% **{lang_label}**.
- Total body word count: strictly **{self.cfg.target_min_words} to {self.cfg.target_max_words} words** (hard max: {self.cfg.hard_max_words}) so it fits comfortably on ONE A4 page.
- Plain prose only (no markdown, no placeholders).
- Keep exact CV metrics; remove any unsupported number or claim.
- Explicitly mention **{ctx.job.company}**.
- `body_paragraphs`: max {self.cfg.max_body_paragraphs} concise, scannable paragraphs (3–4 sentences, ~65–85 words each).
- If writing in French, use natural idiomatic business French (avoid anglicisms like "la business group").
{company_ctx_block}
Candidate CV:
\"\"\"
{ctx.cv_text[:7500]}
\"\"\"

Previous draft:
{json.dumps({
    "subject": draft.subject,
    "salutation": draft.salutation,
    "opening": draft.opening,
    "body_paragraphs": draft.body_paragraphs,
    "closing": draft.closing,
    "sign_off": draft.sign_off,
}, ensure_ascii=False, indent=2)}

Return ONLY the revised JSON object with keys: subject, salutation, opening, body_paragraphs, closing, sign_off."""
        data, resp = self.provider.generate_json(
            prompt,
            system_prompt=_system_guardrail(ctx.target_language),
            temperature=0.2,
        )
        revised = _parse_draft(data, draft.subject, ctx.target_language)
        return revised, resp

    def run(
        self,
        ctx: AgentContext,
        *,
        output_dir: Optional[str | Path] = None,
        render: bool = True,
        stop_event: Optional[threading.Event] = None,
    ) -> AgentArtifactResult:
        t0 = time.perf_counter()
        total_in = 0
        total_out = 0
        revisions = 0
        used_provider = self.provider.name
        used_model = self.provider.model
        fallback_from = ""

        def _track(resp: LLMResponse) -> None:
            nonlocal total_in, total_out, used_provider, used_model, fallback_from
            total_in += resp.input_tokens
            total_out += resp.output_tokens
            if resp.provider:
                used_provider = resp.provider
            if resp.model:
                used_model = resp.model
            if resp.fallback_from:
                fallback_from = resp.fallback_from

        # 1. Plan
        check_stop("motivation_letter.plan", stop_event)
        plan, resp = self._plan(ctx)
        _track(resp)

        # 2. Draft
        check_stop("motivation_letter.draft", stop_event)
        draft, resp = self._draft(ctx, plan)
        _track(resp)

        # 3. Deterministic verify + optional critic + bounded revision loop
        layout: LayoutMetrics = self.renderer.measure(draft, ctx.contact)
        report: GroundingReport = verify_letter_draft(draft, ctx, self.cfg, layout)
        critic_done = False

        for _ in range(self.cfg.max_revisions):
            check_stop("motivation_letter.verify", stop_event)
            if report.violations:
                issues = list(report.violations)
                check_stop("motivation_letter.revise", stop_event)
                cand, resp = self._revise(ctx, draft, issues)
                _track(resp)
                cand_layout = self.renderer.measure(cand, ctx.contact)
                cand_report = verify_letter_draft(cand, ctx, self.cfg, cand_layout)
                revisions += 1
                if len(cand_report.violations) <= len(report.violations):
                    draft, layout, report = cand, cand_layout, cand_report
                continue

            if self.cfg.critic_enabled and not critic_done:
                critic_done = True
                check_stop("motivation_letter.critic", stop_event)
                approved, critic_issues, resp = self._critic(ctx, draft)
                _track(resp)
                if not approved and critic_issues:
                    check_stop("motivation_letter.critic_revise", stop_event)
                    cand, resp = self._revise(ctx, draft, critic_issues)
                    _track(resp)
                    cand_layout = self.renderer.measure(cand, ctx.contact)
                    cand_report = verify_letter_draft(cand, ctx, self.cfg, cand_layout)
                    revisions += 1
                    # Keep critic revision only if it introduces no new hard violations.
                    if cand_report.is_valid:
                        draft, layout, report = cand, cand_layout, cand_report
                    continue
            break

        warnings = list(report.warnings) + [f"UNRESOLVED: {v}" for v in report.violations]

        # 4. Render single-page A4 Word (.docx)
        out_path: Optional[Path] = None
        if render:
            check_stop("motivation_letter.render", stop_event)
            target_dir = Path(output_dir or self.cfg.output_dir)
            filename = build_letter_filename(
                ctx.job.company,
                ctx.job.title,
                language=ctx.target_language,
            )
            out_path, layout = self.renderer.render(
                draft,
                ctx.contact,
                ctx.job,
                target_dir / filename,
                target_language=ctx.target_language,
                layout=layout,
            )

        elapsed = round(time.perf_counter() - t0, 2)
        meta: dict[str, Any] = {
            "subject": draft.subject,
            "height_ratio": layout.height_ratio,
            "fits_one_page": layout.fits_one_page,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "plan_priorities": plan.role_priorities,
            "ungrounded_numbers": report.ungrounded_numbers,
        }
        if fallback_from:
            meta["fallback_from"] = fallback_from

        return AgentArtifactResult(
            task_type=self.task_type,
            job_url=ctx.job.url,
            job_id=ctx.job.job_id,
            company=ctx.job.company,
            title=ctx.job.title,
            language=ctx.target_language,
            output_path=out_path,
            provider=used_provider,
            model=used_model,
            word_count=draft.word_count(),
            estimated_pages=layout.estimated_pages,
            typography_tier=layout.tier_name,
            revisions=revisions,
            grounding_warnings=warnings,
            metadata=meta,
            elapsed_sec=elapsed,
        )
