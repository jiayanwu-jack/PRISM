from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from .assignment_limits import (
    load_assignment_limit_settings,
    resolve_judge_assignment_limits,
)
from .constants import (
    AMBIGUOUS_GEOGRAPHIES,
    GEOGRAPHY_ALIASES,
    JUDGE_PROFILE_TYPES,
    REVENUE_GROUPS,
    SECTORS,
)


LIST_COLUMNS = {
    "startups": (
        "secondary_sectors",
        "specialist_topics",
        "functional_needs",
    ),
    "judges": (
        "primary_specialist_topics",
        "secondary_specialist_topics",
        "primary_geographic_focus",
        "secondary_geographic_focus",
        "primary_functional_expertise",
        "secondary_functional_expertise",
        "preferred_startup_focus_areas",
    ),
}

CONFIDENCE_COLUMNS = {
    "startups": (
        "sector_confidence",
        "topic_confidence",
        "stage_confidence",
        "geography_confidence",
        "functional_confidence",
    ),
    "judges": (
        "sector_confidence",
        "topic_confidence",
        "stage_confidence",
        "geography_confidence",
        "functional_confidence",
    ),
}

REQUIRED_COLUMNS = {
    "startups": {
        "startup_id",
        "startup_name",
        "primary_sector",
        "secondary_sectors",
        "specialist_topics",
        "revenue_group",
        "market_region_1",
        "market_region_2",
        "market_region_3",
        "functional_needs",
    },
    "judges": {
        "judge_id",
        "judge_name",
        "primary_organization_type",
        "primary_start_date",
        "primary_end_date",
        "primary_sector",
        "primary_geographic_focus",
        "primary_specialist_topics",
        "primary_functional_expertise",
        "secondary_organization_type",
        "secondary_start_date",
        "secondary_end_date",
        "secondary_sector",
        "secondary_geographic_focus",
        "secondary_specialist_topics",
        "secondary_functional_expertise",
        "preferred_startup_focus_areas",
        "willing_outside_industry",
        "english_confirmed",
        "appointment_confirmed",
        "min_assignments",
        "max_assignments",
        "available",
    },
    "conflicts": {"startup_id", "judge_id", "severity", "reason"},
}


def split_values(value: object) -> frozenset[str]:
    if pd.isna(value) or str(value).strip() == "":
        return frozenset()
    return frozenset(part.strip() for part in str(value).split(";") if part.strip())


def split_geographies(value: object) -> frozenset[str]:
    """Normalise legacy country/subregion values to the judge-form taxonomy."""

    aliases = {
        re.sub(r"[\W_]+", " ", key.casefold()).strip(): region
        for key, region in GEOGRAPHY_ALIASES.items()
    }
    ambiguous = {
        re.sub(r"[\W_]+", " ", value.casefold()).strip()
        for value in AMBIGUOUS_GEOGRAPHIES
    }
    normalised: set[str] = set()
    for raw_value in split_values(value):
        key = re.sub(r"[\W_]+", " ", raw_value.casefold()).strip()
        if key in ambiguous:
            continue
        normalised.add(aliases.get(key, raw_value))
    return frozenset(normalised)


def parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    normalised = str(value).strip().lower()
    if normalised in {"true", "1", "yes", "y"}:
        return True
    if normalised in {"false", "0", "no", "n"}:
        return False
    raise ValueError(f"Invalid boolean value: {value!r}")


def _require_columns(name: str, frame: pd.DataFrame) -> None:
    missing = REQUIRED_COLUMNS[name] - set(frame.columns)
    if missing:
        raise ValueError(f"{name}.csv is missing columns: {', '.join(sorted(missing))}")


def _validate_inputs(startups: pd.DataFrame, judges: pd.DataFrame, conflicts: pd.DataFrame) -> None:
    for name, frame in (("startups", startups), ("judges", judges), ("conflicts", conflicts)):
        _require_columns(name, frame)

    if startups["startup_id"].isna().any() or not startups["startup_id"].is_unique:
        raise ValueError("startup_id values must be present and unique")
    if judges["judge_id"].isna().any() or not judges["judge_id"].is_unique:
        raise ValueError("judge_id values must be present and unique")

    invalid_sectors = (
        set(startups["primary_sector"].fillna("")) - {""} - set(SECTORS)
    )
    if invalid_sectors:
        raise ValueError(f"Unknown startup sectors: {', '.join(sorted(invalid_sectors))}")
    invalid_categories = set(judges["category"].fillna("")) - set(JUDGE_PROFILE_TYPES)
    if invalid_categories:
        raise ValueError(f"Unknown judge categories: {', '.join(sorted(invalid_categories))}")
    invalid_revenue_groups = (
        set(startups["revenue_group"].fillna("")) - {""} - set(REVENUE_GROUPS)
    )
    if invalid_revenue_groups:
        raise ValueError(
            "Unknown startup revenue groups: "
            + ", ".join(sorted(invalid_revenue_groups))
        )

    minimums = pd.to_numeric(judges["min_assignments"], errors="coerce")
    maximums = pd.to_numeric(judges["max_assignments"], errors="coerce")
    if (
        minimums.isna().any()
        or (minimums < 0).any()
        or (minimums > 99).any()
        or (minimums % 1 != 0).any()
    ):
        raise ValueError("min_assignments must be an integer from 0 to 99")
    if (
        maximums.isna().any()
        or (maximums < 0).any()
        or (maximums > 99).any()
        or (maximums % 1 != 0).any()
    ):
        raise ValueError("max_assignments must be an integer from 0 to 99")
    if (minimums > maximums).any():
        raise ValueError(
            "min_assignments cannot be greater than max_assignments for any judge"
        )

    unknown_startups = set(conflicts["startup_id"]) - set(startups["startup_id"])
    unknown_judges = set(conflicts["judge_id"]) - set(judges["judge_id"])
    if unknown_startups or unknown_judges:
        raise ValueError("conflicts.csv contains unknown startup_id or judge_id values")



