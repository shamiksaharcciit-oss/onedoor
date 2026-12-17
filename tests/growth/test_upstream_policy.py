"""Upstream policy format "0.1": loading, and the replay inputs derived from it.

The two policies and four golden files are copied byte for byte from the oneloop-policy-format
pack (Apache-2.0; see `policy_format/README.md`) and pinned by sha256 here. The derivation in
`onedoor.growth.upstream_policy` is written from the format's text alone; it must give each
golden file, compared as parsed JSON, from its policy under its flag.

Loading refuses anything the format does not allow, all or nothing; one test per refusal
class below, each naming the key the refusal reports.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from onedoor.growth import upstream_policy
from onedoor.growth.upstream_policy import PolicyFormatError

HERE = Path(__file__).resolve().parent / "policy_format"

PINS = {
    "golden/claims-tools-are-privileges.json": "9fa0b4b015ed28dce140f7acfe7fa00d8691e3d970f6f408920f5e2377eb9078",
    "golden/claims-tools-not-privileges.json": "ca7da01d750afbc2229972bbe216edd9c7fd4c9aed7ff8ba15753c3093432ecf",
    "golden/ingest-tools-are-privileges.json": "4fe752a3a44239b850d1b4a54596f0fdd89159fdf1fcc817447a9075db4a29c4",
    "golden/ingest-tools-not-privileges.json": "aa98f23a745318f1eec9cb689a267027b8ac6b0b17c0a463dfe7a54ecc873d3f",
    "policies/claims-growth.yaml": "07ef4360ff41620ccd68a95318a469e5328fd8996176bd98025e076bfd8b2326",
    "policies/ingest-growth.yaml": "51968b860546d28de5e0fae4c781da3bbd4e179eb5b5c36752c8be8a98d7552e",
}

CASES = [
    (policy, flag)
    for policy in ("ingest", "claims")
    for flag in ("tools-are-privileges", "tools-not-privileges")
]


def _pinned(name: str) -> bytes:
    raw = (HERE / name).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PINS[name], f"{name} differs from its pin"
    return raw


def _policy(name: str) -> upstream_policy.UpstreamPolicy:
    return upstream_policy.parse(yaml.safe_load(_pinned(f"policies/{name}-growth.yaml")))


def test_every_file_in_the_folder_is_pinned() -> None:
    found = sorted(
        p.relative_to(HERE).as_posix() for p in HERE.rglob("*") if p.suffix in (".yaml", ".json")
    )
    assert found == sorted(PINS)


@pytest.mark.parametrize(("policy", "flag"), CASES)
def test_the_derivation_gives_each_golden_file(policy: str, flag: str) -> None:
    golden = json.loads(_pinned(f"golden/{policy}-{flag}.json"))
    derived = upstream_policy.replay_inputs(
        _policy(policy), tools_are_privileges=flag == "tools-are-privileges"
    )
    assert derived == golden


def test_the_ingest_grown_chunker_may_do_nothing_when_tools_are_privileges() -> None:
    """POLICY-FORMAT.md section 2, by design: the ingest policy's tools are not privilege
    names, so the narrowed ceiling is empty and a grown chunker may do nothing."""
    derived = upstream_policy.replay_inputs(_policy("ingest"), tools_are_privileges=True)
    assert derived["grown_type"] == "chunker.grown"
    assert derived["catalogue"]["chunker.grown"] == []


def test_a_ceiling_taken_unchanged_keeps_file_order_and_a_narrowed_one_is_sorted() -> None:
    claims = _policy("claims")
    unchanged = upstream_policy.replay_inputs(claims, tools_are_privileges=False)
    narrowed = upstream_policy.replay_inputs(claims, tools_are_privileges=True)
    assert unchanged["catalogue"]["agent.grown"] == list(claims.catalogue["agent"])
    assert narrowed["catalogue"]["agent.grown"] == sorted(narrowed["catalogue"]["agent.grown"])


def test_the_budget_is_a_decimal_string_under_the_grow_rule() -> None:
    assert upstream_policy.replay_inputs(_policy("ingest"), tools_are_privileges=False)[
        "budgets"
    ] == {"R-grow": "2"}


# --- refusals: one per class -----------------------------------------------------------------


def _base() -> dict[str, Any]:
    raw = yaml.safe_load(_pinned("policies/ingest-growth.yaml"))
    assert isinstance(raw, dict)
    return raw


def _refused(raw: Any) -> str:
    with pytest.raises(PolicyFormatError) as refused:
        upstream_policy.parse(raw)
    return refused.value.key


def _with(path: str, value: Any) -> dict[str, Any]:
    raw = copy.deepcopy(_base())
    node: Any = raw
    *parents, last = path.split(".")
    for part in parents:
        node = node[part]
    node[last] = value
    return raw


def _without(key: str) -> dict[str, Any]:
    raw = copy.deepcopy(_base())
    del raw[key]
    return raw


def test_the_unchanged_base_loads() -> None:
    assert upstream_policy.parse(_base()).budget == 2


def test_not_a_mapping_is_refused() -> None:
    assert _refused(["oneloop"]) == "(file)"


@pytest.mark.parametrize("key", ["oneloop", "catalogue", "budget", "remove_when"])
def test_a_missing_key_is_refused(key: str) -> None:
    assert _refused(_without(key)) == key


def test_an_unknown_top_level_key_is_refused() -> None:
    assert _refused({**_base(), "budgets": 3}) == "budgets"


@pytest.mark.parametrize("value", [0.1, "0.2", "0.10"])
def test_only_the_string_0_1_is_the_format(value: Any) -> None:
    assert _refused(_with("oneloop", value)) == "oneloop"


@pytest.mark.parametrize("value", [["read", ""], "read", ["read", 3]])
def test_a_bad_root_privilege_is_refused(value: Any) -> None:
    assert _refused(_with("root_privilege", value)) == "root_privilege"


def test_a_ceiling_outside_root_privilege_is_refused() -> None:
    assert _refused(_with("catalogue.chunker", ["read", "pay"])) == "catalogue.chunker"


@pytest.mark.parametrize(
    "item",
    [{"name": "x"}, {"name": "x", "type": "chunker", "extra": "y"}, {"name": "x", "type": "nope"}],
)
def test_a_bad_installed_item_is_refused(item: dict[str, str]) -> None:
    assert _refused(_with("installed", [item])) == "installed"


@pytest.mark.parametrize(
    "may_add",
    [
        {"chunker": {"tools": ["a"]}, "embedder": {"tools": ["b"]}},
        {"nope": {"tools": ["a"]}},
    ],
)
def test_may_add_with_other_than_one_catalogue_type_is_refused(may_add: dict[str, Any]) -> None:
    assert _refused(_with("may_add", may_add)) == "may_add"


def test_may_add_with_a_key_besides_tools_is_refused() -> None:
    assert _refused(_with("may_add", {"chunker": {"tools": ["a"], "more": ["b"]}})) == (
        "may_add.chunker"
    )


@pytest.mark.parametrize(
    ("path", "value", "key"),
    [
        ("grow_when.above", 1.0, "grow_when.above"),
        ("grow_when.above", -0.1, "grow_when.above"),
        ("grow_when.above", True, "grow_when.above"),
        ("grow_when.min_inputs", 0, "grow_when.min_inputs"),
        ("grow_when.min_inputs", 1.5, "grow_when.min_inputs"),
        ("grow_when.writable_by", ["ops-metrics", ""], "grow_when.writable_by"),
        ("exam.pass", 0, "exam.pass"),
        ("exam.pass", 1.5, "exam.pass"),
        ("drafts_per_gap", 0, "drafts_per_gap"),
        ("shadow.min_inputs", False, "shadow.min_inputs"),
        ("budget", -1, "budget"),
        ("budget", True, "budget"),
        ("approval.grow", "sometimes", "approval.grow"),
        ("approval.promote", "auto", "approval.promote"),
        ("remove_when.above", 0, "remove_when.above"),
    ],
)
def test_a_value_out_of_range_or_of_the_wrong_type_is_refused(
    path: str, value: Any, key: str
) -> None:
    assert _refused(_with(path, value)) == key


def test_an_integer_is_accepted_where_a_number_is_asked_for() -> None:
    assert upstream_policy.parse(_with("exam.pass", 1)).budget == 2


def test_a_budget_of_zero_loads() -> None:
    assert upstream_policy.parse(_with("budget", 0)).budget == 0


@pytest.mark.parametrize(
    ("block", "value"),
    [
        ("grow_when", {"instrument": "x", "writable_by": [], "above": 0.1}),
        ("exam", {"pass": 1.0, "retries": 2}),
        ("approval", {"grow": "person"}),
    ],
)
def test_a_block_without_exactly_its_keys_is_refused(block: str, value: dict[str, Any]) -> None:
    assert _refused(_with(block, value)) == block
