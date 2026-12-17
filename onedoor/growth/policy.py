"""onedoor's `growth:` policy section: one entry per workflow, loaded all or nothing.

Each workflow names its upstream policy file (format "0.1") and how the host grants
privileges, and onedoor derives the replay inputs from that file exactly as the upstream tool's own
`replay-inputs` command does (`upstream_policy.replay_inputs`). onedoor keeps no copy of the
root privilege, catalogue or budgets beside the derivation, so the two cannot drift.

The section also declares:

- **instruments**: instrument -> the principals that can write it. This is the only source
  of an event's `condition.writable_by`; a caller never supplies it. An entry `X` covers the
  instrument `X` and every `X.<anything>`, since the growth client writes instruments per input class
  (`parse_error_rate.pdf`); the longest matching entry wins. For a growth workflow every
  entry's writers must equal the policy's `grow_when.writable_by`, except the install
  instrument `operator.install`, which only `operator` writes.
- **rules**: the five rule ids the growth client writes (`R-install`, `R-grow`, `R-promote`,
  `R-remove`, `R-requalify`), each with its `version`, `production`, `composition_check`
  and `tier`. A tier may be stricter than the upstream policy's, never weaker: a policy whose
  growth needs a person (`approval.grow: person`) requires `R-grow` at `confirm`;
  `R-promote` is always `confirm` (promotion always needs a person in format "0.1");
  `R-install` is written only by the install command, at `confirm`; `R-remove` and
  `R-requalify` only shrink, so any tier is allowed.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from onedoor.growth import upstream_policy
from onedoor.growth.checker import TIERS
from onedoor.growth.console import ConsoleConfig, ConsoleConfigError

RULE_IDS = ("R-install", "R-grow", "R-promote", "R-remove", "R-requalify")
EXAM_INSTRUMENT = "exam_pass_rate"
INSTALL_INSTRUMENT = "operator.install"
INSTALL_WRITERS = ("operator",)
_ALWAYS_CONFIRM = ("R-install", "R-promote")
_WORKFLOW_KEYS = (
    "oneloop_policy",
    "tools_are_privileges",
    "instruments",
    "rules",
    "requesters",
    "capabilities",
    "console",
)
_RULE_FIELDS = ("version", "production", "composition_check", "tier")


class GrowthPolicyError(ValueError):
    """A `growth:` section onedoor refuses to load. Nothing from it is loaded."""

    def __init__(self, key: str, problem: str) -> None:
        super().__init__(f"{key}: {problem}")
        self.key = key


@dataclass(frozen=True)
class RuleSpec:
    version: str
    production: str
    composition_check: str
    tier: str


@dataclass(frozen=True)
class WorkflowGrowth:
    workflow: str
    upstream: upstream_policy.UpstreamPolicy
    tools_are_privileges: bool
    replay_inputs: dict[str, Any]
    instruments: dict[str, tuple[str, ...]]
    rules: dict[str, RuleSpec]
    requesters: tuple[str, ...]
    """The principal names allowed to ask for growth in this workflow (a named decide key's
    name). The event's `requester` is the name, never a key or its fingerprint."""
    capabilities: dict[str, str]
    """action type -> the capability it needs: what a grown node's privilege is checked
    against when it asks onedoor to decide an action. An unmapped action type, from a
    grown node, is refused."""
    console: ConsoleConfig
    """Where the workflow's record is uploaded and its confirm answers read: the console's
    URL, and where its bearer token is (an environment variable or a file; never the token
    itself, which is never in a policy file, a row, an export or a log line)."""
    oneloop_text: str
    """The upstream policy file's text, exactly as read: what the derivation came from."""

    @property
    def oneloop_sha256(self) -> str:
        return hashlib.sha256(self.oneloop_text.encode("utf-8")).hexdigest()

    def config(self) -> dict[str, Any]:
        """The workflow's canonical configuration, as stored and as snapshotted: enough to
        rebuild it (`from_config`) and to re-derive its replay inputs."""
        return {
            "workflow": self.workflow,
            "oneloop_policy_text": self.oneloop_text,
            "oneloop_policy_sha256": self.oneloop_sha256,
            "tools_are_privileges": self.tools_are_privileges,
            "replay_inputs": self.replay_inputs,
            "instruments": {k: list(v) for k, v in sorted(self.instruments.items())},
            "requesters": list(self.requesters),
            "capabilities": dict(sorted(self.capabilities.items())),
            "console": {
                k: v
                for k, v in (
                    ("url", self.console.url),
                    ("token_env", self.console.token_env),
                    ("token_file", self.console.token_file),
                    ("ca_file", self.console.ca_file),
                )
                if v is not None
            },
            "rules": {
                k: {
                    "version": r.version,
                    "production": r.production,
                    "composition_check": r.composition_check,
                    "tier": r.tier,
                }
                for k, r in sorted(self.rules.items())
            },
        }

    def config_json(self) -> str:
        return json.dumps(self.config(), sort_keys=True, separators=(",", ":"))

    def instrument_entry(self, instrument: str) -> str | None:
        """The table entry covering `instrument`: itself, or the longest `X` with
        `instrument` starting `X.`. None when no entry covers it."""
        best: str | None = None
        for entry in self.instruments:
            if (instrument == entry or instrument.startswith(entry + ".")) and (
                best is None or len(entry) > len(best)
            ):
                best = entry
        return best

    def writers_for(self, instrument: str) -> tuple[str, ...] | None:
        entry = self.instrument_entry(instrument)
        return None if entry is None else self.instruments[entry]


