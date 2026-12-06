"""Intake business logic, independent of HTTP: easy to test and to reuse."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from pi_toolkit.intake.models import Lead
from pi_toolkit.quickbooks.client import DuplicateCustomerError, QuickBooksClient
from pi_toolkit.retry import retry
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


def qb_display_name(client_name: str, case_number: str) -> str:
    # QuickBooks DisplayName must be unique: adding the case number avoids clashes between
    # two clients with the same name, and makes "create" safe to repeat.
    return f"{client_name} ({case_number})"


def sync_customer_to_quickbooks(
    conn: sqlite3.Connection,
    case_number: str,
    qb: QuickBooksClient,
    sleep=None,
) -> str:
    """Make sure the case has a QuickBooks customer; return its QuickBooks id.

    Safe to call many times: does nothing if already linked, and links the existing
    customer if a previous attempt created it but crashed before saving the id.
    """
    case = conn.execute(
        "SELECT client_name, client_email, client_phone, qb_customer_id "
        "FROM cases WHERE case_number = ?",
        (case_number,),
    ).fetchone()
    if case["qb_customer_id"]:
        return case["qb_customer_id"]

    name = qb_display_name(case["client_name"], case_number)

    def create_or_link() -> str:
        try:
            return qb.create_customer(name, email=case["client_email"], phone=case["client_phone"])[
                "id"
            ]
        except DuplicateCustomerError:
            existing = qb.find_customer_by_name(name)
            if existing is None:
                raise
            return existing["id"]

    kwargs = {"sleep": sleep} if sleep else {}
    qb_id = retry(create_or_link, **kwargs)
    with conn:
        conn.execute(
            "UPDATE cases SET qb_customer_id = ? WHERE case_number = ?", (qb_id, case_number)
        )
    return qb_id
