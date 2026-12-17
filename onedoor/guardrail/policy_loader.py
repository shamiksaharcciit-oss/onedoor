"""Seed and validate the policy table from ``config/policies.yaml`` at boot.

Fail-closed: a Tier-1 policy without a registered compensating command is
rejected (invariant 10 — if there's no reversal, it cannot be Tier 1). Loading is
idempotent (upsert), so repeated boots converge to the file's contents.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import warnings
from decimal import Decimal
from ipaddress import ip_network
from pathlib import Path
from typing import Any

import yaml

from onedoor.guardrail import opaque_hosts, urlcanon
from onedoor.guardrail import policy as policy_module
from onedoor.guardrail.models import Caps, EffectPolicy, Policy, Tier
from onedoor.store.clock import now_utc, to_iso

log = logging.getLogger("onedoor.guardrail.policy_loader")


def _policy_from_entry(entry: dict[str, Any]) -> Policy:
    return Policy.model_validate(entry)


def validate_policy(policy: Policy, *, known_action_types: frozenset[str] | None = None) -> None:
    # Every tier that executes without a human needs a registered reversal, not
    # just Tier 1. A budget does not make an irreversible action safe to automate.
    if policy.tier in (Tier.AUTO, Tier.AUTO_CAPPED) and not policy.compensating_command:
        raise ValueError(
            f"policy '{policy.action_type}' is Tier {int(policy.tier)} (auto-executing) "
            "but has no compensating_command (no reversal => cannot auto-execute)"
        )
    # A compensating_command that names nothing is a fiction: the policy loads
    # clean, and nothing notices until an actual undo is attempted and finds
    # nowhere to go. `known_action_types`, when given, is every action type
    # this load already knows about -- the ones already in the table, and
    # every other policy in the same file, so a pair of policies that name
    # each other's own action type as their own reversal (the common shape)
    # validates regardless of which one is checked first. `None` (every
    # caller before this check existed, and `upsert`'s own direct calls,
    # which validate one policy with no view of what else exists) skips the
    # check entirely rather than rejecting a policy for a fact nobody gave it
    # the means to know.
    if (
        known_action_types is not None
        and policy.compensating_command  # same falsy check as the presence rule above --
        # an empty string means "no reversal" here too, not a target to resolve
        and policy.compensating_command not in known_action_types
    ):
        raise ValueError(
            f"policy '{policy.action_type}' declares compensating_command "
            f"'{policy.compensating_command}', which names no known action "
            "type -- declare a policy for it (in this file, or already "
            "loaded) before an undo of this action has anywhere to go"
        )
    # A euro cap needs a resolvable amount. Declaring `cost_param` is the only
    # way policy can supply one, and a parameter that may be absent is not a
    # source -- so it must also be required. The alternative, an amount the
    # engine cannot find, was silently treated as zero and passed every budget.
    if policy.cost_param is not None and policy.cost_param not in policy.bounds.required:
        raise ValueError(
            f"policy '{policy.action_type}' declares cost_param "
            f"'{policy.cost_param}' but does not list it under bounds.required "
            "(an absent amount is not a zero amount)"
        )
    # known_values (0.15): one param in both known_values (hold an unlisted
    # value) and bounds.enum (deny it) would be two answers to one question --
    # neither may win silently. A blank value can never be a value a person
    # expects, and is almost certainly a typo. An EMPTY list is allowed: it
    # holds every value of that param, by design.
    if policy.known_values is not None:
        both = sorted(set(policy.known_values) & set(policy.bounds.enum))
        if both:
            raise ValueError(
                f"policy '{policy.action_type}' names {', '.join(both)} in both "
                "known_values (an unlisted value is held) and bounds.enum (an unlisted "
                "value is denied) -- declare each param in one of them"
            )
        for param, values in policy.known_values.items():
            if not param.strip():
                raise ValueError(
                    f"policy '{policy.action_type}' declares a blank param name in known_values"
                )
            if any(not v.strip() for v in values):
                raise ValueError(
                    f"policy '{policy.action_type}' declares a blank value under "
                    f"known_values.{param}"
                )
    for rule in policy.param_effects:
        if rule.pattern is not None:
            try:
                re.compile(rule.pattern)
            except re.error as exc:
                raise ValueError(
                    f"policy '{policy.action_type}' param_effects pattern "
                    f"{rule.pattern!r} does not compile: {exc}"
                ) from exc
        if rule.url is not None:
            # Validate the URL rule when the POLICY is written, not when a request
            # arrives. An unencodable host or a malformed CIDR is an authoring error,
            # and discovering it at decision time would turn one bad policy line into
            # a stream of runtime denials with no obvious cause.
            for host in rule.url.hosts:
                try:
                    urlcanon.canonicalize(f"https://{host}/")
                except urlcanon.CanonicalizationError as exc:
                    raise ValueError(
                        f"policy '{policy.action_type}' declares an uninterpretable "
                        f"host {host!r} in a param_effects url rule: {exc}"
                    ) from exc
            for cidr in rule.url.cidrs:
                try:
                    ip_network(cidr, strict=False)
                except ValueError as exc:
                    raise ValueError(
                        f"policy '{policy.action_type}' declares an invalid CIDR "
                        f"{cidr!r} in a param_effects url rule: {exc}"
                    ) from exc
            opaque = rule.url.opaque
            if opaque is not None:
                for host in opaque.extra:
                    try:
                        opaque_hosts.declared_members([host])
                    except urlcanon.CanonicalizationError as exc:
                        raise ValueError(
                            f"policy '{policy.action_type}' declares an uninterpretable "
                            f"opaque host {host!r}: {exc}"
                        ) from exc
                if not opaque.builtin and not opaque.extra:
                    raise ValueError(
                        f"policy '{policy.action_type}' declares an opaque block with "
                        f"the builtin list off and no extra hosts -- it names no host "
                        f"at all, and a declaration that declares nothing is almost "
                        f"certainly not what was meant (omit the block to turn the "
                        f"mechanism off)"
                    )
            if not rule.url.hosts and not rule.url.cidrs:
                raise ValueError(
                    f"policy '{policy.action_type}' declares a param_effects url rule "
                    f"with neither hosts nor cidrs -- it can never match, and a rule "
                    f"that can never match is almost certainly not what was meant"
                )


def upsert_effect(conn: sqlite3.Connection, ep: EffectPolicy) -> None:
    conn.execute(
        "INSERT INTO effect_policies (effect, min_tier, caps_json, updated_at) "
        "VALUES (?,?,?,?) "
        "ON CONFLICT(effect) DO UPDATE SET min_tier=excluded.min_tier,"
        " caps_json=excluded.caps_json, updated_at=excluded.updated_at",
        (
            ep.effect,
            int(ep.min_tier) if ep.min_tier is not None else None,
            ep.caps.model_dump_json(),
            to_iso(now_utc()),
        ),
    )
    record_snapshot(conn)


def _require_sensitive_params_column(conn: sqlite3.Connection) -> None:
    """Refuses outright, by name, rather than writing a policy whose
    `sensitive_params` silently never reaches the column meant to carry it.
    A connection that has not yet run migration 0058 has no such column at
    all -- not a value to fall back on, a thing that is simply not there --
    so continuing would mean building the INSERT's own parameter list one
    column short of what it names, not degrading gracefully.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(policies)")}
    for column, migration in (
        ("sensitive_params_json", "0058_policy_sensitive_params.sql"),
        ("known_values_json", "0060_policy_known_values.sql"),
    ):
        if column not in columns:
            raise RuntimeError(
                f"policies.{column} is missing on this connection -- it has "
                f"not run migration {migration} yet. Run "
                "onedoor.store.db.run_migrations(conn) (or Database(path).init()) before "
                "calling upsert()."
            )


