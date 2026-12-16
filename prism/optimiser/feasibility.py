from __future__ import annotations

import heapq
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

from .constants import REVENUE_GROUPS
from .experience import judge_experiences, qualified_roles, values_set


FEASIBILITY_JUDGES_FILENAME = "feasibility_judge_diagnostics.csv"
FEASIBILITY_REJECTIONS_FILENAME = "feasibility_strongest_rejections.csv"

REJECTION_LABELS = {
    "JUDGE_NOT_OPERATIONAL": "Judge is unavailable or has incomplete confirmations",
    "STARTUP_REVENUE_MISSING": "Required startup classification is missing",
    "CONFLICT": "Blocked or unresolved conflict",
    "NO_MANDATORY_ROLE": "No qualifying mandatory-role experience",
    "EXPERIENCE_UNDER_MINIMUM": "No experience record reaches the minimum duration",
    "NO_RELEVANT_BACKGROUND": "No sector, specialist-topic or functional relevance in a qualifying experience record",
    "BELOW_GOOD_FIT_SCORE": "Match score is below the Good Fit threshold",
}


class FeasibilityDiagnosticsCollector:
    """Collect compact pair-level rejection evidence while candidates are built."""

    def __init__(
        self,
        *,
        minimum_experience_months: int,
        good_fit_score_threshold: float,
        strongest_rejections_per_judge: int = 10,
    ) -> None:
        self.minimum_experience_months = int(minimum_experience_months)
        self.good_fit_score_threshold = float(good_fit_score_threshold)
        self.strongest_rejections_per_judge = int(strongest_rejections_per_judge)
        self._counts: dict[str, Counter[str]] = defaultdict(Counter)
        self._strongest: dict[str, list[tuple[float, int, dict[str, object]]]] = (
            defaultdict(list)
        )
        self._sequence = 0

    def record_pair(
        self,
        *,
        startup_id: str,
        startup_name: str,
        revenue_group: str,
        judge_id: str,
        judge_name: str,
        operational: bool,
        conflict_blocked: bool,
        qualifying_roles: tuple[str, ...],
        longest_experience_months: int,
        relevant_experience_months: int,
        relevant_evidence: tuple[str, ...],
        total_score: float,
        score_components: dict[str, float] | None,
        missing_dimensions: str,
        candidate_eligible: bool,
    ) -> None:
        counts = self._counts[judge_id]
        counts["startups_assessed"] += 1
        if revenue_group in REVENUE_GROUPS:
            counts[f"assessed_{revenue_group}"] += 1
        else:
            counts["missing_revenue"] += 1
        if not operational:
            counts["not_operational"] += 1
        if conflict_blocked:
            counts["conflicts"] += 1
        if qualifying_roles:
            counts["has_mandatory_role"] += 1
        if longest_experience_months >= self.minimum_experience_months:
            counts["experience_duration_pass"] += 1
        if relevant_evidence and relevant_experience_months >= self.minimum_experience_months:
            counts["background_relevance_pass"] += 1
        if total_score >= self.good_fit_score_threshold:
            counts["good_fit_score_pass"] += 1
        if candidate_eligible:
            counts["raw_candidate_eligible"] += 1
            return

        reasons: list[str] = []
        if not operational:
            reasons.append("JUDGE_NOT_OPERATIONAL")
        if revenue_group not in REVENUE_GROUPS:
            reasons.append("STARTUP_REVENUE_MISSING")
        if conflict_blocked:
            reasons.append("CONFLICT")
        if not qualifying_roles and operational and revenue_group in REVENUE_GROUPS:
            reasons.append("NO_MANDATORY_ROLE")
            if longest_experience_months < self.minimum_experience_months:
                reasons.append("EXPERIENCE_UNDER_MINIMUM")
            elif not relevant_evidence:
                reasons.append("NO_RELEVANT_BACKGROUND")
            if total_score < self.good_fit_score_threshold:
                reasons.append("BELOW_GOOD_FIT_SCORE")
                if total_score >= max(0.0, self.good_fit_score_threshold - 10.0):
                    counts["near_threshold_rejections"] += 1
        if not reasons:
            reasons.append("NO_RELEVANT_BACKGROUND")

        primary = reasons[0]
        for reason in reasons:
            counts[f"rejected_{reason}"] += 1
        row = {
            "judge_id": judge_id,
            "judge_name": judge_name,
            "startup_id": startup_id,
            "startup_name": startup_name,
            "total_score": round(float(total_score), 2),
            "good_fit_score_gap": round(
                max(0.0, self.good_fit_score_threshold - float(total_score)), 2
            ),
            "qualifying_mandatory_roles": ";".join(qualifying_roles),
            "longest_experience_months": int(longest_experience_months),
            "relevant_experience_months": int(relevant_experience_months),
            "relevant_evidence": ";".join(relevant_evidence),
            "sector_score": round(float((score_components or {}).get("sector_score", 0)), 2),
            "missing_dimensions": str(missing_dimensions or ""),
            "primary_rejection_reason": REJECTION_LABELS[primary],
            "all_rejection_reasons": "; ".join(
                REJECTION_LABELS[reason] for reason in reasons
            ),
        }
        self._sequence += 1
        item = (float(total_score), self._sequence, row)
        strongest = self._strongest[judge_id]
        if len(strongest) < self.strongest_rejections_per_judge:
            heapq.heappush(strongest, item)
        elif item[:2] > strongest[0][:2]:
            heapq.heapreplace(strongest, item)

    def finalise(
        self,
        startups: pd.DataFrame,
        judges: pd.DataFrame,
        candidates: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        def has_value(value: object) -> bool:
            return not pd.isna(value) and bool(str(value).strip())

        edge_counts: dict[tuple[str, str], int] = {}
        mandatory_counts: dict[str, int] = {}
        additional_counts: dict[str, int] = {}
        if not candidates.empty:
            unique_edges = candidates[
                ["judge_id", "startup_id", "revenue_group"]
            ].drop_duplicates()
            grouped = unique_edges.groupby(["judge_id", "revenue_group"])[
                "startup_id"
            ].nunique()
            edge_counts = {
                (str(judge_id), str(group)): int(count)
                for (judge_id, group), count in grouped.items()
            }
            mandatory_counts = (
                candidates[candidates["assignment_type"].eq("MANDATORY")]
                .drop_duplicates(["judge_id", "startup_id"])
                .groupby("judge_id")["startup_id"]
                .nunique()
                .astype(int)
                .to_dict()
            )
            additional_counts = (
                candidates[candidates["assignment_type"].eq("ADDITIONAL")]
                .drop_duplicates(["judge_id", "startup_id"])
                .groupby("judge_id")["startup_id"]
                .nunique()
                .astype(int)
                .to_dict()
            )

        rows: list[dict[str, object]] = []
        for _, judge in judges.iterrows():
            judge_id = str(judge["judge_id"])
            counts = self._counts[judge_id]
            operational = bool(
                judge["available"]
                and judge["english_confirmed"]
                and judge["appointment_confirmed"]
            )
            minimum = int(judge["min_assignments"]) if operational else 0
            maximum = int(judge["max_assignments"]) if operational else 0
            pre_revenue = edge_counts.get((judge_id, "Pre-Revenue"), 0)
            revenue_generating = edge_counts.get(
                (judge_id, "Revenue Generating"), 0
            )
            maximum_single_group = max(pre_revenue, revenue_generating)
            maximum_feasible = (
                min(maximum, maximum_single_group) if operational else 0
            )
            shortfall = max(0, minimum - maximum_feasible)
            roles = qualified_roles(judge, self.minimum_experience_months)
            experiences = judge_experiences(judge)
            longest_experience = max(
                (int(experience["months"]) for experience in experiences),
                default=0,
            )
            profile_issues: list[str] = []
            if not bool(judge.get("available", False)):
                profile_issues.append("Availability is not confirmed")
            if not bool(judge.get("english_confirmed", False)):
                profile_issues.append("English confirmation is missing")
            if not bool(judge.get("appointment_confirmed", False)):
                profile_issues.append("Appointment acknowledgement is missing")
            if not has_value(judge.get("primary_organization_type", "")):
                profile_issues.append("Primary organisation type is blank")
            if not has_value(judge.get("primary_start_date", "")):
                profile_issues.append("Primary start date is blank")
            secondary_type = (
                str(judge.get("secondary_organization_type", "")).strip()
                if has_value(judge.get("secondary_organization_type", ""))
                else ""
            )
            if not secondary_type:
                if str(judge.get("category", "")).strip() == "Entrepreneur":
                    profile_issues.append(
                        "No secondary experience is recorded; this may limit "
                        "mandatory-role substitution"
                    )
            elif not has_value(judge.get("secondary_start_date", "")):
                profile_issues.append("Secondary start date is blank")
            if not any(
                has_value(judge.get(column, ""))
                for column in ("primary_sector", "secondary_sector")
            ):
                profile_issues.append("Sector evidence is blank")
            if not any(
                values_set(judge.get(column, ""))
                for column in (
                    "primary_specialist_topics",
                    "secondary_specialist_topics",
                )
            ):
                profile_issues.append("Specialist topics are blank")
            if not any(
                values_set(judge.get(column, ""))
                for column in (
                    "primary_functional_expertise",
                    "secondary_functional_expertise",
                )
            ):
                profile_issues.append("Functional expertise is blank")

            suggestions: list[str] = []
            if not operational:
                suggestions.append("Confirm availability and acknowledgements")
            if operational and shortfall:
                suggestions.append(
                    "Reduce the individual minimum or increase eligible assignments "
                    f"under the current hard constraints by {shortfall}"
                )
            if operational and not roles:
                suggestions.append(
                    "Complete a valid 36-month Academic, VC, Industry or Government "
                    "experience record if applicable"
                )
            if counts["rejected_NO_RELEVANT_BACKGROUND"]:
                suggestions.append(
                    "Review sector, specialist-topic and functional-expertise evidence"
                )
            if counts["rejected_BELOW_GOOD_FIT_SCORE"]:
                suggestions.append(
                    "Review the strongest below-threshold candidates and Good Fit settings"
                )
            if counts["conflicts"]:
                suggestions.append("Resolve any REVIEW conflicts where appropriate")

            rows.append(
                {
                    "judge_id": judge_id,
                    "judge_name": str(judge.get("judge_name", "")),
                    "profile_type": str(judge.get("category", "")),
                    "operational": int(operational),
                    "effective_minimum": minimum,
                    "effective_maximum": maximum,
                    "qualifying_mandatory_roles": ";".join(sorted(roles)),
                    "longest_experience_months": longest_experience,
                    "eligible_mandatory_startups": int(
                        mandatory_counts.get(judge_id, 0)
                    ),
                    "eligible_additional_startups": int(
                        additional_counts.get(judge_id, 0)
                    ),
                    "maximum_feasible_assignments": maximum_feasible,
                    "minimum_shortfall": shortfall,
                    "diagnostic_status": (
                        "NOT_OPERATIONAL"
                        if not operational
                        else "SHORTFALL"
                        if shortfall
                        else "OK"
                    ),
                    "startups_assessed": counts["startups_assessed"] or len(startups),
                    "conflict_rejections": counts["rejected_CONFLICT"],
                    "operational_rejections": counts["rejected_JUDGE_NOT_OPERATIONAL"],
                    "input_data_rejections": counts[
                        "rejected_STARTUP_REVENUE_MISSING"
                    ],
                    "no_mandatory_role_rejections": counts[
                        "rejected_NO_MANDATORY_ROLE"
                    ],
                    "experience_duration_rejections": counts[
                        "rejected_EXPERIENCE_UNDER_MINIMUM"
                    ],
                    "background_relevance_rejections": counts[
                        "rejected_NO_RELEVANT_BACKGROUND"
                    ],
                    "good_fit_score_rejections": counts[
                        "rejected_BELOW_GOOD_FIT_SCORE"
                    ],
                    "near_threshold_rejections": counts[
                        "near_threshold_rejections"
                    ],
                    "best_rejected_score": round(
                        max(
                            (
                                float(item[0])
                                for item in self._strongest.get(judge_id, [])
                            ),
                            default=0.0,
                        ),
                        2,
                    ),
                    "profile_data_issues": "; ".join(profile_issues),
                    "suggested_actions": "; ".join(dict.fromkeys(suggestions)),
                }
            )

        rejected_rows = [
            item[2]
            for judge_items in self._strongest.values()
            for item in sorted(judge_items, reverse=True)
        ]
        return pd.DataFrame(rows), pd.DataFrame(rejected_rows)


def save_feasibility_diagnostics(
    output_dir: Path,
    judge_diagnostics: pd.DataFrame,
    strongest_rejections: pd.DataFrame,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    judge_diagnostics.to_csv(
        output_dir / FEASIBILITY_JUDGES_FILENAME,
        index=False,
    )
    strongest_rejections.to_csv(
        output_dir / FEASIBILITY_REJECTIONS_FILENAME,
        index=False,
    )
