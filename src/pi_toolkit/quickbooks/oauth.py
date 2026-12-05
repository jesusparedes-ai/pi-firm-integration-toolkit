"""OAuth 2.0 Authorization Code flow for QuickBooks Online (Intuit).

Flow:
  1. build_authorization_url() -> the user approves access in the browser.
  2. Intuit redirects to our redirect_uri with ?code=...&state=...&realmId=...
  3. parse_callback() checks `state` (CSRF protection) and extracts code + realmId.
  4. exchange_code_for_tokens() trades the code for access + refresh tokens.
  5. TokenManager hands out a valid access token, refreshing it automatically.
"""

from __future__ import annotations

import secrets
import time
from urllib.parse import urlencode

import httpx

from pi_toolkit.config import QuickBooksSettings
from pi_toolkit.quickbooks.token_store import TokenSet, TokenStore

AUTHORIZATION_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SCOPE = "com.intuit.quickbooks.accounting"  # least privilege: accounting only


class OAuthError(RuntimeError):
    """The OAuth flow failed."""


class ReauthorizationRequired(OAuthError):
    """No usable refresh token: a human must run the authorization flow again."""


def new_state() -> str:
    """Random, unguessable value tying the callback to the request we started."""
    return secrets.token_urlsafe(32)


def build_authorization_url(settings: QuickBooksSettings, state: str) -> str:
    params = {
        "client_id": settings.client_id,
        "response_type": "code",
        "scope": SCOPE,
        "redirect_uri": settings.redirect_uri,
        "state": state,
    }
    return f"{AUTHORIZATION_URL}?{urlencode(params)}"


def parse_callback(params: dict[str, str], expected_state: str) -> tuple[str, str]:
    """Validate the redirect from Intuit and return (code, realm_id)."""
    if "error" in params:
        raise OAuthError(f"Authorization was not granted: {params['error']}")
    # compare_digest avoids leaking information through timing differences.
    if not secrets.compare_digest(params.get("state", ""), expected_state):
        raise OAuthError("State mismatch: possible CSRF attack. Start the flow again.")
    code, realm_id = params.get("code"), params.get("realmId")
    if not code or not realm_id:
        raise OAuthError("Callback is missing 'code' or 'realmId'.")
    return code, realm_id


def _error_code(response: httpx.Response) -> str | None:
    try:
        return response.json().get("error")
    except ValueError:  # body was not JSON
        return None


def _token_request(settings: QuickBooksSettings, data: dict[str, str], http: httpx.Client) -> dict:
    response = http.post(
        TOKEN_URL,
        data=data,
        # The client secret travels only here, to Intuit's token endpoint (HTTP Basic auth).
        auth=(settings.client_id, settings.client_secret),
        headers={"Accept": "application/json"},
        timeout=30,
    )
    if response.status_code == 400 and _error_code(response) == "invalid_grant":
        raise ReauthorizationRequired(
            "Refresh token is invalid, expired or revoked. "
            "Run: uv run python scripts/qb_authorize.py"
        )
    if response.status_code != 200:
        # Never log the request body: it contains the code or refresh token.
        raise OAuthError(f"Token endpoint returned HTTP {response.status_code}")
    return response.json()


def _to_token_set(payload: dict, realm_id: str, now: float) -> TokenSet:
    return TokenSet(
        access_token=payload["access_token"],
        refresh_token=payload["refresh_token"],
        realm_id=realm_id,
        access_token_expires_at=now + payload["expires_in"],
        refresh_token_expires_at=now + payload["x_refresh_token_expires_in"],
    )


def exchange_code_for_tokens(
    settings: QuickBooksSettings, code: str, realm_id: str, http: httpx.Client
) -> TokenSet:
    now = time.time()
    payload = _token_request(
        settings,
        {"grant_type": "authorization_code", "code": code, "redirect_uri": settings.redirect_uri},
        http,
    )
    return _to_token_set(payload, realm_id, now)


def refresh_tokens(settings: QuickBooksSettings, tokens: TokenSet, http: httpx.Client) -> TokenSet:
    now = time.time()
    payload = _token_request(
        settings, {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}, http
    )
    # Intuit may rotate the refresh token: always keep the one from the latest response.
    return _to_token_set(payload, tokens.realm_id, now)


class TokenManager:
    """Single entry point for 'give me a valid access token'."""

    def __init__(self, settings: QuickBooksSettings, store: TokenStore, http: httpx.Client):
        self.settings = settings
        self.store = store
        self.http = http

    def get_tokens(self, force_refresh: bool = False) -> TokenSet:
        tokens = self.store.load()
        if tokens is None:
            raise ReauthorizationRequired(
                "No QuickBooks tokens found. Run: uv run python scripts/qb_authorize.py"
            )
        if force_refresh or tokens.access_token_expired():
            if tokens.refresh_token_expired():
                raise ReauthorizationRequired(
                    "Refresh token expired. Run: uv run python scripts/qb_authorize.py"
                )
            tokens = refresh_tokens(self.settings, tokens, self.http)
            self.store.save(tokens)  # persist immediately, before anything else can fail
        return tokens
