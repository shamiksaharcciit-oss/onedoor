"""Teams phase 1, commit 3: `notify()` gains `action_type`/`cost_eur`/
`proposed_by`, and the `teams` channel -- onedoor's own sender
(`_send_teams`), not a deployer-supplied one. `urllib.request.urlopen` is
monkeypatched throughout: nothing here opens a real socket.
"""

from __future__ import annotations

import json
import urllib.request
from decimal import Decimal

import pytest

from onedoor.guardrail.approval_link import NotifyConfig
from onedoor.guardrail.models import ApprovalNotify
from onedoor.integrations import approval_notify
from tests.conftest import FROZEN_NOW

KEYS = {"k1": b"a-test-signing-key-at-least-32-bytes-long!!"}


def _config(teams_webhook_url: str | None) -> NotifyConfig:
    return NotifyConfig(
        approval_link_base_url="https://onedoor.example/links",
        approval_link_signing_keys=KEYS,
        approval_link_signing_key_id="k1",
        approval_link_issuer="test-deployment",
        teams_webhook_url=teams_webhook_url,
    )


def test_a_configured_webhook_posts_exactly_the_described_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_url: dict[str, str] = {}
    captured_body: dict[str, dict[str, object]] = {}

    class _Resp:
        def close(self) -> None:
            pass

    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        captured_url["url"] = req.full_url
        captured_body["body"] = json.loads(req.data.decode())
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    policy = ApprovalNotify(channel="teams", recipient="ops@example.test")
    result = approval_notify.notify(
        approval_id=5,
        notify_policy=policy,
        config=_config("https://teams.example/webhook/abc"),
        now=FROZEN_NOW,
        ttl_seconds=3600,
        request_digest="test-digest",
        action_type="money.transfer",
        cost_eur=Decimal("12.50"),
        proposed_by="agent-1",
    )

    assert result is not None
    assert result.sent is True
    assert captured_url["url"] == "https://teams.example/webhook/abc"
    text = str(captured_body["body"]["text"])
    assert "money.transfer" in text
    assert "12.50" in text
    assert "agent-1" in text
    assert result.approve_url in text
    assert result.deny_url in text


def test_no_cost_at_all_says_not_stated_never_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_body: dict[str, dict[str, object]] = {}

    class _Resp:
        def close(self) -> None:
            pass

    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        captured_body["body"] = json.loads(req.data.decode())
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    policy = ApprovalNotify(channel="teams", recipient="ops@example.test")
    approval_notify.notify(
        approval_id=55,
        notify_policy=policy,
        config=_config("https://teams.example/webhook/abc"),
        now=FROZEN_NOW,
        ttl_seconds=3600,
        request_digest="test-digest",
        action_type="money.transfer",
        # cost_eur omitted -- the default is None, "not stated"
        proposed_by="agent-1",
    )
    text = str(captured_body["body"]["text"])
    assert "not stated" in text
    assert "0 EUR" not in text


def test_no_webhook_configured_warns_and_does_not_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        raise AssertionError("must not be called when no webhook is configured")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    policy = ApprovalNotify(channel="teams", recipient="ops@example.test")
    result = approval_notify.notify(
        approval_id=6,
        notify_policy=policy,
        config=_config(None),
        now=FROZEN_NOW,
        ttl_seconds=3600,
        request_digest="test-digest",
    )
    assert result is not None
    assert result.sent is False


def test_a_post_failure_never_touches_the_approvals_own_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        raise ConnectionError("stand-in failure")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    policy = ApprovalNotify(channel="teams", recipient="ops@example.test")
    result = approval_notify.notify(
        approval_id=7,
        notify_policy=policy,
        config=_config("https://teams.example/webhook/abc"),
        now=FROZEN_NOW,
        ttl_seconds=3600,
        request_digest="test-digest",
    )
    assert result is not None  # did not raise
    assert result.sent is False


def test_the_post_carries_the_configured_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_timeout: dict[str, float] = {}

    class _Resp:
        def close(self) -> None:
            pass

    def fake_urlopen(req, timeout):  # type: ignore[no-untyped-def]
        seen_timeout["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    policy = ApprovalNotify(channel="teams", recipient="ops@example.test")
    approval_notify.notify(
        approval_id=8,
        notify_policy=policy,
        config=_config("https://teams.example/webhook/abc"),
        now=FROZEN_NOW,
        ttl_seconds=3600,
        request_digest="test-digest",
    )
    assert seen_timeout["timeout"] == approval_notify.TEAMS_SEND_TIMEOUT_SECONDS
