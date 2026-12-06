"""Send a signed, fictional lead to the local intake webhook.

uv run python scripts/send_test_lead.py                     # new random lead
uv run python scripts/send_test_lead.py --lead-id LD-1001   # send it twice: duplicate
uv run python scripts/send_test_lead.py --bad-signature     # expect 401
uv run python scripts/send_test_lead.py --invalid           # expect 422
"""

from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path

import httpx

from pi_toolkit.config import webhook_secret
from pi_toolkit.intake.signature import compute_signature

URL = "http://127.0.0.1:8000/webhooks/intake"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lead-id", default=f"LD-{uuid.uuid4().hex[:8]}")
    parser.add_argument("--bad-signature", action="store_true")
    parser.add_argument("--invalid", action="store_true", help="send a lead without email")
    parser.add_argument("--file", type=Path, help="send this lead JSON file instead")
    args = parser.parse_args()

    lead = {
        "lead_id": args.lead_id,
        "first_name": "Carmen",
        "last_name": "Delgado",
        "email": "carmen.delgado@example.com",
        "phone": "(213) 555-0142",
        "case_type": "auto_accident",
        "incident_date": "2026-11-20",
        "description": "Rear-ended at a red light on Wilshire Blvd. Neck pain, urgent care.",
        "source": "website",
    }
    if args.file:
        lead = json.loads(args.file.read_text())
        args.lead_id = lead["lead_id"]
    if args.invalid:
        del lead["email"]

    body = json.dumps(lead).encode()
    timestamp = str(int(time.time()))
    secret = "wrong-secret-" + "x" * 32 if args.bad_signature else webhook_secret()
    headers = {
        "Content-Type": "application/json",
        "X-Timestamp": timestamp,
        "X-Signature": compute_signature(secret, timestamp, body),
    }
    try:
        response = httpx.post(URL, content=body, headers=headers, timeout=60)
    except httpx.ConnectError:
        raise SystemExit(f"No server at {URL}. Start it first with: uv run pi-intake") from None
    print(f"lead_id={args.lead_id} -> HTTP {response.status_code}")
    print(json.dumps(response.json(), indent=2))


if __name__ == "__main__":
    main()
