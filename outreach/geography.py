"""Shared geographic coverage helpers for founder and judge outreach."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import pandas as pd
import plotly.graph_objects as go
import pycountry


_COUNTRY_OVERRIDES = {
    "brunei": ("Brunei", "BRN"),
    "hong kong": ("Hong Kong", "HKG"),
    "iran": ("Iran", "IRN"),
    "laos": ("Laos", "LAO"),
    "macau": ("Macau", "MAC"),
    "macao": ("Macau", "MAC"),
    "moldova": ("Moldova", "MDA"),
    "north korea": ("North Korea", "PRK"),
    "russia": ("Russia", "RUS"),
    "south korea": ("South Korea", "KOR"),
    "syria": ("Syria", "SYR"),
    "taiwan": ("Taiwan", "TWN"),
    "tanzania": ("Tanzania", "TZA"),
    "timor-leste": ("Timor-Leste", "TLS"),
    "turkey": ("Türkiye", "TUR"),
    "turkiye": ("Türkiye", "TUR"),
    "türkiye": ("Türkiye", "TUR"),
    "uae": ("United Arab Emirates", "ARE"),
    "united arab emirates": ("United Arab Emirates", "ARE"),
    "united states": ("United States", "USA"),
    "usa": ("United States", "USA"),
    "us": ("United States", "USA"),
    "united kingdom": ("United Kingdom", "GBR"),
    "uk": ("United Kingdom", "GBR"),
    "venezuela": ("Venezuela", "VEN"),
    "vietnam": ("Vietnam", "VNM"),
}

_COMPACT_COUNTRY_COORDINATES = {
    "BRN": (4.5353, 114.7277),
    "HKG": (22.3193, 114.1694),
    "MAC": (22.1987, 113.5439),
    "SGP": (1.3521, 103.8198),
}


@dataclass(frozen=True)
class CountryCoverage:
    counts: pd.DataFrame
    unmapped: pd.DataFrame
    total_contacts: int
    missing_count: int

    @property
    def mapped_count(self) -> int:
        return int(self.counts["contact_count"].sum()) if not self.counts.empty else 0

    @property
    def unmapped_count(self) -> int:
        return int(self.unmapped["contact_count"].sum()) if not self.unmapped.empty else 0

    @property
    def country_count(self) -> int:
        return int(self.counts['iso3'].nunique())


@lru_cache(maxsize=2048)
def resolve_country(value: object) -> tuple[str, str]:
    """Return a readable country name and ISO-3 code without guessing."""

    label = str(value or "").strip()
    if not label:
        return "", ""
    override = _COUNTRY_OVERRIDES.get(label.casefold())
    if override:
        return override
    try:
        country = pycountry.countries.lookup(label)
    except LookupError:
        return label, ""
    display = country.name if len(label) in {2, 3} else label
    return display, country.alpha_3


def contact_country_coverage(contacts: pd.DataFrame) -> CountryCoverage:
    """Aggregate one audience's contacts by country."""

    if "country" not in contacts.columns:
        raise ValueError("Contact data has no 'country' column.")
    labels = contacts["country"].fillna("").astype(str).str.strip()
    missing_count = int(labels.eq("").sum())
    resolved = pd.DataFrame(
        [resolve_country(label) for label in labels if label],
        columns=["country", "iso3"],
    )
    if resolved.empty:
        counts = pd.DataFrame(columns=["country", "iso3", "contact_count", "share_of_selection"])
        unmapped = pd.DataFrame(columns=["country", "contact_count"])
        return CountryCoverage(counts, unmapped, len(contacts), missing_count)

    counts = (
        resolved[resolved["iso3"].ne("")]
        .groupby("iso3", as_index=False)
        .size()
        .rename(columns={"size": "contact_count"})
        .assign(country=lambda rows: rows["iso3"].map(_world_countries()))
        .sort_values(["contact_count", "country"], ascending=[False, True])
        .reset_index(drop=True)
    )
    counts["share_of_selection"] = counts["contact_count"] / max(len(contacts), 1)
    unmapped = (
        resolved[resolved["iso3"].eq("")]
        .groupby("country", as_index=False)
        .size()
        .rename(columns={"size": "contact_count"})
        .sort_values(["contact_count", "country"], ascending=[False, True])
        .reset_index(drop=True)
    )
    return CountryCoverage(counts, unmapped, len(contacts), missing_count)


