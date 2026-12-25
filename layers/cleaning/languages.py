"""Language-requirement detection (required vs nice-to-have, level) and assessment vs the candidate."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from layers.scoring.profile import LEVEL_NAMES, CandidateProfile
from shared.text import is_optional, norm, segments

# (iso code, display label, accent-folded lowercase regex)
LANGUAGE_SPECS: list[tuple[str, str, str]] = [
    ("fr", "French", r"francais|french"),
    ("en", "English", r"anglais|english"),
    ("ar", "Arabic", r"arabe|arabic"),
    ("de", "German", r"allemand|german|deutsch"),
    ("es", "Spanish", r"espagnol|spanish|castillan|castilian"),
    ("it", "Italian", r"italien|italian"),
    ("pt", "Portuguese", r"portugais|portuguese"),
    ("nl", "Dutch", r"neerlandais|dutch|flamand|flemish"),
    ("pl", "Polish", r"polonais|polish"),
    ("ru", "Russian", r"russe|russian"),
    ("uk", "Ukrainian", r"ukrainien|ukrainian"),
    ("zh", "Chinese", r"chinois|mandarin|chinese|cantonais|cantonese"),
    ("ja", "Japanese", r"japonais|japanese"),
    ("ko", "Korean", r"coreen|korean"),
    ("tr", "Turkish", r"turc|turkish"),
    ("sv", "Swedish", r"suedois|swedish"),
    ("da", "Danish", r"danois|danish"),
    ("no", "Norwegian", r"norvegien|norwegian"),
    ("fi", "Finnish", r"finnois|finnish"),
    ("cs", "Czech", r"tcheque|czech"),
    ("sk", "Slovak", r"slovaque|slovak"),
    ("ro", "Romanian", r"roumain|romanian"),
    ("hu", "Hungarian", r"hongrois|hungarian"),
    ("el", "Greek", r"grec|greek"),
    ("he", "Hebrew", r"hebreu|hebrew"),
    ("hi", "Hindi", r"hindi"),
    ("vi", "Vietnamese", r"vietnamien|vietnamese"),
    ("th", "Thai", r"thai|thailandais"),
    ("bg", "Bulgarian", r"bulgare|bulgarian"),
    ("hr", "Croatian", r"croate|croatian"),
    ("sr", "Serbian", r"serbe|serbian"),
]
_LANG_RES = [(code, label, re.compile(rf"\b(?:{rx})\b")) for code, label, rx in LANGUAGE_SPECS]
LANG_LABELS = {code: label for code, label, _ in LANGUAGE_SPECS}

# A clause only counts as a *language requirement* if it talks about language skills.
_LANG_CONTEXT_RE = re.compile(
    r"\b(?:langues?|languages?|linguisti\w*|parle[rsez]?|parlee?s?|speak\w*|spoken|ecrit\w*|written|oral\w*|"
    r"courant\w*|fluent\w*|fluency|bilingu\w*|natif|native|maternelle|mother\s+tongue|maitris\w*|"
    r"proficien\w*|niveau|level|toeic|toefl|ielts|dalf|delf|cefr|cecrl|[abc][12]|"
    r"required|mandatory|must\s+speak|requis\w*|exig\w*|obligatoire|indispensable|necessaire|"
    r"communiquer|communicate|communication|command\s+of|working\s+knowledge|notions?)\b"
)
_CEFR_RE = re.compile(r"\b([abc][12])\b")
_LEVEL_WORDS: list[tuple[int, re.Pattern[str]]] = [
    (7, re.compile(r"\b(?:langue\s+maternelle|natif|native|mother\s+tongue|native[\s-]speaker)\b")),
    (6, re.compile(r"\b(?:bilingue|bilingual|parfaite?\s+maitrise|perfect(?:ly)?|excellent\s+(?:command|level|niveau))\b")),
    (5, re.compile(r"\b(?:courante?s?|fluent\w*|fluency|tres\s+bon\s+niveau|maitrise[es]?|advanced|avance|full\s+professional|lu,?\s+ecrit,?\s+parle|written\s+and\s+spoken|ecrit\s+et\s+oral|oral\s+et\s+ecrit)\b")),
    (4, re.compile(r"\b(?:professionnel(?:le)?|professional|working\s+proficiency|operationnel(?:le)?|bon\s+niveau|good\s+(?:level|command|knowledge)|business\s+level|solide)\b")),
    (3, re.compile(r"\b(?:intermediaire|intermediate|niveau\s+moyen|correct)\b")),
    (2, re.compile(r"\b(?:notions?|basic|basique|debutant|elementaire|beginner|elementary|scolaire)\b")),
]
_CEFR_TO_INT = {"a1": 1, "a2": 2, "b1": 3, "b2": 4, "c1": 5, "c2": 6}
_TOEIC_RE = re.compile(r"\btoeic\s*(?:de\s*|:\s*)?(\d{3})")
_ALT_JOIN_RE = r"\s*(?:,|ou|or|/|et/ou|and/or)\s*"
_CLAUSE_SPLIT_RE = re.compile(r"(?:,|\bet\b|\band\b|\bou\b|\bor\b|\(|\)|/)")


def _level_in(text: str) -> Optional[int]:
    if not text:
        return None
    m = _CEFR_RE.search(text)
    if m:
        return _CEFR_TO_INT[m.group(1)]
    t = _TOEIC_RE.search(text)
    if t:
        score = int(t.group(1))
        return 5 if score >= 900 else 4 if score >= 785 else 3 if score >= 550 else 2
    for val, rx in _LEVEL_WORDS:
        if rx.search(text):
            return val
    return None


@dataclass
class LanguageRequirement:
    code: str
    label: str
    level: Optional[int]  # None = unspecified
    required: bool
    alternatives: tuple[str, ...] = ()
    evidence: str = ""
    implicit: bool = False

    @property
    def level_name(self) -> str:
        return LEVEL_NAMES.get(self.level or 0, "unspecified")

    def describe(self) -> str:
        kind = "required" if self.required else "nice-to-have"
        alt = f" (or {', '.join(LANG_LABELS.get(a, a) for a in self.alternatives)})" if self.alternatives else ""
        return f"{self.label} {self.level_name} {kind}{alt}"


def detect_language_requirements(description: str, job_language: str = "") -> list[LanguageRequirement]:
    """Detect explicit language requirements in a job description (FR/EN aware)."""
    text = norm(description)
    found: dict[str, LanguageRequirement] = {}

    for seg in segments(text):
        mentions = [(code, label, m) for code, label, rx in _LANG_RES for m in rx.finditer(seg)]
        if not mentions:
            continue
        if not _LANG_CONTEXT_RE.search(seg):
            continue  # "German market", "Italian subsidiary", "groupe allemand"...
        optional = is_optional(seg)
        codes_in_seg = sorted({c for c, _, _ in mentions})
        seg_level = _level_in(seg)

        # Alternatives: "anglais ou allemand", "German/Dutch", "English, Spanish or Italian"
        alt_groups: dict[str, tuple[str, ...]] = {}
        if len(codes_in_seg) > 1:
            ordered = sorted(mentions, key=lambda t: t[2].start())
            for (c1, _, m1), (c2, _, m2) in zip(ordered, ordered[1:]):
                between = seg[m1.end() : m2.start()]
                between_core = re.sub(r"\b(?:courant|fluent|bilingue|native|natif|[abc][12])\b", "", between)
                if re.fullmatch(_ALT_JOIN_RE, between_core.strip() and f" {between_core.strip()} " or " "):
                    pass
                if re.search(r"(?:^|\s)(?:ou|or|et/ou|and/or)(?:\s|$)|/", between_core):
                    group = tuple(sorted({c1, c2}))
                    for c in group:
                        alt_groups[c] = tuple(sorted(set(alt_groups.get(c, ())) | set(group)))

        for code, label, m in mentions:
            after = _CLAUSE_SPLIT_RE.split(seg[m.end() : m.end() + 70], maxsplit=1)[0]
            before = _CLAUSE_SPLIT_RE.split(seg[max(0, m.start() - 45) : m.start()])[-1]
            level = _level_in(after) or _level_in(before)
            if level is None and len(codes_in_seg) == 1:
                level = seg_level
            alts = tuple(a for a in alt_groups.get(code, ()) if a != code)
            req = LanguageRequirement(
                code=code,
                label=label,
                level=level,
                required=not optional,
                alternatives=alts,
                evidence=seg[:160],
            )
            prev = found.get(code)
            if prev is None or _stronger(req, prev):
                found[code] = req

    # Implicit requirement: the posting itself is written in a language.
    jl = (job_language or "").strip().lower()
    if jl in ("fr", "en") and jl not in found:
        found[jl] = LanguageRequirement(
            code=jl,
            label=LANG_LABELS[jl],
            level=4,
            required=True,
            evidence=f"posting written in {LANG_LABELS[jl]}",
            implicit=True,
        )
    return list(found.values())


def _stronger(a: LanguageRequirement, b: LanguageRequirement) -> bool:
    if a.required != b.required:
        return a.required
    if a.alternatives != b.alternatives:
        return not a.alternatives  # a strict requirement beats an "A or B" one
    return (a.level or 0) > (b.level or 0)


@dataclass
class LanguageAssessment:
    blockers: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    fit: float = 1.0  # 0..1
    max_gap: int = 0
    requirements: list[LanguageRequirement] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return bool(self.blockers)

    def summary(self) -> str:
        reqs = "; ".join(r.describe() for r in self.requirements if not r.implicit) or "none stated"
        return reqs


def assess_languages(
    requirements: list[LanguageRequirement],
    profile: CandidateProfile,
    *,
    hard_reject_gap: int = 2,
    unknown_required_policy: str = "reject",
    default_required_level: int = 4,
) -> LanguageAssessment:
    out = LanguageAssessment(requirements=requirements)
    known = profile.known_language_codes()
    penalty = 0.0

    for req in requirements:
        cand = profile.language_level(req.code)
        alt_levels = [profile.language_level(a) for a in req.alternatives]
        needed = req.level or default_required_level

        # Satisfied through an alternative language the candidate speaks well enough.
        if req.alternatives and any((lv or 0) >= needed - 1 for lv in alt_levels):
            continue

        if req.code not in known:
            if req.required:
                msg = f"requires {req.label} ({req.level_name}) — not in your languages"
                if unknown_required_policy == "reject":
                    out.blockers.append(msg)
                else:
                    out.gaps.append(msg)
                    penalty += 0.6
            else:
                out.notes.append(f"{req.label} is a nice-to-have")
                penalty += 0.05
            continue

        gap = needed - (cand or 0)
        if gap <= 0:
            continue
        if not req.required:
            penalty += 0.05 * gap
            out.notes.append(f"{req.label} {req.level_name} preferred (you: {LEVEL_NAMES.get(cand or 0)})")
            continue
        out.max_gap = max(out.max_gap, gap)
        msg = f"{req.label} {req.level_name} required (you: {LEVEL_NAMES.get(cand or 0)})"
        if gap >= hard_reject_gap:
            out.blockers.append(msg)
        else:
            out.gaps.append(msg)
            penalty += 0.35 * gap

    out.fit = 0.0 if out.blockers else max(0.0, round(1.0 - penalty, 3))
    return out
