"""Alerts to Slack (incoming webhook) when something needs a human.

Rules:
- An alert must never break the request it reports on: failures are logged, not raised.
- Alerts carry identifiers (case number, lead id) and the error, NOT client personal
  data: Slack is not where a client's name, email or injury details should live.
- If SLACK_WEBHOOK_URL is not set (local dev, tests), alerts are only logged.
"""

from __future__ import annotations

import logging
import os

import httpx

logger = logging.getLogger("pi_toolkit.alerts")


class Alerter:
    def __init__(self, webhook_url: str | None, http: httpx.Client | None = None):
        self.webhook_url = webhook_url
        self.http = http or httpx.Client(timeout=5)

    @classmethod
    def from_env(cls) -> Alerter:
        return cls(os.getenv("SLACK_WEBHOOK_URL") or None)

    def send(self, title: str, details: dict[str, str], action: str | None = None) -> bool:
        lines = [f":rotating_light: *{title}*"]
        lines += [f"• *{key}:* {value}" for key, value in details.items()]
        if action:
            lines.append(f":point_right: {action}")
        text = "\n".join(lines)

        if not self.webhook_url:
            logger.warning("Alert (Slack not configured): %s", title, extra={"alert": details})
            return False
        try:
            response = self.http.post(self.webhook_url, json={"text": text})
            response.raise_for_status()
            logger.info("Alert sent: %s", title)
            return True
        except httpx.HTTPError as e:
            # Don't log the URL: it is a secret (anyone with it can post to the channel).
            logger.error("Could not send alert '%s': %s", title, type(e).__name__)
            return False
