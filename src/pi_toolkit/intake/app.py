"""FastAPI app receiving new leads: POST /webhooks/intake.

Order matters: verify the signature on the raw body FIRST (cheap, rejects strangers),
then validate the JSON, then do the work.

Status codes tell the sender what to do:
  201 created / 200 duplicate -> done, don't resend
  401 bad signature / 422 invalid data -> resending the same thing won't help
  5xx -> our problem; the sender should retry later (safe, because we're idempotent)
"""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from pi_toolkit import db
from pi_toolkit.intake.models import Lead
from pi_toolkit.intake.service import IntakeResult, create_case_from_lead
from pi_toolkit.intake.signature import InvalidSignature, verify_signature

logger = logging.getLogger("pi_toolkit.intake")


def create_app(db_path: Path, secret: str) -> FastAPI:
    app = FastAPI(title="PI intake webhook")

    def process(lead: Lead) -> IntakeResult:
        with closing(db.connect(db_path)) as conn:
            return create_case_from_lead(conn, lead)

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
            logger.warning("Rejected webhook: %s", e)
            # Don't tell the caller which check failed.
            raise HTTPException(status_code=401, detail="Invalid signature") from e

        try:
            lead = Lead.model_validate_json(body)
        except ValidationError as e:
            # include_input=False: never echo or log the submitted personal data.
            errors = e.errors(include_url=False, include_input=False, include_context=False)
            return JSONResponse(status_code=422, content={"detail": errors})

        # SQLite calls are blocking: run them in a thread so the server stays responsive.
        result = await run_in_threadpool(process, lead)
        status = "created" if result.created else "duplicate"
        logger.info("Lead %s -> case %s (%s)", lead.lead_id, result.case_number, status)
        return JSONResponse(
            status_code=201 if result.created else 200,
            content={"status": status, "case_number": result.case_number},
        )

    return app


def main() -> None:
    import uvicorn

    from pi_toolkit.config import database_path, webhook_secret

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    uvicorn.run(create_app(database_path(), webhook_secret()), host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
