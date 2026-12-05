"""Tests for the QuickBooks OAuth flow. Intuit is simulated with httpx.MockTransport:
no network calls, no real credentials."""

import base64
import stat
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from pi_toolkit.config import ConfigError, QuickBooksSettings, load_quickbooks_settings
from pi_toolkit.quickbooks.oauth import (
    TOKEN_URL,
    OAuthError,
    ReauthorizationRequired,
    TokenManager,
    build_authorization_url,
    exchange_code_for_tokens,
    parse_callback,
)
from pi_toolkit.quickbooks.token_store import TokenSet, TokenStore


@pytest.fixture
def settings(tmp_path):
    return QuickBooksSettings(
        client_id="test-client-id",
        client_secret="test-client-secret",
        redirect_uri="http://localhost:8765/callback",
        environment="sandbox",
        token_path=tmp_path / "tokens.json",
    )


@pytest.fixture
def store(settings):
    return TokenStore(settings.token_path)


def make_tokens(access_expires_in: float, refresh_expires_in: float = 86400) -> TokenSet:
    now = time.time()
    return TokenSet(
        access_token="old-access",
        refresh_token="old-refresh",
        realm_id="1234",
        access_token_expires_at=now + access_expires_in,
        refresh_token_expires_at=now + refresh_expires_in,
    )


def token_response(access="new-access", refresh="new-refresh") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": 3600,
            "x_refresh_token_expires_in": 8726400,
            "token_type": "bearer",
        },
    )


class FakeIntuit:
    """Records every request and answers with a canned response."""

    def __init__(self, response: httpx.Response):
        self.response = response
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.response

        return httpx.Client(transport=httpx.MockTransport(handler))


# --- Authorization URL and callback ---------------------------------------------------


def test_authorization_url_contains_required_params(settings):
    url = build_authorization_url(settings, state="abc123")
    params = parse_qs(urlparse(url).query)
    assert params["client_id"] == ["test-client-id"]
    assert params["response_type"] == ["code"]
    assert params["scope"] == ["com.intuit.quickbooks.accounting"]
    assert params["redirect_uri"] == ["http://localhost:8765/callback"]
    assert params["state"] == ["abc123"]


def test_callback_returns_code_and_realm():
    code, realm = parse_callback({"code": "c", "realmId": "r", "state": "s"}, expected_state="s")
    assert (code, realm) == ("c", "r")


def test_callback_rejects_state_mismatch():
    with pytest.raises(OAuthError, match="State mismatch"):
        parse_callback({"code": "c", "realmId": "r", "state": "evil"}, expected_state="s")


def test_callback_reports_user_denial():
    with pytest.raises(OAuthError, match="access_denied"):
        parse_callback({"error": "access_denied", "state": "s"}, expected_state="s")


# --- Code exchange ---------------------------------------------------------------------


def test_exchange_code_sends_basic_auth_and_returns_tokens(settings):
    intuit = FakeIntuit(token_response())
    tokens = exchange_code_for_tokens(settings, "the-code", "1234", intuit.client())

    request = intuit.requests[0]
    assert str(request.url) == TOKEN_URL
    expected = base64.b64encode(b"test-client-id:test-client-secret").decode()
    assert request.headers["Authorization"] == f"Basic {expected}"
    body = parse_qs(request.content.decode())
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["the-code"]

    assert tokens.access_token == "new-access"
    assert tokens.realm_id == "1234"
    assert not tokens.access_token_expired()


# --- Automatic refresh (TokenManager) -------------------------------------------------


def test_valid_token_is_used_without_calling_intuit(settings, store):
    store.save(make_tokens(access_expires_in=3000))
    intuit = FakeIntuit(token_response())

    tokens = TokenManager(settings, store, intuit.client()).get_tokens()

    assert tokens.access_token == "old-access"
    assert intuit.requests == []


def test_expired_token_is_refreshed_and_rotated_refresh_token_is_saved(settings, store):
    store.save(make_tokens(access_expires_in=-10))  # already expired
    intuit = FakeIntuit(token_response(access="fresh-access", refresh="rotated-refresh"))

    tokens = TokenManager(settings, store, intuit.client()).get_tokens()

    body = parse_qs(intuit.requests[0].content.decode())
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == ["old-refresh"]
    assert tokens.access_token == "fresh-access"
    # The new refresh token must be persisted, or the next refresh would fail.
    assert store.load().refresh_token == "rotated-refresh"


def test_token_about_to_expire_is_refreshed_early(settings, store):
    store.save(make_tokens(access_expires_in=30))  # inside the 60s safety margin
    intuit = FakeIntuit(token_response())

    TokenManager(settings, store, intuit.client()).get_tokens()

    assert len(intuit.requests) == 1


def test_force_refresh_refreshes_even_a_valid_token(settings, store):
    store.save(make_tokens(access_expires_in=3000))
    intuit = FakeIntuit(token_response())

    TokenManager(settings, store, intuit.client()).get_tokens(force_refresh=True)

    assert len(intuit.requests) == 1


def test_revoked_refresh_token_requires_reauthorization(settings, store):
    store.save(make_tokens(access_expires_in=-10))
    intuit = FakeIntuit(httpx.Response(400, json={"error": "invalid_grant"}))

    with pytest.raises(ReauthorizationRequired):
        TokenManager(settings, store, intuit.client()).get_tokens()


def test_expired_refresh_token_requires_reauthorization_without_calling_intuit(settings, store):
    store.save(make_tokens(access_expires_in=-10, refresh_expires_in=-10))
    intuit = FakeIntuit(token_response())

    with pytest.raises(ReauthorizationRequired):
        TokenManager(settings, store, intuit.client()).get_tokens()
    assert intuit.requests == []


def test_missing_tokens_requires_reauthorization(settings, store):
    with pytest.raises(ReauthorizationRequired, match="qb_authorize"):
        TokenManager(settings, store, FakeIntuit(token_response()).client()).get_tokens()


def test_other_token_endpoint_errors_raise_oauth_error(settings, store):
    store.save(make_tokens(access_expires_in=-10))
    intuit = FakeIntuit(httpx.Response(503, text="Service Unavailable"))

    with pytest.raises(OAuthError, match="503"):
        TokenManager(settings, store, intuit.client()).get_tokens()


# --- Token storage and config ---------------------------------------------------------


def test_token_file_roundtrip_and_is_private(store):
    tokens = make_tokens(access_expires_in=3600)
    store.save(tokens)

    assert store.load() == tokens
    mode = stat.S_IMODE(store.path.stat().st_mode)
    assert mode == 0o600  # only the owner can read it


def test_missing_config_fails_fast(monkeypatch):
    for name in ("QB_CLIENT_ID", "QB_CLIENT_SECRET", "QB_REDIRECT_URI"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError, match="QB_CLIENT_ID"):
        load_quickbooks_settings(env_file=None)
