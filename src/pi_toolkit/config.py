"""Settings loaded from environment variables (.env in local development).

We fail fast: if a required variable is missing, the program stops at startup with a
clear message instead of failing later with a confusing HTTP error.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"


class ConfigError(RuntimeError):
    """A required setting is missing or invalid."""


@dataclass(frozen=True)
class QuickBooksSettings:
    client_id: str
    client_secret: str
    redirect_uri: str
    environment: str  # "sandbox" or "production"
    token_path: Path

    @property
    def api_base_url(self) -> str:
        if self.environment == "production":
            return "https://quickbooks.api.intuit.com"
        return "https://sandbox-quickbooks.api.intuit.com"


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"Missing required environment variable {name}. See .env.example.")
    return value


def load_quickbooks_settings(env_file: Path | None = DEFAULT_ENV_FILE) -> QuickBooksSettings:
    # load_dotenv never overrides variables that are already set, so real environment
    # variables (CI, production) always win over the .env file.
    if env_file is not None:
        load_dotenv(env_file)

    environment = os.getenv("QB_ENVIRONMENT", "sandbox").strip().lower()
    if environment not in {"sandbox", "production"}:
        raise ConfigError("QB_ENVIRONMENT must be 'sandbox' or 'production'.")

    token_path = Path(os.getenv("QB_TOKEN_PATH", "data/qb_tokens.json"))
    if not token_path.is_absolute():
        token_path = PROJECT_ROOT / token_path

    return QuickBooksSettings(
        client_id=_require("QB_CLIENT_ID"),
        client_secret=_require("QB_CLIENT_SECRET"),
        redirect_uri=_require("QB_REDIRECT_URI"),
        environment=environment,
        token_path=token_path,
    )


def database_path(env_file: Path | None = DEFAULT_ENV_FILE) -> Path:
    if env_file is not None:
        load_dotenv(env_file)
    path = Path(os.getenv("DATABASE_PATH", "data/cases.db"))
    return path if path.is_absolute() else PROJECT_ROOT / path


def webhook_secret(env_file: Path | None = DEFAULT_ENV_FILE) -> str:
    if env_file is not None:
        load_dotenv(env_file)
    secret = _require("WEBHOOK_SECRET")
    if len(secret) < 32:
        raise ConfigError("WEBHOOK_SECRET must be at least 32 characters.")
    return secret
