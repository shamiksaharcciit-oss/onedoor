"""A growth workflow's stored configuration, pinned byte for byte.

onedoor stores each workflow's canonical configuration as `config_json()` and rebuilds the
workflow from it with `from_config`. Those bytes are part of every stored workflow's
identity, so renaming code around them must leave them exactly as they are: the same key
names, the same values, the same serialisation. This pins them for one fixed policy, by
the sha256 of the stored JSON and by the names of the two keys that carry the policy file's
text and its sha256.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from onedoor.growth import policy as growth_policy

POLICIES = Path(__file__).resolve().parent / "policy_format" / "policies"
RULE = {"version": "1", "production": "spawn-specialist", "composition_check": "C0"}

# The stored JSON's sha256 for SECTION below, taken from the code as it stood before any
# rename. A change here is a change to every stored workflow's configuration.
PINNED_SHA256 = "3ebe0da6e0149c20eed76ebb5b57f8297e993597a0e7b57c37a3bebd998e28be"
TEXT_KEY = "oneloop_policy_text"
SHA_KEY = "oneloop_policy_sha256"


def _section() -> dict[str, Any]:
    return {
        "ingest": {
            "oneloop_policy": "ingest-growth.yaml",
            "tools_are_privileges": False,
            "instruments": {
                "parse_error_rate": ["ops-metrics"],
                "exam_pass_rate": ["ops-metrics"],
                "operator.install": ["operator"],
            },
            "rules": {
                "R-install": {**RULE, "tier": "confirm"},
                "R-grow": {**RULE, "tier": "confirm"},
                "R-promote": {**RULE, "tier": "confirm"},
                "R-remove": {**RULE, "tier": "auto"},
                "R-requalify": {**RULE, "tier": "auto_capped"},
            },
            "requesters": ["ingest-govern"],
            "capabilities": {"chunk.write": "write:chunks", "doc.read": "read"},
            "console": {"url": "http://127.0.0.1:9", "token_env": "ONEDOOR_TEST_CONSOLE_TOKEN"},
        }
    }


def _stored(tmp_path: Path) -> str:
    shutil.copy(POLICIES / "ingest-growth.yaml", tmp_path / "ingest-growth.yaml")
    return growth_policy.load_section(_section(), tmp_path)["ingest"].config_json()


def test_the_stored_configuration_is_pinned_byte_for_byte(tmp_path: Path) -> None:
    stored = _stored(tmp_path)
    assert hashlib.sha256(stored.encode("utf-8")).hexdigest() == PINNED_SHA256


def test_the_policy_file_keys_keep_their_names(tmp_path: Path) -> None:
    config = json.loads(_stored(tmp_path))
    assert TEXT_KEY in config
    assert SHA_KEY in config
    assert config[SHA_KEY] == hashlib.sha256(config[TEXT_KEY].encode("utf-8")).hexdigest()


def test_the_stored_configuration_rebuilds_to_itself(tmp_path: Path) -> None:
    stored = _stored(tmp_path)
    assert growth_policy.from_config(json.loads(stored)).config_json() == stored
