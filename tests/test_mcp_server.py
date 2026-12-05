"""MCP server tests through a real MCP client (in memory): they exercise tool discovery,
argument validation and error reporting exactly as Claude would see them."""

import asyncio
import json
from datetime import date

import pytest
from mcp.client import Client

from pi_toolkit import db
from pi_toolkit.mcp_server.server import create_server
from pi_toolkit.quickbooks.client import QuickBooksError
from pi_toolkit.quickbooks.oauth import ReauthorizationRequired
from pi_toolkit.seed import seed


class FakeQuickBooks:
    def __init__(self, error: Exception | None = None):
        self.error = error

    def list_customers(self, limit):
        if self.error:
            raise self.error
        return [{"id": "1", "display_name": "Amy's Bird Sanctuary", "balance": 239.0}][:limit]

    def list_invoices(self, limit):
        if self.error:
            raise self.error
        return [{"id": "130", "doc_number": "1037", "total": 362.07}][:limit]


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "cases.db"
    conn = db.connect(path)
    seed(conn, today=date.today())
    conn.close()
    return path


def call(server, tool: str, args: dict | None = None):
    """Call a tool through an in-memory MCP client; return (is_error, parsed payload)."""

    async def _run():
        async with Client(server) as client:
            return await client.call_tool(tool, args or {})

    result = asyncio.run(_run())
    if result.is_error:
        return True, result.content[0].text
    if result.structured_content is not None:
        return False, result.structured_content.get("result", result.structured_content)
    return False, json.loads(result.content[0].text)


def list_tools(server):
    async def _run():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    return asyncio.run(_run())


def test_exposes_the_six_tools_with_descriptions(db_path):
    tools = {t.name: t for t in list_tools(create_server(db_path))}
    assert set(tools) == {
        "search_cases",
        "get_case",
        "get_upcoming_deadlines",
        "create_task",
        "list_qb_customers",
        "list_qb_invoices",
    }
    assert all(t.description for t in tools.values())
    assert tools["get_case"].annotations.read_only_hint is True
    assert tools["create_task"].annotations.read_only_hint is False


def test_stage_is_an_enum_in_the_schema(db_path):
    tools = {t.name: t for t in list_tools(create_server(db_path))}
    schema = json.dumps(tools["search_cases"].input_schema)
    assert "treatment" in schema and "litigation" in schema


def test_search_and_get_case(db_path):
    server = create_server(db_path)
    is_error, cases = call(server, "search_cases", {"stage": "treatment"})
    assert not is_error and cases
    number = cases[0]["case_number"]

    is_error, case = call(server, "get_case", {"case_number": number.lower()})
    assert not is_error
    assert case["case_number"] == number
    assert any(d["kind"] == "sol" for d in case["deadlines"])


def test_invalid_stage_is_rejected_by_schema(db_path):
    is_error, message = call(create_server(db_path), "search_cases", {"stage": "on_fire"})
    assert is_error


def test_get_case_schema_explains_case_number_format(db_path):
    tools = {t.name: t for t in list_tools(create_server(db_path))}
    assert "search_cases" in tools["get_case"].description
    prop = tools["get_case"].input_schema["properties"]["case_number"]
    assert "PI-2025-0012" in prop["description"]
    assert "pattern" in prop


def test_client_name_instead_of_case_number_is_rejected(db_path):
    is_error, _ = call(create_server(db_path), "get_case", {"case_number": "Maria Lopez"})
    assert is_error


def test_unknown_case_returns_helpful_error(db_path):
    is_error, message = call(create_server(db_path), "get_case", {"case_number": "PI-0000-9999"})
    assert is_error
    assert "search_cases" in message


def test_upcoming_deadlines(db_path):
    is_error, deadlines = call(create_server(db_path), "get_upcoming_deadlines", {"days": 30})
    assert not is_error and deadlines
    assert deadlines == sorted(deadlines, key=lambda d: d["due_date"])


def test_create_task_persists(db_path):
    server = create_server(db_path)
    _, cases = call(server, "search_cases", {"limit": 1})
    number = cases[0]["case_number"]

    is_error, task = call(
        server,
        "create_task",
        {"case_number": number, "title": "Request police report", "due_date": "2026-12-20"},
    )
    assert not is_error and task["id"] > 0
    _, case = call(server, "get_case", {"case_number": number})
    assert case["tasks"][0]["title"] == "Request police report"


def test_create_task_with_bad_date_explains_format(db_path):
    server = create_server(db_path)
    _, cases = call(server, "search_cases", {"limit": 1})
    is_error, message = call(
        server,
        "create_task",
        {"case_number": cases[0]["case_number"], "title": "x", "due_date": "next friday"},
    )
    assert is_error and "YYYY-MM-DD" in message


def test_quickbooks_tools(db_path):
    server = create_server(db_path, qb_client_factory=FakeQuickBooks)
    assert call(server, "list_qb_customers", {"limit": 5})[1][0]["id"] == "1"
    assert call(server, "list_qb_invoices", {})[1][0]["doc_number"] == "1037"


def test_quickbooks_not_connected_is_a_clear_tool_error(db_path):
    server = create_server(
        db_path, qb_client_factory=lambda: FakeQuickBooks(ReauthorizationRequired("no tokens"))
    )
    is_error, message = call(server, "list_qb_customers")
    assert is_error and "not connected" in message


def test_quickbooks_api_error_is_reported(db_path):
    server = create_server(
        db_path, qb_client_factory=lambda: FakeQuickBooks(QuickBooksError("HTTP 500", 500))
    )
    is_error, message = call(server, "list_qb_invoices")
    assert is_error and "500" in message


def test_case_tools_work_without_quickbooks(db_path):
    def broken_factory():
        raise AssertionError("QuickBooks must not be built for case tools")

    server = create_server(db_path, qb_client_factory=broken_factory)
    assert call(server, "get_upcoming_deadlines")[0] is False
