from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Mapping

import numpy as np
import pandas as pd

from .constants import MANDATORY_ROLES, REVENUE_GROUPS
from .experience import startup_revenue_group
from .matching_settings import DEFAULT_MATCHING_SETTINGS
from .optimizer import OptimisationResult, _solve, _time_limited
from .scoring import _relevant_experience, default_sector_matrix, eligible_pair, score_pair


@dataclass(frozen=True)
class MandatoryStageError(ValueError):
    shortages: pd.DataFrame
    time_limited: bool = False

    def __str__(self) -> str:
        if self.time_limited:
            return (
                "Matching reached its time limit before it found a complete "
                "mandatory allocation. One may still exist."
            )
        details = "; ".join(
            f"{row.panel_role}: {row.shortage} shortage(s)"
            for row in self.shortages.itertuples()
            if int(row.shortage) > 0
        )
        return (
            "Mandatory-panel assignment is infeasible under the current role, "
            "conflict and capacity conditions. " + (details or "No complete mandatory allocation was found.")
        )


def _mandatory_model(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    candidates: pd.DataFrame,
    *,
    exact_roles: bool,
) -> tuple[pd.DataFrame, list[tuple[dict[int, float], float, float]], int]:
    edges = candidates[candidates["assignment_type"].eq("MANDATORY")].copy()
    edges = edges.reset_index(drop=True)
    edge_count = len(edges)
    revenue_variable: dict[tuple[str, str], int] = {}
    next_index = edge_count
    for judge_id in judges["judge_id"].astype(str):
        for group in REVENUE_GROUPS:
            revenue_variable[(judge_id, group)] = next_index
            next_index += 1

    rows: list[tuple[dict[int, float], float, float]] = []
    for startup_id in startups["startup_id"]:
        for role in MANDATORY_ROLES:
            indices = edges.index[
                edges["startup_id"].eq(startup_id)
                & edges["panel_role"].eq(role)
            ].tolist()
            rows.append(
                (
                    {int(index): 1.0 for index in indices},
                    1.0 if exact_roles else 0.0,
                    1.0,
                )
            )

    for (_, _), group in edges.groupby(["startup_id", "judge_id"]):
        rows.append(({int(index): 1.0 for index in group.index}, 0.0, 1.0))

    for _, judge in judges.iterrows():
        judge_id = str(judge["judge_id"])
        indices = edges.index[edges["judge_id"].astype(str).eq(judge_id)].tolist()
        operational = bool(
            judge["available"]
            and judge["english_confirmed"]
            and judge["appointment_confirmed"]
        )
        maximum = float(judge["max_assignments"]) if operational else 0.0
        rows.append(({int(index): 1.0 for index in indices}, 0.0, maximum))
        selectors = {
            revenue_variable[(judge_id, group)]: 1.0 for group in REVENUE_GROUPS
        }
        rows.append((selectors, 0.0, 1.0))
        for revenue_group in REVENUE_GROUPS:
            group_indices = edges.index[
                edges["judge_id"].astype(str).eq(judge_id)
                & edges["revenue_group"].eq(revenue_group)
            ].tolist()
            coefficients = {int(index): 1.0 for index in group_indices}
            coefficients[revenue_variable[(judge_id, revenue_group)]] = -maximum
            rows.append((coefficients, -np.inf, 0.0))
    return edges, rows, next_index


def mandatory_category_shortages(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    candidates: pd.DataFrame,
) -> pd.DataFrame:
    """Return the best achievable mandatory coverage and shortage by role."""

    edges, rows, variable_count = _mandatory_model(
        startups, judges, candidates, exact_roles=False
    )
    objective = np.zeros(variable_count)
    if not edges.empty:
        objective[: len(edges)] = -1.0 - (
            edges["total_score"].to_numpy(dtype=float) * 1e-6
        )
    result = _solve(objective, rows, variable_count)
    selected = (
        edges.loc[result.x[: len(edges)] > 0.5]
        if result.x is not None and len(edges)
        else edges.iloc[0:0]
    )
    records = []
    for role in MANDATORY_ROLES:
        assigned = int(selected["panel_role"].eq(role).sum())
        demand = len(startups)
        records.append(
            {
                "panel_role": role,
                "required": demand,
                "maximum_feasible": assigned,
                "shortage": max(0, demand - assigned),
            }
        )
    shortages = pd.DataFrame(records)
    shortages.attrs["time_limited"] = _time_limited(result)
    return shortages


