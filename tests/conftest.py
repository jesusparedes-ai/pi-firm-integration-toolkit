import time

import httpx
import pytest

from pi_toolkit.config import QuickBooksSettings
from pi_toolkit.quickbooks.token_store import TokenSet, TokenStore


@pytest.fixture(autouse=True)
def no_real_alerts(monkeypatch):
    """Tests must never post to the real Slack channel, even if .env was loaded."""
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)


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
