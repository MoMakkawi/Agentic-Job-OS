"""Deterministic France-only geography, entry-level, contract, and keyword filters."""

from __future__ import annotations

import re
from typing import Optional

from shared.text import fold_accents

FRENCH_CITIES_AND_REGIONS: set[str] = {
    "france",
    # 13 Metropolitan regions
    "ile-de-france",
    "auvergne-rhone-alpes",
    "nouvelle-aquitaine",
    "occitanie",
    "hauts-de-france",
    "grand-est",
    "bretagne",
    "normandie",
    "pays-de-la-loire",
    "provence-alpes-cote-d-azur",
    "paca",
    "bourgogne-franche-comte",
    "centre-val-de-loire",
    "corse",
    # Paris + Île-de-France communes
    "paris",
    "neuilly-sur-seine",
    "boulogne-billancourt",
    "levallois-perret",
    "issy-les-moulineaux",
    "courbevoie",
    "puteaux",
    "la-defense",
    "puteaux-la-defense",
    "clichy",
    "saint-ouen",
    "saint-ouen-sur-seine",
    "montrouge",
    "nanterre",
    "saint-denis",
    "vincennes",
    "ivry-sur-seine",
    "vanves",
    "malakoff",
    "gentilly",
    "suresnes",
    "colombes",
    "asnieres-sur-seine",
    "aubervilliers",
    "pantin",
    "bobigny",
    "creteil",
    "guyancourt",
    "velizy-villacoublay",
    "velizy",
    "massy",
    "palaiseau",
    "saclay",
    "orsay",
    "saint-cloud",
    "rueil-malmaison",
    "meudon",
    "chatillon",
    "clamart",
    "fontenay-sous-bois",
    "noisy-le-grand",
    "cergy",
    "versailles",
    "saint-quentin-en-yvelines",
    "roissy",
    "evry",
    "antony",
    "bagneux",
    "arcueil",
    "charenton-le-pont",
    "joinville-le-pont",
    "gennevilliers",
    "bezons",
    "poissy",
    "chartres",
    "melun",
    "chambourcy",
    "garches",
    "saint-mande",
    "vitry-sur-seine",
    "le-kremlin-bicetre",
    "nogent-sur-marne",
    "neuilly-plaisance",
    "les-ulis",
    "gif-sur-yvette",
    "buc",
    "elancourt",
    "trappes",
    "plaisir",
    "argenteuil",
    "sarcelles",
    "bois-colombes",
    "courcouronnes",
    "bondy",
    "montreuil",
    "bagnolet",
    "le-pre-saint-gervais",
    "maisons-alfort",
    "saint-maur-des-fosses",
    "villejuif",
    "bourg-la-reine",
    "sceaux",
    "fontenay-aux-roses",
    "le-plessis-robinson",
    "sevres",
    "ville-d-avray",
    "marnes-la-coquette",
    "bougival",
    "chatou",
    "le-vesinet",
    "croissy-sur-seine",
    "saint-germain-en-laye",
    "sartrouville",
    "houilles",
    "maisons-laffitte",
    "conflans-sainte-honorine",
    "pontoise",
    "enghien-les-bains",
    "roissy-en-france",
    "tremblay-en-france",
    "villepinte",
    "marne-la-vallee",
    "noisiel",
    "torcy",
    "bussy-saint-georges",
    "champs-sur-marne",
    "lognes",
    "fontainebleau",
    "meaux",
    "corbeil-essonnes",
    "rambouillet",
    "mantes-la-jolie",
    "orly",
    "rungis",
    "thiais",
    "choisy-le-roi",
    "alfortville",
    "champigny-sur-marne",
    "le-perreux-sur-marne",
    # Lyon + suburbs
    "lyon",
    "villeurbanne",
    "ecully",
    "venissieux",
    "caluire-et-cuire",
    "saint-priest",
    "genas",
    "dardilly",
    "limonest",
    "bron",
    "vaulx-en-velin",
    "saint-etienne",
    "oullins",
    "tassin-la-demi-lune",
    "marcy-l-etoile",
    "charbonnieres-les-bains",
    "meyzieu",
    "decines-charpieu",
    "corbas",
    "feyzin",
    "saint-fons",
    "irigny",
    "pierre-benite",
    "craponne",
    "francheville",
    "sainte-foy-les-lyon",
    "rillieux-la-pape",
    # Major French cities & tech hubs
    "marseille",
    "aix-en-provence",
    "toulouse",
    "blagnac",
    "labege",
    "colomiers",
    "bordeaux",
    "merignac",
    "pessac",
    "talence",
    "begles",
    "lille",
    "villeneuve-d-ascq",
    "roubaix",
    "tourcoing",
    "marcq-en-baroeul",
    "wasquehal",
    "croix",
    "seclin",
    "nantes",
    "saint-herblain",
    "carquefou",
    "orvault",
    "reze",
    "strasbourg",
    "illkirch-graffenstaden",
    "schiltigheim",
    "montpellier",
    "castelnau-le-lez",
    "nice",
    "sophia-antipolis",
    "sophia",
    "valbonne",
    "biot",
    "cannes",
    "antibes",
    "grasse",
    "cagnes-sur-mer",
    "rennes",
    "cesson-sevigne",
    "bruz",
    "saint-gregoire",
    "grenoble",
    "meylan",
    "saint-martin-d-heres",
    "montbonnot-saint-martin",
    "echirolles",
    "coublevie",
    "rouen",
    "reims",
    "toulon",
    "dijon",
    "angers",
    "nimes",
    "clermont-ferrand",
    "tours",
    "limoges",
    "amiens",
    "metz",
    "nancy",
    "orleans",
    "mulhouse",
    "caen",
    "besancon",
    "annecy",
    "chambery",
    "pau",
    "bayonne",
    "biarritz",
    "la-rochelle",
    "poitiers",
    "valence",
    "avignon",
    "brest",
    "saint-malo",
    "niort",
    "perpignan",
    "le-havre",
    "le-mans",
    "troyes",
    "dunkerque",
    "calais",
    "saint-nazaire",
    "vannes",
    "lorient",
    "quimper",
    "belfort",
    "colmar",
    "compiegne",
    "beauvais",
    "evreux",
    "arras",
    "valenciennes",
    "lens",
    "douai",
    "chalon-sur-saone",
    "macon",
    "auxerre",
    "bourges",
    "chateauroux",
    "blois",
    "laval",
    "cholet",
    "la-roche-sur-yon",
    "angouleme",
    "agen",
    "brive-la-gaillarde",
    "tarbes",
    "albi",
    "castres",
    "beziers",
    "narbonne",
    "carcassonne",
    "montauban",
    "arles",
    "salon-de-provence",
    "martigues",
    "aubagne",
    "la-ciotat",
    "vitrolles",
    "marignane",
    "frejus",
    "saint-raphael",
    "hyeres",
    "ajaccio",
    "bastia",
    "epinal",
    "thionville",
    "charleville-mezieres",
    "saint-quentin",
    "cherbourg",
    "alencon",
    "saint-brieuc",
    "lannion",
    "morlaix",
    "vitre",
    "fougeres",
    "aurillac",
    "vichy",
    "roanne",
    "bourg-en-bresse",
    "annemasse",
    "thonon-les-bains",
    "voiron",
    "romans-sur-isere",
    "montelimar",
    "nevers",
    "sens",
    "montbeliard",
    "dole",
    "lons-le-saunier",
    "vesoul",
    "dax",
    "mont-de-marsan",
    "libourne",
    "arcachon",
    "cognac",
    "saintes",
    "rochefort",
    "chatellerault",
    "gap",
    "digne-les-bains",
    "carpentras",
    "cavaillon",
    "orange",
    "ales",
    "sete",
    "rodez",
    "cahors",
    "auch",
    "foix",
    "mende",
    "le-puy-en-velay",
    "moulins",
    "gueret",
    "tulle",
    "perigueux",
    "tournon-sur-rhone",
    "aubenas",
    "albertville",
    "aix-les-bains",
}

