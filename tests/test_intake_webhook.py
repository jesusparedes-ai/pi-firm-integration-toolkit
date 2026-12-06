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
from pi_toolkit.quickbooks.client import DuplicateCustomerError, QuickBooksError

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


class FakeQuickBooks:
    """In-memory QuickBooks. `failures` are raised (in order) before calls succeed."""

    def __init__(self, failures=()):
        self.failures = list(failures)
        self.customers: dict[str, dict] = {}
        self.create_calls = 0

    def create_customer(self, display_name, email=None, phone=None):
        self.create_calls += 1
        if self.failures:
            raise self.failures.pop(0)
        if display_name in self.customers:
            raise DuplicateCustomerError("Duplicate Name Exists Error", 400, "6240")
        customer = {"id": str(100 + len(self.customers)), "display_name": display_name}
        self.customers[display_name] = customer
        return customer

    def find_customer_by_name(self, display_name):
        return self.customers.get(display_name)


class FakeAlerter:
    def __init__(self):
        self.alerts: list[dict] = []

    def send(self, title, details, action=None):
        self.alerts.append({"title": title, "details": details, "action": action})
        return True


@pytest.fixture
def alerter():
    return FakeAlerter()


@pytest.fixture
def fake_qb():
    return FakeQuickBooks()


@pytest.fixture
def client(db_path, fake_qb, alerter):
    app = create_app(
        db_path, SECRET, qb_client_factory=lambda: fake_qb, sleep=no_wait, alerter=alerter
    )
    return TestClient(app)


def no_wait(seconds):
    pass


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
    assert second.json()["status"] == "duplicate"
    assert second.json()["case_number"] == first.json()["case_number"]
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


# --- QuickBooks sync -------------------------------------------------------------------


def qb_id_of(db_path, case_number):
    conn = db.connect(db_path)
    try:
        return db.get_case(conn, case_number)["qb_customer_id"]
    finally:
        conn.close()


def test_new_lead_creates_quickbooks_customer_named_after_case(client, db_path, fake_qb):
    body = post_lead(client, lead_payload()).json()

    assert body["quickbooks"] == "synced"
    expected_name = f"Carmen Delgado ({body['case_number']})"
    assert expected_name in fake_qb.customers
    assert qb_id_of(db_path, body["case_number"]) == fake_qb.customers[expected_name]["id"]


def test_duplicate_lead_does_not_create_a_second_customer(client, fake_qb):
    post_lead(client, lead_payload())
    post_lead(client, lead_payload())
    assert fake_qb.create_calls == 1
    assert len(fake_qb.customers) == 1


def test_transient_quickbooks_errors_are_retried(db_path):
    fake = FakeQuickBooks(failures=[QuickBooksError("503", 503), QuickBooksError("503", 503)])
    waits = []
    client = TestClient(
        create_app(db_path, SECRET, qb_client_factory=lambda: fake, sleep=waits.append)
    )

    body = post_lead(client, lead_payload()).json()

    assert body["quickbooks"] == "synced"
    assert fake.create_calls == 3
    assert len(waits) == 2


def test_quickbooks_down_keeps_the_case_and_marks_pending(db_path):
    fake = FakeQuickBooks(failures=[QuickBooksError("503", 503)] * 10)
    client = TestClient(create_app(db_path, SECRET, qb_client_factory=lambda: fake, sleep=no_wait))

    response = post_lead(client, lead_payload())

    assert response.status_code == 201  # the lead is safe
    assert response.json()["quickbooks"] == "pending"
    assert fake.create_calls == 4  # gave up after 4 attempts
    assert qb_id_of(db_path, response.json()["case_number"]) is None


def test_resending_a_pending_lead_retries_quickbooks(db_path):
    fake = FakeQuickBooks(failures=[QuickBooksError("503", 503)] * 4)
    client = TestClient(create_app(db_path, SECRET, qb_client_factory=lambda: fake, sleep=no_wait))

    first = post_lead(client, lead_payload()).json()
    second = post_lead(client, lead_payload()).json()  # QuickBooks is back

    assert first["quickbooks"] == "pending"
    assert second == {**first, "status": "duplicate", "quickbooks": "synced"}


def test_validation_errors_from_quickbooks_are_not_retried(db_path):
    fake = FakeQuickBooks(failures=[QuickBooksError("400 bad request", 400)])
    client = TestClient(create_app(db_path, SECRET, qb_client_factory=lambda: fake, sleep=no_wait))

    assert post_lead(client, lead_payload()).json()["quickbooks"] == "pending"
    assert fake.create_calls == 1


def test_customer_created_but_id_not_saved_is_linked_not_duplicated(db_path, fake_qb):
    """A previous attempt created the customer in QuickBooks but crashed before saving
    its id. The next attempt gets 'duplicate name' and must link the existing one."""
    client = TestClient(
        create_app(db_path, SECRET, qb_client_factory=lambda: fake_qb, sleep=no_wait)
    )
    case_number = post_lead(client, lead_payload()).json()["case_number"]
    conn = db.connect(db_path)
    with conn:
        conn.execute("UPDATE cases SET qb_customer_id = NULL")  # simulate the crash
    conn.close()

    again = post_lead(client, lead_payload()).json()

    assert again["quickbooks"] == "synced"
    assert len(fake_qb.customers) == 1
    assert qb_id_of(db_path, case_number) == "100"


def test_quickbooks_not_configured_keeps_the_case(db_path):
    def no_tokens():
        from pi_toolkit.quickbooks.oauth import ReauthorizationRequired

        raise ReauthorizationRequired("no tokens")

    client = TestClient(create_app(db_path, SECRET, qb_client_factory=no_tokens, sleep=no_wait))
    response = post_lead(client, lead_payload())
    assert response.status_code == 201
    assert response.json()["quickbooks"] == "pending"


# --- Alerts ----------------------------------------------------------------------------


def test_quickbooks_down_sends_alert_without_personal_data(db_path, alerter):
    fake = FakeQuickBooks(failures=[QuickBooksError("HTTP 503", 503)] * 10)
    app = create_app(
        db_path, SECRET, qb_client_factory=lambda: fake, sleep=no_wait, alerter=alerter
    )

    body = post_lead(TestClient(app), lead_payload()).json()

    [alert] = alerter.alerts
    assert alert["details"]["case"] == body["case_number"]
    assert "503" in alert["details"]["error"]
    text = json.dumps(alert)
    assert "Carmen" not in text and "carmen.delgado" not in text  # no client PII in Slack


def test_reauthorization_alert_says_how_to_fix_it(db_path, alerter):
    def no_tokens():
        from pi_toolkit.quickbooks.oauth import ReauthorizationRequired

        raise ReauthorizationRequired("Refresh token expired")

    app = create_app(db_path, SECRET, qb_client_factory=no_tokens, sleep=no_wait, alerter=alerter)
    post_lead(TestClient(app), lead_payload())

    assert "qb_authorize" in alerter.alerts[0]["action"]


def test_successful_lead_sends_no_alert(client, alerter):
    post_lead(client, lead_payload())
    assert alerter.alerts == []


def test_unexpected_bug_returns_500_and_alerts(db_path, alerter):
    def buggy_factory():
        raise ZeroDivisionError("a real bug")

    app = create_app(db_path, SECRET, qb_client_factory=buggy_factory, alerter=alerter)
    response = post_lead(TestClient(app, raise_server_exceptions=False), lead_payload())

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal error"}  # no internals leaked
    assert alerter.alerts[0]["details"]["error"] == "ZeroDivisionError"
