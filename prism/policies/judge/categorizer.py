"""Classify candidates into the configured judge categories.

Categories: industry, policymaker, academic, vc, tto.
A manual `judge_category_hint` on the input row always wins (confidence 1.0).
Otherwise keyword scoring over title + organization + bio decides, and the
margin between the top two categories sets the confidence.
"""

import re

from .discovery.language_packs import compile_vocabulary

from .config import JUDGE_CATEGORIES, canonical_category

_SIGNALS = {
    "tto": [
        (r"\btechnology transfer\b", 5),
        (r"\bknowledge transfer\b", 5),
        (r"\btechnology (?:licensing|commerciali[sz]ation)\b", 5),
        (r"\bcommerciali[sz]ation\b", 3),
        (r"\btechnology management\b", 3),
        (r"\btechnology portfolio\b", 3),
        (r"\btechnology advancement\b", 3),
        (r"\bip (?:agreements?|portfolio)\b", 4),
        (r"\blicensing(?: and ventures?)?\b", 3),
        (r"\bintellectual property\b", 2), (r"\bip management\b", 3),
        (r"\bip & licensing\b", 4), (r"\bspin-?offs? licensing\b", 4),
        (r"\bresearch translation\b", 3), (r"\bventure creation\b", 2),
        (r"\btechnology transfer office\b", 5),
        (r"\btechnologietransfer\b", 5), (r"\btransfert de technologie\b", 5),
        (r"\bvalorisation\b", 3), (r"\bausgründungen\b", 3),
        (r"\bpatente? und lizenzen\b", 4), (r"\btekniköverföring\b", 5),
        (r"\bnyttiggörande\b", 3), (r"\binnovationsstöd\b", 3),
        (r"\btransferencia de tecnolog[íi]a\b", 5), (r"\btransferencia tecnol[óo]gica\b", 5),
        (r"\btransferencia y desarrollo\b", 4), (r"\bvinculaci[óo]n tecnol[óo]gica\b", 4),
        (r"\bag[êe]ncia de inova[çc][ãa]o\b", 5), (r"\bpropriedade intelectual\b", 3),
        (r"\bpropiedad intelectual\b", 3), (r"\blicenciamiento\b", 3),
        (r"\bchuyển giao công nghệ\b", 5), (r"\bchuyển giao tri thức\b", 5),
        (r"\bsở hữu trí tuệ\b", 3), (r"\bthương mại hóa\b", 3),
        (r"\btechnology business incubator\b", 4), (r"\btechnology licensing office\b", 5),
        (r"نقل التكنولوجيا", 5), (r"الملكية الفكرية", 3), (r"تسويق التكنولوجيا", 4),
        (r"העברת טכנולוגיה", 5), (r"מסחור טכנולוגיות", 5), (r"קניין רוחני", 3),
        (r"\buhawilishaji teknolojia\b", 5), (r"\buhamishaji teknolojia\b", 5),
        (r"\bmiliki bunifu\b", 3), (r"\btegnologie-oordrag\b", 5),
        (r"\bkommersialisering\b", 3), (r"\bintellektuele eiendom\b", 3),
        (r"የቴክኖሎጂ ሽግግር", 5), (r"የአእምሮአዊ ንብረት", 3),
    ],
    "vc": [
        (r"\bventure capital\b", 3), (r"\bventures?\b", 2), (r"\bvc\b", 3),
        (r"\bgeneral partner\b", 3), (r"\bmanaging partner\b", 2),
        (r"\binvestment(s)?\b", 2), (r"\binvestor\b", 2), (r"\bfund\b", 2),
        (r"\bcapital\b", 2), (r"\bprivate equity\b", 2),
        (r"\bimpact invest", 3), (r"\bportfolio\b", 1),
    ],
    "policymaker": [
        (r"\bministry\b", 3), (r"\bminister\b", 3), (r"\bgovernment\b", 3),
        (r"\bagency\b", 2), (r"\bauthority\b", 3), (r"\bstatutory board\b", 3),
        (r"\bpublic service\b", 2), (r"\bregulator\b", 3), (r"\bpolicy\b", 3),
        (r"\ba\*star\b", 3), (r"\bnational\b", 1), (r"\bpermanent secretary\b", 3),
        (r"\b(edb|imda|nea|pub|ema|bca|lta|mpa|caas|htx|jtc|moh|mti|mas)\b", 3),
        (r"\benterprise singapore\b", 3), (r"\binnovate uk\b", 3),
        (r"\bcentre for liveable cities\b", 3),
    ],
    "academic": [
        (r"\bprofessor\b", 3), (r"\bprof\b", 3), (r"\bemeritus\b", 3),
        (r"\buniversity\b", 3), (r"\bdean\b", 3), (r"\bfaculty\b", 3),
        (r"\bschool of\b", 2), (r"\bresearch institute\b", 2),
        (r"\bacadem", 3), (r"\blecturer\b", 2), (r"\bphd\b", 1),
        (r"\b(nus|ntu|smu|sutd|insead|eth|mit|stanford)\b", 2),
        (r"\bcollege\b", 2), (r"\bdepartment of\b", 2),
    ],
    "founder": [
        (r"\bfounder\b", 3), (r"\bco[- ]?founder\b", 3),
        (r"\bfounding\b", 2), (r"\bentrepreneur\b", 3),
        (r"\bstartup\b", 1), (r"\bfounded\b", 2),
    ],
    "corporate_leader": [
        (r"\bchief executive officer\b", 3), (r"\bceo\b", 3),
        (r"\bchief operating officer\b", 3), (r"\bcoo\b", 3),
        (r"\bchief technology officer\b", 3), (r"\bcto\b", 3),
        (r"\bchief information officer\b", 3), (r"\bcio\b", 3),
        (r"\bchief digital officer\b", 3), (r"\bcdo\b", 3),
        (r"\bchief sustainability officer\b", 3), (r"\bcso\b", 3),
        (r"\bchief innovation officer\b", 3),
        (r"\bchief financial officer\b", 3), (r"\bcfo\b", 3),
        (r"\bchief human resources? officer\b", 3), (r"\bchro\b", 3),
        (r"\bchief legal officer\b", 3), (r"\bchief risk officer\b", 3),
        (r"\bchief investment officer\b", 3),
        (r"\bgroup (chief|ceo|president)\b", 2),
        (r"\bregional (ceo|president|managing director)\b", 3),
        (r"\bcountry (ceo|president|managing director|general manager)\b", 3),
        (r"\bpresident\b", 3), (r"\bchief representative\b", 2),
        (r"\bmanaging director\b", 2),
        (r"\bexecutive vice president\b", 2), (r"\bevp\b", 2),
        (r"\bsenior vice president\b", 2), (r"\bsvp\b", 2),
        (r"\bhead of (innovation|technology|digital|sustainability|strategy|"
         r"transformation|corporate ventures?)\b", 3),
        (r"\bgroup head of\b", 3),
        (r"\bhead,\s*[a-z]", 2),
        (r"\bhead of (operations|commercial|business development|"
         r"human resources?|infrastructure)\b", 2),
        (r"\bcorporate (innovation|ventures?|strategy|sustainability)\b", 2),
    ],
}

