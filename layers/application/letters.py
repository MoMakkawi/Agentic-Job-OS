"""Layer 3 — Tailored motivation letter drafting strictly grounded in the candidate CV."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from shared.llm import call_llm, resolve_llm_provider
from shared.models import JobOffer, SearchConfig
from shared.text import fold_accents

_WINDOWS_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def _sanitize_slug(value: str, max_len: int = 40) -> str:
    ascii_ish = fold_accents(value or "")
    cleaned = _WINDOWS_ILLEGAL_RE.sub("_", ascii_ish)
    cleaned = re.sub(r"[\s\-–—/]+", "_", cleaned)
    cleaned = re.sub(r"[^A-Za-z0-9_]", "", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_.")
    if not cleaned:
        cleaned = "unknown"
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"{cleaned}_role"
    return cleaned[:max_len].strip("_.") or "unknown"


def sanitize_filename(
    company: str,
    title: str,
    date_str: Optional[str] = None,
    max_total_len: int = 120,
) -> str:
    """Return a Windows-safe filename: YYYY-MM-DD_<company>_<title>.md."""
    day = (date_str or datetime.now().strftime("%Y-%m-%d")).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
        day = datetime.now().strftime("%Y-%m-%d")

    comp_slug = _sanitize_slug(company, max_len=36)
    title_slug = _sanitize_slug(title, max_len=60)
    filename = f"{day}_{comp_slug}_{title_slug}.md"

    if len(filename) > max_total_len:
        excess = len(filename) - max_total_len
        title_slug = title_slug[: max(10, len(title_slug) - excess)].strip("_.")
        filename = f"{day}_{comp_slug}_{title_slug}.md"

    stem = filename[:-3].rstrip(". ")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"{stem}_file"
    return f"{stem}.md"


def build_letter_prompt(job: JobOffer, cv_text: str, target_language: str) -> tuple[str, str]:
    lang_label = "French" if target_language == "fr" else "English"
    system_prompt = (
        f"You are an expert career writer drafting a tailored motivation letter strictly in {lang_label}. "
        "CRITICAL TRUTH RULE: Do NOT invent, exaggerate, extrapolate, or assume ANY skills, tools, "
        "programming languages, spoken languages, degrees, certifications, employers, job titles, "
        "or quantitative metrics that are not explicitly written in the candidate's CV."
    )
    user_prompt = f"""Write a tailored, concise motivation letter in **{lang_label}** for the role below.

Requirements:
1. Language: Write 100% in **{lang_label}** (matching the job description).
2. Length: **250 to 350 words** (strictly concise).
3. Structure: Clean professional motivation letter (greeting, brief opening, 2 concise body paragraphs, short closing & sign-off). Use placeholders like `[Your Name]` only if the candidate's name/contact info is absent from the CV.
4. Grounded evidence: Explicitly map **2 to 3 concrete achievements or projects from the CV** directly to requirements mentioned in the job description.
5. **Strict honesty rule:** Do NOT invent, exaggerate, or assume any skills, tools, languages, or metrics not explicitly present in the CV. If a job requirement is missing from the CV, do not claim to have it.

Candidate CV:
\"\"\"
{cv_text[:10000]}
\"\"\"

Job Offer:
- Title: {job.title}
- Company: {job.company}
- Location: {job.location}
- Contract type: {job.contract_type}
- Description:
\"\"\"
{job.description[:10000]}
\"\"\"

Output only the motivation letter in clean Markdown (no meta-commentary or word-count notes)."""
    return system_prompt, user_prompt


def _count_words(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text or "", flags=re.UNICODE))


def generate_motivation_letter(
    job: JobOffer,
    cv_text: str,
    config: SearchConfig,
    letters_dir: Optional[str | Path] = None,
) -> tuple[str, Path]:
    """Generate and save a tailored 250-350 word motivation letter grounded strictly in the CV."""
    provider = resolve_llm_provider(config)
    if provider == "heuristic":
        raise RuntimeError(
            "Cannot generate motivation letters without an LLM provider. "
            "Copy .env.example to .env and configure GEMINI_API_KEY, OPENAI_API_KEY, "
            "ANTHROPIC_API_KEY, or OLLAMA_HOST, then re-run with `python main.py draft`."
        )

    target_lang = "fr" if (job.language or "").lower() == "fr" else "en"
    system_prompt, user_prompt = build_letter_prompt(job, cv_text, target_lang)
    letter_text = call_llm(user_prompt, config, system_prompt=system_prompt, json_mode=False).strip()

    wc = _count_words(letter_text)
    if wc < 220 or wc > 380:
        adjust_prompt = (
            f"{user_prompt}\n\n"
            f"IMPORTANT: Your previous draft was {wc} words. Rewrite it to be strictly between "
            "260 and 340 words while keeping every factual claim 100% grounded in the CV.\n\n"
            f"Previous draft:\n\"\"\"\n{letter_text}\n\"\"\""
        )
        letter_text = call_llm(adjust_prompt, config, system_prompt=system_prompt, json_mode=False).strip()

    out_dir = Path(letters_dir or config.storage.letters_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = sanitize_filename(job.company, job.title)
    out_path = out_dir / filename
    out_path.write_text(letter_text + "\n", encoding="utf-8")
    return letter_text, out_path
