"""Tests for the case database, the seed data and the SOL rules."""

from datetime import date, timedelta

import pytest

from pi_toolkit.db import (
    CaseNotFoundError,
    connect,
    create_task,
    get_case,
    search_cases,
    upcoming_deadlines,
)
from pi_toolkit.intake.models import Lead
from pi_toolkit.intake.service import create_case_from_lead
from pi_toolkit.seed import seed
from pi_toolkit.sol import california_sol

TODAY = date(2026, 12, 5)


@pytest.fixture
def conn():
    conn = connect(":memory:")
    seed(conn, today=TODAY)
    return conn


def test_seed_creates_30_cases_with_unique_numbers(conn):
    numbers = [r[0] for r in conn.execute("SELECT case_number FROM cases")]
    assert len(numbers) == 30
    assert len(set(numbers)) == 30


def test_seed_is_deterministic():
    a, b = connect(":memory:"), connect(":memory:")
    seed(a, today=TODAY)
    seed(b, today=TODAY)
    query = "SELECT case_number, client_name, sol_deadline FROM cases ORDER BY id"
    assert a.execute(query).fetchall() == b.execute(query).fetchall()


def test_no_open_case_has_a_blown_statute_of_limitations(conn):
    blown = conn.execute(
        """SELECT case_number FROM deadlines d JOIN cases c ON c.id = d.case_id
           WHERE d.kind = 'sol' AND d.completed = 0 AND d.due_date < ?""",
        (TODAY.isoformat(),),
    ).fetchall()
    assert blown == []


def test_search_by_name_is_partial_and_case_insensitive(conn):
    name = conn.execute("SELECT client_name FROM cases LIMIT 1").fetchone()[0]
    results = search_cases(conn, query=name.split()[1].lower())
    assert any(r["client_name"] == name for r in results)


def test_search_filters_by_stage(conn):
    results = search_cases(conn, stage="treatment", limit=100)
    assert results
    assert all(r["stage"] == "treatment" for r in results)


def test_search_input_is_not_executed_as_sql(conn):
    assert search_cases(conn, query="x' OR '1'='1") == []


def test_get_case_includes_deadlines_and_tasks(conn):
    number = conn.execute("SELECT case_number FROM cases LIMIT 1").fetchone()[0]
    case = get_case(conn, number)
    assert case["case_number"] == number
    assert any(d["kind"] == "sol" for d in case["deadlines"])
    assert case["tasks"] == []


def test_get_unknown_case_raises(conn):
    with pytest.raises(CaseNotFoundError):
        get_case(conn, "PI-0000-9999")


def test_upcoming_deadlines_are_open_sorted_and_in_window(conn):
    deadlines = upcoming_deadlines(conn, days=30, today=TODAY)
    assert deadlines, "seed should always produce upcoming deadlines"
    dates = [d["due_date"] for d in deadlines]
    assert dates == sorted(dates)
    assert all(d <= (TODAY + timedelta(days=30)).isoformat() for d in dates)
    # the seed always puts a few statutes of limitations in the next 45 days
    assert any(d["kind"] == "sol" for d in upcoming_deadlines(conn, days=45, today=TODAY))


def test_create_task_is_visible_in_case(conn):
    number = conn.execute("SELECT case_number FROM cases LIMIT 1").fetchone()[0]
    task = create_task(conn, number, "Call client", due_date="2026-12-10", assigned_to="Intake")
    assert task["id"] > 0
    assert get_case(conn, number)["tasks"][0]["title"] == "Call client"


def test_create_task_rejects_unknown_case_and_bad_date(conn):
    with pytest.raises(CaseNotFoundError):
        create_task(conn, "PI-0000-9999", "x")
    number = conn.execute("SELECT case_number FROM cases LIMIT 1").fetchone()[0]
    with pytest.raises(ValueError):
        create_task(conn, number, "x", due_date="next friday")


@pytest.mark.parametrize(
    ("case_type", "incident", "expected"),
    [
        ("auto_accident", date(2025, 3, 10), date(2027, 3, 10)),
        ("medical_malpractice", date(2025, 3, 10), date(2026, 3, 10)),
        ("dog_bite", date(2024, 2, 29), date(2026, 2, 28)),  # leap day
    ],
)
def test_california_sol(case_type, incident, expected):
    assert california_sol(case_type, incident) == expected


def test_unknown_case_type_raises():
    with pytest.raises(ValueError):
        california_sol("alien_abduction", date(2025, 1, 1))


def test_case_numbers_are_never_reused_after_reseeding(conn):
    # Case numbers end up in QuickBooks display names ("Ana Ruiz (PI-2026-0031)"). If a
    # reseed handed out PI-2026-0031 again, a new client would be linked to an old
    # QuickBooks customer.
    def new_lead(lead_id: str):
        lead = Lead(
            lead_id=lead_id,
            first_name="Ana",
            last_name="Ruiz",
            email="ana.ruiz@example.com",
            case_type="auto_accident",
            incident_date=TODAY - timedelta(days=10),
        )
        return create_case_from_lead(conn, lead, today=TODAY).case_number

    first = new_lead("LD-A")
    seed(conn, today=TODAY)  # deletes every case, including the one above
    second = new_lead("LD-B")

    assert first == "PI-2026-0031"
    assert second != first
    assert int(second[-4:]) > int(first[-4:])