def upsert(conn: sqlite3.Connection, policy: Policy) -> None:
    validate_policy(policy)
    _require_sensitive_params_column(conn)
    conn.execute(
        "INSERT INTO policies ("
        " action_type, tier, bounds_json, caps_json, effects_json, param_effects_json,"
        " dry_run, dry_run_until,"
        " compensating_command, cost_param, undo_window_seconds, requires_step_up,"
        " requires_external_authorization, present_bound, bound_permit_action_type,"
        " untrusted_params_json, sensitive_params_json, sequence_json, approval_json,"
        " approval_notify_json, known_values_json, updated_at"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(action_type) DO UPDATE SET "
        " tier=excluded.tier, bounds_json=excluded.bounds_json, caps_json=excluded.caps_json,"
        " effects_json=excluded.effects_json, param_effects_json=excluded.param_effects_json,"
        " dry_run=excluded.dry_run, dry_run_until=excluded.dry_run_until,"
        " compensating_command=excluded.compensating_command,"
        " cost_param=excluded.cost_param,"
        " undo_window_seconds=excluded.undo_window_seconds,"
        " requires_step_up=excluded.requires_step_up,"
        " requires_external_authorization=excluded.requires_external_authorization,"
        " present_bound=excluded.present_bound,"
        " bound_permit_action_type=excluded.bound_permit_action_type,"
        " untrusted_params_json=excluded.untrusted_params_json,"
        " sensitive_params_json=excluded.sensitive_params_json,"
        " sequence_json=excluded.sequence_json,"
        " approval_json=excluded.approval_json,"
        " approval_notify_json=excluded.approval_notify_json,"
        " known_values_json=excluded.known_values_json,"
        " updated_at=excluded.updated_at",
        (
            policy.action_type,
            int(policy.tier),
            policy.bounds.model_dump_json(),
            policy.caps.model_dump_json(),
            json.dumps(policy.effects),
            json.dumps([r.model_dump() for r in policy.param_effects]),
            int(policy.dry_run),
            to_iso(policy.dry_run_until) if policy.dry_run_until else None,
            policy.compensating_command,
            policy.cost_param,
            policy.undo_window_seconds,
            int(policy.requires_step_up),
            int(policy.requires_external_authorization),
            policy.present_bound,
            policy.bound_permit_action_type,
            policy.untrusted_params.model_dump_json() if policy.untrusted_params else None,
            json.dumps(policy.sensitive_params),
            policy.sequence.model_dump_json() if policy.sequence else None,
            policy.approval.model_dump_json() if policy.approval else None,
            policy.approval_notify.model_dump_json() if policy.approval_notify else None,
            json.dumps(policy.known_values, sort_keys=True)
            if policy.known_values is not None
            else None,
            to_iso(now_utc()),
        ),
    )
    record_snapshot(conn)


