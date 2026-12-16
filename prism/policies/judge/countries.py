"""Canonical country labels shared by discovery, scoring, and the app."""

import re

import pycountry


_COUNTRY_ALIASES = {
    "sg": "Singapore",
    "singapore": "Singapore",
    "us": "United States",
    "usa": "United States",
    "u.s.": "United States",
    "u.s.a.": "United States",
    "united states": "United States",
    "united states of america": "United States",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "gb": "United Kingdom",
    "gbr": "United Kingdom",
    "great britain": "United Kingdom",
    "united kingdom": "United Kingdom",
    "cn": "China",
    "chn": "China",
    "prc": "China",
    "china": "China",
    "mainland china": "China",
    "中国": "China",
    "中國": "China",
    "hk": "Hong Kong",
    "hkg": "Hong Kong",
    "hong kong": "Hong Kong",
    "hong kong sar": "Hong Kong",
    "香港": "Hong Kong",
    "au": "Australia",
    "aus": "Australia",
    "ca": "Canada",
    "can": "Canada",
    "de": "Germany",
    "deu": "Germany",
    "ger": "Germany",
    "bn": "Brunei",
    "brn": "Brunei",
    "brunei darussalam": "Brunei",
    "kh": "Cambodia",
    "khm": "Cambodia",
    "id": "Indonesia",
    "idn": "Indonesia",
    "in": "India",
    "ind": "India",
    "jp": "Japan",
    "jpn": "Japan",
    "kr": "South Korea",
    "kor": "South Korea",
    "republic of korea": "South Korea",
    "south korea": "South Korea",
    "la": "Laos",
    "lao": "Laos",
    "lao pdr": "Laos",
    "my": "Malaysia",
    "mys": "Malaysia",
    "mm": "Myanmar",
    "mmr": "Myanmar",
    "ph": "Philippines",
    "phl": "Philippines",
    "the philippines": "Philippines",
    "th": "Thailand",
    "tha": "Thailand",
    "tl": "Timor-Leste",
    "tls": "Timor-Leste",
    "east timor": "Timor-Leste",
    "vn": "Vietnam",
    "vnm": "Vietnam",
    "viet nam": "Vietnam",
    "nl": "Netherlands",
    "nld": "Netherlands",
    "the netherlands": "Netherlands",
    "netherlands": "Netherlands",
    "il": "Israel",
    "isr": "Israel",
    "global": "Global",
    "ae": "United Arab Emirates",
    "are": "United Arab Emirates",
    "uae": "United Arab Emirates",
    "cz": "Czechia",
    "cze": "Czechia",
    "czech republic": "Czechia",
    "ru": "Russia",
    "rus": "Russia",
    "russian federation": "Russia",
    "tr": "Türkiye",
    "tur": "Türkiye",
    "turkey": "Türkiye",
    "turkiye": "Türkiye",
    "türkiye": "Türkiye",
    "t-rkiye": "Türkiye",
    "tw": "Taiwan",
    "twn": "Taiwan",
    "taiwan, province of china": "Taiwan",
    "ir": "Iran",
    "irn": "Iran",
    "iran, islamic republic of": "Iran",
    "bo": "Bolivia",
    "bol": "Bolivia",
    "bolivia, plurinational state of": "Bolivia",
    "ve": "Venezuela",
    "ven": "Venezuela",
    "venezuela, bolivarian republic of": "Venezuela",
    "tz": "Tanzania",
    "tza": "Tanzania",
    "tanzania, united republic of": "Tanzania",
    "md": "Moldova",
    "mda": "Moldova",
    "moldova, republic of": "Moldova",
    "sy": "Syria",
    "syr": "Syria",
    "syrian arab republic": "Syria",
    "ci": "Côte d'Ivoire",
    "civ": "Côte d'Ivoire",
    "ivory coast": "Côte d'Ivoire",
    "côte d’ivoire": "Côte d'Ivoire",
    "cd": "Democratic Republic of the Congo",
    "cod": "Democratic Republic of the Congo",
    "congo, the democratic republic of the": "Democratic Republic of the Congo",
    "democratic republic of congo": "Democratic Republic of the Congo",
    "dr congo": "Democratic Republic of the Congo",
    "cg": "Republic of the Congo",
    "cog": "Republic of the Congo",
    "congo": "Republic of the Congo",
    "kp": "North Korea",
    "prk": "North Korea",
    "korea, democratic people's republic of": "North Korea",
    "ps": "Palestine",
    "pse": "Palestine",
    "palestine, state of": "Palestine",
    "va": "Vatican City",
    "vat": "Vatican City",
    "holy see (vatican city state)": "Vatican City",
    "cv": "Cabo Verde",
    "cpv": "Cabo Verde",
    "cape verde": "Cabo Verde",
    "sz": "Eswatini",
    "swz": "Eswatini",
    "swaziland": "Eswatini",
    "mk": "North Macedonia",
    "mkd": "North Macedonia",
    "macedonia": "North Macedonia",
    "macao": "Macau",
}