def contacts_in_country(contacts: pd.DataFrame, iso3: str) -> pd.DataFrame:
    target = str(iso3 or "").strip().upper()
    if contacts.empty or not target:
        return contacts.iloc[0:0].copy()
    mask = contacts["country"].fillna("").map(lambda value: resolve_country(value)[1] == target)
    return contacts.loc[mask].copy()


def selected_country_codes(points: list[dict] | None) -> list[str]:
    codes: list[str] = []
    for point in points or []:
        code = str(point.get("location", "")).strip().upper()
        if not code:
            custom_data = point.get("customdata", []) or []
            if len(custom_data) >= 3:
                code = str(custom_data[2]).strip().upper()
        if code and code not in codes:
            codes.append(code)
    return codes


@lru_cache(maxsize=1)
def _world_countries() -> dict[str, str]:
    world = {country.alpha_3: country.name for country in pycountry.countries}
    for display, iso3 in _COUNTRY_OVERRIDES.values():
        world[iso3] = display
    return world


def build_country_choropleth(counts: pd.DataFrame, audience_label: str) -> go.Figure:
    """Create the same interactive country coverage treatment used in Tasks 1 and 2."""

    figure = go.Figure()
    world = _world_countries()
    active_codes = set(counts["iso3"]) if not counts.empty else set()
    empty_codes = [code for code in world if code not in active_codes]
    if empty_codes:
        figure.add_trace(
            go.Choropleth(
                locations=empty_codes,
                z=[0] * len(empty_codes),
                text=[world[code] for code in empty_codes],
                colorscale=[[0, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0)"]],
                showscale=False,
                marker={"line": {"width": 0.7, "color": "rgba(100,116,139,0.45)"}},
                hovertemplate="%{text}<extra></extra>",
                name="Other countries",
            )
        )

    if not counts.empty:
        figure.add_trace(
            go.Choropleth(
                locations=counts["iso3"],
                z=counts["contact_count"],
                text=counts["country"],
                colorscale=[[0, "#93c5fd"], [0.45, "#3b82f6"], [1, "#1d4ed8"]],
                colorbar={"title": {"text": audience_label}, "thickness": 14, "len": 0.7},
                customdata=counts[["share_of_selection", "country", "iso3"]].to_numpy(),
                hovertemplate=(
                    "<b>%{text}</b><br>"
                    f"{audience_label}: %{{z:,}}<br>"
                    "Share: %{customdata[0]:.1%}<br>"
                    "<i>Click to inspect contacts</i><extra></extra>"
                ),
                marker={"line": {"width": 0.9, "color": "rgba(71,85,105,0.65)"}},
            )
        )
        compact = counts[counts["iso3"].isin(_COMPACT_COUNTRY_COORDINATES)].copy()
        if not compact.empty:
            compact["lat"] = compact["iso3"].map(lambda code: _COMPACT_COUNTRY_COORDINATES[code][0])
            compact["lon"] = compact["iso3"].map(lambda code: _COMPACT_COUNTRY_COORDINATES[code][1])
            figure.add_trace(
                go.Scattergeo(
                    lat=compact["lat"],
                    lon=compact["lon"],
                    mode="markers+text",
                    text=compact["country"],
                    textposition="top center",
                    hovertext=compact["country"],
                    customdata=compact[["share_of_selection", "country", "iso3", "contact_count"]].to_numpy(),
                    marker={"size": 12, "color": "#38bdf8", "line": {"color": "#ffffff", "width": 1.2}},
                    hovertemplate=(
                        "<b>%{hovertext}</b><br>"
                        f"{audience_label}: %{{customdata[3]:,}}<br>"
                        "Share: %{customdata[0]:.1%}<extra></extra>"
                    ),
                    showlegend=False,
                )
            )

    figure.update_geos(
        projection_type="natural earth",
        showframe=False,
        showcoastlines=True,
        coastlinecolor="rgba(100,116,139,0.65)",
        showland=True,
        landcolor="rgba(148,163,184,0.10)",
        showocean=True,
        oceancolor="rgba(56,189,248,0.035)",
        showcountries=True,
        countrycolor="rgba(100,116,139,0.55)",
        bgcolor="rgba(0,0,0,0)",
    )
    figure.update_layout(
        height=440,
        margin={"l": 0, "r": 0, "t": 0, "b": 0},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        clickmode="event+select",
    )
    return figure
