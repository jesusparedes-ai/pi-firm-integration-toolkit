"""MCP server exposing PI case management and QuickBooks tools to Claude.

Transport is stdio: Claude Desktop / Claude Code start this process and talk JSON-RPC
over stdin/stdout. That's why nothing here may print to stdout - logs go to stderr.

Tool docstrings and parameter types are what Claude reads to decide when and how to
call each tool, so they are written for the model, not just for humans.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from pi_toolkit import db
from pi_toolkit.config import database_path
from pi_toolkit.quickbooks.client import QuickBooksClient, QuickBooksError, build_client
from pi_toolkit.quickbooks.oauth import OAuthError, ReauthorizationRequired

logger = logging.getLogger("pi_toolkit.mcp")

Stage = Literal[
    "intake",
    "investigation",
    "treatment",
    "demand",
    "negotiation",
    "litigation",
    "settled",
    "closed",
]
CaseType = Literal[
    "auto_accident",
    "motorcycle_accident",
    "truck_accident",
    "pedestrian",
    "slip_and_fall",
    "premises_liability",
    "dog_bite",
    "medical_malpractice",
]

CaseNumber = Annotated[
    str,
    Field(
        description="Case number like PI-2025-0012 (not a client name).",
        pattern=r"^[Pp][Ii]-\d{4}-\d{4}$",
    ),
]

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
READ_ONLY_EXTERNAL = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

INSTRUCTIONS = """Tools for a personal injury law firm. All case data is FICTIONAL demo data.
Case numbers look like PI-2025-0012. Dates are ISO (YYYY-MM-DD).
Statute of limitations (SOL) deadlines are critical: mention them first when relevant.
QuickBooks tools read the firm's accounting sandbox."""


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def create_server(
    db_path: Path,
    qb_client_factory: Callable[[], QuickBooksClient] = build_client,
) -> MCPServer:
    server = MCPServer("pi-firm-toolkit", instructions=INSTRUCTIONS)
    qb_client: QuickBooksClient | None = None

    def get_qb() -> QuickBooksClient:
        nonlocal qb_client  # build lazily: case tools work even if QuickBooks isn't set up
        if qb_client is None:
            qb_client = qb_client_factory()
        return qb_client

    def call_qb(fn: Callable[[QuickBooksClient], list[dict]]) -> list[dict]:
        try:
            return fn(get_qb())
        except ReauthorizationRequired as e:
            raise ToolError(f"QuickBooks is not connected: {e}") from e
        except (QuickBooksError, OAuthError) as e:
            logger.error("QuickBooks call failed: %s", e)
            raise ToolError(str(e)) from e

    # --- case management -------------------------------------------------------------

    @server.tool(annotations=READ_ONLY)
    def search_cases(
        query: str | None = None,
        stage: Stage | None = None,
        case_type: CaseType | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """Search PI cases by client name, case number or email (partial match), optionally
        filtered by stage and case type. Results are sorted by statute of limitations date,
        soonest first. Use get_case for full details of one case."""
        with closing(db.connect(db_path)) as conn:
            return db.search_cases(conn, query, stage, case_type, _clamp(limit, 1, 100))

    @server.tool(annotations=READ_ONLY)
    def get_case(case_number: CaseNumber) -> dict:
        """Full details of one case: client, case type, stage, incident date, statute of
        limitations, insurer and policy limit, plus its deadlines and tasks.
        Requires the case number. If you only have the client's name, call search_cases
        first to find it."""
        with closing(db.connect(db_path)) as conn:
            try:
                return db.get_case(conn, case_number.strip().upper())
            except db.CaseNotFoundError as e:
                raise ToolError(f"{e}. Use search_cases to find the right case number.") from e

    @server.tool(annotations=READ_ONLY)
    def get_upcoming_deadlines(days: int = 30) -> list[dict]:
        """Open deadlines due within the next `days` days across all active cases,
        including overdue ones (negative days_left). Sorted by due date."""
        with closing(db.connect(db_path)) as conn:
            return db.upcoming_deadlines(conn, _clamp(days, 1, 365))

    @server.tool(annotations=WRITE)
    def create_task(
        case_number: CaseNumber,
        title: str,
        due_date: str | None = None,
        assigned_to: str | None = None,
    ) -> dict:
        """Create a follow-up task on a case (use search_cases first if you only have the
        client's name). due_date must be YYYY-MM-DD.
        Confirm with the user before creating tasks they did not explicitly ask for."""
        if not title.strip():
            raise ToolError("Task title cannot be empty.")
        with closing(db.connect(db_path)) as conn:
            try:
                task = db.create_task(
                    conn, case_number.strip().upper(), title.strip(), due_date, assigned_to
                )
            except db.CaseNotFoundError as e:
                raise ToolError(str(e)) from e
            except ValueError as e:
                raise ToolError(f"Invalid due_date '{due_date}': use YYYY-MM-DD.") from e
        logger.info("Task %s created on %s", task["id"], task["case_number"])
        return task

    # --- QuickBooks ------------------------------------------------------------------

    @server.tool(annotations=READ_ONLY_EXTERNAL)
    def list_qb_customers(limit: int = 20) -> list[dict]:
        """List customers from the firm's QuickBooks Online company (id, name, email,
        phone, open balance)."""
        return call_qb(lambda qb: qb.list_customers(_clamp(limit, 1, 100)))

    @server.tool(annotations=READ_ONLY_EXTERNAL)
    def list_qb_invoices(limit: int = 20) -> list[dict]:
        """List the most recent QuickBooks invoices (number, customer, total, open
        balance, dates)."""
        return call_qb(lambda qb: qb.list_invoices(_clamp(limit, 1, 100)))

    return server


def main() -> None:
    logging.basicConfig(  # stderr only: stdout belongs to the MCP protocol
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    path = database_path()
    if not path.exists():
        logger.error("Database not found at %s. Run: uv run python scripts/seed_db.py", path)
        sys.exit(1)
    create_server(path).run()  # stdio transport


if __name__ == "__main__":
    main()
