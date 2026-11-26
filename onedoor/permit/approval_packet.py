"""The approval packet, format `onedoor-approval-packet/1`
(docs/approval-packet-v1.md). Pure: no DB, no `Policy` lookup -- every input
the packet needs is passed in by the caller, already resolved."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from onedoor._vendor.canonical import canon_datetime, canon_decimal
from onedoor.permit import jcs

FORMAT = "onedoor-approval-packet/1"

PACKET_DOMAIN_TAG = b"aadp:approval-packet:v1"
"""New; parallel to and distinct from `action_digest`'s own `aadp:action:v1`
(permit/action.py:27) -- so the two digests can never collide on a
similar-shaped object (spec Section 6)."""

SENSITIVE_PARAM_DOMAIN_TAG = b"aadp:approval-param:v1"
"""New; parallel to and distinct from both `PACKET_DOMAIN_TAG` and
`action_digest`'s own tag (spec Section 3)."""


def _render_numbers(value: object) -> object:
    """Section 4, applied throughout a structure: every `Decimal`, at any
    depth, becomes its `canon_decimal` string; every `int` (bool included --
    `bool` is checked by nothing here since it is never rendered) passes
    through unchanged; everything else is returned as-is."""
    if isinstance(value, Decimal):
        return canon_decimal(value)
    if isinstance(value, dict):
        return {k: _render_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_numbers(v) for v in value]
    return value


def redact_param(value: object) -> dict[str, Any]:
    """Section 3: the two-member object that replaces a sensitive value in
    the packet's own copy of `params`. `value` is the real, plaintext value
    -- not yet rendered -- since a value that is itself an object or array
    may carry a number at any depth, and every one of them is rendered per
    Section 4 before the digest is taken, never after.
    """
    rendered = _render_numbers(value)
    body = SENSITIVE_PARAM_DOMAIN_TAG + b"\x00" + jcs.canonical_bytes(rendered)
    digest = hashlib.sha256(body).digest()
    return {
        "onedoor_redacted": True,
        "digest": "sha-256=:" + base64.b64encode(digest).decode("ascii") + ":",
    }


def build_packet(
    *,
    approval_id: int,
    action_type: str,
    tier: str,
    rule: str,
    params: Mapping[str, Any],
    proposed_by: str | None,
    cost_eur: Decimal,
    created_at: datetime,
    expires_at: datetime,
    policy_version: str,
) -> dict[str, Any]:
    """Section 1: the eleven-member packet.

    `params` must already have every `Policy.sensitive_params` path replaced
    per Section 3 (`resolve_sensitive_paths`) -- this function does not
    consult a policy at all, sensitive or otherwise. It still renders every
    number left in `params` per Section 4, the same as every other quantity
    here, since redaction and number-rendering are independent steps (a
    param can carry a number that is not sensitive).

    `tier`, `rule` and `policy_version` are the caller's to supply -- Section
    1 sources them from this approval's own `PROPOSED` decision row, never
    from a live policy lookup, and this function does not know where they
    came from.
    """
    return {
        "format": FORMAT,
        "approval_id": approval_id,
        "action_type": action_type,
        "tier": tier,
        "rule": rule,
        "params": _render_numbers(dict(params)),
        "proposed_by": proposed_by,
        "cost_eur": canon_decimal(cost_eur),
        "created_at": canon_datetime(created_at),
        "expires_at": canon_datetime(expires_at),
        "policy_version": policy_version,
    }


def _redact_at_path(node: dict[str, Any], segments: list[str]) -> None:
    key = segments[0]
    if key not in node:
        return
    if len(segments) == 1:
        node[key] = redact_param(node[key])
        return
    child = node[key]
    if not isinstance(child, dict):
        return
    copy_of_child = dict(child)
    node[key] = copy_of_child
    _redact_at_path(copy_of_child, segments[1:])


def resolve_sensitive_paths(params: Mapping[str, Any], paths: list[str]) -> dict[str, Any]:
    """Section 2: a copy of `params` with every path in `paths` that
    resolves replaced by `redact_param` of the value there. Each path is a
    `.`-separated chain of exact object keys into `params` itself -- not
    prefixed by the word "params" -- applied left to right. A path that
    does not resolve (a missing key, or a non-object value at a non-final
    segment) matches nothing: never an error, and `params` is unchanged at
    that path. Arrays are out of scope for `/1`: a path whose resolution
    would have to pass through a list segment does not match either, since
    a list value is never a `dict` and so never satisfies the
    `isinstance(child, dict)` check a non-final segment requires.
    """
    result = dict(params)
    for path in paths:
        _redact_at_path(result, path.split("."))
    return result


def packet_digest(packet: Mapping[str, Any]) -> str:
    """Section 6."""
    body = PACKET_DOMAIN_TAG + b"\x00" + jcs.canonical_bytes(dict(packet))
    digest = hashlib.sha256(body).digest()
    return "sha-256=:" + base64.b64encode(digest).decode("ascii") + ":"
