"""3-layer deduplication, URL canonicalization, hashing, and FR/EN language detection."""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from layers.scraping.utils.geo import fold_accents
from shared.models import JobOffer, JobStatus

try:
    from rapidfuzz import fuzz as _rapidfuzz_fuzz  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    _rapidfuzz_fuzz = None


_TRACKING_PARAM_PREFIXES = ("utm_", "mtm_", "pk_", "ga_", "hsa_")
_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "msclkid",
    "ref",
    "refid",
    "refsrc",
    "trk",
    "trkinfo",
    "source",
    "origin",
    "position",
    "searchid",
    "from",
    "mc_cid",
    "mc_eid",
    "yclid",
    "igshid",
    "s_kwcid",
}

_FR_STOPWORDS = {
    "le", "la", "les", "des", "une", "un", "du", "de", "dans", "pour", "avec",
    "sur", "par", "plus", "vous", "nous", "votre", "notre", "nos", "vos", "est",
    "sont", "être", "avoir", "aux", "qui", "que", "mais", "ou", "donc", "car",
    "chez", "poste", "mission", "missions", "profil", "recherchons", "entreprise",
    "équipe", "equipe", "expérience", "experience", "compétences", "competences",
    "formation", "salaire", "candidature", "travail", "télétravail", "teletravail",
    "contrat", "cdi", "cdd", "stage", "alternance", "rejoindre", "sein", "au",
    "en", "et", "à", "ce", "cette", "ces", "son", "sa", "ses", "leur", "leurs",
}

_EN_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "our", "you",
    "we", "are", "is", "will", "have", "has", "been", "their", "they", "about",
    "into", "across", "within", "through", "role", "job", "team", "company",
    "responsibilities", "requirements", "qualifications", "skills", "experience",
    "working", "work", "build", "manage", "support", "opportunity", "join",
    "looking", "seeking", "strong", "degree", "benefits", "salary", "hybrid",
    "remote", "location", "contract", "apply", "candidate", "who", "what", "how",
}

_FR_DIACRITICS_RE = re.compile(r"[éèêëàâäîïôöùûüÿçœæ]", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-zàâäéèêëîïôöùûüÿçœæ']+", re.IGNORECASE)
_DETAIL_URL_RE = re.compile(
    r"(?:/job-offers/[^/]+|/companies/[^/]+/jobs/[^/]+|/fr-fr/emplois/\d+\.html|/job/[^/]+)",
    re.IGNORECASE,
)
_SMARTRECRUITERS_POSTING_RE = re.compile(
    r"^https?://jobs\.smartrecruiters\.com/([^/]+)/(\d+)(?:-[^/?#]*)?$",
    re.IGNORECASE,
)
_GLASSDOOR_LISTING_RE = re.compile(
    r"^https?://(?:www\.)?glassdoor\.(?:com|fr)/job-listing/",
    re.IGNORECASE,
)


def canonicalize_url(url: str) -> str:
    """Return a clean canonical URL with tracking parameters and fragments stripped."""
    raw = (url or "").strip()
    if not raw:
        return ""

    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    if scheme == "http" and (
        "jobteaser.com" in parts.netloc.lower()
        or "welcometothejungle.com" in parts.netloc.lower()
        or "hellowork.com" in parts.netloc.lower()
        or "startupmap.one" in parts.netloc.lower()
        or "jobs.stationf.co" in parts.netloc.lower()
        or "glassdoor.com" in parts.netloc.lower()
        or "glassdoor.fr" in parts.netloc.lower()
    ):
        scheme = "https"
    netloc = parts.netloc.lower()
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/")
    if not path:
        path = "/"

    # For Glassdoor /job-listing/ URLs, strip all query params except the unique `jl` listing ID.
    if ("glassdoor.com" in netloc or "glassdoor.fr" in netloc) and "/job-listing/" in path.lower():
        jl_vals = [v for k, v in parse_qsl(parts.query, keep_blank_values=False) if k.lower() == "jl" and v.isdigit()]
        query = urlencode([("jl", jl_vals[0])]) if jl_vals else ""
    # For JobTeaser and Welcome to the Jungle offer detail URLs, query params are tracking/search context.
    elif _DETAIL_URL_RE.search(path):
        query = ""
    else:
        kept_params: list[tuple[str, str]] = []
        for k, v in parse_qsl(parts.query, keep_blank_values=False):
            kl = k.lower()
            if kl in _TRACKING_PARAMS or kl.startswith(_TRACKING_PARAM_PREFIXES):
                continue
            kept_params.append((k, v))
        kept_params.sort(key=lambda kv: (kv[0].lower(), kv[1]))
        query = urlencode(kept_params)

    return urlunsplit((scheme, netloc, path, query, ""))


def url_dedup_aliases(url: str) -> set[str]:
    """Return canonical URL plus normalized alias keys for cross-format URL matching."""
    canon = canonicalize_url(url)
    if not canon:
        return set()
    keys = {canon}
    sr_match = _SMARTRECRUITERS_POSTING_RE.match(canon)
    if sr_match:
        slug, posting_id = sr_match.group(1), sr_match.group(2)
        keys.add(f"https://jobs.smartrecruiters.com/{slug.lower()}/{posting_id}")
    if _GLASSDOOR_LISTING_RE.match(canon):
        parts = urlsplit(canon)
        jl_vals = [v for k, v in parse_qsl(parts.query, keep_blank_values=False) if k.lower() == "jl" and v.isdigit()]
        if jl_vals:
            keys.add(f"https://www.glassdoor.com/job-listing/?jl={jl_vals[0]}")
    return keys


def normalize_text(text: str) -> str:
    """Lowercase, strip accents for stable comparison, and collapse whitespace."""
    if not text:
        return ""
    lowered = unicodedata.normalize("NFKC", text).lower()
    lowered = re.sub(r"\s+", " ", lowered).strip()
    return lowered.strip(".,;:|-–—/()[]{} ")


def normalize_for_similarity(text: str) -> str:
    """Normalize description text for hashing and fuzzy comparison."""
    if not text:
        return ""
    lowered = unicodedata.normalize("NFKC", text).lower()
    lowered = re.sub(r"[^\w\s]", " ", lowered, flags=re.UNICODE)
    return re.sub(r"\s+", " ", lowered).strip()


def compute_content_hash(description: str) -> str:
    """Compute SHA-256 hash of normalized description text."""
    normalized = normalize_for_similarity(description)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def extract_city(location: str) -> str:
    """Extract a normalized primary city token from a location string."""
    if not location:
        return ""
    norm = fold_accents(unicodedata.normalize("NFKC", location).lower())
    norm = re.sub(r"\([^)]*\)", " ", norm)
    norm = re.sub(r"\s+", " ", norm).strip(".,;:|-–—/()[]{} ")
    if not norm:
        return ""

    if any(token in norm for token in ("remote", "teletravail", "full remote", "distanciel")):
        if "," not in norm and "/" not in norm and "-" not in norm:
            return "remote"
        # Prefer explicit city if present alongside remote, else return remote
        parts = re.split(r"[,/|–—]+", norm)
        for part in parts:
            cleaned = re.sub(r"\b\d{2,5}\b", " ", part)
            cleaned = re.sub(r"\b(remote|teletravail|full remote|distanciel|france)\b", " ", cleaned)
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" -()")
            if cleaned:
                return cleaned
        return "remote"

    # Take first comma/slash/pipe segment, strip postal codes and department codes.
    first = re.split(r"[,/|]+", norm)[0]
    first = re.sub(r"\b\d{2,5}\b", " ", first)
    first = re.sub(r"\s+cedex\b.*$", "", first)
    first = re.sub(r"\s+", " ", first).strip(" -()")
    return first


