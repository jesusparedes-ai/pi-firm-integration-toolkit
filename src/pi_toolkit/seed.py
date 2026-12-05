"""Generate fictional PI cases. Deterministic (fixed random seed) and relative to `today`,
so there are always deadlines coming up no matter when you run it.

All people, insurers, emails (example.com) and phones (555-01xx) are fictional.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta

from pi_toolkit.sol import CASE_TYPES, california_sol

FIRST = [
    "Maria",
    "James",
    "Sofia",
    "Daniel",
    "Ana",
    "Michael",
    "Lucia",
    "David",
    "Elena",
    "Robert",
    "Camila",
    "Thomas",
    "Isabel",
    "Kevin",
    "Rosa",
    "Brian",
    "Valeria",
    "Eric",
]
LAST = [
    "Garcia",
    "Nguyen",
    "Hernandez",
    "Smith",
    "Kim",
    "Rodriguez",
    "Patel",
    "Lopez",
    "Johnson",
    "Martinez",
    "Chen",
    "Ramirez",
    "Brown",
    "Flores",
    "Davis",
    "Torres",
]
INSURERS = [
    "Golden State Mutual",
    "Pacific Shield Insurance",
    "Sierra Auto Indemnity",
    "Bayview Casualty",
    "Redwood General",
]
POLICY_LIMITS = [30_000, 50_000, 100_000, 250_000, 500_000, 1_000_000]
ATTORNEYS = ["A. Reyes", "J. Whitman", "S. Okafor"]
STAGE_BY_AGE = [  # (max days since incident, possible stages)
    (60, ["intake", "investigation"]),
    (240, ["investigation", "treatment"]),
    (450, ["treatment", "demand", "negotiation"]),
    (10_000, ["negotiation", "litigation", "settled"]),
]
OTHER_DEADLINES = [
    ("Request medical records", "medical"),
    ("Send demand letter", "demand"),
    ("Discovery responses due", "discovery"),
    ("Mediation", "hearing"),
    ("Follow up with adjuster", "follow_up"),
]


def seed(conn: sqlite3.Connection, today: date | None = None, n: int = 30) -> int:
    today = today or date.today()
    rng = random.Random(42)
    with conn:
        conn.execute("DELETE FROM cases")  # cascades to deadlines and tasks
        for i in range(1, n + 1):
            case_type = rng.choice(CASE_TYPES)
            if i <= 4:
                # A few cases whose SOL is close, so "upcoming deadlines" is interesting.
                sol_target = today + timedelta(days=rng.randint(5, 45))
                years = 1 if case_type == "medical_malpractice" else 2
                incident = sol_target - timedelta(days=365 * years)
            else:
                # Keep every open case inside its SOL (a blown SOL would be malpractice).
                max_age = 300 if case_type == "medical_malpractice" else 650
                incident = today - timedelta(days=rng.randint(15, max_age))
            age = (today - incident).days
            stage = rng.choice(next(s for max_age, s in STAGE_BY_AGE if age <= max_age))
            first, last = rng.choice(FIRST), rng.choice(LAST)

            cursor = conn.execute(
                """INSERT INTO cases (case_number, client_name, client_email, client_phone,
                       case_type, stage, incident_date, sol_deadline, insurer, policy_limit,
                       attorney)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    f"PI-{incident.year}-{i:04d}",
                    f"{first} {last}",
                    f"{first}.{last}{i}@example.com".lower(),
                    f"(310) 555-01{i:02d}",  # 555-0100..0199 are reserved fictional numbers
                    case_type,
                    stage,
                    incident.isoformat(),
                    california_sol(case_type, incident).isoformat(),
                    rng.choice(INSURERS),
                    rng.choice(POLICY_LIMITS),
                    rng.choice(ATTORNEYS),
                ),
            )
            case_id = cursor.lastrowid
            sol = california_sol(case_type, incident)
            conn.execute(
                "INSERT INTO deadlines (case_id, title, kind, due_date, completed) "
                "VALUES (?, 'Statute of limitations', 'sol', ?, ?)",
                (case_id, sol.isoformat(), int(stage in ("litigation", "settled"))),
            )
            for title, kind in rng.sample(OTHER_DEADLINES, k=rng.randint(1, 2)):
                due = today + timedelta(days=rng.randint(-10, 90))
                done = int(due < today and rng.random() < 0.6)
                conn.execute(
                    "INSERT INTO deadlines (case_id, title, kind, due_date, completed) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (case_id, title, kind, due.isoformat(), done),
                )
    return n
