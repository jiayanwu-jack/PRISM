from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd


DEFAULT_MIN_ASSIGNMENTS = 9
DEFAULT_MAX_ASSIGNMENTS = 15
ASSIGNMENT_LIMITS_FILENAME = "assignment_limits.json"


def _is_blank(value: object) -> bool:
    return pd.isna(value) or str(value).strip() == ""


def _integer_limit(value: object, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be an integer from 0 to 99.")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} must be an integer from 0 to 99.") from error
    if not math.isfinite(numeric) or not numeric.is_integer():
        raise ValueError(f"{label} must be an integer from 0 to 99.")
    result = int(numeric)
    if not 0 <= result <= 99:
        raise ValueError(f"{label} must be an integer from 0 to 99.")
    return result


def validate_assignment_limit_settings(
    minimum: object,
    maximum: object,
) -> dict[str, int]:
    """Validate and return the global fallback workload settings."""

    resolved_minimum = _integer_limit(minimum, "Global minimum assignments")
    resolved_maximum = _integer_limit(maximum, "Global maximum assignments")
    if resolved_minimum > resolved_maximum:
        raise ValueError(
            "Global minimum assignments cannot exceed global maximum assignments."
        )
    return {
        "min_assignments": resolved_minimum,
        "max_assignments": resolved_maximum,
    }


def load_assignment_limit_settings(input_dir: Path) -> dict[str, int]:
    """Load saved global fallbacks, using documented defaults when absent."""

    path = input_dir / ASSIGNMENT_LIMITS_FILENAME
    if not path.exists():
        return {
            "min_assignments": DEFAULT_MIN_ASSIGNMENTS,
            "max_assignments": DEFAULT_MAX_ASSIGNMENTS,
        }
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read {path.name}: {error}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must contain a JSON object.")
    return validate_assignment_limit_settings(
        payload.get("min_assignments"),
        payload.get("max_assignments"),
    )


def save_assignment_limit_settings(
    input_dir: Path,
    minimum: object,
    maximum: object,
) -> Path:
    """Persist global fallback limits without overwriting judge-specific cells."""

    settings = validate_assignment_limit_settings(minimum, maximum)
    input_dir.mkdir(parents=True, exist_ok=True)
    path = input_dir / ASSIGNMENT_LIMITS_FILENAME
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return path


def normalise_judge_assignment_overrides(judges: pd.DataFrame) -> pd.DataFrame:
    """Validate optional judge-specific limits while preserving blank fallbacks."""

    result = judges.copy()
    for column in ("min_assignments", "max_assignments"):
        if column not in result.columns:
            result[column] = pd.NA

        normalised: list[object] = []
        for index, value in result[column].items():
            if _is_blank(value):
                normalised.append(pd.NA)
                continue
            judge_id = (
                str(result.at[index, "judge_id"]).strip()
                if "judge_id" in result.columns
                else f"row {index + 1}"
            )
            normalised.append(
                _integer_limit(value, f"{column} for judge {judge_id}")
            )
        result[column] = pd.array(normalised, dtype="Int64")

    both_supplied = (
        result["min_assignments"].notna() & result["max_assignments"].notna()
    )
    invalid_order = both_supplied & (
        result["min_assignments"] > result["max_assignments"]
    )
    if invalid_order.any():
        judge_ids = (
            result.loc[invalid_order, "judge_id"].astype(str).tolist()
            if "judge_id" in result.columns
            else [str(index + 1) for index in result.index[invalid_order]]
        )
        raise ValueError(
            "Judge-specific minimum assignments cannot exceed maximum assignments "
            "for: " + ", ".join(judge_ids)
        )
    return result


def resolve_judge_assignment_limits(
    judges: pd.DataFrame,
    *,
    global_minimum: object = DEFAULT_MIN_ASSIGNMENTS,
    global_maximum: object = DEFAULT_MAX_ASSIGNMENTS,
) -> pd.DataFrame:
    """Apply global fallbacks only where a judge-specific override is blank."""

    settings = validate_assignment_limit_settings(global_minimum, global_maximum)
    result = normalise_judge_assignment_overrides(judges)
    result["min_assignments"] = (
        result["min_assignments"]
        .fillna(settings["min_assignments"])
        .astype(int)
    )
    result["max_assignments"] = (
        result["max_assignments"]
        .fillna(settings["max_assignments"])
        .astype(int)
    )
    invalid_order = result["min_assignments"] > result["max_assignments"]
    if invalid_order.any():
        judge_ids = (
            result.loc[invalid_order, "judge_id"].astype(str).tolist()
            if "judge_id" in result.columns
            else [str(index + 1) for index in result.index[invalid_order]]
        )
        raise ValueError(
            "Effective minimum assignments exceed effective maximum assignments "
            "for: "
            + ", ".join(judge_ids)
            + ". Review the judge-specific override or the global fallback."
        )
    return result