_CORPORATE_EXECUTIVE_TITLE_RE = re.compile(
    r"\b(chief executive officer|ceo|chief operating officer|coo|"
    r"chief technology officer|cto|chief information officer|cio|"
    r"chief digital officer|cdo|chief sustainability officer|cso|"
    r"chief innovation officer|chief financial officer|cfo|"
    r"chief human resources? officer|chro|chief legal officer|"
    r"chief risk officer|chief investment officer|president|"
    r"managing director|executive vice president|evp|"
    r"senior vice president|svp|group head of)\b|\bhead,\s*[a-z]"
)
_FOUNDER_TITLE_RE = re.compile(r"\b(co[- ]?)?founder\b|\bfounding\b")
_VC_TITLE_RE = re.compile(
    r"\b(general partner|managing partner|venture capitalist|vc partner)\b"
)
_TTO_ROLE_RE = re.compile(
    r"\b(technology transfer|knowledge transfer|technology licensing|"
    r"technology commerciali[sz]ation|commerciali[sz]ation|ip management|"
    r"research translation|venture creation|technology management|"
    r"technology portfolio|technology advancement|"
    r"ip\s+(?:agreements?|portfolio)|technologietransfer|"
    r"transfert de technologie|valorisation|ip & licensing|spin-?offs? licensing|"
    r"patente? und lizenzen|tekniköverföring|innovationsstöd|"
    r"transferencia de tecnolog[íi]a|transferencia tecnol[óo]gica|"
    r"transferencia y desarrollo|vinculaci[óo]n tecnol[óo]gica|"
    r"ag[êe]ncia de inova[çc][ãa]o|propriedade intelectual|propiedad intelectual|"
    r"chuyển giao công nghệ|chuyển giao tri thức|sở hữu trí tuệ|thương mại hóa|"
    r"technology business incubator|technology licensing office|"
    r"نقل التكنولوجيا|تسويق التكنولوجيا|الملكية الفكرية|"
    rf"העברת טכנולוגיה|מסחור טכנולוגיות|קניין רוחני)|"
    rf"(?:{compile_vocabulary('tto').pattern})",
    re.I,
)