def optimise_mandatory_stage(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    candidates: pd.DataFrame,
    settings: Mapping[str, float | int] | None = None,
) -> OptimisationResult:
    """Maximise mandatory-panel Match score without Stage 2 workload minimums."""

    model_settings = {**DEFAULT_MATCHING_SETTINGS, **dict(settings or {})}
    edges, rows, variable_count = _mandatory_model(
        startups, judges, candidates, exact_roles=True
    )
    if edges.empty:
        raise MandatoryStageError(
            mandatory_category_shortages(startups, judges, candidates)
        )
    objective = np.zeros(variable_count)
    objective[: len(edges)] = -edges["total_score"].to_numpy(dtype=float)
    result = _solve(
        objective,
        rows,
        variable_count,
        relative_gap=float(model_settings.get("optimality_gap", 0.0)),
    )
    if result.x is None:
        shortages = mandatory_category_shortages(startups, judges, candidates)
        # Running out of time proves nothing unless the shortage check itself finished and found a gap.
        unproven = _time_limited(result) and (
            shortages.attrs["time_limited"] or not shortages["shortage"].any()
        )
        raise MandatoryStageError(shortages, time_limited=unproven)
    selected = edges.loc[result.x[: len(edges)] > 0.5].copy()
    selected["weak_mandatory_flag"] = selected["total_score"].lt(
        float(model_settings["mandatory_warning_threshold"])
    ).astype(int)
    selected = selected.sort_values(
        ["startup_id", "panel_role", "total_score"],
        ascending=[True, True, False],
    ).reset_index(drop=True)
    selected.insert(0, "assignment_id", [f"A-{index + 1:05d}" for index in range(len(selected))])
    return OptimisationResult(
        assignments=selected,
        solver_status=str(result.message),
        objective_value=round(float(selected["total_score"].sum()), 2),
        mandatory_quality=round(float(selected["total_score"].sum()), 2),
        additional_assignments=0,
        time_limited=_time_limited(result),
    )


def build_relaxed_additional_candidates(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    conflicts: pd.DataFrame,
    mandatory_assignments: pd.DataFrame,
    *,
    weights: Mapping[str, float] | None = None,
    sector_matrix: pd.DataFrame | None = None,
    settings: Mapping[str, float | int] | None = None,
) -> pd.DataFrame:
    """Build auditable Stage 2 candidates even when Good Fit rules are missed."""

    model_settings = {**DEFAULT_MATCHING_SETTINGS, **dict(settings or {})}
    minimum_months = int(model_settings["minimum_relevant_experience_months"])
    threshold = float(model_settings["additional_score_threshold"])
    matrix = sector_matrix if sector_matrix is not None else default_sector_matrix()
    blocked = set(
        conflicts.loc[
            conflicts["severity"].isin(("DISQUALIFYING", "REVIEW")),
            ["startup_id", "judge_id"],
        ].itertuples(index=False, name=None)
    )
    mandatory_pairs = set(
        mandatory_assignments[["startup_id", "judge_id"]].itertuples(
            index=False, name=None
        )
    )
    rows: list[dict[str, object]] = []
    for _, startup in startups.iterrows():
        for _, judge in judges.iterrows():
            pair = (startup["startup_id"], judge["judge_id"])
            eligible, _ = eligible_pair(startup, judge)
            if not eligible or pair in blocked or pair in mandatory_pairs:
                continue
            score = score_pair(startup, judge, weights=weights, sector_matrix=matrix)
            duration, evidence = _relevant_experience(
                startup,
                judge,
                matrix,
                minimum_months=0,
                sector_threshold=float(model_settings["sector_relevance_threshold"]),
            )
            score_violation = float(score["total_score"]) < threshold
            duration_violation = int(duration) < minimum_months
            background_violation = not bool(evidence)
            rows.append(
                {
                    "startup_id": startup["startup_id"],
                    "startup_name": startup["startup_name"],
                    "judge_id": judge["judge_id"],
                    "judge_name": judge["judge_name"],
                    "judge_category": judge["category"],
                    "revenue_group": startup_revenue_group(startup),
                    **score,
                    "assignment_type": "ADDITIONAL",
                    "panel_role": "Additional",
                    "category": "Additional",
                    "qualified_experience_months": int(duration),
                    "good_fit_reason": ", ".join(evidence),
                    "good_fit_threshold_violation": int(score_violation),
                    "experience_duration_violation": int(duration_violation),
                    "background_relevance_violation": int(background_violation),
                    "_fit_violation_count": int(score_violation)
                    + int(duration_violation)
                    + int(background_violation),
                }
            )
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame = frame.sort_values(
        ["_fit_violation_count", "total_score", "startup_id", "judge_id"],
        ascending=[True, False, True, True],
    )
    startup_shortlist = frame.groupby("startup_id", sort=False).head(40)
    base_workloads = mandatory_assignments.groupby("judge_id").size()
    judge_minimums = judges.set_index("judge_id")["min_assignments"]
    required = (judge_minimums - base_workloads.reindex(judge_minimums.index).fillna(0)).clip(lower=0).astype(int)
    judge_ranked = frame.sort_values(
        ["judge_id", "revenue_group", "_fit_violation_count", "total_score", "startup_id"],
        ascending=[True, True, True, False, True],
    ).drop_duplicates(["judge_id", "revenue_group", "startup_id"])
    judge_ranked["_rank"] = judge_ranked.groupby(["judge_id", "revenue_group"]).cumcount() + 1
    judge_ranked["_required"] = judge_ranked["judge_id"].map(required).fillna(0).astype(int)
    support_pairs = judge_ranked[judge_ranked["_rank"] <= judge_ranked["_required"]][
        ["startup_id", "judge_id"]
    ]
    support = frame.merge(support_pairs, on=["startup_id", "judge_id"], how="inner")
    return (
        pd.concat([startup_shortlist, support], ignore_index=True)
        .drop_duplicates(["startup_id", "judge_id"])
        .drop(columns=["_fit_violation_count"], errors="ignore")
        .reset_index(drop=True)
    )


