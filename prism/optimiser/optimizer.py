from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import lil_matrix

from .constants import MANDATORY_ROLES, REVENUE_GROUPS
from .matching_settings import DEFAULT_MATCHING_SETTINGS


@dataclass(frozen=True)
class OptimisationResult:
    assignments: pd.DataFrame
    solver_status: str
    objective_value: float
    mandatory_quality: float
    additional_assignments: int
    time_limited: bool = False


def assignment_capacity_issues(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    candidates: pd.DataFrame,
    settings: Mapping[str, float | int] | None = None,
) -> list[str]:
    """Explain the most common infeasibility causes before invoking HiGHS."""

    model_settings = {**DEFAULT_MATCHING_SETTINGS, **dict(settings or {})}
    required_per_role = len(startups)
    issues: list[str] = []
    mandatory = candidates[candidates["assignment_type"].eq("MANDATORY")]

    for startup_id in startups["startup_id"]:
        for role in MANDATORY_ROLES:
            if not (
                mandatory["startup_id"].eq(startup_id)
                & mandatory["panel_role"].eq(role)
            ).any():
                issues.append(
                    f"{startup_id}: no conflict-free operational judge has "
                    f"at least three years of qualifying {role} experience."
                )

    for role in MANDATORY_ROLES:
        role_judge_ids = mandatory.loc[
            mandatory["panel_role"].eq(role), "judge_id"
        ].unique()
        role_judges = judges[judges["judge_id"].isin(role_judge_ids)]
        capacity = int(role_judges["max_assignments"].sum())
        if capacity < required_per_role:
            count = len(role_judges)
            uniform = math.ceil(required_per_role / count) if count else 0
            issues.append(
                f"{role}: {capacity} qualifying assignment slots for "
                f"{required_per_role} startups. "
                + (
                    f"With {count} qualifying judges, a uniform maximum of at "
                    f"least {uniform} is required."
                    if count
                    else f"Add a judge with at least three years of {role} experience."
                )
            )

    max_total = len(startups) * (
        len(MANDATORY_ROLES) + int(model_settings["max_additional_judges"])
    )
    operational = judges[
        judges["available"].astype(bool)
        & judges["english_confirmed"].astype(bool)
        & judges["appointment_confirmed"].astype(bool)
    ]
    minimum_total = int(operational["min_assignments"].sum())
    if minimum_total > max_total:
        issues.append(
            f"Judge minimum workloads require {minimum_total} assignments, but "
            f"panels allow at most {max_total}. Reduce individual/global minimums "
            "or allow more startups."
        )

    possible_by_judge_group = (
        candidates[["judge_id", "startup_id", "revenue_group"]]
        .drop_duplicates()
        .groupby(["judge_id", "revenue_group"])["startup_id"]
        .nunique()
    )
    for judge in operational.itertuples():
        pre_revenue = int(
            possible_by_judge_group.get((judge.judge_id, "Pre-Revenue"), 0)
        )
        revenue_generating = int(
            possible_by_judge_group.get(
                (judge.judge_id, "Revenue Generating"), 0
            )
        )
        possible = max(pre_revenue, revenue_generating)
        if possible < int(judge.min_assignments):
            issues.append(
                f"{judge.judge_id} can receive at most {possible} eligible startups "
                "under the current hard constraints but has a minimum of "
                f"{int(judge.min_assignments)}. Review the feasibility diagnostics, "
                "profile evidence, conflicts, Good Fit threshold or the minimum override."
            )
    return issues


def _solve(
    objective: np.ndarray,
    rows: list[tuple[dict[int, float], float, float]],
    variable_count: int,
    *,
    fixed_values: Mapping[int, float] | None = None,
    relative_gap: float = 0.0,
) -> object:
    matrix = lil_matrix((len(rows), variable_count), dtype=float)
    lower = np.empty(len(rows))
    upper = np.empty(len(rows))
    for row_index, (coefficients, lower_bound, upper_bound) in enumerate(rows):
        for column_index, coefficient in coefficients.items():
            matrix[row_index, column_index] = coefficient
        lower[row_index] = lower_bound
        upper[row_index] = upper_bound
    lower_bounds = np.zeros(variable_count)
    upper_bounds = np.ones(variable_count)
    for index, value in (fixed_values or {}).items():
        lower_bounds[int(index)] = float(value)
        upper_bounds[int(index)] = float(value)
    return milp(
        c=objective,
        integrality=np.ones(variable_count),
        bounds=Bounds(lower_bounds, upper_bounds),
        constraints=LinearConstraint(matrix.tocsr(), lower, upper),
        options={"time_limit": 120.0, "mip_rel_gap": relative_gap},
    )