class _DecimalSafeLoader(yaml.SafeLoader):
    """A SafeLoader that yields `Decimal` where PyYAML would yield `float`.

    E10 applies to policy YAML as explicitly as it applies to the wire: *or bounds
    compare a Decimal against a float and the money-through-a-float defect reopens*.
    A policy written `max: 500.10` must mean exactly 500.10, not the double nearest
    to it -- otherwise the bound admits anything that rounds onto it.
    """


def _decimal_constructor(loader: yaml.SafeLoader, node: yaml.Node) -> object:
    value = loader.construct_scalar(node)  # type: ignore[arg-type]
    text = str(value)
    lowered = text.lower().lstrip("+-")
    if lowered in {".inf", ".nan"} or "inf" in lowered or "nan" in lowered:
        # E10: NaN and Infinity are malformed input, never silently accepted.
        raise yaml.constructor.ConstructorError(
            None, None, f"non-finite number in policy: {text!r}", node.start_mark
        )
    return Decimal(text)


_DecimalSafeLoader.add_constructor("tag:yaml.org,2002:float", _decimal_constructor)


def _safe_load_decimal(text: str) -> dict[str, Any]:
    """Load policy YAML with numbers as Decimal. Shape-checked, not trusted."""
    loaded = yaml.load(text, Loader=_DecimalSafeLoader)  # noqa: S506 - SafeLoader subclass
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ValueError(f"policy file must be a mapping, got {type(loaded).__name__}")
    return loaded


