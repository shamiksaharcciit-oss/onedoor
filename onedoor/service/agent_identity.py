"""An outside agent identity bound to a decide key (onedoor 0.16): what it is, and what
onedoor does and does not know about it.

**Recorded, not verified.** An admin gives the identity once, when creating a decide key,
and onedoor copies it into every decision made with that key. onedoor checks no token and
asks no issuer: the decision row says "this key was registered as this identity", nothing
more. onedoor still authenticates only its own key; the binding rides on that.

The member names are those of onetrace's receipt design for an agent identity, so a
decision row and a receipt describe the same agent in the same words:

- `profile`: `wag-02`, `entra-agent-id` or `other`;
- `issuer` and `subject`: required -- an identity is never `subject` alone;
- `tenant`: optional, where the issuer has one;
- `on_behalf_of`: optional, `{issuer, tenant, subject}`; it can name a person;
- `more`: optional, strings only (for example Entra's `azp`);
- `source`: always `configuration`, written by onedoor, never given;
- `tokens`: **never written.** A key is long-lived and onedoor sees no token.

Stored as the canonical JSON of a one-entry list (one key, one binding).
"""

from __future__ import annotations

import json
from collections.abc import Mapping

PROFILES = ("wag-02", "entra-agent-id", "other")
SOURCE = "configuration"
MEMBERS = ("profile", "issuer", "tenant", "subject", "on_behalf_of", "more")
"""What an admin may give. `source` is onedoor's; `tokens` is never recorded."""
ON_BEHALF_OF_MEMBERS = ("issuer", "tenant", "subject")

RECORDED_NOT_VERIFIED = (
    "agent_identity_json, where a row has it, is the outside identity an admin registered "
    "for the decide key: recorded by onedoor, not verified (no token was checked)"
)
"""Said wherever the identity is shown or exported."""


class AgentIdentityError(ValueError):
    """A binding refused at creation, naming the member at fault. Nothing is written."""


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AgentIdentityError(f"{where} must be a non-blank string")
    return value


def binding_json(given: Mapping[str, object]) -> str:
    """The canonical JSON of the one-entry list for `given`, or `AgentIdentityError`.

    `given` holds only what an admin may give (`MEMBERS`). `tokens` and `source` are
    refused by name: the first is never recorded, the second is always `configuration`."""
    if not isinstance(given, Mapping):
        raise AgentIdentityError("an agent identity must be an object")
    if "tokens" in given:
        raise AgentIdentityError(
            "tokens: onedoor never records a token; a decide key's identity is configuration"
        )
    if "source" in given:
        raise AgentIdentityError("source: always 'configuration', set by onedoor, never given")
    unknown = sorted(set(given) - set(MEMBERS))
    if unknown:
        raise AgentIdentityError(f"unknown member(s): {', '.join(unknown)}")
    profile = given.get("profile")
    if profile not in PROFILES:
        raise AgentIdentityError(f"profile must be one of {', '.join(PROFILES)}")
    entry: dict[str, object] = {
        "profile": profile,
        "issuer": _text(given.get("issuer"), "issuer"),
        "subject": _text(given.get("subject"), "subject"),
        "source": SOURCE,
    }
    if given.get("tenant") is not None:
        entry["tenant"] = _text(given["tenant"], "tenant")
    obo = given.get("on_behalf_of")
    if obo is not None:
        if not isinstance(obo, Mapping):
            raise AgentIdentityError("on_behalf_of must be an object")
        extra = sorted(set(obo) - set(ON_BEHALF_OF_MEMBERS))
        if extra:
            raise AgentIdentityError(f"on_behalf_of: unknown member(s): {', '.join(extra)}")
        person: dict[str, object] = {
            "issuer": _text(obo.get("issuer"), "on_behalf_of.issuer"),
            "subject": _text(obo.get("subject"), "on_behalf_of.subject"),
        }
        if obo.get("tenant") is not None:
            person["tenant"] = _text(obo["tenant"], "on_behalf_of.tenant")
        entry["on_behalf_of"] = person
    more = given.get("more")
    if more is not None:
        if not isinstance(more, Mapping) or not more:
            raise AgentIdentityError("more must be a non-empty object of strings")
        entry["more"] = {_text(k, "more: a name"): _text(v, f"more.{k}") for k, v in more.items()}
    return json.dumps([entry], sort_keys=True, separators=(",", ":"), ensure_ascii=True)