def _score(category: str, text: str) -> int:
    return sum(
        weight for pattern, weight in _SIGNALS[category]
        if re.search(pattern, text)
    )


def categorize(title: str, organization: str, bio: str = "", hint: str = "") -> tuple[str, float]:
    """Return (judge_category, confidence 0-1)."""
    hint = canonical_category(hint)
    if hint in JUDGE_CATEGORIES:
        return hint, 1.0

    title_text = title.lower()
    organization_text = organization.lower()
    text = " ".join(filter(None, [title, organization, bio])).lower()

    # University TTO leaders would otherwise be classified as academics just
    # because their employer is a university. Their operational technology-
    # transfer remit is the stronger signal for this dedicated category.
    if _TTO_ROLE_RE.search(text):
        return "tto", 1.0

    # A person's current executive title is stronger evidence than incidental
    # words in a roster biography (for example, a COO described as a platform
    # founder, or a regional president whose remit includes investments).
    # Preserve the institutional categories when the employer itself clearly
    # identifies a government, university, or investment organisation.
    if (_CORPORATE_EXECUTIVE_TITLE_RE.search(title_text)
            and not _FOUNDER_TITLE_RE.search(title_text)):
        if _score("policymaker", organization_text) >= 3:
            return "policymaker", 1.0
        if _score("academic", organization_text) >= 2:
            return "academic", 1.0
        if (_VC_TITLE_RE.search(title_text)
                or _score("vc", organization_text) >= 2):
            return "vc", 1.0
        return "industry", 1.0

    scores = {}
    for category, signals in _SIGNALS.items():
        scores[category] = sum(w for pattern, w in signals if re.search(pattern, text))

    # "Partner" alone is common in consulting, advisory and law firms. It is
    # a VC signal only when the surrounding organisation/bio identifies an
    # investment firm; General/Managing Partner remain explicit signals.
    if (re.search(r"\bpartner\b", title_text)
            and not re.search(r"\b(general|managing) partner\b", title_text)
            and re.search(
                r"\b(venture capital|ventures?|vc|private equity|investment "
                r"(?:firm|fund)|capital|fund)\b",
                " ".join(filter(None, [organization, bio])).lower(),
            )):
        scores["vc"] += 1

    combined = {}
    for category, score in scores.items():
        key = canonical_category(category)
        combined[key] = max(score, combined.get(key, 0))
    ranked = sorted(combined.items(), key=lambda kv: kv[1], reverse=True)
    best_cat, best = ranked[0]
    second = ranked[1][1]
    if best == 0:
        return "unclassified", 0.0
    # Industry and investing signals may both apply to the same person.
    confidence = min(1.0, 0.4 + 0.6 * (best - second) / max(best, 1))
    return best_cat, round(confidence, 2)