def load_file(conn: sqlite3.Connection, path: str | Path) -> int:
    """Load and upsert all policies from a YAML file. Validates before writing any.

    Returns the number of policies loaded. Raises before mutating the table if any
    entry is invalid (fail-closed — no partial population).
    """
    raw = _safe_load_decimal(Path(path).read_text(encoding="utf-8")) or {}
    entries = raw.get("policies", [])
    policies = [_policy_from_entry(e) for e in entries]
    known_action_types = frozenset(
        {row["action_type"] for row in conn.execute("SELECT action_type FROM policies")}
        | {p.action_type for p in policies}
    )
    for policy in policies:  # validate all first
        validate_policy(policy, known_action_types=known_action_types)
    effect_entries = raw.get("effects", {}) or {}
    effect_policies = [
        EffectPolicy(
            effect=name,
            min_tier=Tier(int(cfg["min_tier"])) if cfg.get("min_tier") is not None else None,
            caps=Caps.model_validate(cfg.get("caps", {}) or {}),
        )
        for name, cfg in effect_entries.items()
    ]
    growth_workflows = _load_growth(conn, raw.get("growth"), Path(path).parent)
    for policy in policies:  # then write
        upsert(conn, policy)
    for ep in effect_policies:
        upsert_effect(conn, ep)
    for workflow in growth_workflows.values():
        conn.execute(
            "INSERT INTO growth_policies (workflow, config_json, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(workflow) DO UPDATE SET config_json=excluded.config_json,"
            " updated_at=excluded.updated_at",
            (workflow.workflow, workflow.config_json(), to_iso(now_utc())),
        )
    if growth_workflows:
        # The growth rows were written after the policies' own upserts took their
        # snapshots, so take one now: the version in force names this growth
        # configuration, on every boot, not only after the next policy edit.
        record_snapshot(conn)
    _verify_growth_records(conn)
    # 0.14.0: tier 0 (OBSERVE) now honours `dry_run`, which it never checked
    # before -- a policy in this file that is still rehearsing because it was
    # never given `dry_run: false` gets named here, once, at the one moment
    # (a boot) every caller of this function already represents: the
    # service, the MCP gateway, and `onedoor.integrations.langchain_middleware.
    # open_engine` all load their policy file through this exact function, so
    # one check here reaches all three plus anyone calling it as a library.
    for observer in policy_module.dry_run_observers(policies, now_utc()):
        message = policy_module.dry_run_observer_message(observer)
        # Both, not either: a Python warning is filtered (or silenced
        # entirely by -W ignore / PYTHONWARNINGS) in plenty of real
        # deployments that never touch this codebase's own test suite --
        # the service's own startup log is where an operator actually
        # looks, and warnings.warn alone cannot reach it.
        warnings.warn(message, stacklevel=2)
        log.warning(message)
    return len(policies)


def _load_growth(conn: sqlite3.Connection, section: Any, base_dir: Path) -> dict[str, Any]:
    """The `growth:` section (onedoor 0.15), validated before anything is written.

    Each workflow's upstream policy file is read and its replay inputs derived
    (`onedoor.growth.policy`). A workflow that already has a growth record must still
    replay, whole, under the inputs this load derives: a budget lowered below what was
    spent, or a root privilege or catalogue changed under existing nodes, refuses the
    whole load, as the format's own engine refuses to start on a record its policy cannot
    satisfy. The way forward is a new workflow, with a new genesis.
    """
    if section is None:
        return {}
    from onedoor.growth import policy as growth_policy
    from onedoor.growth import record as growth_record

    workflows = growth_policy.load_section(section, base_dir)
    for name, workflow in workflows.items():
        if not growth_record.has_events(conn, name):
            continue
        replayed = growth_record.replay(
            growth_record.events(conn, name),
            growth_record.Inputs.from_replay_inputs(workflow.replay_inputs),
        )
        if isinstance(replayed, dict):
            raise ValueError(
                f"growth workflow {name!r}: its existing record does not replay under this "
                f"policy ({replayed}); a policy change the record cannot satisfy needs a new "
                "workflow"
            )
    return workflows


def _verify_growth_records(conn: sqlite3.Connection) -> None:
    """At every boot: each growth workflow's stored graph and budget spend must equal a
    fresh replay of its record under its stored configuration. A mismatch is a corrupt
    record or a corrupt table, and nothing starts on it (`GrowthRecordError`)."""
    from onedoor.growth import policy as growth_policy
    from onedoor.growth import record as growth_record

    for config in _growth_rows(conn):
        workflow = growth_policy.from_config(config)
        if growth_record.has_events(conn, workflow.workflow):
            growth_record.verify(
                conn,
                workflow.workflow,
                growth_record.Inputs.from_replay_inputs(workflow.replay_inputs),
            )