def _solve_additional_pool(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    mandatory: pd.DataFrame,
    candidates: pd.DataFrame,
    settings: Mapping[str, float | int],
    *,
    enforce_maximum: bool,
    enforce_single_revenue_group: bool,
    relative_gap: float = 0.0,
) -> object:
    edges = candidates.reset_index(drop=True)
    edge_count = len(edges)
    if edge_count == 0:
        base = mandatory.groupby("judge_id").size()
        feasible = all(
            int(base.get(row.judge_id, 0)) >= int(row.min_assignments)
            for row in judges.itertuples()
            if bool(row.available and row.english_confirmed and row.appointment_confirmed)
        )
        return SimpleNamespace(
            success=feasible,
            x=np.zeros(0) if feasible else None,
            message="No additional assignments required." if feasible else "No additional candidates.",
        )

    revenue_variable: dict[tuple[str, str], int] = {}
    next_index = edge_count
    if enforce_single_revenue_group:
        for judge_id in judges["judge_id"].astype(str):
            for group in REVENUE_GROUPS:
                revenue_variable[(judge_id, group)] = next_index
                next_index += 1
    rows: list[tuple[dict[int, float], float, float]] = []
    max_additional = int(settings["max_additional_judges"])
    for startup_id in startups["startup_id"]:
        indices = edges.index[edges["startup_id"].eq(startup_id)].tolist()
        rows.append(({int(index): 1.0 for index in indices}, 0.0, float(max_additional)))

    base_workloads = mandatory.groupby("judge_id").size()
    mandatory_groups = mandatory.groupby("judge_id")["revenue_group"].agg(
        lambda values: tuple(dict.fromkeys(str(value) for value in values if str(value)))
    )
    for _, judge in judges.iterrows():
        judge_id = str(judge["judge_id"])
        indices = edges.index[edges["judge_id"].astype(str).eq(judge_id)].tolist()
        operational = bool(
            judge["available"] and judge["english_confirmed"] and judge["appointment_confirmed"]
        )
        base = int(base_workloads.get(judge_id, 0))
        minimum = max(0, int(judge["min_assignments"]) - base) if operational else 0
        maximum = max(0, int(judge["max_assignments"]) - base) if operational else 0
        upper = float(maximum if enforce_maximum else len(indices))
        rows.append(({int(index): 1.0 for index in indices}, float(minimum), upper))

        if enforce_single_revenue_group:
            selectors = {
                revenue_variable[(judge_id, group)]: 1.0 for group in REVENUE_GROUPS
            }
            rows.append((selectors, 0.0, 1.0))
            fixed_groups = mandatory_groups.get(judge_id, ())
            if fixed_groups:
                allowed = str(fixed_groups[0])
                for group in REVENUE_GROUPS:
                    selector = revenue_variable[(judge_id, group)]
                    value = 1.0 if group == allowed else 0.0
                    rows.append(({selector: 1.0}, value, value))
            for group in REVENUE_GROUPS:
                group_indices = edges.index[
                    edges["judge_id"].astype(str).eq(judge_id)
                    & edges["revenue_group"].eq(group)
                ].tolist()
                coefficients = {int(index): 1.0 for index in group_indices}
                coefficients[revenue_variable[(judge_id, group)]] = -float(max(1, len(group_indices)))
                rows.append((coefficients, -np.inf, 0.0))

    objective = np.zeros(next_index)
    threshold = float(settings["additional_score_threshold"])
    cost = float(settings["additional_assignment_cost"])
    for index, edge in edges.iterrows():
        violations = (
            1000.0 * float(edge.get("background_relevance_violation", 0))
            + 500.0 * float(edge.get("experience_duration_violation", 0))
            + 10.0 * max(0.0, threshold - float(edge["total_score"]))
        )
        objective[index] = violations - (float(edge["total_score"]) - threshold - cost)
    return _solve(objective, rows, next_index, relative_gap=relative_gap)


