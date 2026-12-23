"""CV parsing, Stage 3 job scoring, Stage 4 tailored motivation letter generation."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from pypdf import PdfReader

from core.geo import fold_accents
from core.models import JobOffer, SearchConfig

_WINDOWS_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "our", "you",
    "are", "will", "have", "has", "been", "their", "they", "about", "into",
    "across", "within", "through", "les", "des", "une", "dans", "pour", "avec",
    "sur", "par", "plus", "vous", "nous", "votre", "notre", "est", "sont",
    "aux", "qui", "que", "mais", "chez", "poste", "role", "team", "work",
    "company", "entreprise", "équipe", "equipe", "experience", "expérience",
    "skills", "compétences", "competences", "job", "mission", "missions",
    "profil", "recherchons", "candidate", "candidature", "contract", "contrat",
    "location", "france", "paris", "lyon", "remote",
}

_SENIOR_PATTERNS = re.compile(
    r"\b(senior|lead|principal|staff|head of|director|vp|directeur|directrice|responsable confirme|confirmé|"
    r"[5-9]\+?\s*(?:years|ans)|10\+?\s*(?:years|ans))\b",
    re.IGNORECASE,
)

_JUNIOR_PATTERNS = re.compile(
    r"\b(junior|graduate|entry[- ]level|young graduate|débutant|debutant|jeune diplômé|jeune diplome|"
    r"0[-–to à]2\s*(?:years|ans)|1[-–to à]3\s*(?:years|ans)|first experience|première expérience)\b",
    re.IGNORECASE,
)


def load_cv(cv_path: str | Path) -> str:
    """Load CV text from a .pdf, .md, or .txt file."""
    path = Path(cv_path)
    if not path.exists():
        raise FileNotFoundError(
            f"CV file not found at '{path}'. "
            "Place your CV at ./cv/my_cv.pdf or ./cv/my_cv.md (or update cv_path in config.yaml)."
        )

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        reader = PdfReader(str(path))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n\n".join(p for p in pages if p).strip()
    elif suffix in (".md", ".txt"):
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    else:
        raise ValueError(f"Unsupported CV format '{suffix}'. Use .pdf, .md, or .txt.")

    if not text:
        raise ValueError(f"CV file '{path}' appears empty or contains no extractable text.")
    return text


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

    # Guard against Windows trailing dots/spaces or reserved stems.
    stem = filename[:-3].rstrip(". ")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"{stem}_file"
    return f"{stem}.md"


def resolve_llm_provider(config: SearchConfig) -> str:
    """Resolve active LLM provider from env/config: gemini | openai | anthropic | ollama | heuristic."""
    requested = (os.getenv("LLM_PROVIDER") or config.llm.provider or "auto").strip().lower()
    if requested != "auto":
        return requested

    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "gemini"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    if os.getenv("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.getenv("OLLAMA_HOST"):
        return "ollama"
    return "heuristic"


_LLM_CLIENT_LOCK = threading.Lock()
_LLM_CLIENTS: dict[tuple[str, str], object] = {}


def _get_llm_client(provider: str, api_key: str) -> object:
    """Return a cached, reusable LLM SDK client per (provider, api_key)."""
    key = (provider, api_key)
    with _LLM_CLIENT_LOCK:
        cached = _LLM_CLIENTS.get(key)
        if cached is not None:
            return cached
        if provider == "gemini":
            from google import genai

            client = genai.Client(api_key=api_key)
        elif provider == "openai":
            from openai import OpenAI

            client = OpenAI(api_key=api_key)
        elif provider == "anthropic":
            import anthropic

            client = anthropic.Anthropic(api_key=api_key)
        else:
            raise RuntimeError(f"Unsupported cached client provider: {provider}")
        _LLM_CLIENTS[key] = client
        return client


def _is_retryable_llm_error(exc: Exception) -> bool:
    name = exc.__class__.__name__.lower()
    msg = str(exc).lower()
    if any(tok in name for tok in ("ratelimit", "timeout", "connection", "apiconnection", "serviceunavailable")):
        return True
    return any(tok in msg for tok in ("429", "rate limit", "quota", "temporarily unavailable", "503", "502", "timeout"))


def _call_llm(prompt: str, config: SearchConfig, system_prompt: str = "", json_mode: bool = False) -> str:
    provider = resolve_llm_provider(config)
    model_override = os.getenv("LLM_MODEL", "").strip()
    model = model_override or config.llm.models.get(provider, "")

    max_retries = 3
    for attempt in range(max_retries + 1):
        try:
            if provider == "gemini":
                api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
                if not api_key:
                    raise RuntimeError("GEMINI_API_KEY is not set.")
                from google.genai import types

                client = _get_llm_client("gemini", api_key)
                cfg_kwargs = {}
                if system_prompt:
                    cfg_kwargs["system_instruction"] = system_prompt
                if json_mode:
                    cfg_kwargs["response_mime_type"] = "application/json"
                resp = client.models.generate_content(  # type: ignore[attr-defined]
                    model=model or "gemini-2.5-flash",
                    contents=prompt,
                    config=types.GenerateContentConfig(**cfg_kwargs) if cfg_kwargs else None,
                )
                return (resp.text or "").strip()

            if provider == "openai":
                api_key = os.getenv("OPENAI_API_KEY")
                if not api_key:
                    raise RuntimeError("OPENAI_API_KEY is not set.")
                client = _get_llm_client("openai", api_key)
                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})
                kwargs = {"model": model or "gpt-4o-mini", "messages": messages, "temperature": 0.2}
                if json_mode:
                    kwargs["response_format"] = {"type": "json_object"}
                resp = client.chat.completions.create(**kwargs)  # type: ignore[attr-defined]
                return (resp.choices[0].message.content or "").strip()

            if provider == "anthropic":
                api_key = os.getenv("ANTHROPIC_API_KEY")
                if not api_key:
                    raise RuntimeError("ANTHROPIC_API_KEY is not set.")
                client = _get_llm_client("anthropic", api_key)
                resp = client.messages.create(  # type: ignore[attr-defined]
                    model=model or "claude-3-5-sonnet-latest",
                    max_tokens=1200,
                    system=system_prompt or "You are a precise career assistant.",
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.2,
                )
                return "".join(block.text for block in resp.content if getattr(block, "text", None)).strip()

            if provider == "ollama":
                import ollama

                messages = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})
                kwargs = {"model": model or "llama3.2", "messages": messages}
                if json_mode:
                    kwargs["format"] = "json"
                resp = ollama.chat(**kwargs)
                return (resp["message"]["content"] or "").strip()

            raise RuntimeError(
                "No LLM provider is configured. Copy .env.example to .env and set "
                "GEMINI_API_KEY, OPENAI_API_KEY, ANTHROPIC_API_KEY, or OLLAMA_HOST."
            )
        except Exception as exc:
            if attempt >= max_retries or not _is_retryable_llm_error(exc):
                raise
            time.sleep(min(8.0, 1.0 * (2 ** attempt)))
    raise RuntimeError("Unexpected LLM retry exit.")


def _extract_json_object(raw_text: str) -> dict:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


def _tokenize(text: str) -> set[str]:
    norm = fold_accents((text or "").lower())
    tokens = re.findall(r"[a-z0-9\+\#]{3,}", norm)
    return {t for t in tokens if t not in _STOPWORDS}


def heuristic_score_job(job: JobOffer, cv_text: str, config: SearchConfig) -> tuple[int, str]:
    """Deterministic fallback scorer when no LLM API key is configured."""
    title_low = (job.title or "").lower()
    desc_low = (job.description or "").lower()
    combined = f"{title_low}\n{desc_low}"
    contract_low = (job.contract_type or "").lower()
    location_low = (job.location or "").lower()

    score = 0
    strengths: list[str] = []
    gaps: list[str] = []

    # 1. Role / keyword match (0-35)
    matched_kw = [kw for kw in config.keywords if kw.lower() in combined]
    title_kw = [kw for kw in config.keywords if kw.lower() in title_low]
    if title_kw:
        score += 35
        strengths.append(f"title matches target role ({', '.join(title_kw[:2])})")
    elif matched_kw:
        score += min(26, 14 + 6 * len(matched_kw))
        strengths.append(f"description references {', '.join(matched_kw[:2])}")
    else:
        gaps.append("title/description lacks target role keywords")

    # 2. CV keyword overlap (0-30)
    cv_tokens = _tokenize(cv_text)
    job_tokens = _tokenize(combined)
    overlap = sorted(cv_tokens.intersection(job_tokens))
    if job_tokens:
        overlap_ratio = len(overlap) / max(1, min(len(cv_tokens), 60))
        cv_pts = int(round(min(30, overlap_ratio * 65)))
        score += cv_pts
        if overlap:
            strengths.append(f"CV overlaps on {len(overlap)} terms ({', '.join(overlap[:4])})")
        else:
            gaps.append("minimal direct term overlap with CV")

    # 3. Contract type match (0-15)
    if config.contract_types:
        contract_match = [ct for ct in config.contract_types if ct.lower() in contract_low or re.search(rf"\b{re.escape(ct.lower())}\b", desc_low[:600])]
        if contract_match:
            score += 15
            strengths.append(f"contract matches ({contract_match[0]})")
        elif contract_low:
            gaps.append(f"contract '{job.contract_type}' differs from {config.contract_types}")
        else:
            score += 5
            gaps.append("contract type not clearly listed")
    else:
        score += 10

    # 4. Location match (0-10)
    if config.locations:
        loc_match = [loc for loc in config.locations if loc.lower() in location_low or loc.lower() in desc_low[:400]]
        if loc_match:
            score += 10
            strengths.append(f"location fits ({loc_match[0]})")
        elif location_low:
            gaps.append(f"location '{job.location}' outside preferred list")
        else:
            score += 4
            gaps.append("location unspecified")
    else:
        score += 8

    # 5. Experience & language fit (0-10, penalty if clearly senior)
    if job.language and config.languages_accepted and job.language.lower() not in config.languages_accepted:
        gaps.append(f"language '{job.language}' not in accepted languages")
    else:
        score += 5

    if _JUNIOR_PATTERNS.search(combined):
        score += 5
        strengths.append("junior/graduate friendly")
    elif _SENIOR_PATTERNS.search(title_low) or _SENIOR_PATTERNS.search(desc_low[:1200]):
        score -= 15
        gaps.append("posting asks for senior/5+ years experience")
    else:
        score += 3

    final_score = max(0, min(100, int(score)))
    s_text = "; ".join(strengths[:3]) if strengths else "limited direct alignment detected"
    g_text = "; ".join(gaps[:3]) if gaps else "no major gaps flagged heuristically"
    reason = f"[Heuristic] Strengths: {s_text}. Gaps: {g_text}."
    return final_score, reason


def build_scoring_prompt(job: JobOffer, cv_text: str, config: SearchConfig) -> tuple[str, str]:
    system_prompt = (
        "You are an objective recruiting evaluator. Score how well a candidate's CV and "
        "search preferences match a job posting. Never invent candidate skills that are "
        "not explicitly present in the CV. Respond strictly with valid JSON."
    )
    user_prompt = f"""Evaluate this job offer against the candidate CV and search parameters.