def _text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _instrument_name_ok(name: Any) -> bool:
    return _text(name) and all(part != "" for part in str(name).split("."))


def _load_instruments(
    key: str, raw: Any, policy: upstream_policy.UpstreamPolicy
) -> dict[str, tuple[str, ...]]:
    if not isinstance(raw, dict):
        raise GrowthPolicyError(key, "must be a mapping of instrument to writers")
    table: dict[str, tuple[str, ...]] = {}
    for name, writers in raw.items():
        if not _instrument_name_ok(name):
            raise GrowthPolicyError(key, f"{name!r} is not an instrument name")
        if not isinstance(writers, list) or not all(_text(w) for w in writers):
            raise GrowthPolicyError(f"{key}.{name}", "must be a list of non-empty strings")
        table[name] = tuple(writers)
    for required in (policy.instrument, EXAM_INSTRUMENT, INSTALL_INSTRUMENT):
        if required not in table:
            raise GrowthPolicyError(f"{key}.{required}", "must be declared")
    for name, writers in table.items():
        expected = INSTALL_WRITERS if name == INSTALL_INSTRUMENT else policy.writable_by
        if set(writers) != set(expected):
            raise GrowthPolicyError(f"{key}.{name}", f"writers must equal {sorted(set(expected))}")
    return table


def _load_rules(key: str, raw: Any, policy: upstream_policy.UpstreamPolicy) -> dict[str, RuleSpec]:
    if not isinstance(raw, dict):
        raise GrowthPolicyError(key, "must be a mapping of rule id to its declaration")
    for rule_id in raw:
        if rule_id not in RULE_IDS:
            raise GrowthPolicyError(f"{key}.{rule_id}", "is not a rule this workflow writes")
    rules: dict[str, RuleSpec] = {}
    for rule_id in RULE_IDS:
        body = raw.get(rule_id)
        if body is None:
            raise GrowthPolicyError(f"{key}.{rule_id}", "must be declared")
        if not isinstance(body, dict) or set(body) != set(_RULE_FIELDS):
            raise GrowthPolicyError(
                f"{key}.{rule_id}", f"must have exactly {', '.join(_RULE_FIELDS)}"
            )
        for field in ("version", "production", "composition_check"):
            if not _text(body[field]):
                raise GrowthPolicyError(f"{key}.{rule_id}", f"{field} must be a non-empty string")
        tier = body["tier"]
        tier_key = f"{key}.{rule_id}.tier"
        if tier not in TIERS:
            raise GrowthPolicyError(tier_key, f"must be one of {sorted(TIERS)}")
        if rule_id in _ALWAYS_CONFIRM and tier != "confirm":
            raise GrowthPolicyError(tier_key, "must be confirm")
        if rule_id == "R-grow" and policy.approval_grow == "person" and tier != "confirm":
            raise GrowthPolicyError(
                tier_key, "must be confirm: the upstream policy's growth needs a person"
            )
        rules[rule_id] = RuleSpec(
            body["version"], body["production"], body["composition_check"], tier
        )
    return rules


def _load_workflow(workflow: str, raw: Any, base_dir: Path) -> WorkflowGrowth:
    if not isinstance(raw, dict) or set(raw) != set(_WORKFLOW_KEYS):
        raise GrowthPolicyError(workflow, f"must have exactly {', '.join(_WORKFLOW_KEYS)}")
    flag = raw["tools_are_privileges"]
    if not isinstance(flag, bool):
        raise GrowthPolicyError(f"{workflow}.tools_are_privileges", "must be true or false")
    path_value = raw["oneloop_policy"]
    if not _text(path_value):
        raise GrowthPolicyError(f"{workflow}.oneloop_policy", "must name a file")
    path = (base_dir / path_value).resolve()
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as undecodable:
        raise GrowthPolicyError(f"{workflow}.oneloop_policy", "is not UTF-8") from undecodable
    except FileNotFoundError as missing:
        raise GrowthPolicyError(f"{workflow}.oneloop_policy", f"{path} not found") from missing
    return _build(workflow, raw, text)


