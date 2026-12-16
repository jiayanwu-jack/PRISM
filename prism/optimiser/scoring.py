from __future__ import annotations

import math
from pathlib import Path
from typing import Mapping

import pandas as pd

from .constants import MANDATORY_ROLES, SECTORS
from .experience import (
    judge_experiences,
    qualified_roles,
    startup_revenue_group,
    values_set,
)
from .matching_settings import DEFAULT_MATCHING_SETTINGS

DEFAULT_MANDATORY_SHORTLIST_SIZE = 15
DEFAULT_ADDITIONAL_SHORTLIST_SIZE = 30
from .io import read_csv_with_fallback
from .feasibility import FeasibilityDiagnosticsCollector


DEFAULT_WEIGHTS = {
    "sector_score": 100.0,
}
WEIGHTS = DEFAULT_WEIGHTS.copy()

COMPONENT_LABELS = {
    "sector_score": "Sector",
}

DIMENSION_LABELS = {
    "sector_score": "sector",
}

# Editable starting assumptions based on thematic proximity between the official
# LKYGBPC Focus Area definitions. They are not hard eligibility rules.
SECTOR_SIMILARITIES = {
    ("Carbon Tech", "Climate Tech"): 0.85,
    ("Carbon Tech", "Emerging Tech"): 0.35,
    ("Carbon Tech", "Energy Solutions"): 0.70,
    ("Carbon Tech", "Food & Land Use"): 0.40,
    ("Carbon Tech", "Green Buildings & Construction"): 0.60,
    ("Carbon Tech", "Sustainable Materials & Circularity"): 0.70,
    ("Carbon Tech", "Transport & Logistics"): 0.45,
    ("Carbon Tech", "Urban Mobility"): 0.40,
    ("Carbon Tech", "Water Solutions"): 0.25,
    ("Climate Tech", "Emerging Tech"): 0.40,
    ("Climate Tech", "Energy Solutions"): 0.65,
    ("Climate Tech", "Food & Land Use"): 0.60,
    ("Climate Tech", "Green Buildings & Construction"): 0.60,
    ("Climate Tech", "Urban Security"): 0.30,
    ("Climate Tech", "Sustainable Materials & Circularity"): 0.55,
    ("Climate Tech", "Transport & Logistics"): 0.50,
    ("Climate Tech", "Urban Mobility"): 0.55,
    ("Climate Tech", "Water Solutions"): 0.60,
    ("Emerging Tech", "Energy Solutions"): 0.45,
    ("Emerging Tech", "Food & Land Use"): 0.40,
    ("Emerging Tech", "Green Buildings & Construction"): 0.45,
    ("Emerging Tech", "Urban Security"): 0.60,
    ("Emerging Tech", "Longevity & Health Tech"): 0.60,
    ("Emerging Tech", "Sustainable Materials & Circularity"): 0.45,
    ("Emerging Tech", "Transport & Logistics"): 0.55,
    ("Emerging Tech", "Urban Mobility"): 0.60,
    ("Emerging Tech", "Water Solutions"): 0.40,
    ("Energy Solutions", "Green Buildings & Construction"): 0.55,
    ("Energy Solutions", "Urban Security"): 0.30,
    ("Energy Solutions", "Sustainable Materials & Circularity"): 0.50,
    ("Energy Solutions", "Transport & Logistics"): 0.75,
    ("Energy Solutions", "Urban Mobility"): 0.70,
    ("Energy Solutions", "Water Solutions"): 0.30,
    ("Food & Land Use", "Longevity & Health Tech"): 0.45,
    ("Food & Land Use", "Sustainable Materials & Circularity"): 0.65,
    ("Food & Land Use", "Transport & Logistics"): 0.35,
    ("Food & Land Use", "Urban Mobility"): 0.20,
    ("Food & Land Use", "Water Solutions"): 0.70,
    ("Green Buildings & Construction", "Urban Security"): 0.35,
    ("Green Buildings & Construction", "Sustainable Materials & Circularity"): 0.80,
    ("Green Buildings & Construction", "Transport & Logistics"): 0.50,
    ("Green Buildings & Construction", "Urban Mobility"): 0.80,
    ("Green Buildings & Construction", "Water Solutions"): 0.50,
    ("Urban Security", "Longevity & Health Tech"): 0.25,
    ("Urban Security", "Transport & Logistics"): 0.45,
    ("Urban Security", "Urban Mobility"): 0.50,
    ("Urban Security", "Water Solutions"): 0.30,
    ("Longevity & Health Tech", "Sustainable Materials & Circularity"): 0.40,
    ("Longevity & Health Tech", "Urban Mobility"): 0.20,
    ("Longevity & Health Tech", "Water Solutions"): 0.40,
    ("Sustainable Materials & Circularity", "Transport & Logistics"): 0.45,
    ("Sustainable Materials & Circularity", "Urban Mobility"): 0.40,
    ("Sustainable Materials & Circularity", "Water Solutions"): 0.55,
    ("Transport & Logistics", "Urban Mobility"): 0.90,
    ("Transport & Logistics", "Water Solutions"): 0.25,
    ("Urban Mobility", "Water Solutions"): 0.35,
}