def _flag_stage_two_violations(
    assignments: pd.DataFrame,
    judges: pd.DataFrame,
    settings: Mapping[str, float | int],
) -> pd.DataFrame:
    result = assignments.copy()
    for column in (
        "good_fit_threshold_violation",
        "experience_duration_violation",
        "background_relevance_violation",
        "workload_capacity_violation",
        "mixed_revenue_violation",
    ):
        if column not in result:
            result[column] = 0
        result[column] = pd.to_numeric(result[column], errors="coerce").fillna(0).astype(int)
    if "violated_rules" not in result:
        result["violated_rules"] = ""
    result["violated_rules"] = result["violated_rules"].astype("string").fillna("")

    minimum_months = int(settings["minimum_relevant_experience_months"])
    threshold = float(settings["additional_score_threshold"])
    additional_mask = result["assignment_type"].eq("ADDITIONAL")
    for index in result.index[additional_mask]:
        reasons: list[str] = []
        if int(result.at[index, "good_fit_threshold_violation"]):
            reasons.append(
                f"Match score {float(result.at[index, 'total_score']):.2f} is below Good Fit threshold {threshold:.2f}"
            )
        if int(result.at[index, "experience_duration_violation"]):
            reasons.append(
                f"Relevant experience {int(result.at[index, 'qualified_experience_months'])} months is below {minimum_months} months"
            )
        if int(result.at[index, "background_relevance_violation"]):
            reasons.append("No qualifying sector, specialist-topic or functional evidence")
        result.at[index, "violated_rules"] = "; ".join(reasons)

    judge_limits = judges.set_index("judge_id")["max_assignments"]
    for judge_id, group in result.groupby("judge_id"):
        overflow = max(0, len(group) - int(judge_limits.get(judge_id, 0)))
        if overflow:
            candidates = group[group["assignment_type"].eq("ADDITIONAL")].sort_values(
                "total_score", ascending=True
            ).head(overflow)
            for index in candidates.index:
                result.at[index, "workload_capacity_violation"] = 1
                note = f"Judge maximum workload exceeded by {overflow} assignment(s)"
                existing = str(result.at[index, "violated_rules"]).strip()
                result.at[index, "violated_rules"] = "; ".join(filter(None, (existing, note)))

        revenue_groups = tuple(dict.fromkeys(str(value) for value in group["revenue_group"] if str(value)))
        if len(revenue_groups) > 1:
            mandatory_groups = tuple(
                dict.fromkeys(
                    str(value)
                    for value in group.loc[group["assignment_type"].eq("MANDATORY"), "revenue_group"]
                    if str(value)
                )
            )
            retained_group = mandatory_groups[0] if mandatory_groups else str(
                group.groupby("revenue_group")["total_score"].sum().idxmax()
            )
            candidates = group[
                group["assignment_type"].eq("ADDITIONAL")
                & group["revenue_group"].ne(retained_group)
            ]
            for index in candidates.index:
                result.at[index, "mixed_revenue_violation"] = 1
                existing = str(result.at[index, "violated_rules"]).strip()
                note = "Judge portfolio contains both revenue groups"
                result.at[index, "violated_rules"] = "; ".join(filter(None, (existing, note)))

    result["rule_violation"] = result["violated_rules"].astype(str).str.strip().ne("").astype(int)
    return result