def _build(workflow: str, raw: dict[str, Any], text: str) -> WorkflowGrowth:
    flag = raw["tools_are_privileges"]
    if not isinstance(flag, bool):
        raise GrowthPolicyError(f"{workflow}.tools_are_privileges", "must be true or false")
    try:
        policy = upstream_policy.parse(yaml.safe_load(text))
    except upstream_policy.PolicyFormatError as refused:
        raise GrowthPolicyError(f"{workflow}.oneloop_policy", str(refused)) from refused
    except yaml.YAMLError as unreadable:
        raise GrowthPolicyError(f"{workflow}.oneloop_policy", "is not valid YAML") from unreadable
    return WorkflowGrowth(
        workflow=workflow,
        upstream=policy,
        tools_are_privileges=flag,
        replay_inputs=upstream_policy.replay_inputs(policy, tools_are_privileges=flag),
        instruments=_load_instruments(f"{workflow}.instruments", raw["instruments"], policy),
        rules=_load_rules(f"{workflow}.rules", raw["rules"], policy),
        requesters=_load_requesters(f"{workflow}.requesters", raw["requesters"]),
        capabilities=_load_capabilities(f"{workflow}.capabilities", raw["capabilities"], policy),
        console=_load_console(f"{workflow}.console", raw["console"]),
        oneloop_text=text,
    )


def _load_console(key: str, raw: Any) -> ConsoleConfig:
    allowed = {"url", "token_env", "token_file", "ca_file"}
    if not isinstance(raw, dict) or not set(raw) <= allowed or "url" not in raw:
        raise GrowthPolicyError(key, f"must be a mapping with url and some of {sorted(allowed)}")
    if not all(_text(v) for v in raw.values()):
        raise GrowthPolicyError(key, "every value must be a non-empty string")
    config = ConsoleConfig(
        url=raw["url"],
        token_env=raw.get("token_env"),
        token_file=raw.get("token_file"),
        ca_file=raw.get("ca_file"),
    )
    try:
        config.validate()
    except ConsoleConfigError as bad:
        raise GrowthPolicyError(key, str(bad)) from bad
    return config


def _load_requesters(key: str, raw: Any) -> tuple[str, ...]:
    from onedoor.service.key_store import KeyStoreError, validate_principal

    if not isinstance(raw, list) or not raw:
        raise GrowthPolicyError(key, "must be a non-empty list of principal names")
    for name in raw:
        try:
            validate_principal(name)
        except KeyStoreError as bad:
            raise GrowthPolicyError(key, str(bad)) from bad
    if len(set(raw)) != len(raw):
        raise GrowthPolicyError(key, "names a principal twice")
    return tuple(raw)


def _load_capabilities(
    key: str, raw: Any, policy: upstream_policy.UpstreamPolicy
) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise GrowthPolicyError(key, "must be a mapping of action type to capability")
    table: dict[str, str] = {}
    for action_type, capability in raw.items():
        if not _text(action_type) or not _text(capability):
            raise GrowthPolicyError(key, "action types and capabilities must be non-empty strings")
        if capability not in policy.root_privilege:
            raise GrowthPolicyError(
                f"{key}.{action_type}", f"{capability!r} is not in the root privilege"
            )
        table[action_type] = capability
    return table


def from_config(config: dict[str, Any]) -> WorkflowGrowth:
    """Rebuild a workflow from its stored configuration, validating it again exactly as
    the `growth:` section was validated: a stored row is never trusted on its own word."""
    workflow = config["workflow"]
    raw = {
        "tools_are_privileges": config["tools_are_privileges"],
        "instruments": config["instruments"],
        "rules": config["rules"],
        "requesters": config["requesters"],
        "capabilities": config["capabilities"],
        "console": config["console"],
    }
    built = _build(workflow, raw, config["oneloop_policy_text"])
    if built.config() != config:
        raise GrowthPolicyError(workflow, "the stored configuration does not rebuild to itself")
    return built


def load_section(section: Any, base_dir: Path) -> dict[str, WorkflowGrowth]:
    """Validate a whole `growth:` section; an upstream policy path is relative to `base_dir`
    (the directory of the policy file that holds the section)."""
    if not isinstance(section, dict) or not all(_text(name) for name in section):
        raise GrowthPolicyError("growth", "must be a mapping of workflow id to its declaration")
    return {name: _load_workflow(name, body, base_dir) for name, body in section.items()}
