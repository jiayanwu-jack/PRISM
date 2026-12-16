"""Scoring policy shared with the original 2027 founder pipeline."""
from dataclasses import dataclass


@dataclass
class Settings:
    competition_year: int = 2027

    @property
    def graduation_cutoff_year(self):
        return self.competition_year - 5
