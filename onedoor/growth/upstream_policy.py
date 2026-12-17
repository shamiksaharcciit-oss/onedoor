"""The upstream growth policy, format "0.1", and the replay inputs derived from it.

Written from oneLoop's POLICY-FORMAT.md (format "0.1") alone, by AI agents in this
programme, never from the upstream tool's code. The derivation must give exactly what
`python -m oneloop replay-inputs <policy> --tools-are-privileges | --tools-not-privileges`
gives; the golden files in `tests/growth/policy_format/` pin that.

Loading refuses anything the format does not understand, so a typo can never widen what
growth may do: every key is required, no other top-level key is allowed, there are no
defaults and no partial loads. A refusal is `PolicyFormatError`, naming the key at fault.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FORMAT = "0.1"
REPLAY_FORMAT = "0.2.0"
GROW_RULE = "R-grow"
"""The only budgeted rule a format "0.1" policy declares."""

_TOP_LEVEL = (
    "oneloop",
    "root_privilege",
    "catalogue",
    "installed",
    "may_add",
    "grow_when",
    "exam",
    "drafts_per_gap",
    "shadow",
    "budget",
    "approval",
    "remove_when",
)


class PolicyFormatError(ValueError):
    """An upstream policy file the format does not allow. Nothing is loaded."""

    def __init__(self, key: str, problem: str) -> None:
        super().__init__(f"{key}: {problem}")
        self.key = key


@dataclass(frozen=True)
class UpstreamPolicy:
    root_privilege: tuple[str, ...]
    catalogue: dict[str, tuple[str, ...]]
    installed: tuple[tuple[str, str], ...]
    """(name, type), in file order."""
    grown_from: str
    """The single `may_add` type."""
    tools: tuple[str, ...]
    instrument: str
    writable_by: tuple[str, ...]
    budget: int
    approval_grow: str
    approval_promote: str


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _text(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _text_list(key: str, value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(_text(member) for member in value):
        raise PolicyFormatError(key, "must be a list of non-empty strings")
    return tuple(value)


def _exact_keys(key: str, value: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise PolicyFormatError(key, f"must be a mapping with exactly {', '.join(keys)}")
    return value


def _number_in(
    key: str, value: Any, low: float, high: float, *, low_open: bool, high_open: bool
) -> None:
    if not _is_number(value):
        raise PolicyFormatError(key, "must be a number")
    if (value <= low if low_open else value < low) or (
        value >= high if high_open else value > high
    ):
        raise PolicyFormatError(key, "is out of range")


def _integer_at_least(key: str, value: Any, least: int) -> int:
    if not _is_integer(value) or value < least:
        raise PolicyFormatError(key, f"must be an integer of at least {least}")
    return int(value)


def parse(raw: Any) -> UpstreamPolicy:
    """Validate a parsed policy document against format "0.1"; all or nothing."""
    if not isinstance(raw, dict):
        raise PolicyFormatError("(file)", "must be one YAML mapping")
    missing = [key for key in _TOP_LEVEL if key not in raw]
    if missing:
        raise PolicyFormatError(missing[0], "is required")
    extra = sorted(set(raw) - set(_TOP_LEVEL), key=str)
    if extra:
        raise PolicyFormatError(str(extra[0]), "is not a key this format allows")
    if raw["oneloop"] != FORMAT or not isinstance(raw["oneloop"], str):
        raise PolicyFormatError("oneloop", f'must be exactly the string "{FORMAT}"')

    root = _text_list("root_privilege", raw["root_privilege"])

    catalogue_raw = raw["catalogue"]
    if not isinstance(catalogue_raw, dict) or not catalogue_raw:
        raise PolicyFormatError("catalogue", "must be a mapping of node type to a list")
    catalogue: dict[str, tuple[str, ...]] = {}
    for node_type, ceiling in catalogue_raw.items():
        if not _text(node_type):
            raise PolicyFormatError("catalogue", "a node type must be a non-empty string")
        caps = _text_list(f"catalogue.{node_type}", ceiling)
        if not set(caps) <= set(root):
            raise PolicyFormatError(f"catalogue.{node_type}", "must be a subset of root_privilege")
        catalogue[node_type] = caps

    installed_raw = raw["installed"]
    if not isinstance(installed_raw, list):
        raise PolicyFormatError("installed", "must be a list")
    installed: list[tuple[str, str]] = []
    for item in installed_raw:
        entry = _exact_keys("installed", item, ("name", "type"))
        if not _text(entry["name"]) or not _text(entry["type"]):
            raise PolicyFormatError("installed", "name and type must be non-empty strings")
        if entry["type"] not in catalogue:
            raise PolicyFormatError("installed", f"type {entry['type']!r} is not a catalogue key")
        installed.append((entry["name"], entry["type"]))

    may_add = raw["may_add"]
    if not isinstance(may_add, dict) or len(may_add) != 1:
        raise PolicyFormatError("may_add", "must be a mapping with exactly one entry")
    ((grown_from, grow_spec),) = may_add.items()
    if grown_from not in catalogue:
        raise PolicyFormatError("may_add", f"type {grown_from!r} is not a catalogue key")
    grow_spec = _exact_keys(f"may_add.{grown_from}", grow_spec, ("tools",))
    tools = _text_list(f"may_add.{grown_from}.tools", grow_spec["tools"])

    grow_when = _exact_keys(
        "grow_when", raw["grow_when"], ("instrument", "writable_by", "above", "min_inputs")
    )
    if not _text(grow_when["instrument"]):
        raise PolicyFormatError("grow_when.instrument", "must be a non-empty string")
    writable_by = _text_list("grow_when.writable_by", grow_when["writable_by"])
    _number_in("grow_when.above", grow_when["above"], 0, 1, low_open=False, high_open=True)
    _integer_at_least("grow_when.min_inputs", grow_when["min_inputs"], 1)

    exam = _exact_keys("exam", raw["exam"], ("pass",))
    _number_in("exam.pass", exam["pass"], 0, 1, low_open=True, high_open=False)
    _integer_at_least("drafts_per_gap", raw["drafts_per_gap"], 1)
    shadow = _exact_keys("shadow", raw["shadow"], ("min_inputs",))
    _integer_at_least("shadow.min_inputs", shadow["min_inputs"], 1)
    budget = _integer_at_least("budget", raw["budget"], 0)

    approval = _exact_keys("approval", raw["approval"], ("grow", "promote"))
    if approval["grow"] not in ("person", "auto"):
        raise PolicyFormatError("approval.grow", 'must be "person" or "auto"')
    if approval["promote"] != "person":
        raise PolicyFormatError("approval.promote", 'must be "person" in this version')
    remove_when = _exact_keys("remove_when", raw["remove_when"], ("above",))
    _number_in("remove_when.above", remove_when["above"], 0, 1, low_open=True, high_open=False)

    return UpstreamPolicy(
        root_privilege=root,
        catalogue=catalogue,
        installed=tuple(installed),
        grown_from=grown_from,
        tools=tools,
        instrument=grow_when["instrument"],
        writable_by=writable_by,
        budget=budget,
        approval_grow=approval["grow"],
        approval_promote=approval["promote"],
    )


def load(path: str | Path) -> UpstreamPolicy:
    return parse(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def replay_inputs(policy: UpstreamPolicy, *, tools_are_privileges: bool) -> dict[str, Any]:
    """The replay inputs, as POLICY-FORMAT.md section 2 derives them."""
    grown_type = f"{policy.grown_from}.grown"
    ceiling = policy.catalogue[policy.grown_from]
    grown = sorted(set(ceiling) & set(policy.tools)) if tools_are_privileges else list(ceiling)
    catalogue = {node_type: list(caps) for node_type, caps in policy.catalogue.items()}
    catalogue[grown_type] = grown
    return {
        "format": REPLAY_FORMAT,
        "root_privilege": list(policy.root_privilege),
        "budgets": {GROW_RULE: str(policy.budget)},
        "grown_type": grown_type,
        "catalogue": catalogue,
    }
