"""Candidate profile (cv_profile.yaml) — the reviewed, human-editable source of truth for scoring."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

from shared.text import sha1_of

# Numeric proficiency scale used everywhere in Layer 2.
LEVEL_SCALE: dict[str, int] = {
    "A1": 1,
    "A2": 2,
    "B1": 3,
    "B2": 4,
    "C1": 5,
    "C2": 6,
    "NATIVE": 7,
    "BILINGUAL": 6,
    "FLUENT": 5,
    "ADVANCED": 5,
    "PROFESSIONAL": 4,
    "INTERMEDIATE": 3,
    "MEDIUM": 3,
    "BASIC": 2,
    "BEGINNER": 1,
}
LEVEL_NAMES = {1: "A1", 2: "A2", 3: "B1", 4: "B2", 5: "C1", 6: "C2", 7: "Native"}


def level_to_int(level: Any) -> Optional[int]:
    if level is None:
        return None
    if isinstance(level, (int, float)):
        return int(level)
    key = str(level).strip().upper()
    if not key:
        return None
    if key in LEVEL_SCALE:
        return LEVEL_SCALE[key]
    for token in re.split(r"[\s/,()+-]+", key):
        if token in LEVEL_SCALE:
            return LEVEL_SCALE[token]
    return None


@dataclass
class CandidateProfile:
    name: str = ""
    headline: str = ""
    summary: str = ""
    total_years_experience: Optional[float] = None
    target_roles: list[str] = field(default_factory=list)
    languages: dict[str, str] = field(default_factory=dict)  # iso code -> level (CEFR / Native)
    work_modes_accepted: list[str] = field(default_factory=lambda: ["onsite", "hybrid"])
    open_to_relocation: bool = True
    needs_visa_sponsorship: bool = False
    min_salary_eur: Optional[int] = None
    preferred_industries: list[str] = field(default_factory=list)
    avoid_domains: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    education: list[str] = field(default_factory=list)
    experiences: list[str] = field(default_factory=list)
    achievements: list[str] = field(default_factory=list)
    certifications: list[str] = field(default_factory=list)
    # Runtime-only fields (not serialized back to YAML)
    cv_text: str = field(default="", repr=False)
    cv_texts: dict[str, str] = field(default_factory=dict, repr=False)
    version: str = field(default="", repr=False)
    source_path: str = field(default="", repr=False)

    @property
    def rejects_full_remote(self) -> bool:
        modes = {m.strip().lower() for m in self.work_modes_accepted}
        return "remote" not in modes and "full_remote" not in modes

    def language_level(self, code: str) -> Optional[int]:
        return level_to_int(self.languages.get(code.lower()))

    def known_language_codes(self) -> set[str]:
        return {k.lower() for k, v in self.languages.items() if level_to_int(v)}

    def cv_for_language(self, lang: str = "") -> str:
        """Return language-matched CV text ('fr' or 'en'), falling back cleanly."""
        key = (lang or "").strip().lower()
        if key and key in self.cv_texts and self.cv_texts[key]:
            return self.cv_texts[key]
        for fallback in ("en", "fr"):
            if self.cv_texts.get(fallback):
                return self.cv_texts[fallback]
        if self.cv_texts:
            return next((t for t in self.cv_texts.values() if t), self.cv_text)
        return self.cv_text

    def to_yaml_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("cv_text", "cv_texts", "version", "source_path"):
            d.pop(k, None)
        return d

    def compact_text(self, max_items: int = 40) -> str:
        """Short textual rendering for prompts and semantic matching."""
        langs = ", ".join(f"{k.upper()}={v}" for k, v in self.languages.items())
        lines = [
            f"Headline: {self.headline}" if self.headline else "",
            f"Summary: {self.summary}" if self.summary else "",
            f"Total experience (years): {self.total_years_experience}"
            if self.total_years_experience is not None
            else "",
            f"Target roles: {', '.join(self.target_roles[:15])}" if self.target_roles else "",
            f"Languages: {langs}" if langs else "",
            f"Skills: {', '.join(self.skills[:max_items])}" if self.skills else "",
            f"Tools: {', '.join(self.tools[:max_items])}" if self.tools else "",
            f"Domains/industries: {', '.join(self.domains[:20])}" if self.domains else "",
            f"Education: {' | '.join(self.education[:5])}" if self.education else "",
            ("Experience:\n- " + "\n- ".join(self.experiences[:12])) if self.experiences else "",
            ("Achievements:\n- " + "\n- ".join(self.achievements[:10])) if self.achievements else "",
            f"Work modes accepted: {', '.join(self.work_modes_accepted)}; relocation: "
            f"{'yes' if self.open_to_relocation else 'no'}; visa sponsorship needed: "
            f"{'yes' if self.needs_visa_sponsorship else 'no'}",
        ]
        return "\n".join(l for l in lines if l)


# --------------------------------------------------------------------------- CV text loading

_TEX_COMMENT_RE = re.compile(r"(?<!\\)%.*")
_TEX_BEGIN_MINIPAGE_RE = re.compile(r"\\begin\{minipage\}(?:\[[^\]]*\])?\{[^}]*\}")
_TEX_ENV_RE = re.compile(r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?")
_TEX_STRIP_WITH_ARG_RE = re.compile(
    r"\\(?:includegraphics|color|textcolor|vspace|hspace|label|pagestyle|thispagestyle|urlstyle)\*?"
    r"(?:\[[^\]]*\])?\{[^{}]*\}"
)
_TEX_HREF_RE = re.compile(r"\\href\{[^{}]*\}\{([^{}]*)\}")
_TEX_RESUME_SUBHEADING_RE = re.compile(
    r"\\resumeSubheading\s*\{([^{}]*)\}\s*\{([^{}]*)\}\s*\{([^{}]*)\}\s*\{([^{}]*)\}",
    re.DOTALL,
)
_TEX_RESUME_SUBITEM_RE = re.compile(r"\\resumeSubItem\s*\{([^{}]*)\}\s*\{([^{}]*)\}", re.DOTALL)
_TEX_RESUME_ITEM_RE = re.compile(r"\\resumeItem(?:NoTitle|Single)\s*\{([^{}]*)\}", re.DOTALL)
_TEX_CMD_WITH_ARG_RE = re.compile(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}")
_TEX_CMD_RE = re.compile(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?")

_ESCAPED_TOKENS = (
    (r"\&", "__AMP__"),
    (r"\#", "__HASH__"),
    (r"\%", "__PCT__"),
    (r"\_", "__USCORE__"),
    (r"\$", "__DOLLAR__"),
)


def _latex_to_text(src: str) -> str:
    body = src
    if "\\begin{document}" in body:
        body = body.split("\\begin{document}", 1)[1]
    body = body.split("\\end{document}", 1)[0]
    body = _TEX_COMMENT_RE.sub("", body)

    # Protect escaped literal symbols before command stripping.
    for esc, tok in _ESCAPED_TOKENS:
        body = body.replace(esc, tok)

    # Strip non-content commands & layout args.
    body = _TEX_STRIP_WITH_ARG_RE.sub(" ", body)
    body = _TEX_BEGIN_MINIPAGE_RE.sub("\n", body)
    body = re.sub(r"\\makebox(?:\[[^\]]*\]){0,2}", " ", body)

    # Handle structured resume macros before generic unwrapping.
    body = _TEX_HREF_RE.sub(r"\1", body)
    body = _TEX_RESUME_SUBHEADING_RE.sub(lambda m: f"\n{m.group(1).strip()} | {m.group(2).strip()} — {m.group(3).strip()} ({m.group(4).strip()})\n", body)
    body = _TEX_RESUME_SUBITEM_RE.sub(lambda m: f"\n{m.group(1).strip()}: {m.group(2).strip()}\n", body)
    body = _TEX_RESUME_ITEM_RE.sub(lambda m: f"\n- {m.group(1).strip()}\n", body)

    # Remove remaining environment wrappers and generic formatting commands.
    body = _TEX_ENV_RE.sub("\n", body)
    body = re.sub(r"\\\\\s*(?:\[[^\]]*\])?", "\n", body)
    body = re.sub(r"\\(?:hfill|noindent|raggedleft|raggedright|raggedbottom|small|normalsize|large|Large|LARGE|huge|Huge|bfseries|itshape|scshape|centering)\b", " ", body)
    for _ in range(5):
        new = _TEX_CMD_WITH_ARG_RE.sub(r" \1 ", body)
        if new == body:
            break
        body = new
    body = _TEX_CMD_RE.sub(" ", body)

    # Restore escaped literals and clean leftover LaTeX punctuation.
    body = body.replace("__AMP__", "&").replace("__HASH__", "#").replace("__PCT__", "%").replace("__USCORE__", "_").replace("__DOLLAR__", "$")
    body = body.replace("\\ ", " ").replace("~", " ").replace("--", "–").replace("``", '"').replace("''", '"')
    body = re.sub(r"[{}$\\]", " ", body)
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r" *\n *", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body.strip()


def load_cv_text(cv_path: str | Path) -> str:
    """Load CV text from .pdf, .tex, .md or .txt."""
    path = Path(cv_path)
    if not path.exists():
        raise FileNotFoundError(
            f"CV file not found at '{path}'. Put your CV there (PDF, .tex, .md or .txt) "
            "or update cv_path / cv_paths in config/app.yaml."
        )
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        text = "\n\n".join((p.extract_text() or "").strip() for p in reader.pages).strip()
    elif suffix == ".tex":
        text = _latex_to_text(path.read_text(encoding="utf-8", errors="replace"))
    elif suffix in (".md", ".txt"):
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    else:
        raise ValueError(f"Unsupported CV format '{suffix}'. Use .pdf, .tex, .md or .txt.")
    if not text:
        raise ValueError(f"CV file '{path}' contains no extractable text.")
    return text


# --------------------------------------------------------------------------- profile I/O

_PROFILE_FIELDS = set(CandidateProfile.__dataclass_fields__) - {"cv_text", "cv_texts", "version", "source_path"}


def _coerce_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    return [str(x).strip() for x in raw if str(x or "").strip()]


def profile_from_dict(raw: dict[str, Any]) -> CandidateProfile:
    p = CandidateProfile()
    for key, val in (raw or {}).items():
        if key not in _PROFILE_FIELDS:
            continue
        default = getattr(p, key)
        if isinstance(default, list):
            setattr(p, key, _coerce_list(val))
        elif key == "languages":
            setattr(
                p,
                key,
                {str(k).strip().lower(): str(v).strip() for k, v in (val or {}).items() if str(k).strip()},
            )
        elif key in ("open_to_relocation", "needs_visa_sponsorship"):
            setattr(p, key, bool(val))
        elif key == "total_years_experience":
            setattr(p, key, None if val in (None, "") else float(val))
        elif key == "min_salary_eur":
            setattr(p, key, None if val in (None, "") else int(val))
        else:
            setattr(p, key, "" if val is None else str(val).strip())
    return p


def load_profile(
    profile_path: str | Path,
    cv_path: str | Path | None = None,
    cv_paths: dict[str, str | Path] | None = None,
) -> CandidateProfile:
    """Load cv_profile.yaml (+ single or bilingual CV text) and compute a stable version hash."""
    ppath = Path(profile_path)
    raw_bytes = ppath.read_bytes() if ppath.exists() else b""
    raw = yaml.safe_load(raw_bytes.decode("utf-8")) if raw_bytes else {}
    if raw is not None and not isinstance(raw, dict):
        raise ValueError(f"{ppath} must contain a YAML mapping")
    profile = profile_from_dict(raw or {})
    profile.source_path = str(ppath)

    version_chunks: list[bytes] = [raw_bytes]
    loaded_texts: dict[str, str] = {}

    if cv_paths:
        for lang, raw_p in sorted(cv_paths.items()):
            lang_key = str(lang).strip().lower()
            if not lang_key or not raw_p:
                continue
            cp = Path(raw_p)
            if cp.exists():
                version_chunks.append(lang_key.encode("utf-8"))
                version_chunks.append(cp.read_bytes())
                try:
                    loaded_texts[lang_key] = load_cv_text(cp)
                except ValueError:
                    pass

    if cv_path:
        cp = Path(cv_path)
        if cp.exists():
            resolved = str(cp.resolve())
            already = any(
                (Path(p).exists() and str(Path(p).resolve()) == resolved)
                for p in (cv_paths or {}).values()
                if p
            )
            if not already:
                version_chunks.append(cp.read_bytes())
            try:
                profile.cv_text = load_cv_text(cp)
            except ValueError:
                profile.cv_text = ""

    if loaded_texts:
        profile.cv_texts = loaded_texts
        if not profile.cv_text:
            profile.cv_text = loaded_texts.get("en") or loaded_texts.get("fr") or next(iter(loaded_texts.values()))
    elif profile.cv_text:
        profile.cv_texts = {"default": profile.cv_text}

    profile.version = sha1_of(*version_chunks)
    return profile


def save_profile(profile: CandidateProfile, profile_path: str | Path, header: str = "") -> Path:
    ppath = Path(profile_path)
    body = yaml.safe_dump(profile.to_yaml_dict(), allow_unicode=True, sort_keys=False, width=110)
    ppath.write_text((header + "\n" if header else "") + body, encoding="utf-8")
    return ppath


def profile_evidence_text(profile: CandidateProfile) -> str:
    """Everything that counts as 'candidate evidence' (all loaded CVs + reviewed profile)."""
    parts: list[str] = []
    seen: set[str] = set()
    for text in list(profile.cv_texts.values()) + ([profile.cv_text] if profile.cv_text else []):
        if text and text not in seen:
            seen.add(text)
            parts.append(text)
    parts.append(profile.compact_text(max_items=200))
    return "\n\n".join(parts)