FOREIGN_LOCATION_TOKENS: set[str] = {
    "germany", "deutschland", "allemagne",
    "dusseldorf", "duesseldorf", "munich", "munchen", "muenchen",
    "berlin", "frankfurt", "stuttgart", "hamburg", "koln", "cologne",
    "recklinghausen", "hannover", "hanover", "nuremberg", "nurnberg",
    "dresden", "leipzig", "dortmund", "essen", "bochum", "bonn", "bremen",
    "mannheim", "karlsruhe", "augsburg", "wiesbaden", "mainz", "freiburg",
    "aachen", "kiel", "munster", "erlangen", "walldorf",
    "uk", "gb", "england", "scotland", "wales", "london", "londres",
    "manchester", "edinburgh", "birmingham", "bristol", "cambridge", "oxford",
    "ireland", "irlande", "dublin", "cork", "galway",
    "usa", "us", "united-states", "etats-unis",
    "new-york", "ny", "nyc", "san-francisco", "sf", "boston", "chicago",
    "austin", "seattle", "los-angeles", "miami", "denver", "atlanta", "dallas",
    "canada", "montreal", "toronto", "quebec", "vancouver", "ottawa", "calgary",
    "belgium", "belgique", "brussels", "bruxelles", "antwerp", "anvers",
    "liege", "gand", "ghent", "namur", "charleroi", "louvain", "leuven",
    "switzerland", "suisse", "geneva", "geneve", "zurich", "lausanne",
    "basel", "bale", "bern", "berne", "lugano", "zug", "nyon", "morges",
    "luxembourg",
    "spain", "espagne", "madrid", "barcelona", "barcelone", "algeciras",
    "valencia", "seville", "sevilla", "bilbao", "malaga", "zaragoza",
    "italy", "italie", "milan", "milano", "rome", "roma", "turin", "torino",
    "florence", "bologna", "naples", "genoa", "venice",
    "netherlands", "pays-bas", "amsterdam", "rotterdam", "utrecht", "eindhoven", "the-hague", "den-haag", "la-haye",
    "portugal", "lisbon", "lisbonne", "porto", "braga",
    "poland", "pologne", "warsaw", "varsovie", "krakow", "wroclaw", "gdansk", "poznan",
    "czech", "prague", "praha", "brno",
    "austria", "autriche", "vienna", "vienne", "salzburg", "graz", "linz",
    "sweden", "suede", "stockholm", "gothenburg", "malmo",
    "denmark", "danemark", "copenhagen", "copenhague", "aarhus",
    "norway", "norvege", "oslo", "bergen",
    "finland", "finlande", "helsinki", "tampere",
    "morocco", "maroc", "casablanca", "rabat", "tanger", "marrakech",
    "tunisia", "tunisie", "tunis", "sousse", "sfax",
    "senegal", "dakar", "ivory-coast", "cote-d-ivoire", "abidjan",
    "madagascar", "antananarivo", "mauritius", "maurice", "cameroon", "douala", "yaounde",
    "algeria", "algerie", "alger", "algiers",
    "japan", "japon", "tokyo", "osaka", "yokohama",
    "china", "chine", "shanghai", "beijing", "pekin", "shenzhen", "hong-kong",
    "korea", "seoul", "taiwan", "taipei",
    "singapore", "singapour", "malaysia", "kuala-lumpur", "thailand", "bangkok", "vietnam",
    "dubai", "uae", "abu-dhabi", "qatar", "doha", "saudi", "riyadh", "israel", "tel-aviv",
    "india", "inde", "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad", "pune", "chennai",
    "brazil", "bresil", "sao-paulo", "rio",
    "mexico", "mexique", "argentina", "buenos-aires", "colombia", "bogota", "chile", "santiago",
    "australia", "australie", "sydney", "melbourne", "brisbane",
    "saint-domingue", "santo-domingo",
    "romania", "roumanie", "bucharest", "bucarest", "cluj",
    "hungary", "hongrie", "budapest",
    "greece", "grece", "athens", "athenes",
    "turkey", "turquie", "istanbul", "ankara",
    "bulgaria", "sofia", "croatia", "zagreb", "serbia", "belgrade", "slovakia", "bratislava",
}