def default_sector_matrix() -> pd.DataFrame:
    """Return a symmetric, expert-reviewable sector-similarity starting matrix."""

    matrix = pd.DataFrame(
        0.10,
        index=pd.Index(SECTORS, name="startup_sector"),
        columns=SECTORS,
    )
    for sector in SECTORS:
        matrix.at[sector, sector] = 1.0
    for (left, right), similarity in SECTOR_SIMILARITIES.items():
        matrix.at[left, right] = similarity
        matrix.at[right, left] = similarity
    return matrix


def load_score_weights(path: Path) -> dict[str, float]:
    if not path.exists():
        return DEFAULT_WEIGHTS.copy()
    frame = read_csv_with_fallback(path)
    required = {"component", "weight"}
    if not required <= set(frame.columns):
        raise ValueError("scoring_weights.csv needs component and weight columns.")
    values = {
        str(row.component): float(row.weight)
        for row in frame.itertuples(index=False)
    }
    # Older app versions saved five component weights. Only the sector entry is
    # relevant now, so accept that legacy file and ignore its retired rows.
    values = {
        component: values[component]
        for component in DEFAULT_WEIGHTS
        if component in values
    }
    if set(values) != set(DEFAULT_WEIGHTS):
        raise ValueError(
            "scoring_weights.csv must contain sector_score exactly once."
        )
    if any(not math.isfinite(value) or value < 0 for value in values.values()):
        raise ValueError("Scoring weights must be finite numbers of zero or greater.")
    if sum(values.values()) <= 0:
        raise ValueError("At least one scoring weight must be greater than zero.")
    return values


def save_score_weights(path: Path, weights: Mapping[str, float]) -> None:
    compatible = dict(weights)
    values = {
        component: float(compatible[component]) for component in DEFAULT_WEIGHTS
    }
    if any(not math.isfinite(value) or value < 0 for value in values.values()):
        raise ValueError("Scoring weights must be finite numbers of zero or greater.")
    if sum(values.values()) <= 0:
        raise ValueError("At least one scoring weight must be greater than zero.")
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "component": list(values),
            "weight": list(values.values()),
        }
    ).to_csv(path, index=False)


def load_sector_matrix(path: Path) -> pd.DataFrame:
    if not path.exists():
        return default_sector_matrix()
    frame = read_csv_with_fallback(path)
    if "startup_sector" not in frame.columns:
        raise ValueError("sector_matrix.csv needs a startup_sector column.")
    from .constants import SECTOR_LABEL_ALIASES
    frame['startup_sector'] = frame['startup_sector'].replace(SECTOR_LABEL_ALIASES)
    frame = frame.rename(columns=SECTOR_LABEL_ALIASES)
    if frame['startup_sector'].duplicated().any() or frame.columns.duplicated().any():
        raise ValueError('Sector aliases create duplicate rows or columns; review the matrix before importing.')
    matrix = frame.set_index("startup_sector")
    if set(matrix.index) != set(SECTORS) or set(matrix.columns) != set(SECTORS):
        raise ValueError(
            "sector_matrix.csv must contain every controlled sector as one row "
            "and one judge-sector column."
        )
    matrix = matrix.loc[list(SECTORS), list(SECTORS)].apply(
        pd.to_numeric,
        errors="coerce",
    )
    if matrix.isna().any().any() or ((matrix < 0) | (matrix > 1)).any().any():
        raise ValueError("Sector-matrix values must be numbers between zero and one.")
    matrix.index.name = "startup_sector"
    return matrix.astype(float)


def save_sector_matrix(path: Path, matrix: pd.DataFrame) -> None:
    checked = matrix.copy().loc[list(SECTORS), list(SECTORS)].apply(
        pd.to_numeric,
        errors="coerce",
    )
    if checked.isna().any().any() or ((checked < 0) | (checked > 1)).any().any():
        raise ValueError("Sector-matrix values must be numbers between zero and one.")
    checked.index = pd.Index(SECTORS, name="startup_sector")
    path.parent.mkdir(parents=True, exist_ok=True)
    checked.to_csv(path)


