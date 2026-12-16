from __future__ import annotations

import json
import math
from pathlib import Path


MATCHING_SETTINGS_FILENAME = "matching_settings.json"
DEFAULT_MATCHING_SETTINGS: dict[str, float | int] = {
    "max_additional_judges": 4,
    "additional_score_threshold": 65.0,
    "additional_assignment_cost": 5.0,
    "mandatory_warning_threshold": 45.0,
    "minimum_relevant_experience_months": 36,
    "sector_relevance_threshold": 0.50,
}


def validate_matching_settings(values: dict[str, object]) -> dict[str, float | int]:
    merged: dict[str, object] = {**DEFAULT_MATCHING_SETTINGS, **values}

    def integer(name: str, low: int, high: int) -> int:
        value = merged[name]
        if isinstance(value, bool):
            raise ValueError(f"{name} must be an integer from {low} to {high}.")
        try:
            number = float(value)
        except (TypeError, ValueError) as error:
            raise ValueError(f"{name} must be an integer from {low} to {high}.") from error
        if not math.isfinite(number) or not number.is_integer() or not low <= number <= high:
            raise ValueError(f"{name} must be an integer from {low} to {high}.")
        return int(number)

    def number(name: str, low: float, high: float) -> float:
        try:
            value = float(merged[name])
        except (TypeError, ValueError) as error:
            raise ValueError(f"{name} must be between {low} and {high}.") from error
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}.")
        return value

    return {
        "max_additional_judges": integer("max_additional_judges", 0, 4),
        "additional_score_threshold": number("additional_score_threshold", 0, 100),
        "additional_assignment_cost": number("additional_assignment_cost", 0, 100),
        "mandatory_warning_threshold": number("mandatory_warning_threshold", 0, 100),
        "minimum_relevant_experience_months": integer(
            "minimum_relevant_experience_months", 0, 1200
        ),
        "sector_relevance_threshold": number("sector_relevance_threshold", 0, 1),
    }


def load_matching_settings(input_dir: Path) -> dict[str, float | int]:
    path = input_dir / MATCHING_SETTINGS_FILENAME
    if not path.exists():
        return DEFAULT_MATCHING_SETTINGS.copy()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read {path.name}: {error}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must contain a JSON object.")
    return validate_matching_settings(payload)


def save_matching_settings(input_dir: Path, values: dict[str, object]) -> Path:
    settings = validate_matching_settings(values)
    input_dir.mkdir(parents=True, exist_ok=True)
    path = input_dir / MATCHING_SETTINGS_FILENAME
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return path
