"""Teams phase 1, commit 1: `NotifyConfig.teams_webhook_url`, read from
`ONEDOOR_TEAMS_APPROVAL_WEBHOOK` at `EngineState.__init__` time, the same
way `build_notifier()` already reads its own env var -- but only ever onto
an existing `notify_config`, since there is no base URL/signing keys to
issue a link under otherwise.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.guardrail.approval_link import NotifyConfig
from onedoor.service.app import create_app

ROOT = Path(__file__).parent.parent.parent
KEYS = {"k1": b"a-test-signing-key-at-least-32-bytes-long!!"}


def _client(monkeypatch: pytest.MonkeyPatch, *, notify_config: NotifyConfig | None) -> TestClient:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    app = create_app(
        db_path=tempfile.mktemp(suffix=".db"),
        policies=str(ROOT / "config" / "policies.yaml"),
        notify_config=notify_config,
    )
    return TestClient(app)


def _base_notify_config() -> NotifyConfig:
    return NotifyConfig(
        approval_link_base_url="https://onedoor.example/links",
        approval_link_signing_keys=KEYS,
        approval_link_signing_key_id="k1",
        approval_link_issuer="test-deployment",
    )


def test_the_env_var_set_carries_onto_an_existing_notify_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEDOOR_TEAMS_APPROVAL_WEBHOOK", "https://teams.example/webhook/abc")
    client = _client(monkeypatch, notify_config=_base_notify_config())
    engine = client.app.state.engine  # type: ignore[attr-defined]
    assert engine.notify_config.teams_webhook_url == "https://teams.example/webhook/abc"


def test_unset_leaves_it_none(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, notify_config=_base_notify_config())
    engine = client.app.state.engine  # type: ignore[attr-defined]
    assert engine.notify_config.teams_webhook_url is None


def test_the_env_var_alone_with_no_notify_config_at_all_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEDOOR_TEAMS_APPROVAL_WEBHOOK", "https://teams.example/webhook/abc")
    client = _client(monkeypatch, notify_config=None)
    engine = client.app.state.engine  # type: ignore[attr-defined]
    assert engine.notify_config is None