FOREIGN_JOB_MARKERS: set[str] = {
    "werkstudent",
    "praktikum",
    "vollzeit",
    "teilzeit",
    "stellenangebot",
    "schwerpunkt",
    "referent",
    "mitarbeiter",
    "ausbildung",
    "trainee-program-de",
}

_FOREIGN_GENDER_RE = re.compile(
    r"(?:^|[\s\-_/(])(?:m[-/]w[-/]d|w[-/]m[-/]d|m[-/]f[-/]d|f[-/]m[-/]d|d[-/]m[-/]w|m[-/]w[-/]x)(?:$|[\s\-_/):,])",
    re.IGNORECASE,
)

# Pre-sorted multi-word entries (longest first) for reliable phrase extraction.
_MULTI_WORD_FRENCH = sorted(
    (c for c in FRENCH_CITIES_AND_REGIONS if "-" in c),
    key=len,
    reverse=True,
)
_SINGLE_WORD_FRENCH = {c for c in FRENCH_CITIES_AND_REGIONS if "-" not in c}
_MULTI_WORD_FOREIGN = sorted(
    (c for c in FOREIGN_LOCATION_TOKENS if "-" in c),
    key=len,
    reverse=True,
)
_SINGLE_WORD_FOREIGN = {c for c in FOREIGN_LOCATION_TOKENS if "-" not in c}