def optimise_additional_stage(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    conflicts: pd.DataFrame,
    mandatory_assignments: pd.DataFrame,
    strict_candidates: pd.DataFrame,
    *,
    weights: Mapping[str, float] | None = None,
    sector_matrix: pd.DataFrame | None = None,
    settings: Mapping[str, float | int] | None = None,
    relaxed_candidates: pd.DataFrame | None = None,
    allow_relaxation: bool = True,
) -> tuple[OptimisationResult, str]:
    """Add optional judges, progressively relaxing only auditable Stage 2 rules."""

    model_settings = {**DEFAULT_MATCHING_SETTINGS, **dict(settings or {})}
    mandatory_pairs = set(
        mandatory_assignments[["startup_id", "judge_id"]].itertuples(index=False, name=None)
    )
    strict = strict_candidates[
        strict_candidates["assignment_type"].eq("ADDITIONAL")
    ].copy()
    if not strict.empty:
        strict = strict[
            ~strict.apply(lambda row: (row["startup_id"], row["judge_id"]) in mandatory_pairs, axis=1)
        ].drop_duplicates(["startup_id", "judge_id"])
        for column in (
            "good_fit_threshold_violation",
            "experience_duration_violation",
            "background_relevance_violation",
        ):
            strict[column] = 0

    attempts: list[tuple[str, pd.DataFrame, bool, bool]] = [
        ("strict", strict, True, True),
    ]
    if allow_relaxation:
        if relaxed_candidates is None:
            relaxed = build_relaxed_additional_candidates(
                startups,
                judges,
                conflicts,
                mandatory_assignments,
                weights=weights,
                sector_matrix=sector_matrix,
                settings=model_settings,
            )
        else:
            relaxed = relaxed_candidates.copy()
            pairs = pd.MultiIndex.from_frame(relaxed[["startup_id", "judge_id"]])
            relaxed = relaxed.loc[~pairs.isin(mandatory_pairs)].drop_duplicates(["startup_id", "judge_id"])
        attempts.extend([
            ("fit_rules_relaxed", relaxed, True, True),
            ("portfolio_rule_relaxed", relaxed, True, False),
            ("capacity_rule_relaxed", relaxed, False, False),
        ])

    chosen_pool = pd.DataFrame()
    chosen_result = None
    relaxation_level = ""
    time_limited = False
    for label, pool, enforce_maximum, enforce_group in attempts:
        result = _solve_additional_pool(
            startups,
            judges,
            mandatory_assignments,
            pool,
            model_settings,
            enforce_maximum=enforce_maximum,
            enforce_single_revenue_group=enforce_group,
            # Penalties dominate the relaxed scores, so only the strict stage may stop early.
            relative_gap=float(model_settings.get("optimality_gap", 0.0)) if label == "strict" else 0.0,
        )
        time_limited = time_limited or _time_limited(result)
        if result.x is not None:
            chosen_pool = pool.reset_index(drop=True)
            chosen_result = result
            relaxation_level = label
            break
    if chosen_result is None:
        if time_limited:
            raise ValueError(
                "Matching reached its time limit before it could place the additional judges."
            )
        if not allow_relaxation:
            raise ValueError(
                "The strict additional stage cannot meet judge minimum workloads. "
                "Check the workload limits, eligible candidates and available panel slots."
            )
        raise ValueError(
            "Stage 2 cannot meet all judge minimum workloads even after relaxing "
            "Good Fit, experience, portfolio and maximum-capacity rules. Increase "
            "the per-startup additional limit or reduce judge minimum workloads."
        )

    selected_additional = (
        chosen_pool.loc[chosen_result.x[: len(chosen_pool)] > 0.5].copy()
        if len(chosen_pool)
        else chosen_pool.copy()
    )
    combined = pd.concat([mandatory_assignments, selected_additional], ignore_index=True, sort=False)
    combined = _flag_stage_two_violations(combined, judges, model_settings)
    role_order = {role: index for index, role in enumerate(MANDATORY_ROLES)}
    combined["_role_order"] = combined["panel_role"].map(role_order).fillna(99)
    combined = combined.sort_values(
        ["startup_id", "_role_order", "total_score"],
        ascending=[True, True, False],
    ).drop(columns="_role_order").reset_index(drop=True)
    combined["assignment_id"] = [f"A-{index + 1:05d}" for index in range(len(combined))]
    return (
        OptimisationResult(
            assignments=combined,
            solver_status=str(chosen_result.message),
            objective_value=round(float(combined["total_score"].sum()), 2),
            mandatory_quality=round(
                float(combined.loc[combined["assignment_type"].eq("MANDATORY"), "total_score"].sum()), 2
            ),
            additional_assignments=int(combined["assignment_type"].eq("ADDITIONAL").sum()),
            time_limited=time_limited,
        ),
        relaxation_level,
    )
