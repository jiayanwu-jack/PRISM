"""Central configuration for the judge sourcing pipeline."""

from dataclasses import dataclass, field
from pathlib import Path
import re

EVENT_YEAR = 2027
DEFAULT_EVENT_DATES = "2027, Singapore (exact dates to be confirmed)"


def standardise_event_dates(value: str) -> str:
    """Do not carry a previous event's month/day into the confirmed 2027 event."""
    value = str(value or "").strip()
    years = re.findall(r"\b20\d{2}\b", value)
    if not value or any(year != str(EVENT_YEAR) for year in years):
        return DEFAULT_EVENT_DATES
    return value if str(EVENT_YEAR) in years else f"{EVENT_YEAR}, {value}"

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"

JUDGE_CATEGORIES = [
    "industry", "policymaker", "academic", "vc", "tto",
]

# Older profiles, imports and role evidence use separate industry labels.
CATEGORY_ALIASES = dict.fromkeys((
    "founder", "founders", "startup_founder", "startup_founders", "start_up_founder", "start_up_founders",
    "corporate_leader", "corporate_leaders", "industry_executive", "industry_executives",
), "industry")


def canonical_category(value: str) -> str:
    """Return the canonical internal category for current and legacy labels."""
    category = re.sub(r"[\s-]+", "_", str(value or "").strip().casefold())
    return CATEGORY_ALIASES.get(category, category)


CATEGORY_LABELS = {
    "industry": "Industry",
    "policymaker": "Policymaker with startup-relevant portfolio",
    "academic": "Academic in business or a selected sector",
    "vc": "Venture capitalist",
    "tto": "Senior technology transfer and commercialisation professional",
}

# Minimum seniority score (0-100) for a candidate to be shortlist-eligible.
DEFAULT_MIN_SENIORITY = 60

# Composite score weights; must sum to 1.0. Warm path is intentionally not a
# ranking component; returning 12th-event candidates are handled by filters.
DEFAULT_WEIGHTS = {
    "seniority": 0.45,
    "sector_fit": 0.30,
    "category_confidence": 0.25,
}


@dataclass
class PipelineConfig:
    candidates_csv: Path = DATA_DIR / "candidates_input.csv"
    previous_judges_csv: Path = DATA_DIR / "previous_judges.csv"
    sector_taxonomy_csv: Path = DATA_DIR / "sector_taxonomy.csv"
    sector_reviews_csv: Path = DATA_DIR / "candidate_sector_reviews.csv"
    seed_sources_csv: Path = DATA_DIR / "seed_sources.csv"
    output_dir: Path = Path("outputs") / "latest"
    include_previous: bool = True
    min_seniority: int = DEFAULT_MIN_SENIORITY
    weights: dict = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    event_name: str = "13th Lee Kuan Yew Global Business Plan Competition"
    event_host: str = "SMU Institute of Innovation & Entrepreneurship"
    event_dates: str = DEFAULT_EVENT_DATES
    reply_contact: str = ""
    # Kept off for direct library callers/tests; the CLI and app enable the
    # incremental stage explicitly. Routine score-only rebuilds then remain
    # network-free unless a newly appended row is still unchecked.
    enrich_profile_links: bool = False
    refresh_profile_links: bool = False
    profile_backend: str = "deepseek"
    profile_model: str = ""
    profile_max_pages: int = 200
    # Official TTO profile/portfolio reading is an optional network stage.
    # Static multilingual and specialised-institution rules always run.
    enrich_tto_sector_profiles: bool = False
    tto_sector_max_pages: int = 80

    def __post_init__(self):
        self.event_dates = standardise_event_dates(self.event_dates)