# Ambiguous short tokens that should only count as foreign inside location fields, not general prose titles.
_AMBIGUOUS_FOREIGN_IN_TITLE = {"us", "uk", "gb", "ny", "sf", "ca", "la", "de", "es", "it", "pt", "be", "ch", "nl", "pl", "cz", "ie", "at", "se", "no", "fi", "dk", "eu"}

DEFAULT_SENIOR_EXCLUDE_TERMS: list[str] = [
    "senior",
    "sr",
    "confirme",
    "experimente",
    "lead",
    "principal",
    "staff",
    "head of",
    "director",
    "directeur",
    "directrice",
    "vp",
    "vice president",
    "chief",
    "cpo",
    "cto",
    "coo",
    "ceo",
    "partner",
    "architect",
    "architecte",
    "expert",
    "group product",
    "executive",
    "responsable de departement",
    "directeur de projet",
    "manager confirme",
    "manager experimente",
]

_SENIOR_YEARS_RE = re.compile(
    r"\b(?:[5-9]|1\d)\s*\+?\s*(?:ans|years|yrs)\b",
    re.IGNORECASE,
)

_JUNIOR_TITLE_PATTERNS = re.compile(
    r"\b(?:junior|jr|graduate|entry[- ]level|associate|assistant|assistante|debutant|"
    r"jeune[- ]diplome|proxy|analyst|analyste|coordinator|coordinateur|coordinatrice|"
    r"charge[- ]de|chargee[- ]de|0[- ]2|1[- ]2|1[- ]3|premiere[- ]experience)\b",
    re.IGNORECASE,
)

_CONTRACT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Stage", re.compile(r"\b(?:stage|stagiaire|cesure|fin[- ]d[- ]etudes|internship|intern|praktikum)\b", re.IGNORECASE)),
    ("Alternance", re.compile(r"\b(?:alternance|alternant|alternante|apprentissage|apprenti|apprentice|apprenticeship|werkstudent|contrat[- ]pro)\b", re.IGNORECASE)),
    ("VIE", re.compile(r"\b(?:vie|via|v\s+i\s+e|v\s+i\s+a)\b", re.IGNORECASE)),
    ("Freelance", re.compile(r"\b(?:freelance|independant|consultant[- ]independant)\b", re.IGNORECASE)),
    ("CDD", re.compile(r"\bcdd\b", re.IGNORECASE)),
    ("CDI", re.compile(r"\bcdi\b", re.IGNORECASE)),
    ("Stage", re.compile(r"\b(?:these|doctorat|phd)\b", re.IGNORECASE)),
]

