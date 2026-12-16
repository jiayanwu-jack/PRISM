"""Composite ranking of judge candidates."""


def score_candidate(cand, weights: dict, min_seniority: int) -> None:
    """Fill total_score / eligible / exclusion_reason in place."""
    cand.total_score = round(
        weights["seniority"] * cand.seniority_score
        + weights["sector_fit"] * cand.sector_fit_score * 100
        + weights["category_confidence"] * cand.category_confidence * 100,
        1,
    )

    reasons = []
    if cand.seniority_score < min_seniority:
        reasons.append(
            f"below seniority bar ({cand.seniority_score} < {min_seniority}): '{cand.title}'"
        )
    if cand.judge_category == "unclassified":
        reasons.append("could not classify into a judge category; needs manual review")
    cand.eligible = not reasons
    cand.exclusion_reason = "; ".join(reasons)
