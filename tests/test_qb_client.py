"""Tests for the QuickBooks API client, with both Intuit endpoints simulated."""

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from pi_toolkit.quickbooks.client import (
    DuplicateCustomerError,
    QuickBooksClient,
    QuickBooksError,
)
from pi_toolkit.quickbooks.oauth import TOKEN_URL, TokenManager
from tests.conftest import make_tokens, token_response

API = "https://sandbox-quickbooks.api.intuit.com/v3/company/1234"


class FakeQuickBooks:
    """Simulates the token endpoint and the accounting API.

    `api_responses` are returned in order, one per API call.
    """

    def __init__(self, *api_responses: httpx.Response):
        self.api_responses = list(api_responses)
        self.api_requests: list[httpx.Request] = []
        self.token_requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            self.token_requests.append(request)
            return token_response(access="refreshed-access")
        self.api_requests.append(request)
        return self.api_responses.pop(0)


@pytest.fixture
def make_client(settings, store):
    def _make(fake: FakeQuickBooks, access_expires_in: float = 3000) -> QuickBooksClient:
        store.save(make_tokens(access_expires_in=access_expires_in))
        http = httpx.Client(transport=httpx.MockTransport(fake.handler))
        return QuickBooksClient(settings, TokenManager(settings, store, http), http)

    return _make


def query_of(request: httpx.Request) -> str:
    return parse_qs(urlparse(str(request.url)).query)["query"][0]


CUSTOMER = {
    "Id": "58",
    "DisplayName": "Jane Doe",
    "PrimaryEmailAddr": {"Address": "jane@example.com"},
    "Balance": 0,
}


def test_list_customers_sends_bearer_token_and_maps_fields(make_client):
    fake = FakeQuickBooks(httpx.Response(200, json={"QueryResponse": {"Customer": [CUSTOMER]}}))

    customers = make_client(fake).list_customers(limit=5)

    request = fake.api_requests[0]
    assert str(request.url).startswith(f"{API}/query")
    assert request.headers["Authorization"] == "Bearer old-access"
    assert query_of(request) == "SELECT * FROM Customer MAXRESULTS 5"
    assert "minorversion=75" in str(request.url)
    assert customers == [
        {
            "id": "58",
            "display_name": "Jane Doe",
            "email": "jane@example.com",
            "phone": None,
            "balance": 0,
        }
    ]


def test_empty_query_response_returns_empty_list(make_client):
    fake = FakeQuickBooks(httpx.Response(200, json={"QueryResponse": {}}))
    assert make_client(fake).list_invoices() == []


def test_list_invoices_maps_fields(make_client):
    invoice = {
        "Id": "130",
        "DocNumber": "1037",
        "CustomerRef": {"value": "58", "name": "Jane Doe"},
        "TotalAmt": 362.07,
        "Balance": 362.07,
        "TxnDate": "2026-11-01",
        "DueDate": "2026-12-01",
    }
    fake = FakeQuickBooks(httpx.Response(200, json={"QueryResponse": {"Invoice": [invoice]}}))

    [result] = make_client(fake).list_invoices()

    assert result["doc_number"] == "1037"
    assert result["customer"] == "Jane Doe"
    assert result["total"] == 362.07


def test_expired_token_is_refreshed_before_the_api_call(make_client):
    fake = FakeQuickBooks(httpx.Response(200, json={"QueryResponse": {}}))

    make_client(fake, access_expires_in=-10).list_customers()

    assert len(fake.token_requests) == 1
    assert fake.api_requests[0].headers["Authorization"] == "Bearer refreshed-access"


def test_401_triggers_one_refresh_and_one_retry(make_client):
    fake = FakeQuickBooks(
        httpx.Response(401, json={"fault": {"error": [{"message": "AuthenticationFailed"}]}}),
        httpx.Response(200, json={"QueryResponse": {"Customer": [CUSTOMER]}}),
    )

    customers = make_client(fake).list_customers()

    assert len(fake.token_requests) == 1
    assert len(fake.api_requests) == 2
    assert fake.api_requests[1].headers["Authorization"] == "Bearer refreshed-access"
    assert customers[0]["id"] == "58"


def test_second_401_raises_instead_of_looping(make_client):
    fake = FakeQuickBooks(httpx.Response(401, json={}), httpx.Response(401, json={}))

    with pytest.raises(QuickBooksError) as exc:
        make_client(fake).list_customers()

    assert exc.value.status_code == 401
    assert len(fake.api_requests) == 2


def test_create_customer_posts_expected_payload(make_client):
    fake = FakeQuickBooks(httpx.Response(200, json={"Customer": CUSTOMER}))

    created = make_client(fake).create_customer("Jane Doe", email="jane@example.com")

    request = fake.api_requests[0]
    assert request.method == "POST"
    assert str(request.url).startswith(f"{API}/customer")
    assert json.loads(request.content) == {
        "DisplayName": "Jane Doe",
        "PrimaryEmailAddr": {"Address": "jane@example.com"},
    }
    assert created["id"] == "58"


def test_duplicate_display_name_raises_specific_error(make_client):
    fault = {
        "Fault": {
            "Error": [
                {
                    "Message": "Duplicate Name Exists Error",
                    "Detail": "The name supplied already exists.",
                    "code": "6240",
                }
            ],
            "type": "ValidationFault",
        }
    }
    fake = FakeQuickBooks(httpx.Response(400, json=fault))

    with pytest.raises(DuplicateCustomerError, match="Duplicate Name"):
        make_client(fake).create_customer("Jane Doe")


def test_find_customer_escapes_quotes(make_client):
    fake = FakeQuickBooks(httpx.Response(200, json={"QueryResponse": {}}))

    assert make_client(fake).find_customer_by_name("Dan O'Brien") is None
    assert query_of(fake.api_requests[0]) == (
        "SELECT * FROM Customer WHERE DisplayName = 'Dan O\\'Brien'"
    )