SNAPSHOT_SCHEMA = "onedoor/policy-snapshot/2"
"""Which canonicalisation produced a `version_hash`.

From 0.4.0 the snapshot renders decimals through the canonical renderer, so `100`,
`100.00` and `1E+2` all record as `100` and hash identically. The consequence is that
an UNCHANGED policy set gets a new hash once, on upgrade -- and disclosure alone does
not make that hash diff *attributable*. Recording the schema lets a reader tell
"renderer changed, rules did not" from "rules changed", from the record rather than
from memory of when the upgrade happened.

Absent means schema 1, by the same absent-value rule as an unstamped `protocol`
column meaning aadp/0.1: pre-0.4.0 rows carry NULL and were hashed under Pydantic's
default rendering, which preserved authored scale and stored numeric bounds as IEEE
doubles.

Once a hash's preimage includes a canonicalisation, the canonicalisation's identity
is part of what the hash means -- a preimage whose definition is not recorded is
re-derivable only by someone who already knows which definition was in force.
"""


def _normalized_snapshot(conn: sqlite3.Connection) -> str:
    """The whole policy set as canonical JSON: sorted keys, stable ordering.

    Canonical form matters — the hash must change when the *rules* change and not
    when a dict happens to serialize in a different order.
    """
    policies = [
        {k: row[k] for k in row.keys() if k != "updated_at"}
        for row in conn.execute("SELECT * FROM policies ORDER BY action_type")
    ]
    effects = [
        {k: row[k] for k in row.keys() if k != "updated_at"}
        for row in conn.execute("SELECT * FROM effect_policies ORDER BY effect")
    ]
    snapshot: dict[str, Any] = {"policies": policies, "effects": effects}
    # The growth section (onedoor 0.15) joins the snapshot only when a workflow exists, so
    # a policy set with no growth workflow keeps exactly the hash it had before.
    growth = _growth_rows(conn)
    if growth:
        snapshot["growth"] = growth
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"))


def _growth_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='growth_policies'"
    ).fetchone()
    if exists is None:
        return []
    return [
        json.loads(row["config_json"])
        for row in conn.execute("SELECT config_json FROM growth_policies ORDER BY workflow")
    ]


def record_snapshot(conn: sqlite3.Connection) -> str:
    """Record the current policy set as a version and return its hash.

    Idempotent: an unchanged policy set yields the same hash and inserts nothing.
    Reverting an edit therefore re-uses the original version row, which is correct —
    the rules genuinely are the same — while the audit log still shows every
    decision made in between under the intervening hash.
    """
    snapshot = _normalized_snapshot(conn)
    version = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
    policy_module.invalidate(conn)  # this connection just wrote; data_version will not tell it
    stamp = to_iso(now_utc())
    conn.execute(
        "INSERT OR IGNORE INTO policy_versions "
        "(version_hash, snapshot_json, created_at, snapshot_schema) "
        "VALUES (?,?,?,?)",
        (version, snapshot, stamp, SNAPSHOT_SCHEMA),
    )
    conn.execute(
        "INSERT INTO policy_current (id, version_hash, updated_at) VALUES (1,?,?) "
        "ON CONFLICT(id) DO UPDATE SET version_hash=excluded.version_hash,"
        " updated_at=excluded.updated_at",
        (version, stamp),
    )
    return version


def current_version(conn: sqlite3.Connection) -> str | None:
    """The hash of the policy set currently in force, or None if never recorded.

    Reads the pointer rather than the newest ``policy_versions`` row: an edit that
    is reverted re-uses the original version, and "most recently inserted" would
    then name the intervening one.
    """
    row = conn.execute("SELECT version_hash FROM policy_current WHERE id=1").fetchone()
    return row["version_hash"] if row else None


def snapshot_for(conn: sqlite3.Connection, version_hash: str) -> str | None:
    """The exact policy set behind a recorded version — the re-derivation input."""
    row = conn.execute(
        "SELECT snapshot_json FROM policy_versions WHERE version_hash=?", (version_hash,)
    ).fetchone()
    return row["snapshot_json"] if row else None
