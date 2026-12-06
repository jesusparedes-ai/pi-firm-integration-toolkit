"""FastAPI app receiving new leads: POST /webhooks/intake.

Order matters: verify the signature on the raw body FIRST (cheap, rejects strangers),
then validate the JSON, then do the work.

Status codes tell the sender what to do:
  201 created / 200 duplicate -> done, don't resend
      ("quickbooks": "pending" means the case is saved but QuickBooks failed)
  401 bad signature / 422 invalid data -> resending the same thing won't help
  5xx -> our problem; the sender should retry later (safe, because we're idempotent)
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from pi_toolkit import db
from pi_toolkit.alerts import Alerter
from pi_toolkit.config import ConfigError
from pi_toolkit.intake.models import Lead
from pi_toolkit.intake.service import (
    IntakeResult,
    create_case_from_lead,
    sync_customer_to_quickbooks,
)
from pi_toolkit.intake.signature import InvalidSignature, verify_signature
from pi_toolkit.quickbooks.client import QuickBooksClient, QuickBooksError, build_client
from pi_toolkit.quickbooks.oauth import OAuthError, ReauthorizationRequired

# Failures we expect from an external system. Anything else is a bug and should surface.
QUICKBOOKS_FAILURES = (QuickBooksError, OAuthError, httpx.HTTPError, ConfigError)

logger = logging.getLogger("pi_toolkit.intake")


def create_app(
    db_path: Path,
    secret: str,
    qb_client_factory: Callable[[], QuickBooksClient] = build_client,
    sleep: Callable[[float], None] | None = None,
    alerter: Alerter | None = None,
) -> FastAPI:
    app = FastAPI(title="PI intake webhook")
    alerter = alerter or Alerter.from_env()
    qb_client: QuickBooksClient | None = None

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # A real bug. Log it with the stack trace, alert a human, and answer 500 so the
        # sender retries later (safe: processing is idempotent).
        logger.exception("Unhandled error in %s", request.url.path)
        alerter.send(
            "Intake webhook error",
            {"path": request.url.path, "error": type(exc).__name__},
            action="Check the logs. The sender will retry; leads are idempotent.",
        )
        return JSONResponse(status_code=500, content={"detail": "Internal error"})

    def sync_quickbooks(conn, case_number: str) -> str:
        nonlocal qb_client
        try:
            if qb_client is None:
                qb_client = qb_client_factory()
            sync_customer_to_quickbooks(conn, case_number, qb_client, sleep=sleep)
            return "synced"
        except QUICKBOOKS_FAILURES as e:
            # The case is already saved, so the lead is safe. QuickBooks stays pending:
            # resending the same lead retries it.
            logger.error(
                "QuickBooks sync failed",
                extra={"case_number": case_number, "error": f"{type(e).__name__}: {e}"},
            )
            if isinstance(e, ReauthorizationRequired):
                action = "Re-connect QuickBooks: uv run python scripts/qb_authorize.py"
            else:
                action = "The case is saved. Resend the lead or create the customer manually."
            alerter.send(
                "QuickBooks sync failed for a new lead",
                {"case": case_number, "error": f"{type(e).__name__}: {e}"},
                action=action,
            )
            return "pending"

    def process(lead: Lead) -> tuple[IntakeResult, str]:
        with closing(db.connect(db_path)) as conn:
            result = create_case_from_lead(conn, lead)
            return result, sync_quickbooks(conn, result.case_number)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/webhooks/intake")
    async def intake(
        request: Request,
        x_timestamp: str | None = Header(default=None),
        x_signature: str | None = Header(default=None),
    ) -> JSONResponse:
        body = await request.body()

        try:
            verify_signature(secret, x_timestamp, x_signature, body)
        except InvalidSignature as e:
            logger.warning("Rejected webhook", extra={"reason": str(e)})
            # Don't tell the caller which check failed.
            raise HTTPException(status_code=401, detail="Invalid signature") from e

        try:
            lead = Lead.model_validate_json(body)
        except ValidationError as e:
            # include_input=False: never echo or log the submitted personal data.
            errors = e.errors(include_url=False, include_input=False, include_context=False)
            return JSONResponse(status_code=422, content={"detail": errors})

        # SQLite calls are blocking: run them in a thread so the server stays responsive.
        result, qb_status = await run_in_threadpool(process, lead)
        status = "created" if result.created else "duplicate"
        logger.info(
            "Lead processed",
            extra={
                "lead_id": lead.lead_id,
                "case_number": result.case_number,
                "status": status,
                "quickbooks": qb_status,
            },
        )
        return JSONResponse(
            status_code=201 if result.created else 200,
            content={
                "status": status,
                "case_number": result.case_number,
                "quickbooks": qb_status,
            },
        )

    return app


def main() -> None:
    import uvicorn

    from pi_toolkit.config import database_path, webhook_secret
    from pi_toolkit.logging_setup import configure_logging

    secret = webhook_secret()  # also loads .env
    configure_logging()
    # log_config=None: uvicorn uses our JSON handler instead of its own format.
    uvicorn.run(create_app(database_path(), secret), host="127.0.0.1", port=8000, log_config=None)


if __name__ == "__main__":
    main()