Search Parameters:
- Target roles: {", ".join(config.keywords)}
- Contract types: {", ".join(config.contract_types)}
- Preferred locations: {", ".join(config.locations)}
- Experience levels: {", ".join(config.experience_levels)}
- Accepted languages: {", ".join(config.languages_accepted)}

Candidate CV:
\"\"\"
{cv_text[:8000]}
\"\"\"

Job Offer:
- Title: {job.title}
- Company: {job.company}
- Location: {job.location}
- Contract type: {job.contract_type}
- Language: {job.language}
- Posted date: {job.posted_date}
- Easy Apply: {job.easy_apply or "Unknown"}
- Years Required: {job.years_required or "Not specified"}
- Required Languages: {job.required_languages or "Not specified"}
- Language Levels: {job.language_levels or "Not specified"}
- Description:
\"\"\"
{job.description[:9000]}
\"\"\"

Return ONLY a JSON object with this exact schema:
{{
  "match_score": <integer from 0 to 100>,
  "match_reason": "<exactly 2 concise sentences summarizing key strengths and any gaps>"
}}"""
    return system_prompt, user_prompt


def score_job(job: JobOffer, cv_text: str, config: SearchConfig) -> tuple[int, str]:
    """Score a job offer (0-100) and return (score, 2-sentence match_reason)."""
    provider = resolve_llm_provider(config)
    if provider == "heuristic":
        return heuristic_score_job(job, cv_text, config)

    system_prompt, user_prompt = build_scoring_prompt(job, cv_text, config)
    raw = _call_llm(user_prompt, config, system_prompt=system_prompt, json_mode=True)
    parsed = _extract_json_object(raw)
    score = max(0, min(100, int(round(float(parsed.get("match_score", 0))))))
    reason = re.sub(r"\s+", " ", str(parsed.get("match_reason", ""))).strip()
    if not reason:
        _, reason = heuristic_score_job(job, cv_text, config)
    return score, reason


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
            "ANTHROPIC_API_KEY, or OLLAMA_HOST, then re-run with --generate-letters."
        )

    target_lang = "fr" if (job.language or "").lower() == "fr" else "en"
    system_prompt, user_prompt = build_letter_prompt(job, cv_text, target_lang)
    letter_text = _call_llm(user_prompt, config, system_prompt=system_prompt, json_mode=False).strip()

    wc = _count_words(letter_text)
    if wc < 220 or wc > 380:
        adjust_prompt = (
            f"{user_prompt}\n\n"
            f"IMPORTANT: Your previous draft was {wc} words. Rewrite it to be strictly between "
            "260 and 340 words while keeping every factual claim 100% grounded in the CV.\n\n"
            f"Previous draft:\n\"\"\"\n{letter_text}\n\"\"\""
        )
        letter_text = _call_llm(adjust_prompt, config, system_prompt=system_prompt, json_mode=False).strip()

    out_dir = Path(letters_dir or config.storage.letters_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = sanitize_filename(job.company, job.title)
    out_path = out_dir / filename
    out_path.write_text(letter_text + "\n", encoding="utf-8")
    return letter_text, out_path
