"""Small QuickBooks Online API client: customers and invoices.

Every request goes through TokenManager, so callers never deal with token expiry.
If QuickBooks still answers 401 (token revoked or expired early), we refresh once and
retry once. Never more: a second 401 means something is really wrong.
"""

from __future__ import annotations

import httpx

from pi_toolkit.config import QuickBooksSettings, load_quickbooks_settings
from pi_toolkit.quickbooks.oauth import TokenManager
from pi_toolkit.quickbooks.token_store import TokenStore

MINOR_VERSION = "75"  # QuickBooks API minor version (controls which fields are returned)
DUPLICATE_NAME_ERROR_CODE = "6240"


class QuickBooksError(RuntimeError):
    def __init__(self, message: str, status_code: int, code: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class DuplicateCustomerError(QuickBooksError):
    """A customer with that DisplayName already exists (DisplayName must be unique)."""


def _escape(value: str) -> str:
    # QuickBooks query language uses single quotes; escape them to avoid broken queries.
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _customer_summary(c: dict) -> dict:
    return {
        "id": c.get("Id"),
        "display_name": c.get("DisplayName"),
        "email": (c.get("PrimaryEmailAddr") or {}).get("Address"),
        "phone": (c.get("PrimaryPhone") or {}).get("FreeFormNumber"),
        "balance": c.get("Balance"),
    }


def _invoice_summary(i: dict) -> dict:
    return {
        "id": i.get("Id"),
        "doc_number": i.get("DocNumber"),
        "customer": (i.get("CustomerRef") or {}).get("name"),
        "total": i.get("TotalAmt"),
        "balance": i.get("Balance"),
        "txn_date": i.get("TxnDate"),
        "due_date": i.get("DueDate"),
    }


class QuickBooksClient:
    def __init__(self, settings: QuickBooksSettings, tokens: TokenManager, http: httpx.Client):
        self.settings = settings
        self.tokens = tokens
        self.http = http

    # --- low level ---------------------------------------------------------------

    def _send(self, method: str, path: str, access_token: str, realm_id: str, **kwargs):
        url = f"{self.settings.api_base_url}/v3/company/{realm_id}/{path}"
        params = {"minorversion": MINOR_VERSION, **kwargs.pop("params", {})}
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        return self.http.request(method, url, params=params, headers=headers, timeout=30, **kwargs)

    def _request(self, method: str, path: str, **kwargs) -> dict:
        tokens = self.tokens.get_tokens()
        response = self._send(method, path, tokens.access_token, tokens.realm_id, **kwargs)
        if response.status_code == 401:
            tokens = self.tokens.get_tokens(force_refresh=True)
            response = self._send(method, path, tokens.access_token, tokens.realm_id, **kwargs)
        if response.status_code >= 400:
            raise self._error_from(response)
        return response.json()

    @staticmethod
    def _error_from(response: httpx.Response) -> QuickBooksError:
        message, code = f"QuickBooks API returned HTTP {response.status_code}", None
        try:
            body = response.json()
            fault = body.get("Fault") or body.get("fault") or {}
            error = (fault.get("Error") or fault.get("error") or [{}])[0]
            code = error.get("code")
            message = f"{message}: {error.get('Message')} - {error.get('Detail')}"
        except (ValueError, AttributeError, IndexError):
            pass
        if code == DUPLICATE_NAME_ERROR_CODE:
            return DuplicateCustomerError(message, response.status_code, code)
        return QuickBooksError(message, response.status_code, code)

    def query(self, statement: str) -> dict:
        return self._request("GET", "query", params={"query": statement}).get("QueryResponse", {})

    # --- public API --------------------------------------------------------------

    def list_customers(self, limit: int = 20) -> list[dict]:
        result = self.query(f"SELECT * FROM Customer MAXRESULTS {int(limit)}")
        return [_customer_summary(c) for c in result.get("Customer", [])]

    def list_invoices(self, limit: int = 20) -> list[dict]:
        result = self.query(f"SELECT * FROM Invoice ORDERBY TxnDate DESC MAXRESULTS {int(limit)}")
        return [_invoice_summary(i) for i in result.get("Invoice", [])]

    def find_customer_by_name(self, display_name: str) -> dict | None:
        result = self.query(f"SELECT * FROM Customer WHERE DisplayName = '{_escape(display_name)}'")
        customers = result.get("Customer", [])
        return _customer_summary(customers[0]) if customers else None

    def create_customer(
        self, display_name: str, email: str | None = None, phone: str | None = None
    ) -> dict:
        payload: dict = {"DisplayName": display_name}
        if email:
            payload["PrimaryEmailAddr"] = {"Address": email}
        if phone:
            payload["PrimaryPhone"] = {"FreeFormNumber": phone}
        return _customer_summary(self._request("POST", "customer", json=payload)["Customer"])


def build_client(http: httpx.Client | None = None) -> QuickBooksClient:
    """Wire settings + token storage + token manager from the environment."""
    settings = load_quickbooks_settings()
    http = http or httpx.Client()
    manager = TokenManager(settings, TokenStore(settings.token_path), http)
    return QuickBooksClient(settings, manager, http)
