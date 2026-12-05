"""Persist OAuth tokens to a local JSON file.

Simple on purpose: a file readable only by the current user (permissions 0600),
written atomically so a crash mid-write never leaves a corrupted token file.
In production this would be a secrets manager (AWS Secrets Manager, Azure Key Vault).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    realm_id: str  # the QuickBooks company these tokens belong to
    access_token_expires_at: float  # unix timestamp
    refresh_token_expires_at: float  # unix timestamp

    def access_token_expired(self, now: float | None = None, leeway: int = 60) -> bool:
        # Treat the token as expired a bit early, so it can't expire mid-request.
        now = time.time() if now is None else now
        return now >= self.access_token_expires_at - leeway

    def refresh_token_expired(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return now >= self.refresh_token_expires_at


class TokenStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> TokenSet | None:
        if not self.path.exists():
            return None
        return TokenSet(**json.loads(self.path.read_text()))

    def save(self, tokens: TokenSet) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        # Create the file with 0600 from the start (no window where others can read it).
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(asdict(tokens), f, indent=2)
        # os.replace is atomic: readers see either the old file or the new one, never half.
        os.replace(tmp_path, self.path)
