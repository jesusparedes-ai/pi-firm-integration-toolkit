"""Intake business logic, independent of HTTP: easy to test and to reuse."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from pi_toolkit.intake.models import Lead
from pi_toolkit.sol import california_sol


@dataclass(frozen=True)
class IntakeResult:
    case_number: str
    created: bool  # False when the lead had already been processed (duplicate)


def find_case_by_lead(conn: sqlite3.Connection, lead_id: str) -> str | None:
    row = conn.execute(
        "SELECT case_number FROM cases WHERE source_lead_id = ?", (lead_id,)
    ).fetchone()
    return row["case_number"] if row else None


def create_case_from_lead(
    conn: sqlite3.Connection, lead: Lead, today: date | None = None
) -> IntakeResult:
    """Create the case once per lead_id, no matter how many times the lead arrives."""
    today = today or date.today()

    # Fast path: we've already seen this lead.
    existing = find_case_by_lead(conn, lead.lead_id)
    if existing:
        return IntakeResult(existing, created=False)

    sol = california_sol(lead.case_type, lead.incident_date)
    try:
        with conn:  # one transaction: case + deadline + task, all or nothing
            cursor = conn.execute(
                """INSERT INTO cases (case_number, client_name, client_email, client_phone,
                       case_type, stage, incident_date, sol_deadline, source_lead_id)
                   VALUES (?, ?, ?, ?, ?, 'intake', ?, ?, ?)""",
                (
                    f"TMP-{uuid.uuid4()}",  # replaced below once the DB assigns the id
                    lead.full_name,
                    lead.email,
                    lead.phone,
                    lead.case_type,
                    lead.incident_date.isoformat(),
                    sol.isoformat(),
                    lead.lead_id,
                ),
            )
            case_id = cursor.lastrowid
            case_number = f"PI-{today.year}-{case_id:04d}"
            conn.execute("UPDATE cases SET case_number = ? WHERE id = ?", (case_number, case_id))
            conn.execute(
                "INSERT INTO deadlines (case_id, title, kind, due_date) "
                "VALUES (?, 'Statute of limitations', 'sol', ?)",
                (case_id, sol.isoformat()),
            )
            conn.execute(
                "INSERT INTO tasks (case_id, title, due_date, assigned_to) "
                "VALUES (?, 'Initial client call', ?, 'Intake team')",
                (case_id, (today + timedelta(days=1)).isoformat()),
            )
    except sqlite3.IntegrityError:
        # Two copies of the same lead arrived at the same time and both passed the check
        # above. The UNIQUE constraint on source_lead_id let only one insert win.
        existing = find_case_by_lead(conn, lead.lead_id)
        if existing:
            return IntakeResult(existing, created=False)
        raise
    return IntakeResult(case_number, created=True)
