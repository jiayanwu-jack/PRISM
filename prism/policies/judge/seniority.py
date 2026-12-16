"""Seniority scoring from job titles.

The competition requires judges who are senior with sufficient experience.
Titles are mapped to tiers; the pipeline excludes candidates below the
configured minimum score (default 60 = Tier 3).
"""

import re

# (tier name, score, regex patterns) — checked top-down, first match wins.
_TIERS = [
    (
        "T1_apex",
        100,
        [
            r"\bfounder\b", r"\bco[- ]?founder\b",
            r"\bchairman\b", r"\bchairperson\b", r"\bchairwoman\b",
            r"\bminister\b", r"\bpermanent secretary\b",
            r"\bchief executive\b", r"\bceo\b", r"\bgroup ceo\b",
            r"\bmanaging partner\b", r"\bgeneral partner\b",
            r"(?<!vice )(?<!vice-)\bpresident\b", r"\bprovost\b", r"\bdean\b",
            r"\bdirector[- ]general\b",
        ],
    ),
    (
        "T2_executive",
        85,
        [
            r"\bc[titsofd]o\b",  # CTO CIO CSO CFO CDO etc.
            r"\bchief\b",
            r"\bdeputy ceo\b", r"\bdeputy chief\b", r"\bassistant chief executive\b",
            r"\bexecutive director\b", r"\bexecutive chairman\b",
            r"\bmanaging director\b", r"\bpartner\b",
            # Japanese board/executive titles.
            r"代表取締役", r"代表取缔役", r"(?<!代表)取締役", r"(?<!代表)取缔役",
            # "MD" = Managing Director, but ", MD" is the medical credential —
            # the lookbehind keeps a surgeon from scoring as an executive.
            r"(?<!,\s)\bmd\b",
            r"\bprofessor\b", r"\bprof\b", r"\bemeritus\b",
            r"\bboard member\b", r"\bnon[- ]executive director\b",
            # Tolerates an inserted qualifier: "Senior *Technical* Advisor".
            r"\bsenior\b.{0,15}\badvis[oe]r\b",
        ],
    ),
    (
        "T3_senior",
        65,
        [
            r"\bvice president\b", r"\bvp\b", r"\bsvp\b", r"\bevp\b",
            r"\bsenior director\b",
            r"\bdirector\b", r"\bhead of\b", r"\bhead\b",
            # Must outrank T4's bare "manager", which would otherwise claim these.
            r"\bgeneral manager\b", r"\bgm\b",
            r"\bassociate professor\b", r"\bprincipal\b",
            r"\bsenior consultant\b", r"\bgroup chief\b",
            # Chinese and Japanese director/head equivalents commonly used by
            # university technology-transfer offices. Deputy heads remain at
            # this tier because they are senior decision-makers in the office.
            r"(?:副)?主任", r"(?:副)?处长", r"(?:副)?處長",
            r"(?:副)?部長", r"(?:副)?部长", r"室長", r"室长",
            r"センター長", r"中心负责人", r"中心負責人",
            # Greek senior technology-transfer titles.
            r"διευθυντ(?:ής|ρια)", r"επικεφαλής",
            r"προϊστάμεν(?:ος|η)",
            r"επιστημονικ(?:ός|ή)\s+υπεύθυν(?:ος|η)",
        ],
    ),
    (
        "T4_mid",
        40,
        [
            r"\bsenior manager\b", r"\blead\b", r"\bassistant professor\b",
            r"\bmanager\b",
            r"チーフコーディネーター", r"(?:シニア)?マネージャー",
            r"(?:高级|高級|资深|資深)?经理",
        ],
    ),
]


def score_seniority(title: str) -> tuple[int, str]:
    """Return (score 0-100, tier name) for a job title."""
    if not title or not title.strip():
        return 0, "unknown"
    text = title.lower()
    for tier, score, patterns in _TIERS:
        for pattern in patterns:
            if re.search(pattern, text):
                return score, tier
    return 20, "T5_junior"
