"""SQLite storage for (fictional) PI cases, deadlines and tasks.

Plain sqlite3 + SQL on purpose: no ORM to explain, and every query is visible.
All functions take a connection, so tests can use a temporary database.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    -- AUTOINCREMENT: ids (and so case numbers) are never reused, even after the seed
    -- deletes every case. A reused number would match an old QuickBooks customer.
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    case_number     TEXT NOT NULL UNIQUE,          -- e.g. PI-2026-0001
    client_name     TEXT NOT NULL,
    client_email    TEXT,
    client_phone    TEXT,
    case_type       TEXT NOT NULL,                 -- auto_accident, slip_and_fall, ...
    stage           TEXT NOT NULL,                 -- intake, investigation, ..., settled
    incident_date   TEXT NOT NULL,                 -- ISO date
    sol_deadline    TEXT NOT NULL,                 -- statute of limitations (ISO date)
    insurer         TEXT,
    policy_limit    INTEGER,                       -- USD
    attorney        TEXT,
    source_lead_id  TEXT UNIQUE,                   -- intake webhook id (idempotency)
    qb_customer_id  TEXT,                          -- QuickBooks Customer.Id
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS deadlines (
    id          INTEGER PRIMARY KEY,
    case_id     INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL,                     -- sol, filing, discovery, medical, ...
    due_date    TEXT NOT NULL,
    completed   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY,
    case_id     INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    due_date    TEXT,
    assigned_to TEXT,
    status      TEXT NOT NULL DEFAULT 'open',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_deadlines_due ON deadlines(due_date) WHERE completed = 0;
"""

STAGES = [
    "intake",
    "investigation",
    "treatment",
    "demand",
    "negotiation",
    "litigation",
    "settled",
    "closed",
]


class CaseNotFoundError(LookupError):
    pass


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row  # rows behave like dicts
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite has them OFF by default
    conn.executescript(SCHEMA)
    return conn


def _rows(cursor: sqlite3.Cursor) -> list[dict]:
    return [dict(row) for row in cursor.fetchall()]


def search_cases(
    conn: sqlite3.Connection,
    query: str | None = None,
    stage: str | None = None,
    case_type: str | None = None,
    limit: int = 20,
) -> list[dict]:
    # Values always go as parameters (?), never pasted into the SQL: no SQL injection.
    sql = """SELECT case_number, client_name, case_type, stage, incident_date,
                    sol_deadline, insurer, policy_limit, attorney
             FROM cases WHERE 1=1"""
    params: list = []
    if query:
        sql += " AND (client_name LIKE ? OR case_number LIKE ? OR client_email LIKE ?)"
        params += [f"%{query}%"] * 3
    if stage:
        sql += " AND stage = ?"
        params.append(stage)
    if case_type:
        sql += " AND case_type = ?"
        params.append(case_type)
    sql += " ORDER BY sol_deadline LIMIT ?"
    params.append(int(limit))
    return _rows(conn.execute(sql, params))


def get_case(conn: sqlite3.Connection, case_number: str) -> dict:
    row = conn.execute("SELECT * FROM cases WHERE case_number = ?", (case_number,)).fetchone()
    if row is None:
        raise CaseNotFoundError(f"Case {case_number} not found")
    case = dict(row)
    case["deadlines"] = _rows(
        conn.execute(
            "SELECT title, kind, due_date, completed FROM deadlines WHERE case_id = ? "
            "ORDER BY due_date",
            (case["id"],),
        )
    )
    case["tasks"] = _rows(
        conn.execute(
            "SELECT id, title, due_date, assigned_to, status FROM tasks WHERE case_id = ? "
            "ORDER BY due_date",
            (case["id"],),
        )
    )
    return case


def upcoming_deadlines(
    conn: sqlite3.Connection, days: int = 30, today: date | None = None
) -> list[dict]:
    """Open deadlines due between today and today + days (overdue ones included)."""
    today = today or date.today()
    end = today + timedelta(days=int(days))
    return _rows(
        conn.execute(
            """SELECT c.case_number, c.client_name, d.title, d.kind, d.due_date,
                  CAST(julianday(d.due_date) - julianday(?) AS INTEGER) AS days_left
           FROM deadlines d JOIN cases c ON c.id = d.case_id
           WHERE d.completed = 0 AND d.due_date <= ?
             AND c.stage NOT IN ('settled', 'closed')
           ORDER BY d.due_date""",
            (today.isoformat(), end.isoformat()),
        )
    )


def create_task(
    conn: sqlite3.Connection,
    case_number: str,
    title: str,
    due_date: str | None = None,
    assigned_to: str | None = None,
) -> dict:
    case = conn.execute("SELECT id FROM cases WHERE case_number = ?", (case_number,)).fetchone()
    if case is None:
        raise CaseNotFoundError(f"Case {case_number} not found")
    if due_date:
        date.fromisoformat(due_date)  # raises ValueError on a bad date
    with conn:  # commits on success, rolls back on error
        cursor = conn.execute(
            "INSERT INTO tasks (case_id, title, due_date, assigned_to) VALUES (?, ?, ?, ?)",
            (case["id"], title, due_date, assigned_to),
        )
    return {
        "id": cursor.lastrowid,
        "case_number": case_number,
        "title": title,
        "due_date": due_date,
        "assigned_to": assigned_to,
        "status": "open",
    }
