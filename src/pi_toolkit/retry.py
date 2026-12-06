"""Retry with exponential backoff and jitter.

Only for TRANSIENT errors (timeouts, 429, 5xx). Retrying a 400 "invalid data" just sends
the same bad request again. Waits grow 0.5s, 1s, 2s... so we don't hammer a service that
is already struggling; jitter (randomness) keeps many clients from retrying in sync.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import TypeVar

import httpx

from pi_toolkit.quickbooks.client import QuickBooksError

T = TypeVar("T")
logger = logging.getLogger("pi_toolkit.retry")

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def is_transient(error: Exception) -> bool:
    if isinstance(error, QuickBooksError):
        return error.status_code in RETRYABLE_STATUS
    # Timeouts, refused connections, DNS failures...
    return isinstance(error, httpx.TransportError)


def retry(
    fn: Callable[[], T],
    *,
    attempts: int = 4,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    should_retry: Callable[[Exception], bool] = is_transient,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as error:
            if attempt == attempts or not should_retry(error):
                raise
            delay = min(max_delay, base_delay * 2 ** (attempt - 1))
            delay = random.uniform(delay / 2, delay)  # jitter
            logger.warning(
                "Attempt %d/%d failed (%s); retrying in %.1fs", attempt, attempts, error, delay
            )
            sleep(delay)
    raise AssertionError("unreachable")
