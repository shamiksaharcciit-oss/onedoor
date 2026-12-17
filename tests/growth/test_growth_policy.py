"""onedoor's own `growth:` policy section, per workflow.

It names the workflow's upstream policy file and the privilege flag, and onedoor derives the
replay inputs from that file; it declares the instrument table (writers come only from
here, never from a caller) and the rule table (tiers may be stricter than the upstream
policy's, never weaker). Loading is all or nothing; every refusal names its key.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any

import pytest

from onedoor.growth import policy as growth_policy
from onedoor.growth.policy import GrowthPolicyError

POLICIES = Path(__file__).resolve().parent / "policy_format" / "policies"
RULE = {"version": "1", "production": "spawn-specialist", "composition_check": "C0"}


def _section(*, grow_tier: str = "confirm") -> dict[str, Any]:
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
                "R-grow": {**RULE, "tier": grow_tier},
                "R-promote": {**RULE, "tier": "confirm"},
                "R-remove": {**RULE, "tier": "auto"},
                "R-requalify": {**RULE, "tier": "auto_capped"},
            },
            "requesters": ["ingest-govern"],
            "capabilities": {"chunk.write": "write:chunks", "doc.read": "read"},
            "console": {"url": "http://127.0.0.1:9", "token_env": "ONEDOOR_TEST_CONSOLE_TOKEN"},
        }
    }


@pytest.fixture
def base_dir(tmp_path: Path) -> Path:
    shutil.copy(POLICIES / "ingest-growth.yaml", tmp_path / "ingest-growth.yaml")
    return tmp_path


def _load(section: Any, base_dir: Path) -> dict[str, growth_policy.WorkflowGrowth]:
    return growth_policy.load_section(section, base_dir)


def _refused(section: Any, base_dir: Path) -> str:
    with pytest.raises(GrowthPolicyError) as refused:
        _load(section, base_dir)
    return refused.value.key


def test_the_section_loads_and_derives_the_replay_inputs(base_dir: Path) -> None:
    workflow = _load(_section(), base_dir)["ingest"]
    assert workflow.replay_inputs["grown_type"] == "chunker.grown"
    assert workflow.replay_inputs["catalogue"]["chunker.grown"] == ["read", "write:chunks"]
    assert workflow.replay_inputs["budgets"] == {"R-grow": "2"}


def test_the_flag_changes_the_derivation(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["tools_are_privileges"] = True
    workflow = _load(section, base_dir)["ingest"]
    assert workflow.replay_inputs["catalogue"]["chunker.grown"] == []


# --- instruments ------------------------------------------------------------------------------


def test_an_entry_covers_itself_and_every_class_form(base_dir: Path) -> None:
    workflow = _load(_section(), base_dir)["ingest"]
    assert workflow.writers_for("parse_error_rate") == ("ops-metrics",)
    assert workflow.writers_for("parse_error_rate.pdf") == ("ops-metrics",)
    assert workflow.writers_for("exam_pass_rate.csv") == ("ops-metrics",)
    assert workflow.writers_for("operator.install") == ("operator",)


def test_an_unlisted_instrument_has_no_writers(base_dir: Path) -> None:
    workflow = _load(_section(), base_dir)["ingest"]
    assert workflow.writers_for("parse_error_ratex") is None
    assert workflow.writers_for("queue_depth.pdf") is None
    assert workflow.writers_for("parse_error") is None


def test_the_longest_matching_entry_wins(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["instruments"]["parse_error_rate.pdf"] = ["ops-metrics"]
    workflow = _load(section, base_dir)["ingest"]
    assert workflow.instrument_entry("parse_error_rate.pdf.v2") == "parse_error_rate.pdf"
    assert workflow.instrument_entry("parse_error_rate.csv") == "parse_error_rate"


def test_writers_must_equal_the_oneloop_policys_grow_when_writers(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["instruments"]["parse_error_rate"] = ["ops-metrics", "pipeline"]
    assert _refused(section, base_dir) == "ingest.instruments.parse_error_rate"
    section = _section()
    section["ingest"]["instruments"]["exam_pass_rate"] = ["someone-else"]
    assert _refused(section, base_dir) == "ingest.instruments.exam_pass_rate"


@pytest.mark.parametrize("missing", ["parse_error_rate", "exam_pass_rate", "operator.install"])
def test_each_instrument_govern_writes_must_be_covered(base_dir: Path, missing: str) -> None:
    section = _section()
    del section["ingest"]["instruments"][missing]
    assert _refused(section, base_dir) == f"ingest.instruments.{missing}"


def test_the_install_instrument_is_written_by_the_operator_only(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["instruments"]["operator.install"] = ["ops-metrics"]
    assert _refused(section, base_dir) == "ingest.instruments.operator.install"


@pytest.mark.parametrize("bad", ["", "rate.", ".rate", "a..b"])
def test_a_malformed_instrument_name_is_refused(base_dir: Path, bad: str) -> None:
    section = _section()
    section["ingest"]["instruments"][bad] = ["ops-metrics"]
    assert _refused(section, base_dir) == "ingest.instruments"


# --- rules and the tier floor ----------------------------------------------------------------


@pytest.mark.parametrize("tier", ["observe", "shadow", "auto_capped", "auto"])
def test_person_grow_requires_r_grow_to_be_confirm(base_dir: Path, tier: str) -> None:
    assert _refused(_section(grow_tier=tier), base_dir) == "ingest.rules.R-grow.tier"


@pytest.mark.parametrize("tier", ["observe", "shadow", "confirm", "auto_capped", "auto"])
def test_auto_grow_allows_any_tier_for_r_grow(tmp_path: Path, tier: str) -> None:
    text = (POLICIES / "ingest-growth.yaml").read_text(encoding="utf-8")
    auto = text.replace(
        "approval: {grow: person, promote: person}", "approval: {grow: auto, promote: person}"
    )
    assert auto != text
    (tmp_path / "ingest-growth.yaml").write_text(auto, encoding="utf-8")
    assert _load(_section(grow_tier=tier), tmp_path)["ingest"].rules["R-grow"].tier == tier


@pytest.mark.parametrize("rule", ["R-promote", "R-install"])
@pytest.mark.parametrize("tier", ["observe", "shadow", "auto_capped", "auto"])
def test_promote_and_install_are_always_confirm(base_dir: Path, rule: str, tier: str) -> None:
    section = _section()
    section["ingest"]["rules"][rule]["tier"] = tier
    assert _refused(section, base_dir) == f"ingest.rules.{rule}.tier"


@pytest.mark.parametrize("rule", ["R-remove", "R-requalify"])
@pytest.mark.parametrize("tier", ["observe", "shadow", "confirm", "auto_capped", "auto"])
def test_shrink_only_rules_allow_any_tier(base_dir: Path, rule: str, tier: str) -> None:
    section = _section()
    section["ingest"]["rules"][rule]["tier"] = tier
    assert _load(section, base_dir)["ingest"].rules[rule].tier == tier


def test_an_unknown_tier_is_refused(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["rules"]["R-remove"]["tier"] = "sometimes"
    assert _refused(section, base_dir) == "ingest.rules.R-remove.tier"


@pytest.mark.parametrize("missing", ["R-install", "R-grow", "R-promote", "R-remove", "R-requalify"])
def test_every_rule_govern_writes_must_be_declared(base_dir: Path, missing: str) -> None:
    section = _section()
    del section["ingest"]["rules"][missing]
    assert _refused(section, base_dir) == f"ingest.rules.{missing}"


def test_an_undeclared_rule_id_is_refused(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["rules"]["R-specialise"] = {**RULE, "tier": "auto"}
    assert _refused(section, base_dir) == "ingest.rules.R-specialise"


@pytest.mark.parametrize("field", ["version", "production", "composition_check"])
def test_a_rule_missing_a_field_is_refused(base_dir: Path, field: str) -> None:
    section = _section()
    del section["ingest"]["rules"]["R-grow"][field]
    assert _refused(section, base_dir) == "ingest.rules.R-grow"


# --- the section itself ----------------------------------------------------------------------


def test_the_flag_is_required_and_must_be_a_boolean(base_dir: Path) -> None:
    section = _section()
    del section["ingest"]["tools_are_privileges"]
    assert _refused(section, base_dir) == "ingest"
    section = _section()
    section["ingest"]["tools_are_privileges"] = "yes"
    assert _refused(section, base_dir) == "ingest.tools_are_privileges"


def test_an_unknown_key_in_a_workflow_is_refused(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["budgets"] = {"R-grow": "9"}
    assert _refused(section, base_dir) == "ingest"


def test_a_missing_or_malformed_oneloop_policy_is_refused(base_dir: Path) -> None:
    section = _section()
    section["ingest"]["oneloop_policy"] = "absent.yaml"
    assert _refused(section, base_dir) == "ingest.oneloop_policy"
    (base_dir / "bad.yaml").write_text('oneloop: "0.2"\n', encoding="utf-8")
    section["ingest"]["oneloop_policy"] = "bad.yaml"
    assert _refused(section, base_dir) == "ingest.oneloop_policy"
    (base_dir / "broken.yaml").write_text("oneloop: [unclosed\n", encoding="utf-8")
    section["ingest"]["oneloop_policy"] = "broken.yaml"
    assert _refused(section, base_dir) == "ingest.oneloop_policy"


def test_the_section_must_be_a_mapping_of_workflows(base_dir: Path) -> None:
    assert _refused(["ingest"], base_dir) == "growth"
    assert _refused({"": _section()["ingest"]}, base_dir) == "growth"


def test_loading_does_not_change_the_given_section(base_dir: Path) -> None:
    section = _section()
    before = copy.deepcopy(section)
    _load(section, base_dir)
    assert section == before
