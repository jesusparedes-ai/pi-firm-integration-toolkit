"""Intake webhook tests: signature, validation and idempotency."""

import json
import sqlite3
import threading
import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from pi_toolkit import db
from pi_toolkit.intake.app import create_app
from pi_toolkit.intake.models import Lead
from pi_toolkit.intake.service import create_case_from_lead
from pi_toolkit.intake.signature import InvalidSignature, compute_signature, verify_signature

SECRET = "test-secret-" + "x" * 32


def lead_payload(**overrides) -> dict:
    payload = {
        "lead_id": "LD-1001",
        "first_name": "Carmen",
        "last_name": "Delgado",
        "email": "carmen.delgado@example.com",
        "phone": "(213) 555-0142",
        "case_type": "auto_accident",
        "incident_date": "2026-11-20",
        "description": "Rear-ended at a red light.",
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "cases.db"
    db.connect(path).close()
    return path


@pytest.fixture
def client(db_path):
    return TestClient(create_app(db_path, SECRET))


def post_lead(client, payload, secret=SECRET, timestamp=None):
    body = json.dumps(payload).encode()
    timestamp = timestamp or str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Timestamp": timestamp,
        "X-Signature": compute_signature(secret, timestamp, body),
    }
    return client.post("/webhooks/intake", content=body, headers=headers)


def count_cases(db_path) -> int:
    conn = db.connect(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    finally:
        conn.close()


# --- Signature -------------------------------------------------------------------------


def test_signature_roundtrip():
    body, ts = b'{"a": 1}', str(int(time.time()))
    verify_signature(SECRET, ts, compute_signature(SECRET, ts, body), body)


def test_tampered_body_is_rejected():
    ts = str(int(time.time()))
    signature = compute_signature(SECRET, ts, b'{"amount": 1}')
    with pytest.raises(InvalidSignature, match="mismatch"):
        verify_signature(SECRET, ts, signature, b'{"amount": 1000}')


def test_old_timestamp_is_rejected_as_replay():
    ts = str(int(time.time()) - 600)
    body = b"{}"
    with pytest.raises(InvalidSignature, match="replay"):
        verify_signature(SECRET, ts, compute_signature(SECRET, ts, body), body)


def test_wrong_secret_returns_401_and_creates_nothing(client, db_path):
    response = post_lead(client, lead_payload(), secret="attacker-secret-" + "y" * 32)
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid signature"}  # no hint about why
    assert count_cases(db_path) == 0


def test_missing_headers_return_401(client):
    response = client.post("/webhooks/intake", json=lead_payload())
    assert response.status_code == 401


# --- Validation ------------------------------------------------------------------------


def test_valid_lead_creates_case_with_sol_deadline_and_task(client, db_path):
    response = post_lead(client, lead_payload())

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "created"

    conn = db.connect(db_path)
    case = db.get_case(conn, body["case_number"])
    conn.close()
    assert case["client_name"] == "Carmen Delgado"
    assert case["stage"] == "intake"
    assert case["sol_deadline"] == "2028-11-20"  # auto accident: 2 years in California
    assert case["deadlines"][0]["kind"] == "sol"
    assert case["tasks"][0]["title"] == "Initial client call"


@pytest.mark.parametrize(
    "overrides",
    [
        {"email": "not-an-email"},
        {"case_type": "alien_abduction"},
        {"incident_date": (date.today() + timedelta(days=3)).isoformat()},
        {"first_name": ""},
    ],
)
def test_invalid_leads_return_422_without_echoing_personal_data(client, db_path, overrides):
    response = post_lead(client, lead_payload(**overrides))
    assert response.status_code == 422
    assert "carmen.delgado" not in response.text
    assert count_cases(db_path) == 0


def test_unknown_fields_are_ignored(client):
    response = post_lead(client, lead_payload(utm_campaign="fall-2026"))
    assert response.status_code == 201


# --- Idempotency -----------------------------------------------------------------------


def test_same_lead_twice_creates_one_case(client, db_path):
    first = post_lead(client, lead_payload())
    second = post_lead(client, lead_payload())

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json() == {"status": "duplicate", "case_number": first.json()["case_number"]}
    assert count_cases(db_path) == 1


def test_different_leads_create_different_cases(client, db_path):
    post_lead(client, lead_payload(lead_id="LD-1"))
    post_lead(client, lead_payload(lead_id="LD-2"))
    assert count_cases(db_path) == 2


def test_concurrent_duplicates_create_one_case(db_path):
    """Both requests pass the 'already seen?' check at the same time; the UNIQUE
    constraint must still let only one of them create the case."""
    lead = Lead(**lead_payload())
    results, barrier = [], threading.Barrier(5)

    def worker():
        conn = sqlite3.connect(db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        barrier.wait()
        results.append(create_case_from_lead(conn, lead))
        conn.close()

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(r.created for r in results) == 1
    assert len({r.case_number for r in results}) == 1
    assert count_cases(db_path) == 1


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
