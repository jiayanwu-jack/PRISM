from __future__ import annotations

from datetime import date
import math
from typing import Iterable

import pandas as pd

from .constants import MANDATORY_ROLES, REVENUE_GROUPS


def _text(value: object) -> str:
    if value is None or (not isinstance(value, (set, frozenset, list, tuple)) and pd.isna(value)):
        return ""
    return str(value).strip()


def values_set(value: object) -> frozenset[str]:
    if isinstance(value, (set, frozenset, list, tuple)):
        return frozenset(str(item).strip() for item in value if str(item).strip())
    text = _text(value)
    return frozenset(part.strip() for part in text.split(";") if part.strip())


def experience_months(start: object, end: object, explicit: object = None) -> int:
    """Return completed calendar months, or zero when dates are unusable."""

    if explicit is not None and _text(explicit):
        try:
            number = float(explicit)
        except (TypeError, ValueError):
            number = math.nan
        if math.isfinite(number) and number >= 0:
            return int(number)
    start_date = pd.to_datetime(start, errors="coerce")
    if pd.isna(start_date):
        return 0
    end_text = _text(end).casefold()
    end_date = (
        pd.Timestamp(date.today())
        if not end_text or end_text in {"present", "current", "ongoing"}
        else pd.to_datetime(end, errors="coerce")
    )
    if pd.isna(end_date) or end_date < start_date:
        return 0
    months = (end_date.year - start_date.year) * 12 + end_date.month - start_date.month
    if end_date.day < start_date.day:
        months -= 1
    return max(0, int(months))


def judge_experiences(judge: pd.Series) -> list[dict[str, object]]:
    """Normalise the two experience records used by the proposed judge form."""

    records: list[dict[str, object]] = []
    for prefix in ("primary", "secondary"):
        organisation_type = _text(
            judge.get(
                f"{prefix}_experience_organization_type",
                judge.get(f"{prefix}_organization_type", ""),
            )
        )
        start = judge.get(
            f"{prefix}_experience_start_date",
            judge.get(f"{prefix}_start_date", ""),
        )
        end = judge.get(
            f"{prefix}_experience_end_date",
            judge.get(f"{prefix}_end_date", ""),
        )
        months = experience_months(
            start,
            end,
            judge.get(f"{prefix}_experience_months", None),
        )
        if not organisation_type and prefix == "primary":
            # Legacy files used a reviewed category. It identifies the type but
            # does not bypass the three-year evidence requirement.
            organisation_type = _text(judge.get("category", ""))
        if organisation_type or months:
            records.append(
                {
                    "source": prefix,
                    "organization_type": organisation_type,
                    "months": months,
                }
            )
    return records


def qualified_roles(judge: pd.Series, minimum_months: int = 36) -> dict[str, int]:
    """Map every mandatory role to the longest qualifying experience duration."""

    result: dict[str, int] = {}
    for experience in judge_experiences(judge):
        role = str(experience["organization_type"])
        months = int(experience["months"])
        if role in MANDATORY_ROLES and months >= minimum_months:
            result[role] = max(result.get(role, 0), months)
    return result


def longest_relevant_experience(judge: pd.Series) -> int:
    return max((int(item["months"]) for item in judge_experiences(judge)), default=0)


def startup_revenue_group(startup: pd.Series) -> str:
    """Return the form-native revenue group, with legacy deck labels as fallback."""

    explicit = _text(startup.get("revenue_group", ""))
    if explicit in REVENUE_GROUPS:
        return explicit
    signals = values_set(startup.get("stage_signals", ""))
    if "Pre-Revenue" in signals and "Revenue Generating" not in signals:
        return "Pre-Revenue"
    if "Revenue Generating" in signals and "Pre-Revenue" not in signals:
        return "Revenue Generating"
    later = {"Seed Funding", "Series A/B", "Late-Stage startups"}
    if signals & later and "Pre-Revenue" not in signals:
        return "Revenue Generating"
    return ""


def judge_revenue_groups(judge: pd.Series) -> frozenset[str]:
    """Resolve direct focus choices first, then the three legacy stage choices."""

    direct = values_set(judge.get("preferred_startup_focus_areas", ""))
    result = set(direct & set(REVENUE_GROUPS))
    if result:
        return frozenset(result)
    stages = values_set(judge.get("preferred_startup_stages", ""))
    result.update(stages & set(REVENUE_GROUPS))
    if not result:
        if "Seed Funding" in stages:
            result.add("Pre-Revenue")
        if stages & {"Series A/B", "Late-Stage startups"}:
            result.add("Revenue Generating")
    # A blank preference must not make a judge unusable. It means either group
    # is acceptable, while the optimiser still prevents a mixed portfolio.
    return frozenset(result or REVENUE_GROUPS)


def startup_market_regions(startup: pd.Series) -> tuple[str, ...]:
    """Return priority-ordered regions from the new startup profile schema.

    Older deck exports are accepted by preferring target markets and using
    current markets only when no target market was supplied.
    """

    regions: list[str] = []
    for column in ("market_region_1", "market_region_2", "market_region_3"):
        regions.extend(values_set(startup.get(column, "")))
    if not regions:
        regions.extend(values_set(startup.get("target_markets", "")))
    if not regions:
        regions.extend(values_set(startup.get("current_markets", "")))
    return tuple(dict.fromkeys(regions))


def judge_specialist_topics(judge: pd.Series) -> frozenset[str]:
    values = set(values_set(judge.get("primary_specialist_topics", "")))
    values.update(values_set(judge.get("secondary_specialist_topics", "")))
    if not values:
        values.update(values_set(judge.get("specialist_topics", "")))
    return frozenset(values)


def judge_functional_expertise(judge: pd.Series) -> frozenset[str]:
    values = set(values_set(judge.get("primary_functional_expertise", "")))
    values.update(values_set(judge.get("secondary_functional_expertise", "")))
    if not values:
        values.update(values_set(judge.get("functional_expertise", "")))
    return frozenset(values)


def judge_geographic_focus(judge: pd.Series) -> frozenset[str]:
    values = set(values_set(judge.get("primary_geographic_focus", "")))
    values.update(values_set(judge.get("secondary_geographic_focus", "")))
    if not values:
        values.update(values_set(judge.get("geographic_focus", "")))
    return frozenset(values)


def join_values(values: Iterable[str]) -> str:
    return ";".join(dict.fromkeys(value for value in values if value))
