import json
import logging
import sys

import httpx

from pi_toolkit.alerts import Alerter
from pi_toolkit.logging_setup import JsonFormatter


def make_record(msg="Lead processed", extra=None, exc_info=None):
    logger = logging.getLogger("test")
    record = logger.makeRecord("test", logging.INFO, __file__, 1, msg, None, exc_info)
    for key, value in (extra or {}).items():
        setattr(record, key, value)
    return record


def test_json_formatter_outputs_one_json_object_with_extra_fields():
    line = JsonFormatter().format(
        make_record(extra={"case_number": "PI-2026-0031", "quickbooks": "pending"})
    )
    entry = json.loads(line)
    assert entry["message"] == "Lead processed"
    assert entry["level"] == "INFO"
    assert entry["case_number"] == "PI-2026-0031"
    assert entry["quickbooks"] == "pending"
    assert "\n" not in line


def test_json_formatter_includes_exception_trace():
    try:
        raise ZeroDivisionError("boom")
    except ZeroDivisionError:
        record = make_record("boom", exc_info=sys.exc_info())
    entry = json.loads(JsonFormatter().format(record))
    assert "ZeroDivisionError" in entry["exception"]


class SlackRecorder:
    def __init__(self, status=200):
        self.status = status
        self.requests = []

    def client(self):
        def handler(request):
            self.requests.append(request)
            return httpx.Response(self.status, text="ok")

        return httpx.Client(transport=httpx.MockTransport(handler))


def test_alert_posts_formatted_message_to_slack():
    slack = SlackRecorder()
    alerter = Alerter("https://hooks.slack.com/services/T/B/X", http=slack.client())

    assert alerter.send("QuickBooks sync failed", {"case": "PI-2026-0031"}, action="Resend")

    text = json.loads(slack.requests[0].content)["text"]
    assert "QuickBooks sync failed" in text
    assert "PI-2026-0031" in text
    assert "Resend" in text


def test_alert_failure_never_raises_and_never_logs_the_url(caplog):
    url = "https://hooks.slack.com/services/T/B/SECRET"
    alerter = Alerter(url, http=SlackRecorder(status=500).client())

    with caplog.at_level(logging.ERROR):
        assert alerter.send("x", {}) is False

    assert "SECRET" not in caplog.text


def test_without_webhook_url_alert_is_only_logged(caplog):
    with caplog.at_level(logging.WARNING):
        assert Alerter(None).send("QuickBooks sync failed", {"case": "PI-1"}) is False
    assert "QuickBooks sync failed" in caplog.text