# Prefer short, commonly used labels over ISO's formal names. ISO lookup still
# provides comprehensive aliases and alpha-2/alpha-3 support for every country.
_ISO_DISPLAY_OVERRIDES = {
    "BRN": "Brunei",
    "HKG": "Hong Kong",
    "IRN": "Iran",
    "LAO": "Laos",
    "MAC": "Macau",
    "MDA": "Moldova",
    "PRK": "North Korea",
    "RUS": "Russia",
    "KOR": "South Korea",
    "SYR": "Syria",
    "TWN": "Taiwan",
    "TZA": "Tanzania",
    "TLS": "Timor-Leste",
    "TUR": "Türkiye",
    "ARE": "United Arab Emirates",
    "GBR": "United Kingdom",
    "USA": "United States",
    "VEN": "Venezuela",
    "VNM": "Vietnam",
}


def canonical_country(value: str) -> str:
    """Return one display label for common country names and ISO aliases."""
    text = re.sub(r"\s+", " ", str(value or "").strip())
    if not text:
        return ""
    alias = _COUNTRY_ALIASES.get(text.casefold())
    if alias:
        return alias
    try:
        country = pycountry.countries.lookup(text)
    except LookupError:
        country = None
    if country is not None:
        return _ISO_DISPLAY_OVERRIDES.get(country.alpha_3, country.name)
    # Preserve non-Latin labels that do not have a reviewed mapping. For
    # ordinary Latin country names, repair accidental all-lower/all-upper case.
    if any(ord(char) > 127 for char in text):
        return text
    if text.islower() or text.isupper():
        return text.title()
    return text


def country_code(value: str) -> str:
    """Return the ISO alpha-2 code for a supported country label or alias."""
    label = canonical_country(value)
    if not label or label.casefold() in {"global", "regional", "asean"}:
        return ""
    try:
        return pycountry.countries.lookup(label).alpha_2
    except LookupError:
        for country in pycountry.countries:
            if _ISO_DISPLAY_OVERRIDES.get(country.alpha_3) == label:
                return country.alpha_2
    return ""


def country_tld(value: str) -> str:
    """Return a country's ccTLD, derived from its ISO alpha-2 code."""
    code = country_code(value)
    return f".{code.lower()}" if code else ""


def iso_country_labels() -> dict[str, str]:
    """Return case-folded ISO names and codes mapped to canonical labels."""
    labels: dict[str, str] = {}
    for country in pycountry.countries:
        display = _ISO_DISPLAY_OVERRIDES.get(country.alpha_3, country.name)
        for key in {
            country.alpha_2, country.alpha_3, country.name,
            getattr(country, "official_name", ""),
            getattr(country, "common_name", ""), display,
        }:
            if key:
                labels[str(key).casefold()] = display
    labels.update(_COUNTRY_ALIASES)
    return labels
