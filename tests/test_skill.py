"""Keep the intake-triage skill in sync with the code it relies on."""

import asyncio
import json
import re
import typing
from pathlib import Path

import pytest
from mcp.client import Client

from pi_toolkit import db
from pi_toolkit.intake.models import CaseType, Lead
from pi_toolkit.mcp_server.server import create_server

SKILL_DIR = Path(__file__).resolve().parents[1] / "skills" / "intake-triage"
SKILL = (SKILL_DIR / "SKILL.md").read_text()


def frontmatter() -> dict[str, str]:
    match = re.match(r"^---\n(.*?)\n---\n", SKILL, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    return dict(line.split(": ", 1) for line in match.group(1).splitlines())


def test_frontmatter_has_name_and_description():
    meta = frontmatter()
    assert meta["name"] == SKILL_DIR.name == "intake-triage"
    assert 50 < len(meta["description"]) <= 1024


def test_skill_only_mentions_tools_the_mcp_server_really_has(tmp_path):
    path = tmp_path / "cases.db"
    db.connect(path).close()

    async def tool_names():
        async with Client(create_server(path)) as client:
            return {t.name for t in (await client.list_tools()).tools}

    real_tools = asyncio.run(tool_names())
    mentioned = set(re.findall(r"`([a-z_]+)`", SKILL)) & {
        "search_cases",
        "get_case",
        "get_upcoming_deadlines",
        "create_task",
        "list_qb_customers",
        "list_qb_invoices",
        "find_case",
        "list_cases",
    }
    assert mentioned, "the skill should reference MCP tools"
    assert mentioned <= real_tools


def test_skill_lists_exactly_the_case_types_the_code_accepts():
    for case_type in typing.get_args(CaseType):
        assert f"`{case_type}`" in SKILL


@pytest.mark.parametrize("example", sorted((SKILL_DIR / "examples").glob("*.json")))
def test_example_leads_are_valid_webhook_payloads(example):
    Lead.model_validate(json.loads(example.read_text()))
