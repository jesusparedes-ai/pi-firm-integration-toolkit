"""Simplified California statute of limitations (SOL) for PI case types.

DEMO ONLY - not legal advice. Real SOL analysis depends on facts this ignores:
discovery rule, minors, government defendants (6-month claim deadline), tolling, etc.
"""

from __future__ import annotations

from datetime import date

# Years from the incident date.
CALIFORNIA_SOL_YEARS = {
    "auto_accident": 2,  # CCP 335.1
    "motorcycle_accident": 2,
    "truck_accident": 2,
    "pedestrian": 2,
    "slip_and_fall": 2,
    "premises_liability": 2,
    "dog_bite": 2,
    "medical_malpractice": 1,  # CCP 340.5: 1 yr from discovery / 3 from injury; simplified
}
CASE_TYPES = list(CALIFORNIA_SOL_YEARS)


def add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # Feb 29 -> Feb 28 in a non-leap year
        return d.replace(year=d.year + years, day=28)


def california_sol(case_type: str, incident_date: date) -> date:
    if case_type not in CALIFORNIA_SOL_YEARS:
        raise ValueError(f"Unknown case type: {case_type}")
    return add_years(incident_date, CALIFORNIA_SOL_YEARS[case_type])
