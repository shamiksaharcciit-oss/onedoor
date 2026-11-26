"""Teams phase 1, commit 4: a failed POST never names the webhook URL --
not in the logged line, not in the exception text it was built from.
The log line names only "the Teams webhook".
"""

from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from onedoor.guardrail.approval_link import NotifyConfig
from onedoor.guardrail.models import ApprovalNotify
from onedoor.integrations import approval_notify
from tests.conftest import FROZEN_NOW

KEYS = {"k1": b"a-test-signing-key-at-least-32-bytes-long!!"}
WEBHOOK_URL = "https://teams.example/webhook/super-secret-path-abc123"


def _config() -> NotifyConfig:
    return NotifyConfig(
        approval_link_base_url="https://onedoor.example/links",
        approval_link_signing_keys=KEYS,
        approval_link_signing_key_id="k1",
        approval_link_issuer="test-deployment",
        teams_webhook_url=WEBHOOK_URL,
    )


def _notify(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, exc: Exception):  # type: ignore[no-untyped-def]
    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        raise exc

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    policy = ApprovalNotify(channel="teams", recipient="ops@example.test")
    with caplog.at_level("WARNING", logger="onedoor.integrations.approval_notify"):
        result = approval_notify.notify(
            approval_id=1,
            notify_policy=policy,
            config=_config(),
            now=FROZEN_NOW,
            ttl_seconds=3600,
            request_digest="test-digest",
        )
    return result, "\n".join(caplog.messages)


def test_an_http_error_naming_the_url_is_not_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    exc = urllib.error.HTTPError(WEBHOOK_URL, 500, "server error", None, None)  # type: ignore[arg-type]
    result, logged = _notify(monkeypatch, caplog, exc)
    assert result is not None
    assert result.sent is False
    assert WEBHOOK_URL not in logged
    assert "the Teams webhook" in logged


def test_a_timeout_naming_the_url_is_not_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    exc = TimeoutError(f"timed out connecting to {WEBHOOK_URL}")
    result, logged = _notify(monkeypatch, caplog, exc)
    assert result is not None
    assert result.sent is False
    assert WEBHOOK_URL not in logged
    assert "the Teams webhook" in logged