def _prepare_compatible_columns(
    startups: pd.DataFrame, judges: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Convert form-native or legacy uploads to the current canonical schema."""

    startups = startups.copy()
    judges = judges.copy()

    def combine(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.Series:
        present = [column for column in columns if column in frame]
        if not present:
            return pd.Series("", index=frame.index, dtype=object)
        return frame[present].apply(
            lambda row: ";".join(
                dict.fromkeys(
                    part.strip()
                    for value in row
                    if not pd.isna(value)
                    for part in str(value).split(";")
                    if part.strip()
                )
            ),
            axis=1,
        )

    for target, source in {
        "summary": "one_sentence_summary",
        "participant_name": "founder_name",
        "pitch_deck_link": "deck_file",
    }.items():
        if target not in startups and source in startups:
            startups[target] = startups[source]
    if "secondary_sectors" not in startups:
        startups["secondary_sectors"] = combine(
            startups, ("secondary_sector_1", "secondary_sector_2")
        )
    if "specialist_topics" not in startups:
        startups["specialist_topics"] = combine(
            startups, ("specialist_topic_1", "specialist_topic_2", "specialist_topic_3")
        )
    if "functional_needs" not in startups:
        startups["functional_needs"] = combine(
            startups, ("functional_need_1", "functional_need_2", "functional_need_3")
        )

    if not {"market_region_1", "market_region_2", "market_region_3"} <= set(startups):
        def preferred_regions(record: pd.Series) -> list[str]:
            def parts(column: str) -> list[str]:
                value = record.get(column, "")
                if pd.isna(value):
                    return []
                return [part.strip() for part in str(value).split(";") if part.strip()]

            return list(dict.fromkeys(parts("target_markets") or parts("current_markets")))[:3]

        regions = startups.apply(preferred_regions, axis=1)
        for position, column in enumerate(
            ("market_region_1", "market_region_2", "market_region_3")
        ):
            if column not in startups:
                startups[column] = regions.map(
                    lambda values, index=position: values[index] if index < len(values) else ""
                )
    for column in (*LIST_COLUMNS["startups"], "market_region_1", "market_region_2", "market_region_3"):
        if column not in startups:
            startups[column] = ""
    if "revenue_group" not in startups:
        stages = startups.get(
            "stage_signals", pd.Series("", index=startups.index, dtype=object)
        ).fillna("").astype(str)
        startups["revenue_group"] = stages.map(
            lambda value: (
                "Pre-Revenue"
                if "Pre-Revenue" in value and "Revenue Generating" not in value
                else "Revenue Generating"
                if "Revenue Generating" in value
                or any(label in value for label in ("Seed Funding", "Series A/B", "Late-Stage startups"))
                else ""
            )
        )

    for target, source in {
        "primary_organization_type": "primary_organisation_type",
        "secondary_organization_type": "secondary_organisation_type",
        "primary_job_title": "title",
        "secondary_job_title": "secondary_organization_title",
        "linkedin_url": "linkedin_profile",
        "willing_outside_industry": "willing_outside_declared_sector",
        "english_confirmed": "english_session_ack",
        "appointment_confirmed": "appointment_withdrawal_ack",
        "primary_geographic_focus": "primary_geographical_focus",
        "secondary_geographic_focus": "secondary_geographical_focus",
        "primary_sector": "primary_industry_expertise",
        "secondary_sector": "secondary_industry_expertise",
    }.items():
        if target not in judges and source in judges:
            judges[target] = judges[source]
    if "judge_name" not in judges and {"first_name", "last_name"} <= set(judges):
        judges["judge_name"] = (
            judges["first_name"].fillna("").astype(str).str.strip()
            + " "
            + judges["last_name"].fillna("").astype(str).str.strip()
        ).str.strip()
    for target, legacy in (
        ("primary_specialist_topics", "specialist_topics"),
        ("secondary_specialist_topics", "specialist_topics"),
        ("primary_functional_expertise", "functional_expertise"),
        ("secondary_functional_expertise", "functional_expertise"),
        ("primary_geographic_focus", "geographic_focus"),
        ("secondary_geographic_focus", "geographic_focus"),
    ):
        if target not in judges:
            judges[target] = judges.get(legacy, "")
    for target, legacy in (
        ("primary_start_date", "primary_experience_start_date"),
        ("primary_end_date", "primary_experience_end_date"),
        ("secondary_start_date", "secondary_experience_start_date"),
        ("secondary_end_date", "secondary_experience_end_date"),
    ):
        if target not in judges:
            judges[target] = judges.get(legacy, "")
    if "preferred_startup_focus_areas" not in judges:
        judges["preferred_startup_focus_areas"] = judges.get(
            "preferred_startup_stages", ""
        )
    if "category" not in judges:
        judges["category"] = judges.get("primary_organization_type", "")
    if "primary_organization_type" not in judges:
        judges["primary_organization_type"] = judges.get("category", "")
    for column in (
        "primary_start_date",
        "primary_end_date",
        "primary_sector",
        "primary_geographic_focus",
        "primary_specialist_topics",
        "primary_functional_expertise",
        "secondary_organization_type",
        "secondary_start_date",
        "secondary_end_date",
        "secondary_sector",
        "secondary_geographic_focus",
        "secondary_specialist_topics",
        "secondary_functional_expertise",
    ):
        if column not in judges:
            judges[column] = ""
    for column, default in (
        ("available", True),
        ("willing_outside_industry", True),
        ("english_confirmed", True),
        ("appointment_confirmed", True),
    ):
        if column not in judges:
            judges[column] = default
    from .constants import SECTOR_LABEL_ALIASES
    aliases = {key.casefold(): value for key, value in SECTOR_LABEL_ALIASES.items()}
    aliases.update({name.casefold(): name for name in SECTORS})
    def canonical(value):
        return aliases.get(str(value).strip().casefold(), str(value).strip())
    for frame in (startups, judges):
        for column in ('primary_sector', 'secondary_sector'):
            if column in frame:
                frame[column] = frame[column].fillna('').map(canonical)
        for column in ('secondary_sectors', 'preferred_startup_focus_areas'):
            if column in frame:
                frame[column] = frame[column].fillna('').map(lambda value: ';'.join(canonical(item) for item in re.split(r'[;|]', str(value)) if item.strip()))
    return startups, judges


CSV_ENCODINGS = (
    "utf-8-sig",
    "utf-8",
    "gb18030",
    "gbk",
    "gb2312",
    "cp936",
    "big5",
    "utf-16",
    "utf-16le",
    "utf-16be",
)


def read_csv_with_fallback(path: Path | str, **kwargs) -> pd.DataFrame:
    """Read CSV trying multiple encodings including Chinese (GB18030/GBK/Big5) and UTF-8."""
    target_path = Path(path)
    for enc in CSV_ENCODINGS:
        try:
            return pd.read_csv(target_path, encoding=enc, **kwargs)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return pd.read_csv(target_path, encoding="gb18030", encoding_errors="replace", **kwargs)


def load_inputs(input_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    startups = read_csv_with_fallback(input_dir / "startups.csv")
    judges = read_csv_with_fallback(input_dir / "judges.csv")
    startups, judges = _prepare_compatible_columns(startups, judges)
    settings = load_assignment_limit_settings(input_dir)
    judges = resolve_judge_assignment_limits(
        judges,
        global_minimum=settings["min_assignments"],
        global_maximum=settings["max_assignments"],
    )
    conflict_path = input_dir / "conflicts.csv"
    if conflict_path.exists() and conflict_path.stat().st_size > 0:
        try:
            conflicts = read_csv_with_fallback(conflict_path)
        except pd.errors.EmptyDataError:
            conflicts = pd.DataFrame()
    else:
        conflicts = pd.DataFrame()
    if conflicts.empty:
        conflicts = pd.DataFrame(
            columns=("startup_id", "judge_id", "severity", "reason", "source")
        )
    _validate_inputs(startups, judges, conflicts)

    for column in LIST_COLUMNS["startups"]:
        startups[column] = startups[column].map(split_values)
    for column in ("market_region_1", "market_region_2", "market_region_3"):
        startups[column] = startups[column].map(
            lambda value: next(iter(split_geographies(value)), "")
        )
    for column in LIST_COLUMNS["judges"]:
        parser = (
            split_geographies if column.endswith("geographic_focus") else split_values
        )
        judges[column] = judges[column].map(parser)
    for column in ("available", "willing_outside_industry", "english_confirmed", "appointment_confirmed"):
        judges[column] = judges[column].map(parse_bool)
    # Confidence and extraction evidence may remain in source files for audit,
    # but the proposed matching model does not consume them.

    return startups, judges, conflicts


def serialise_sets(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    for column in result.columns:
        if result[column].map(lambda value: isinstance(value, (set, frozenset))).any():
            result[column] = result[column].map(
                lambda values: ";".join(sorted(values)) if isinstance(values, (set, frozenset)) else values
            )
    return result