_POSTAL_CODE_RE = re.compile(r"\b(0[1-9]|[1-8]\d|9[0-5])\d{3}\b")
_DEPT_PARENS_RE = re.compile(r"\(\s*(0[1-9]|[1-8]\d|9[0-5])\s*\)")
_DEPT_SUFFIX_RE = re.compile(
    r"^(.+?)\s+[-–—]\s+(0[1-9]|[1-8]\d|9[0-5]|2[AB]|97[1-6])\s*$",
    re.IGNORECASE,
)

# Map common French short region/alias tokens to clean display names.
_DISPLAY_MAP = {
    "paca": "PACA",
    "ile-de-france": "Île-de-France",
    "la-defense": "La Défense",
    "puteaux-la-defense": "Puteaux - La Défense",
    "sophia-antipolis": "Sophia-Antipolis",
    "sophia": "Sophia-Antipolis",
    "france": "France",
}


_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def fold_and_slugify(text: str) -> str:
    """Lowercase, strip accents, and turn separators into single hyphens."""
    if not text:
        return ""
    return _NON_ALNUM_RE.sub("-", fold_accents(text.lower())).strip("-")


def humanize_french_location(slug: str) -> str:
    raw = (slug or "").strip("- ").lower()
    if not raw:
        return ""
    if raw in _DISPLAY_MAP:
        return _DISPLAY_MAP[raw]
    parts = [p for p in raw.split("-") if p]
    joiners = {"de", "du", "des", "la", "le", "les", "en", "et", "sur", "sous", "d"}
    out = [
        p if (i > 0 and p in joiners) else p.capitalize()
        for i, p in enumerate(parts)
    ]
    if len(out) > 1:
        return "-".join(out)
    return out[0]


def has_foreign_marker(text: str, *, strict_short_codes: bool = False) -> bool:
    """Return True if text contains a foreign country/city or German/non-FR job marker."""
    if not text:
        return False
    if _FOREIGN_GENDER_RE.search(text):
        return True

    slug = fold_and_slugify(text)
    if not slug:
        return False
    padded = f"-{slug}-"
    tokens = set(slug.split("-"))

    if tokens.intersection(FOREIGN_JOB_MARKERS):
        return True

    for phrase in _MULTI_WORD_FOREIGN:
        if f"-{phrase}-" in padded:
            return True

    foreign_singles = _SINGLE_WORD_FOREIGN
    if not strict_short_codes:
        foreign_singles = foreign_singles - _AMBIGUOUS_FOREIGN_IN_TITLE

    # Avoid false positive on English preposition/pronoun "us" unless in strict location mode.
    if tokens.intersection(foreign_singles):
        return True

    return False


def extract_french_location(text: str) -> str:
    """Extract and humanize a French city/region name or 'France' from text, else ''."""
    if not text:
        return ""
    slug = fold_and_slugify(text)
    if not slug:
        return ""
    padded = f"-{slug}-"

    # Prefer specific multi-word cities/regions before generic single tokens.
    for phrase in _MULTI_WORD_FRENCH:
        if phrase == "france":
            continue
        if f"-{phrase}-" in padded:
            return humanize_french_location(phrase)

    # Check single-word cities (skip generic 'france' until last).
    tokens = slug.split("-")
    for tok in tokens:
        if tok != "france" and tok in _SINGLE_WORD_FRENCH:
            return humanize_french_location(tok)

    # Check HelloWork-style "City - NN" department suffixes (e.g., "Morlaix - 29", "Ajaccio - 2A").
    dept_match = _DEPT_SUFFIX_RE.match(text.strip())
    if dept_match:
        city_part = dept_match.group(1).strip(" -–—,")
        if city_part:
            return city_part
        return "France"

    # Check French postal codes (e.g., 75008, 69002) or department parens (e.g., (75)).
    if _POSTAL_CODE_RE.search(text) or _DEPT_PARENS_RE.search(text):
        return "France"

    if "france" in tokens:
        return "France"

    return ""


