from __future__ import annotations

from .config import Settings


def canonical_eligibility_status(value: object) -> str:
    """Unrecognised and legacy labels require review, never imply qualification."""
    status = str(value or "").strip().casefold()
    if status in {"not qualified", "ineligible", "excluded"}:
        return "not_qualified"
    return status if status in {"qualified", "not_qualified", "review"} else "review"


def enforce_eligibility(
    candidate: dict, settings: Settings, source_guaranteed: bool = False
) -> dict:
    """Only founder evidence can establish eligibility, never source participation."""
    founders = candidate.get("founders") or []
    qualifying = []
    disqualifying = []
    unknown = []

    for founder in founders:
        status = founder.get("status", "unknown")
        raw_year = founder.get("graduation_year")
        try:
            year = int(raw_year) if raw_year not in (None, "") else None
        except (TypeError, ValueError):
            year = None
        if status == "current_student":
            qualifying.append(founder)
        elif year is not None and int(year) >= settings.graduation_cutoff_year:
            qualifying.append(founder)
        elif year is not None and int(year) < settings.graduation_cutoff_year:
            disqualifying.append(founder)
        else:
            unknown.append(founder)

    if qualifying:
        candidate["eligibility_status"] = "qualified"
        candidate["eligibility_reason"] = (
            f"At least one founder is a current student or graduated in "
            f"{settings.graduation_cutoff_year} or later."
        )
    elif founders and not unknown and disqualifying:
        candidate["eligibility_status"] = "not_qualified"
        candidate["eligibility_reason"] = (
            f"Available graduation evidence predates the {settings.graduation_cutoff_year} cutoff."
        )
    else:
        candidate["eligibility_status"] = "review"
        candidate["eligibility_reason"] = (
            "Insufficient public evidence to verify student or recent-graduate status."
        )

    return candidate


def compute_priority_score(candidate: dict, source_priority: int) -> float:
    eligibility_conf = float(candidate.get("eligibility_confidence") or 0.0)
    component_scores = [
        float(candidate.get("innovation_score") or 0),
        float(candidate.get("scalability_score") or 0),
        float(candidate.get("international_potential_score") or 0),
        float(candidate.get("competition_fit_score") or 0),
    ]
    quality = sum(component_scores) / 4.0
    source_bonus = max(0, 4 - int(source_priority)) * 3
    status = candidate.get("eligibility_status", "review")
    gate_bonus = {"qualified": 20, "review": 5, "not_qualified": 0}.get(status, 5)
    score = min(100.0, eligibility_conf * 50 + quality * 3 + source_bonus + gate_bonus)

    # Accelerator participation is promising but does not prove competition eligibility.
    # Keep unproven and disproven records below founders with current-student or
    # recent-graduate evidence, regardless of source prestige or product scores.
    if status == "review":
        score = min(score, 49.0)
    elif status == "not_qualified":
        score = min(score, 19.0)
    return round(score, 1)
