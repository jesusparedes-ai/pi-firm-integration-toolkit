# PI Firm Integration Toolkit

[![CI](https://github.com/jesusparedes-ai/pi-firm-integration-toolkit/actions/workflows/ci.yml/badge.svg)](https://github.com/jesusparedes-ai/pi-firm-integration-toolkit/actions/workflows/ci.yml)

Integration toolkit for a personal injury (PI) law firm, built as a portfolio project. It connects a lead intake webhook, a case database, **QuickBooks Online** and **Claude** into one workflow, with the reliability features a production integration needs: OAuth 2.0 with automatic token refresh, signed and idempotent webhooks, retries with backoff, structured logging and Slack alerts.

Companion project: [PI Deadline Digest](https://github.com/jesusparedes-ai/pi-deadline-digest) (TypeScript: Claude API summaries delivered through Microsoft 365).

> **All data is fictional.** No real client data or credentials are used. QuickBooks runs against an Intuit **sandbox** company. Statute-of-limitations rules are simplified examples, **not legal advice**.

## What's inside

| Component | What it does |
|---|---|
| **QuickBooks Online integration** | Hand-built OAuth 2.0 authorization code flow (Intuit), token storage and automatic refresh, customer and invoice API client. |
| **MCP server** | Six tools for Claude (`search_cases`, `get_case`, `get_upcoming_deadlines`, `create_task`, `list_qb_customers`, `list_qb_invoices`) over a SQLite database of 30 fictional PI cases. Works in Claude Desktop and Claude Code. |
| **Intake webhook** | FastAPI endpoint that receives new leads: HMAC signature check, Pydantic validation, idempotent case creation, QuickBooks customer creation with retries, JSON logs and Slack alerts. |
| **`intake-triage` Claude skill** | Teaches Claude how the intake team triages a lead: duplicate check, case type, California SOL estimate (including 6-month government claims), priority, questions for the call and proposed tasks. |

## Architecture

```mermaid
flowchart LR
    form["Lead form / Lead Docket"] -- "signed POST" --> webhook["Intake webhook<br/>(FastAPI)"]
    webhook --> db[("SQLite<br/>cases, deadlines, tasks")]
    webhook -- "retry + backoff" --> qbo["QuickBooks Online<br/>(sandbox)"]
    webhook -. "on failure" .-> slack["Slack<br/>#intake-alerts"]

    claude["Claude Desktop / Claude Code<br/>+ intake-triage skill"] <-- "MCP over stdio" --> mcp["MCP server"]
    mcp --> db
    mcp --> qbo

    oauth["OAuth 2.0 TokenManager<br/>(auto refresh)"] -.-> qbo
```

The webhook and the MCP server are thin adapters over the same core modules (`db.py`, `quickbooks/`), so business logic lives in one place. Claude never sees QuickBooks credentials: tokens stay inside the server process and only trimmed results are returned to the model.

### A failure, end to end

1. A lead arrives while QuickBooks is unavailable (or its tokens were revoked).
2. The case, its SOL deadline and an "Initial client call" task are saved anyway: **the lead is never lost**.
3. QuickBooks calls are retried with exponential backoff. If they still fail, the response says `"quickbooks": "pending"`.
4. Slack gets an alert with the case number, the error and how to fix it (no client personal data).
5. Once fixed, resending the same lead is safe: it's recognized as a duplicate and the QuickBooks customer is created.

## Quick start

**Requirements:** [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for you), an [Intuit developer](https://developer.intuit.com) account with a sandbox company, and optionally a Slack workspace with an incoming webhook.

```bash
git clone https://github.com/jesusparedes-ai/pi-firm-integration-toolkit.git
cd pi-firm-integration-toolkit
uv sync
cp .env.example .env        # then fill in the values (see comments in the file)
uv run pytest               # 102 tests, no network needed
```

### 1. Case database

```bash
uv run python scripts/seed_db.py     # 30 fictional cases, dates relative to today
```

### 2. Connect QuickBooks (once)

In your Intuit app, add the redirect URI `http://localhost:8765/callback` (Development keys), then:

```bash
uv run python scripts/qb_authorize.py    # opens the browser, saves tokens to data/
uv run python scripts/qb_demo.py         # lists sandbox customers and invoices
```

### 3. Intake webhook

```bash
uv run pi-intake                                              # http://127.0.0.1:8000
uv run python scripts/send_test_lead.py --lead-id LD-1001     # 201 created
uv run python scripts/send_test_lead.py --lead-id LD-1001     # 200 duplicate
uv run python scripts/send_test_lead.py --bad-signature       # 401
uv run python scripts/send_test_lead.py --file skills/intake-triage/examples/urgent-government-bus.json
```

### 4. MCP server

**Claude Code** (from the repo folder):

```bash
claude mcp add pi-firm -- uv --directory "$(pwd)" run pi-mcp
```

**Claude Desktop:** add this to `~/Library/Application Support/Claude/claude_desktop_config.json` (use the full path to `uv`, from `which uv`, because desktop apps don't inherit your shell's PATH), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "pi-firm": {
      "command": "/Users/you/.local/bin/uv",
      "args": ["--directory", "/path/to/pi-firm-integration-toolkit", "run", "pi-mcp"]
    }
  }
}
```

Try: *"Which deadlines are due in the next 14 days? Statutes of limitations first."*

### 5. The skill

`skills/intake-triage/` is symlinked into `.claude/skills/`, so Claude Code picks it up automatically in this repo. Try: *"Triage case PI-2026-0034"*, or paste one of the example leads.

## Project structure

```
src/pi_toolkit/
├── config.py            # settings from .env, fail fast on missing values
├── db.py                # SQLite schema and queries (parameterized SQL)
├── sol.py               # simplified California statute of limitations
├── seed.py              # fictional cases
├── retry.py             # exponential backoff with jitter, transient errors only
├── logging_setup.py     # JSON logs to stderr
├── alerts.py            # Slack alerts
├── quickbooks/          # oauth.py, token_store.py, client.py
├── mcp_server/          # server.py (6 tools)
└── intake/              # app.py (FastAPI), models.py, signature.py, service.py
scripts/                 # qb_authorize, qb_demo, seed_db, send_test_lead
skills/intake-triage/    # SKILL.md + example leads
tests/                   # 102 tests
```

## Design decisions

**OAuth 2.0 (QuickBooks)**
- Random `state` checked with a constant-time comparison: protects the callback against CSRF.
- Least-privilege scope (`com.intuit.quickbooks.accounting` only).
- The access token is refreshed 60 seconds before it expires, and every rotated refresh token is saved immediately. A revoked or expired refresh token raises `ReauthorizationRequired`, which is never retried (retrying can't fix it) and triggers an alert.
- Tokens are written atomically (temp file + `os.replace`) with `0600` permissions.

**MCP server**
- Tool descriptions, enums and a case-number pattern in the JSON schema are written for the model: that's how Claude picks the right tool with the right arguments.
- Errors are returned as tool errors with actionable messages ("use `search_cases` first"), so Claude can correct itself.
- stdio transport: stdout is the protocol channel, so all logging goes to stderr.
- The QuickBooks client is created lazily: case tools keep working if QuickBooks isn't connected.

**Intake webhook**
- The HMAC-SHA256 signature covers the timestamp and the **raw** body, and is checked before parsing. Requests older than 5 minutes are rejected (replay protection).
- Idempotency has two layers: a fast lookup by `lead_id`, plus a `UNIQUE` constraint that resolves concurrent duplicates (tested with 5 parallel requests).
- The case is saved first and QuickBooks second: a QuickBooks outage never loses a lead.
- Retries only on transient errors (429, 5xx, network), with exponential backoff and jitter, about 3.5 s total to stay within the sender's timeout.
- QuickBooks `DisplayName` is `"<client> (<case number>)"`: it is unique, and a "duplicate name" response links the existing customer, which covers a create that succeeded but whose response was lost.
- Validation errors never echo the submitted personal data.

**Observability**
- One JSON object per log line, with fields such as `case_number` and `quickbooks`, ready for Datadog, Azure Monitor or `jq`.
- Alerts never break the request they report on, never log the Slack webhook URL, and contain identifiers, not client names, emails or injury details.

**Skill vs. code**
- Judgment (reading a free-text description, priority rules the intake manager can edit) lives in the skill. Guarantees (validation, idempotency, no destructive tools) live in code. A skill is guidance, not enforcement.
- Tests keep the skill in sync with the MCP tool names and case types.

## Testing and CI

- **102 tests** with pytest. QuickBooks, Intuit's token endpoint and Slack are simulated (`httpx.MockTransport`, fakes), so tests never touch the network or real credentials. An autouse fixture makes posting to the real Slack channel impossible from tests.
- The MCP tests go through a real MCP client (in memory), so they exercise tool discovery, schemas and error reporting the way Claude sees them.
- **GitHub Actions** runs `ruff check`, `ruff format --check` and the test suite on Python 3.11 and 3.12 on every push. `uv sync --locked` fails the build if `uv.lock` is out of date.

## Known limitations and next steps

These are deliberate scope decisions for a portfolio project, and what I would change for production:

- **Token storage:** a local JSON file. In production: a secrets manager (e.g. Azure Key Vault) or a database, plus a **lock around token refresh**, so two instances don't refresh at the same time and invalidate each other's refresh token.
- **QuickBooks inside the request:** the webhook calls QuickBooks synchronously (retries take up to about 3.5 s). In production: save the case, enqueue the sync (queue or outbox table) and answer immediately.
- **Pending syncs** are recovered when the sender resends the lead. Next step: a scheduled reconciliation job for cases with no QuickBooks customer.
- **Refresh token expiry** (about 100 days) is only detected when it fails. Next step: alert some days before it expires.
- **Government claim deadlines:** the webhook stores the general 2-year SOL because the government-entity fact is only in the free-text description. The skill detects it, but the MCP server has no `add_deadline` or `update_task` tool to record it. Those two tools are the next addition.
- **QuickBooks search:** there's no tool to search customers by name, so Claude has to list them.
- **MCP transport:** stdio means one local user. For the whole firm: Streamable HTTP behind OAuth.
- **SQLite** for simplicity; Postgres in production.
- **Alerts** have no deduplication or rate limiting yet.
- **SOL rules** are simplified California examples. A real system needs attorney-reviewed rules (discovery rule, tolling, minors).

## Built with

Python 3.12 · uv · FastAPI · Pydantic · httpx · official MCP Python SDK · SQLite · pytest · ruff · GitHub Actions. Developed with Claude Code as a pair programmer.
