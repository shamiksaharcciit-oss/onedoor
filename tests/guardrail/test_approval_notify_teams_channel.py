"""Teams phase 1, commit 2: `ApprovalNotify.channel` gains `"teams"`.
`recipient` was already required for every channel (it names who a link
goes to); this adds the new literal value only.
"""

from __future__ import annotations

import pytest

from onedoor.guardrail.models import ApprovalNotify


def test_teams_validates_with_a_recipient() -> None:
    notify = ApprovalNotify(channel="teams", recipient="ops@example.test")
    assert notify.channel == "teams"


def test_teams_without_a_recipient_fails_validation() -> None:
    with pytest.raises(Exception):
        ApprovalNotify(channel="teams")  # type: ignore[call-arg]


def test_email_and_webhook_are_unaffected() -> None:
    assert ApprovalNotify(channel="email", recipient="ops@example.test").channel == "email"
    assert ApprovalNotify(channel="webhook", recipient="https://x.example").channel == "webhook"