def _time_limited(result: object) -> bool:
    """Whether HiGHS stopped at its time limit; ``x`` then holds the best complete solution found, if any."""

    return getattr(result, "status", None) == 1


def optimise_assignments(
    startups: pd.DataFrame,
    judges: pd.DataFrame,
    candidates: pd.DataFrame,
    settings: Mapping[str, float | int] | None = None,
) -> OptimisationResult:
    """Solve feasibility, mandatory quality, then worthwhile optional additions."""

    model_settings = {**DEFAULT_MATCHING_SETTINGS, **dict(settings or {})}
    edges = candidates.reset_index(drop=True).copy()
    judge_rows = judges.reset_index(drop=True)
    edge_count = len(edges)
    if not edge_count:
        raise ValueError("No eligible candidate edges were generated.")
    # Two binary portfolio selectors per judge enforce the no-mixed-revenue rule.
    revenue_variable: dict[tuple[str, str], int] = {}
    next_index = edge_count
    for judge_id in judge_rows["judge_id"]:
        for revenue_group in REVENUE_GROUPS:
            revenue_variable[(judge_id, revenue_group)] = next_index
            next_index += 1
    variable_count = next_index

    capacity_issues = assignment_capacity_issues(
        startups, judges, edges, model_settings
    )
    if capacity_issues:
        raise ValueError(
            "The proposed flexible-panel model is infeasible before optimisation:\n- "
            + "\n- ".join(capacity_issues)
        )

    rows: list[tuple[dict[int, float], float, float]] = []
    mandatory_mask = edges["assignment_type"].eq("MANDATORY")

    # Exactly one qualifying assignment fills each mandatory role.
    for startup_id in startups["startup_id"]:
        for role in MANDATORY_ROLES:
            indices = edges.index[
                mandatory_mask
                & edges["startup_id"].eq(startup_id)
                & edges["panel_role"].eq(role)
            ].tolist()
            rows.append(({index: 1.0 for index in indices}, 1.0, 1.0))

    # A person can appear only once on a startup panel, even when qualified for
    # several mandatory roles and the additional pool.
    for (_, _), group in edges.groupby(["startup_id", "judge_id"]):
        rows.append(({int(index): 1.0 for index in group.index}, 0.0, 1.0))

    max_additional = int(model_settings["max_additional_judges"])
    for startup_id in startups["startup_id"]:
        indices = edges.index[
            edges["startup_id"].eq(startup_id)
            & edges["assignment_type"].eq("ADDITIONAL")
        ].tolist()
        rows.append(({index: 1.0 for index in indices}, 0.0, float(max_additional)))

    # Per-judge effective minimums/maximums already include global fallbacks and
    # valid individual overrides from the input layer.
    for _, judge in judge_rows.iterrows():
        indices = edges.index[edges["judge_id"].eq(judge["judge_id"])].tolist()
        operational = bool(
            judge["available"]
            and judge["english_confirmed"]
            and judge["appointment_confirmed"]
        )
        minimum = float(judge["min_assignments"]) if operational else 0.0
        maximum = float(judge["max_assignments"]) if operational else 0.0
        rows.append(({index: 1.0 for index in indices}, minimum, maximum))

        selectors = {
            revenue_variable[(judge["judge_id"], group)]: 1.0
            for group in REVENUE_GROUPS
        }
        rows.append((selectors, 0.0, 1.0))
        for group in REVENUE_GROUPS:
            group_indices = edges.index[
                edges["judge_id"].eq(judge["judge_id"])
                & edges["revenue_group"].eq(group)
            ].tolist()
            coefficients = {index: 1.0 for index in group_indices}
            coefficients[revenue_variable[(judge["judge_id"], group)]] = -maximum
            rows.append((coefficients, -np.inf, 0.0))

    # Step 1: prove feasibility without letting a score obscure rule failures.
    feasibility = _solve(np.zeros(variable_count), rows, variable_count)
    if not feasibility.success or feasibility.x is None:
        raise ValueError(
            "The proposed flexible-panel model is infeasible. Aggregate capacity "
            "is sufficient, but role qualification, conflicts, revenue-group "
            "separation or judge-specific workload limits cannot all be satisfied."
        )

    # Phase 2: obtain the globally best mandatory-role allocation.
    mandatory_objective = np.zeros(variable_count)
    mandatory_objective[:edge_count] = np.where(
        mandatory_mask,
        -edges["total_score"].to_numpy(dtype=float),
        0.0,
    )
    mandatory_result = _solve(mandatory_objective, rows, variable_count)
    if not mandatory_result.success or mandatory_result.x is None:
        raise RuntimeError(f"Mandatory-quality optimisation failed: {mandatory_result.message}")
    mandatory_quality = float(
        (
            mandatory_result.x[:edge_count]
            * mandatory_mask.to_numpy(dtype=float)
            * edges["total_score"].to_numpy(dtype=float)
        ).sum()
    )

    # Phase 3: retain the globally optimal mandatory allocation from Phase 2,
    # then select only useful optional additions. Fixing mandatory variables
    # avoids re-solving the large role-allocation search in the final pass.
    # Additional variables remain free, so judge minimum workloads can still be
    # met and the optional panel is optimised over remaining capacity.
    frozen_mandatory = {
        int(index): float(mandatory_result.x[index] > 0.5)
        for index in edges.index[mandatory_mask]
    }
    threshold = float(model_settings["additional_score_threshold"])
    assignment_cost = float(model_settings["additional_assignment_cost"])
    final_objective = np.zeros(variable_count)
    for index, edge in edges.iterrows():
        if edge["assignment_type"] == "ADDITIONAL":
            final_objective[index] = -(
                float(edge["total_score"]) - threshold - assignment_cost
            )
        else:
            # Stable, tiny tie-breaker without materially changing the protected
            # mandatory optimum.
            final_objective[index] = -float(edge["total_score"]) * 1e-7
    final_result = _solve(
        final_objective,
        rows,
        variable_count,
        fixed_values=frozen_mandatory,
    )
    if final_result.success and final_result.x is not None:
        final_solution = final_result.x
        solver_status = str(final_result.message)
    elif "time limit" in str(final_result.message).lower():
        # Phase 2 already satisfies every hard constraint, including workload
        # minimums. It also provides the globally optimal mandatory allocation.
        # Do not discard that valid panel merely because HiGHS could not improve
        # the optional additions before its time budget expired.
        final_solution = mandatory_result.x
        solver_status = (
            "Additional-panel optimisation reached its time limit; returned the "
            "feasible panel from the globally optimal mandatory allocation."
        )
    else:
        raise RuntimeError(f"Additional-panel optimisation failed: {final_result.message}")

    selected = edges.loc[final_solution[:edge_count] > 0.5].copy()
    selected["weak_mandatory_flag"] = (
        selected["assignment_type"].eq("MANDATORY")
        & selected["total_score"].lt(
            float(model_settings["mandatory_warning_threshold"])
        )
    ).astype(int)
    role_order = {role: index for index, role in enumerate(MANDATORY_ROLES)}
    selected["_role_order"] = selected["panel_role"].map(role_order).fillna(99)
    selected = selected.sort_values(
        ["startup_id", "_role_order", "total_score"],
        ascending=[True, True, False],
    ).drop(columns="_role_order").reset_index(drop=True)
    selected.insert(
        0,
        "assignment_id",
        [f"A-{index + 1:05d}" for index in range(len(selected))],
    )
    return OptimisationResult(
        assignments=selected,
        solver_status=solver_status,
        objective_value=round(float(selected["total_score"].sum()), 2),
        mandatory_quality=round(mandatory_quality, 2),
        additional_assignments=int(selected["assignment_type"].eq("ADDITIONAL").sum()),
    )