def build_composite_key(company: str, title: str, location: str) -> tuple[str, str, str]:
    """Build the Layer-2 deduplication key: (lowercase company, lowercase title, lowercase city)."""
    return (
        fold_accents(normalize_text(company)),
        fold_accents(normalize_text(title)),
        extract_city(location),
    )


def _normalized_similarity(a: str, b: str, *, cutoff: float = 0.0) -> float:
    """Return similarity in [0.0, 1.0] for already-normalized description strings."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0

    # Length bound short-circuit before running fuzzy ratio.
    min_len, max_len = (len(a), len(b)) if len(a) <= len(b) else (len(b), len(a))
    if max_len > 0:
        upper_bound = (2.0 * min_len) / (min_len + max_len)
        if upper_bound < max(0.70, cutoff):
            return upper_bound

    if _rapidfuzz_fuzz is not None:
        if cutoff > 0.0:
            score = _rapidfuzz_fuzz.ratio(a, b, score_cutoff=cutoff * 100.0)
            return float(score) / 100.0 if score else 0.0
        return float(_rapidfuzz_fuzz.ratio(a, b)) / 100.0

    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def detect_language(text: str, default: str = "fr") -> str:
    """Detect whether job description text is French ('fr') or English ('en')."""
    if not text or not text.strip():
        return default

    tokens = _WORD_RE.findall(text.lower())
    if not tokens:
        return default

    fr_hits = sum(1 for tok in tokens if tok in _FR_STOPWORDS)
    en_hits = sum(1 for tok in tokens if tok in _EN_STOPWORDS)

    # French diacritics are a strong tie-breaker on short postings.
    diacritic_count = len(_FR_DIACRITICS_RE.findall(text))
    fr_score = fr_hits + min(diacritic_count * 0.35, 12.0)
    en_score = float(en_hits)

    if abs(fr_score - en_score) < 1e-6:
        return default
    return "fr" if fr_score > en_score else "en"


@dataclass
class DedupResult:
    is_duplicate: bool
    layer: Optional[str] = None  # "url" | "composite" | "fuzzy"
    matched_url: Optional[str] = None
    similarity: Optional[float] = None
    reason: Optional[str] = None


class DedupIndex:
    """O(1)-indexed 3-layer deduplication structure (URL, composite key, same-company fuzzy)."""

    def __init__(self, existing_jobs: Optional[list[JobOffer]] = None) -> None:
        self._urls: set[str] = set()
        self._composite_keys: dict[tuple[str, str, str], str] = {}
        self._by_company: dict[str, list[tuple[str, str]]] = {}
        self._url_meta: dict[str, tuple[tuple[str, str, str], str]] = {}
        for job in existing_jobs or ():
            self.add(job)

    def add(self, job: JobOffer) -> None:
        canon_url = canonicalize_url(job.url)
        comp_key = build_composite_key(job.company, job.title, job.location)
        comp_norm = comp_key[0]

        if canon_url:
            if canon_url in self._url_meta:
                self.remove_url(canon_url)
            self._urls.add(canon_url)
            self._url_meta[canon_url] = (comp_key, comp_norm)

        if all(comp_key) and comp_key not in self._composite_keys:
            self._composite_keys[comp_key] = canon_url

        if comp_norm and job.description:
            desc_norm = normalize_for_similarity(job.description)
            if desc_norm:
                self._by_company.setdefault(comp_norm, []).append((canon_url, desc_norm))

    def remove_url(self, url: str) -> None:
        canon_url = canonicalize_url(url)
        if not canon_url:
            return
        self._urls.discard(canon_url)
        meta = self._url_meta.pop(canon_url, None)
        if meta is None:
            return
        comp_key, comp_norm = meta
        if all(comp_key) and self._composite_keys.get(comp_key) == canon_url:
            del self._composite_keys[comp_key]
        if comp_norm and comp_norm in self._by_company:
            remaining = [(u, d) for u, d in self._by_company[comp_norm] if u != canon_url]
            if remaining:
                self._by_company[comp_norm] = remaining
            else:
                del self._by_company[comp_norm]

    def check(self, candidate: JobOffer, fuzzy_threshold: float = 0.85) -> DedupResult:
        cand_url = canonicalize_url(candidate.url)
        cand_comp = build_composite_key(candidate.company, candidate.title, candidate.location)
        cand_company_norm = cand_comp[0]
        cand_desc_norm = normalize_for_similarity(candidate.description)

        # Layer 1: Exact canonical URL match
        if cand_url and cand_url in self._urls:
            return DedupResult(
                is_duplicate=True,
                layer="url",
                matched_url=cand_url,
                similarity=1.0,
                reason=f"Layer 1 exact canonical URL match ({cand_url})",
            )

        # Layer 2: Composite key match (company + title + city)
        if all(cand_comp) and cand_comp in self._composite_keys:
            exist_url = self._composite_keys[cand_comp]
            return DedupResult(
                is_duplicate=True,
                layer="composite",
                matched_url=exist_url,
                similarity=None,
                reason=(
                    f"Layer 2 composite key match "
                    f"({cand_comp[0]} | {cand_comp[1]} | {cand_comp[2]})"
                ),
            )

        # Layer 3: Fuzzy description match within the same company
        if cand_company_norm and cand_desc_norm:
            for exist_url, exist_desc_norm in self._by_company.get(cand_company_norm, ()):
                sim = _normalized_similarity(
                    cand_desc_norm,
                    exist_desc_norm,
                    cutoff=fuzzy_threshold,
                )
                if sim >= fuzzy_threshold:
                    return DedupResult(
                        is_duplicate=True,
                        layer="fuzzy",
                        matched_url=exist_url,
                        similarity=round(sim, 4),
                        reason=(
                            f"Layer 3 fuzzy match ({sim:.1%} >= {fuzzy_threshold:.0%}) "
                            f"same company '{candidate.company}'"
                        ),
                    )

        return DedupResult(is_duplicate=False)


def check_duplicate(
    candidate: JobOffer,
    existing_jobs: list[JobOffer],
    fuzzy_threshold: float = 0.85,
) -> DedupResult:
    """Run 3-layer deduplication against existing jobs.

    1. Exact canonical URL match.
    2. Composite key match: lowercase(company) + lowercase(title) + lowercase(city).
    3. Fuzzy description match: same company and description similarity >= fuzzy_threshold.
    """
    return DedupIndex(existing_jobs).check(candidate, fuzzy_threshold=fuzzy_threshold)


def deduplicate_batch(
    candidates: list[JobOffer],
    existing_jobs: list[JobOffer],
    fuzzy_threshold: float = 0.85,
) -> list[tuple[JobOffer, DedupResult]]:
    """Deduplicate a batch of candidates against existing_jobs and earlier items in the batch."""
    index = DedupIndex(existing_jobs)
    results: list[tuple[JobOffer, DedupResult]] = []

    for job in candidates:
        job.url = canonicalize_url(job.url)
        if not job.content_hash and job.description:
            job.content_hash = compute_content_hash(job.description)
        if not job.language:
            job.language = detect_language(job.description)

        res = index.check(job, fuzzy_threshold=fuzzy_threshold)
        if res.is_duplicate:
            job.status = JobStatus.DUPLICATE.value
        else:
            job.status = JobStatus.NEW.value
            index.add(job)

        results.append((job, res))

    return results
