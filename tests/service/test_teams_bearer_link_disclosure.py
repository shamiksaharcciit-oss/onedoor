"""Teams phase 1, commit 5: the startup log line naming the link a bearer
credential and the webhook's 1:1-chat obligation, gated on
`ONEDOOR_TEAMS_APPROVAL_WEBHOOK` actually taking effect (an existing
`notify_config` to attach it to).
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from onedoor.guardrail.approval_link import NotifyConfig
from onedoor.service.app import create_app

ROOT = Path(__file__).parent.parent.parent
KEYS = {"k1": b"a-test-signing-key-at-least-32-bytes-long!!"}


def _base_notify_config() -> NotifyConfig:
    return NotifyConfig(
        approval_link_base_url="https://onedoor.example/links",
        approval_link_signing_keys=KEYS,
        approval_link_signing_key_id="k1",
        approval_link_issuer="test-deployment",
    )


def test_the_env_var_set_logs_the_disclosure_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    monkeypatch.setenv("ONEDOOR_TEAMS_APPROVAL_WEBHOOK", "https://teams.example/webhook/abc")
    with caplog.at_level(logging.INFO, logger="onedoor.service.approval_link"):
        client = TestClient(
            create_app(
                db_path=tempfile.mktemp(suffix=".db"),
                policies=str(ROOT / "config" / "policies.yaml"),
                notify_config=_base_notify_config(),
            )
        )
    assert client is not None
    logged = "\n".join(caplog.messages)
    assert "bearer credential" in logged
    assert "1:1 chat" in logged


def test_unset_logs_nothing_of_the_kind(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("ONEDOOR_DECIDE_KEYS", "dkey")
    monkeypatch.setenv("ONEDOOR_ADMIN_KEYS", "akey")
    with caplog.at_level(logging.INFO, logger="onedoor.service.approval_link"):
        client = TestClient(
            create_app(
                db_path=tempfile.mktemp(suffix=".db"),
                policies=str(ROOT / "config" / "policies.yaml"),
                notify_config=_base_notify_config(),
            )
        )
    assert client is not None
    logged = "\n".join(caplog.messages)
    assert "bearer credential" not in logged
