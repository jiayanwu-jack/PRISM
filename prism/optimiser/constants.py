MANDATORY_ROLES = (
    "Academic",
    "VC",
    "Industry",
    "Government",
)

JUDGE_PROFILE_TYPES = (
    "Academic",
    "VC",
    "Industry",
    "Government",
    "Entrepreneur",
)

# Backward-compatible name used by older UI and import code.  It now means the
# four roles that every startup panel must contain, not a judge's permanent
# category.  A judge can qualify for more than one role through experience.
JUDGE_CATEGORIES = MANDATORY_ROLES

# Generated shared definition; update with scripts/sync_competition_focus.py.
import json
from pathlib import Path

_FOCUS = json.loads((Path(__file__).parent / 'data/focus_areas_2027.json').read_text(encoding='utf-8'))
SECTORS = tuple(area['name'] for area in _FOCUS['areas'])
SECTOR_DEFINITION_SOURCE = _FOCUS['source_url']
SECTOR_LABEL_ALIASES = {alias: area['name'] for area in _FOCUS['areas'] for alias in area['aliases']}
SECTOR_DEFINITIONS = {area['name']: area['description'] for area in _FOCUS['areas']}

SECTOR_CLASSIFICATION_RULES = (
    "Classify the startup's primary customer problem and intended outcome, not "
    "merely the enabling technology it uses.",
    "Use Emerging Tech only when no application-specific focus area is better "
    "supported; AI, robotics or advanced materials alone are not sufficient.",
    "Choose one primary sector with the strongest direct evidence. Add a secondary "
    "sector only when the deck supports a distinct, material second application.",
    "Do not use generic claims such as sustainable, green, smart or AI-powered as "
    "sector evidence without a concrete problem, product or outcome.",
)

COMPETITION_STAGE_GUIDANCE = (
    "Pre-Revenue covers ideation through an MVP that has not launched.",
    "Revenue Generating covers launched startups with initial sales that are "
    "seeking more customers, scaling or entering new markets.",
    "The competition's phrase 'up to Series A' is an eligibility boundary, not "
    "evidence that a startup has completed a Series A round.",
)

SECTOR_TOPICS = {area['name']: tuple(area['topics']) for area in _FOCUS['areas']}

STAGES = (
    "Pre-Revenue",
    "Revenue Generating",
    "Seed Funding",
    "Series A/B",
    "Late-Stage startups",
)

GEOGRAPHIES = (
    "Africa",
    "Asia-Pacific",
    "Europe",
    "Latin America",
    "Middle East",
    "North America",
)

# The judge profile form exposes only the six regions above. Pitch decks often
# name countries or use a more granular subregion, so extraction normalises these
# aliases before validating the shared matching taxonomy. The original country
# or phrase remains in the evidence excerpt for audit and human review.
GEOGRAPHY_ALIASES = {
    # Africa
    "africa": "Africa",
    "algeria": "Africa",
    "egypt": "Africa",
    "ethiopia": "Africa",
    "ghana": "Africa",
    "kenya": "Africa",
    "morocco": "Africa",
    "nigeria": "Africa",
    "south africa": "Africa",
    "tanzania": "Africa",
    "uganda": "Africa",
    # Asia-Pacific
    "asia pacific": "Asia-Pacific",
    "asia-pacific": "Asia-Pacific",
    "apac": "Asia-Pacific",
    "australia": "Asia-Pacific",
    "bangladesh": "Asia-Pacific",
    "brunei": "Asia-Pacific",
    "cambodia": "Asia-Pacific",
    "china": "Asia-Pacific",
    "east asia": "Asia-Pacific",
    "hong kong": "Asia-Pacific",
    "india": "Asia-Pacific",
    "indonesia": "Asia-Pacific",
    "japan": "Asia-Pacific",
    "laos": "Asia-Pacific",
    "malaysia": "Asia-Pacific",
    "myanmar": "Asia-Pacific",
    "new zealand": "Asia-Pacific",
    "north korea": "Asia-Pacific",
    "pakistan": "Asia-Pacific",
    "philippines": "Asia-Pacific",
    "singapore": "Asia-Pacific",
    "south asia": "Asia-Pacific",
    "south korea": "Asia-Pacific",
    "southeast asia": "Asia-Pacific",
    "south-east asia": "Asia-Pacific",
    "taiwan": "Asia-Pacific",
    "thailand": "Asia-Pacific",
    "vietnam": "Asia-Pacific",
    # Europe
    "austria": "Europe",
    "belgium": "Europe",
    "denmark": "Europe",
    "europe": "Europe",
    "finland": "Europe",
    "france": "Europe",
    "germany": "Europe",
    "ireland": "Europe",
    "italy": "Europe",
    "netherlands": "Europe",
    "norway": "Europe",
    "poland": "Europe",
    "portugal": "Europe",
    "spain": "Europe",
    "sweden": "Europe",
    "switzerland": "Europe",
    "united kingdom": "Europe",
    "uk": "Europe",
    # Latin America
    "argentina": "Latin America",
    "brazil": "Latin America",
    "chile": "Latin America",
    "colombia": "Latin America",
    "costa rica": "Latin America",
    "latin america": "Latin America",
    "mexico": "Latin America",
    "peru": "Latin America",
    # Middle East
    "bahrain": "Middle East",
    "israel": "Middle East",
    "jordan": "Middle East",
    "kuwait": "Middle East",
    "middle east": "Middle East",
    "oman": "Middle East",
    "qatar": "Middle East",
    "saudi arabia": "Middle East",
    "turkey": "Middle East",
    "türkiye": "Middle East",
    "uae": "Middle East",
    "united arab emirates": "Middle East",
    # North America
    "canada": "North America",
    "north america": "North America",
    "united states": "North America",
    "united states of america": "North America",
    "usa": "North America",
    "us": "North America",
}

# These labels cannot be converted into one judge-form region without making an
# arbitrary choice. They remain review items rather than broadening a match.
AMBIGUOUS_GEOGRAPHIES = frozenset(
    {
        "asia",
        "global",
        "global market",
        "international",
        "worldwide",
    }
)

ORGANISATION_TYPES = (
    "Academic",
    "Entrepreneur",
    "VC",
    "Industry",
    "Government",
)

REVENUE_GROUPS = (
    "Pre-Revenue",
    "Revenue Generating",
)

FUNCTIONAL_NEEDS = (
    "scientific validation",
    "regulatory strategy",
    "commercialisation",
    "fundraising",
    "go-to-market",
    "manufacturing scale-up",
    "public-sector procurement",
    "international expansion",
)

CATEGORY_FUNCTIONS = {
    "Entrepreneur": ("commercialisation", "go-to-market", "manufacturing scale-up"),
    "Government": ("regulatory strategy", "public-sector procurement", "international expansion"),
    "Academic": ("scientific validation", "regulatory strategy", "commercialisation"),
    "VC": ("fundraising", "go-to-market", "international expansion"),
    "Industry": ("commercialisation", "manufacturing scale-up", "go-to-market"),
}

DEFAULT_CONFIDENCE = {
    "sector": 0.90,
    "topic": 0.70,
    "stage": 0.80,
    "geography": 0.80,
    "functional": 0.65,
}