def is_in_france(location: str, extra_text: str = "") -> tuple[bool, str]:
    """Strictly verify a listing is located in France.

    Returns (True, normalized_location) only when there are NO foreign markers
    AND there is positive French city/region/'France'/postal-code evidence.
    """
    loc = (location or "").strip()
    extra = (extra_text or "").strip()

    # Reject immediately on any foreign location/marker.
    if loc and has_foreign_marker(loc, strict_short_codes=True):
        return False, ""
    if extra and has_foreign_marker(extra, strict_short_codes=False):
        return False, ""

    # Positive French evidence from explicit location field first.
    if loc:
        found = extract_french_location(loc)
        if found:
            return True, found

    # Fallback to extra_text (e.g. URL slug) only when location is missing or generic.
    if extra:
        found = extract_french_location(extra)
        if found:
            return True, found

    return False, ""


def is_entry_level_title(
    text: str,
    exclude_terms: Optional[list[str]] = None,
) -> bool:
    """Return True if the job title does not contain excluded senior/leadership terms."""
    if not text:
        return True
    terms = DEFAULT_SENIOR_EXCLUDE_TERMS if exclude_terms is None else exclude_terms
    norm = fold_and_slugify(text).replace("-", " ")
    if _SENIOR_YEARS_RE.search(norm):
        return False

    padded = f" {norm} "
    for raw_term in terms:
        t = fold_and_slugify(raw_term).replace("-", " ")
        if not t:
            continue
        if f" {t} " in padded:
            return False
    return True


def is_explicit_junior_title(text: str) -> bool:
    """Return True if the title explicitly signals entry-level/junior/graduate."""
    if not text:
        return False
    norm = fold_and_slugify(text).replace("-", " ")
    return bool(_JUNIOR_TITLE_PATTERNS.search(norm))


def infer_contract_from_text(text: str) -> str:
    """Infer contract type label from a URL slug or job title."""
    if not text:
        return ""
    norm = fold_and_slugify(text).replace("-", " ")
    for label, rx in _CONTRACT_PATTERNS:
        if rx.search(norm):
            return label
    return ""


_KEYWORD_STEM_MAP: dict[str, str] = {
    "cheffe": "chef",
    "cheffes": "chef",
    "chargee": "charge",
    "chargees": "charge",
    "consultante": "consultant",
    "consultantes": "consultant",
    "coordinatrice": "coordinateur",
    "coordinatrices": "coordinateur",
    "fonctionnelle": "fonctionnel",
    "fonctionnelles": "fonctionnel",
    "ingenieure": "ingenieur",
    "ingenieures": "ingenieur",
    "operationnelle": "operationnel",
    "operationnelles": "operationnel",
    "digitale": "digital",
    "digitales": "digital",
    "numeriques": "numerique",
}


def normalize_keyword_token(token: str) -> str:
    """Normalize French feminine/inclusive and plural role tokens to a canonical stem."""
    tok = (token or "").strip().lower()
    if not tok:
        return ""
    if tok in _KEYWORD_STEM_MAP:
        return _KEYWORD_STEM_MAP[tok]
    if len(tok) >= 5 and tok.endswith("s") and not tok.endswith(("ss", "us", "is", "ops")):
        return tok[:-1]
    return tok


def keyword_matches_text(keyword: str, text: str) -> bool:
    """Accent-insensitive whole-word keyword matcher supporting slugs, plurals, and inclusive forms."""
    kw_slug = fold_and_slugify(keyword)
    if not kw_slug:
        return False
    text_slug = fold_and_slugify(text)
    if not text_slug:
        return False

    if f"-{kw_slug}-" in f"-{text_slug}-":
        return True

    kw_tokens = [normalize_keyword_token(t) for t in kw_slug.split("-") if t]
    text_tokens = {normalize_keyword_token(t) for t in text_slug.split("-") if t}
    return all(tok in text_tokens for tok in kw_tokens)
