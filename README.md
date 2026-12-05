# PI Firm Integration Toolkit

Integration toolkit for a personal injury law firm, built as a portfolio project:

- **QuickBooks Online** integration with a hand-built OAuth 2.0 flow (Intuit sandbox), including automatic access-token refresh.
- **MCP server** (FastMCP) exposing case-management and QuickBooks tools to Claude.
- **Intake webhook** (FastAPI) with signature verification, idempotency, retries with backoff, structured logging and Slack alerts.
- **Claude skill** (`intake-triage`) that triages a new lead using the MCP tools.

All case data is fictional. No real client data or credentials are used.

> 🚧 Work in progress — sections below will be filled in as each component is built.

## Quick start

Requires [uv](https://docs.astral.sh/uv/) (it installs the right Python version automatically).

```bash
uv sync          # create .venv and install dependencies
uv run pytest    # run tests
uv run ruff check .
```