def _text(value: object) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def overlap_ratio(left: frozenset[str], right: frozenset[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left)


def _sector_ratio(
    startup: pd.Series,
    judge: pd.Series,
    sector_matrix: pd.DataFrame,
) -> float | None:
    startup_primary = _text(startup.get("primary_sector", ""))
    judge_primary = _text(
        judge.get("primary_sector", judge.get("primary_industry_expertise", ""))
    )
    startup_secondary = startup["secondary_sectors"]
    judge_secondary = values_set(
        judge.get("secondary_sector", judge.get("secondary_industry_expertise", ""))
    )
    if not (startup_primary or startup_secondary) or not (judge_primary or judge_secondary):
        return None

    def similarity(startup_sector: str, judge_sector: str) -> float:
        if (
            startup_sector not in sector_matrix.index
            or judge_sector not in sector_matrix.columns
        ):
            return 1.0 if startup_sector == judge_sector else 0.0
        return float(sector_matrix.at[startup_sector, judge_sector])

    candidates: list[float] = []
    if startup_primary and judge_primary:
        candidates.append(similarity(startup_primary, judge_primary))
    candidates.extend(
        0.75 * similarity(startup_primary, judge_sector)
        for judge_sector in judge_secondary
        if startup_primary
    )
    candidates.extend(
        0.75 * similarity(startup_sector, judge_primary)
        for startup_sector in startup_secondary
        if judge_primary
    )
    candidates.extend(
        0.50 * similarity(startup_sector, judge_sector)
        for startup_sector in startup_secondary
        for judge_sector in judge_secondary
    )
    return max(candidates, default=0.0)


def score_pair(
    startup: pd.Series,
    judge: pd.Series,
    weights: Mapping[str, float] | None = None,
    sector_matrix: pd.DataFrame | None = None,
) -> dict[str, object]:
    sector_matrix = (
        sector_matrix if sector_matrix is not None else default_sector_matrix()
    )
    sector_ratio = _sector_ratio(startup, judge, sector_matrix)
    match_score = 100.0 * (sector_ratio if sector_ratio is not None else 0.0)
    missing = ["sector"] if sector_ratio is None else []

    return {
        "sector_score": round(match_score, 2),
        # Retired component columns remain zero-valued so older assignment and
        # candidate exports can still be opened by the review tools.
        "topic_score": 0.0,
        "revenue_score": 0.0,
        "geography_score": 0.0,
        "functional_score": 0.0,
        # Retained as a backward-compatible output alias for existing templates.
        "compatibility_score": round(match_score, 2),
        "total_score": round(match_score, 2),
        "missing_dimensions": ";".join(missing),
    }


def eligible_pair(startup: pd.Series, judge: pd.Series) -> tuple[bool, str]:
    """Return whether a pair passes operational eligibility rules.

    Revenue focus is deliberately a soft scoring preference. The optimiser's
    separate portfolio constraint still prevents a judge receiving both revenue
    groups in the same solution.
    """
    if not (
        bool(judge["available"])
        and bool(judge["english_confirmed"])
        and bool(judge["appointment_confirmed"])
    ):
        return False, "judge eligibility acknowledgement or availability is incomplete"

    group = startup_revenue_group(startup)
    if not group:
        return False, "startup revenue group is missing or ambiguous"
    return True, ""


def _relevant_experience(
    startup: pd.Series,
    judge: pd.Series,
    sector_matrix: pd.DataFrame,
    *,
    minimum_months: int,
    sector_threshold: float,
) -> tuple[int, list[str]]:
    """Require duration and background evidence in the same experience record."""

    best_months = 0
    best_parts: list[str] = []
    for experience in judge_experiences(judge):
        months = int(experience["months"])
        if months < minimum_months:
            continue
        source = str(experience["source"])
        if source == "primary":
            experience_sector = _text(
                judge.get("primary_sector", judge.get("primary_industry_expertise", ""))
            )
            experience_topics = values_set(
                judge.get("primary_specialist_topics", judge.get("specialist_topics", ""))
            )
            experience_functions = values_set(
                judge.get("primary_functional_expertise", judge.get("functional_expertise", ""))
            )
        else:
            experience_sector = _text(judge.get("secondary_sector", ""))
            if not experience_sector:
                experience_sector = next(
                    iter(values_set(judge.get("secondary_industry_expertise", ""))),
                    "",
                )
            experience_topics = values_set(judge.get("secondary_specialist_topics", ""))
            experience_functions = values_set(judge.get("secondary_functional_expertise", ""))

        parts: list[str] = []
        if experience_sector:
            experience_judge = judge.copy()
            experience_judge["primary_sector"] = experience_sector
            experience_judge["secondary_sector"] = ""
            ratio = _sector_ratio(startup, experience_judge, sector_matrix)
            if ratio is not None and ratio >= sector_threshold:
                parts.append("sector")
        if startup["specialist_topics"] and experience_topics & startup["specialist_topics"]:
            parts.append("specialist topic")
        if startup["functional_needs"] and experience_functions & startup["functional_needs"]:
            parts.append("functional expertise")
        if parts and (months > best_months or (months == best_months and len(parts) > len(best_parts))):
            best_months = months
            best_parts = parts
    return best_months, best_parts


def build_candidate_scores(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    conflicts: pd.DataFrame,
    top_k_per_category: int = DEFAULT_MANDATORY_SHORTLIST_SIZE,
    weights: Mapping[str, float] | None = None,
    sector_matrix: pd.DataFrame | None = None,
    settings: Mapping[str, float | int] | None = None,
    diagnostics: FeasibilityDiagnosticsCollector | None = None,
) -> pd.DataFrame:
    model_settings = {**DEFAULT_MATCHING_SETTINGS, **dict(settings or {})}
    minimum_months = int(model_settings["minimum_relevant_experience_months"])
    additional_threshold = float(model_settings["additional_score_threshold"])
    sector_threshold = float(model_settings["sector_relevance_threshold"])
    effective_sector_matrix = (
        sector_matrix if sector_matrix is not None else default_sector_matrix()
    )
    blocked = set(
        conflicts.loc[
            conflicts["severity"].isin(("DISQUALIFYING", "REVIEW")),
            ["startup_id", "judge_id"],
        ].itertuples(index=False, name=None)
    )
    judge_cache: dict[str, dict[str, object]] = {}
    for _, judge in judges.iterrows():
        judge_id = str(judge["judge_id"])
        experiences = judge_experiences(judge)
        judge_cache[judge_id] = {
            "roles": qualified_roles(judge, minimum_months),
            "longest_experience_months": max(
                (int(item["months"]) for item in experiences),
                default=0,
            ),
            "operational": bool(
                judge["available"]
                and judge["english_confirmed"]
                and judge["appointment_confirmed"]
            ),
        }
    rows: list[dict[str, object]] = []
    for _, startup in startups.iterrows():
        for _, judge in judges.iterrows():
            judge_id = str(judge["judge_id"])
            cached = judge_cache[judge_id]
            pair = (startup["startup_id"], judge["judge_id"])
            revenue_group = startup_revenue_group(startup)
            eligible, _ = eligible_pair(startup, judge)
            conflict_blocked = pair in blocked
            if not eligible:
                if diagnostics is not None:
                    diagnostics.record_pair(
                        startup_id=str(startup["startup_id"]),
                        startup_name=str(startup["startup_name"]),
                        revenue_group=revenue_group,
                        judge_id=judge_id,
                        judge_name=str(judge["judge_name"]),
                        operational=bool(cached["operational"]),
                        conflict_blocked=conflict_blocked,
                        qualifying_roles=tuple(
                            sorted(dict(cached["roles"]).keys())
                        ),
                        longest_experience_months=int(
                            cached["longest_experience_months"]
                        ),
                        relevant_experience_months=0,
                        relevant_evidence=(),
                        total_score=0.0,
                        score_components={},
                        missing_dimensions="",
                        candidate_eligible=False,
                    )
                continue
            score = score_pair(
                startup,
                judge,
                weights=weights,
                sector_matrix=sector_matrix,
            )
            base = {
                "startup_id": startup["startup_id"],
                "startup_name": startup["startup_name"],
                "judge_id": judge["judge_id"],
                "judge_name": judge["judge_name"],
                "judge_category": judge["category"],
                "revenue_group": revenue_group,
                **score,
            }
            roles = dict(cached["roles"])
            if not conflict_blocked:
                for role, months in roles.items():
                    rows.append(
                        {
                            **base,
                            "assignment_type": "MANDATORY",
                            "panel_role": role,
                            "category": role,
                            "qualified_experience_months": months,
                            "good_fit_reason": f"{role} experience of at least {minimum_months} months",
                        }
                    )

            duration, relevant_parts = _relevant_experience(
                startup,
                judge,
                effective_sector_matrix,
                minimum_months=minimum_months,
                sector_threshold=sector_threshold,
            )
            additional_eligible = bool(
                duration >= minimum_months
                and relevant_parts
                and float(score["total_score"]) >= additional_threshold
            )
            if additional_eligible and not conflict_blocked:
                rows.append(
                    {
                        **base,
                        "assignment_type": "ADDITIONAL",
                        "panel_role": "Additional",
                        "category": "Additional",
                        "qualified_experience_months": duration,
                        "good_fit_reason": ", ".join(relevant_parts),
                    }
                )
            if diagnostics is not None:
                diagnostics.record_pair(
                    startup_id=str(startup["startup_id"]),
                    startup_name=str(startup["startup_name"]),
                    revenue_group=revenue_group,
                    judge_id=judge_id,
                    judge_name=str(judge["judge_name"]),
                    operational=bool(cached["operational"]),
                    conflict_blocked=conflict_blocked,
                    qualifying_roles=tuple(sorted(roles)),
                    longest_experience_months=int(
                        cached["longest_experience_months"]
                    ),
                    relevant_experience_months=int(duration),
                    relevant_evidence=tuple(relevant_parts),
                    total_score=float(score["total_score"]),
                    score_components={"sector_score": float(score.get("sector_score", 0.0))},
                    missing_dimensions=str(score.get("missing_dimensions", "")),
                    candidate_eligible=bool(
                        not conflict_blocked and (roles or additional_eligible)
                    ),
                )
    candidates = pd.DataFrame(rows)
    if candidates.empty:
        return candidates
    candidates = candidates.sort_values(
        ["startup_id", "assignment_type", "panel_role", "total_score", "judge_id"],
        ascending=[True, True, True, False, True],
    )
    mandatory = candidates[candidates["assignment_type"].eq("MANDATORY")]
    additional = candidates[candidates["assignment_type"].eq("ADDITIONAL")]
    mandatory_shortlist = mandatory.groupby(
        ["startup_id", "panel_role"], sort=False
    ).head(top_k_per_category)
    additional_shortlist = additional.groupby("startup_id", sort=False).head(
        max(top_k_per_category, DEFAULT_ADDITIONAL_SHORTLIST_SIZE)
    )
    startup_shortlist = pd.concat(
        [mandatory_shortlist, additional_shortlist], ignore_index=True
    )

    # A startup-level top-k shortlist can otherwise remove a lower-scoring judge
    # from every candidate set, making a positive minimum workload impossible by
    # construction. Retain each judge's strongest minimum-supporting edges too.
    minimum_by_judge = (
        pd.to_numeric(
            judges.set_index("judge_id").get(
                "min_assignments", pd.Series(dtype=float)
            ),
            errors="coerce",
        )
        .fillna(0)
        .clip(lower=0)
        .astype(int)
    )
    # Rank distinct startups, rather than assignment rows: a judge who can fill
    # several mandatory roles for one startup must not have that single startup
    # consume several of the retained workload-support slots.
    judge_ranked = candidates.sort_values(
        ["judge_id", "revenue_group", "total_score", "startup_id"],
        ascending=[True, True, False, True],
    ).drop_duplicates(["judge_id", "revenue_group", "startup_id"])
    judge_ranked["_judge_candidate_rank"] = (
        judge_ranked.groupby(["judge_id", "revenue_group"]).cumcount() + 1
    )
    judge_ranked["_minimum_to_retain"] = (
        judge_ranked["judge_id"].map(minimum_by_judge).fillna(0).astype(int)
    )
    minimum_support_pairs = judge_ranked[
        judge_ranked["_judge_candidate_rank"]
        <= judge_ranked["_minimum_to_retain"]
    ][["judge_id", "revenue_group", "startup_id"]]
    minimum_support = candidates.merge(
        minimum_support_pairs,
        on=["judge_id", "revenue_group", "startup_id"],
        how="inner",
    )

    return (
        pd.concat([startup_shortlist, minimum_support], ignore_index=True)
        .drop_duplicates(
            ["startup_id", "judge_id", "assignment_type", "panel_role"],
            keep="first",
        )
        .sort_values(
            ["startup_id", "assignment_type", "panel_role", "total_score", "judge_id"],
            ascending=[True, True, True, False, True],
        )
        .reset_index(drop=True)
    )
