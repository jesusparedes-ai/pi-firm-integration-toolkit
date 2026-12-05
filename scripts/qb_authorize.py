"""One-time QuickBooks authorization: run it, approve in the browser, tokens get saved.

    uv run python scripts/qb_authorize.py

Starts a tiny local web server on the redirect URI's port, opens Intuit's consent page,
waits for the redirect, validates it and exchanges the code for tokens.
"""

from __future__ import annotations

import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import httpx

from pi_toolkit.config import ConfigError, load_quickbooks_settings
from pi_toolkit.quickbooks.oauth import (
    OAuthError,
    build_authorization_url,
    exchange_code_for_tokens,
    new_state,
    parse_callback,
)
from pi_toolkit.quickbooks.token_store import TokenStore

TIMEOUT_SECONDS = 300


class CallbackServer(HTTPServer):
    callback_params: dict[str, str] | None = None
    timed_out = False

    def handle_timeout(self) -> None:  # called by handle_request() when nothing arrives
        self.timed_out = True


class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path != "/callback":  # e.g. the browser asking for /favicon.ico
            self.send_response(404)
            self.end_headers()
            return
        self.server.callback_params = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<h2>Done. You can close this tab and go back to the terminal.</h2>")

    def log_message(self, *args) -> None:  # keep the terminal clean (URLs contain the code)
        pass


def main() -> int:
    try:
        settings = load_quickbooks_settings()
    except ConfigError as e:
        print(f"Config error: {e}")
        return 1

    redirect = urlparse(settings.redirect_uri)
    state = new_state()
    auth_url = build_authorization_url(settings, state)

    server = CallbackServer((redirect.hostname, redirect.port), CallbackHandler)
    server.timeout = TIMEOUT_SECONDS

    print("Opening the browser to authorize QuickBooks...")
    print(f"If it doesn't open, visit:\n{auth_url}\n")
    webbrowser.open(auth_url)

    while server.callback_params is None and not server.timed_out:
        server.handle_request()  # returns after one request, or after the timeout
    server.server_close()
    if server.callback_params is None:
        print("Timed out waiting for the authorization.")
        return 1

    try:
        code, realm_id = parse_callback(server.callback_params, expected_state=state)
        with httpx.Client() as http:
            tokens = exchange_code_for_tokens(settings, code, realm_id, http)
    except OAuthError as e:
        print(f"Authorization failed: {e}")
        return 1

    TokenStore(settings.token_path).save(tokens)
    print(f"Connected to QuickBooks company (realmId) {realm_id}.")
    print(f"Tokens saved to {settings.token_path} (never commit this file).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
