import httpx
import pytest

from pi_toolkit.quickbooks.client import QuickBooksError
from pi_toolkit.retry import is_transient, retry


class Flaky:
    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return "ok"


def test_succeeds_after_transient_failures():
    fn, waits = Flaky(QuickBooksError("503", 503), httpx.ReadTimeout("slow")), []
    assert retry(fn, sleep=waits.append) == "ok"
    assert fn.calls == 3
    assert len(waits) == 2


def test_waits_grow_exponentially_with_jitter():
    fn = Flaky(*[QuickBooksError("503", 503)] * 3)
    waits = []
    retry(fn, attempts=4, base_delay=1.0, sleep=waits.append)
    # attempt 1 -> ~1s, attempt 2 -> ~2s, attempt 3 -> ~4s (each jittered to [d/2, d])
    for wait, delay in zip(waits, [1, 2, 4], strict=True):
        assert delay / 2 <= wait <= delay


def test_gives_up_after_max_attempts():
    fn = Flaky(*[QuickBooksError("503", 503)] * 10)
    with pytest.raises(QuickBooksError):
        retry(fn, attempts=4, sleep=lambda s: None)
    assert fn.calls == 4


def test_does_not_retry_permanent_errors():
    fn = Flaky(QuickBooksError("400", 400))
    with pytest.raises(QuickBooksError):
        retry(fn, sleep=lambda s: None)
    assert fn.calls == 1


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (QuickBooksError("429", 429), True),
        (QuickBooksError("503", 503), True),
        (httpx.ConnectError("refused"), True),
        (QuickBooksError("400", 400), False),
        (QuickBooksError("401", 401), False),
        (ValueError("bug"), False),
    ],
)
def test_is_transient(error, expected):
    assert is_transient(error) is expected
