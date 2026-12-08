"""The route-to-role table (design note 014, section 3): a closed,
explicit mapping that fails CLOSED -- an unmapped route refuses rather
than defaulting open, a direct port of onetrace-console's own
`NoRouteTableEntry` shape. `admin` includes every other role and no other
nesting: an admin-mapped route also accepts an operator or viewer
session; an operator-mapped route also accepts a viewer session; a
viewer-mapped route accepts a viewer session only.

Reading the three roles against the inventory (design note 014, section
1): `viewer` is every route that only reads (drafts, history, verify,
policies, live state, the policy API's own schema) -- never a route that
creates, edits, validates, repins, submits, or ratifies anything.
`operator`'s own distinguishing capability is RATIFY, and only ratify --
the one action that moves a draft into the live Policy table, stated
directly in the design note ("operator (also ratify)"). Everything that
AUTHORS a draft without ratifying it -- create, upload, edit a field,
validate, repin, submit via the policy API -- is `admin` only: an
operator may approve a draft someone else prepared, but may not author
one themselves, the same two-person separation a real approval step is
for. The legacy `/draft/{draft_id}/ratify` route (kept through launch
week, ND-052) maps to the SAME role as its replacement
`/drafts/{draft_id}/ratify` -- never its own, weaker entry: a legacy
alias for an action is still that action, and the legacy
`/draft/{draft_id}/repin` route maps the same as its own replacement for
the identical reason.

Public routes (the sign-in surface itself -- `/setup`, `/signin`,
`/signout`) carry no role at all: there is no session to check a role
against before one exists, and `onedoor.ui.auth`'s own pre-setup gate
already governs when `/setup` specifically is reachable. They are
declared here too, as `PUBLIC`, so the completeness check below can be
exhaustive over every registered route without treating "deliberately
ungated" the same as "forgotten."
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"


PUBLIC = "public"
"""Not a role -- a route with no session requirement at all."""

_RANK = {Role.VIEWER: 0, Role.OPERATOR: 1, Role.ADMIN: 2}


class NoRouteTableEntry(RuntimeError):
    """A route was checked against this table with no entry at all --
    refused, never defaulted open."""


def satisfies(session_role: str, required: Role) -> bool:
    """`True` iff a session whose role is `session_role` may reach a
    route requiring `required`."""
    try:
        have = Role(session_role)
    except ValueError:
        return False
    return _RANK[have] >= _RANK[required]


ROUTE_ROLES: dict[tuple[str, str], Role | str] = {
    # The sign-in surface itself: public, no session, no role.
    ("GET", "/setup"): PUBLIC,
    ("POST", "/setup"): PUBLIC,
    ("GET", "/signin"): PUBLIC,
    ("POST", "/signin"): PUBLIC,
    ("POST", "/signout"): PUBLIC,
    # Read-only.
    ("GET", "/"): Role.VIEWER,
    ("GET", "/draft/{draft_id}"): Role.VIEWER,
    ("GET", "/drafts"): Role.VIEWER,
    ("GET", "/drafts/{draft_id}"): Role.VIEWER,
    ("GET", "/drafts/{draft_id}/ratify"): Role.VIEWER,
    ("GET", "/drafts/{draft_id}/edit/{action_type}"): Role.VIEWER,
    ("GET", "/verify"): Role.VIEWER,
    ("GET", "/verify/{ratification_digest}"): Role.VIEWER,
    ("GET", "/verify/{ratification_digest}/receipt.json"): Role.VIEWER,
    ("GET", "/verify/{ratification_digest}/snapshot.json"): Role.VIEWER,
    ("GET", "/policies"): Role.VIEWER,
    ("GET", "/policies/{action_type}"): Role.VIEWER,
    ("GET", "/history"): Role.VIEWER,
    ("GET", "/history/{row_id}"): Role.VIEWER,
    ("GET", "/state"): Role.VIEWER,
    ("GET", "/api/v1/drafts"): Role.VIEWER,
    ("GET", "/api/v1/drafts/{draft_id}"): Role.VIEWER,
    ("GET", "/api/v1/drafts/{draft_id}/validation"): Role.VIEWER,
    ("GET", "/api/v1/policies"): Role.VIEWER,
    ("GET", "/api/v1/policies/{action_type}"): Role.VIEWER,
    ("GET", "/api/v1/versions"): Role.VIEWER,
    ("GET", "/api/v1/openapi.json"): Role.VIEWER,
    ("HEAD", "/api/v1/openapi.json"): Role.VIEWER,
    # Ratify: operator's own distinguishing capability.
    ("POST", "/drafts/{draft_id}/ratify"): Role.OPERATOR,
    ("POST", "/draft/{draft_id}/ratify"): Role.OPERATOR,  # legacy -- same as its replacement
    # Authoring/editing a draft, not yet live: admin only.
    ("POST", "/draft"): Role.ADMIN,
    ("POST", "/drafts"): Role.ADMIN,
    ("POST", "/drafts/upload"): Role.ADMIN,
    ("POST", "/drafts/{draft_id}/validate"): Role.ADMIN,
    ("POST", "/drafts/{draft_id}/repin"): Role.ADMIN,
    ("POST", "/draft/{draft_id}/repin"): Role.ADMIN,  # legacy, same as its replacement
    ("POST", "/drafts/{draft_id}/edit/{action_type}"): Role.ADMIN,
    ("POST", "/api/v1/drafts"): Role.ADMIN,
    ("DELETE", "/api/v1/drafts/{draft_id}"): Role.ADMIN,
    ("PUT", "/api/v1/drafts/{draft_id}/rules/{action_type}"): Role.ADMIN,
    ("DELETE", "/api/v1/drafts/{draft_id}/rules/{action_type}"): Role.ADMIN,
    ("POST", "/api/v1/drafts/{draft_id}/submit"): Role.ADMIN,
    # The key-management screen (slice 7): create/rotate/revoke a
    # service key is as sensitive as authoring policy itself, so it is
    # admin-only, with no operator-level reading of it either -- a key's
    # own existence, role and label are not exposed to viewer/operator
    # sessions at all.
    ("GET", "/keys"): Role.ADMIN,
    ("POST", "/keys"): Role.ADMIN,
    ("POST", "/keys/{key_id}/rotate"): Role.ADMIN,
    ("POST", "/keys/{key_id}/revoke"): Role.ADMIN,
    # The engage-only kill-switch control (slice 8): admin only, same as
    # the key-management screen -- an operator or viewer session reads
    # live state (GET /state, above) but may not act on the switch.
    ("POST", "/state/engage"): Role.ADMIN,
}


def role_for(method: str, path: str) -> Role | str:
    """The role (or `PUBLIC`) required for `(method, path)`.

    Raises `NoRouteTableEntry` rather than returning a default -- an
    unmapped route is a refusal, not an open door.
    """
    try:
        return ROUTE_ROLES[(method.upper(), path)]
    except KeyError:
        raise NoRouteTableEntry(
            f"{method.upper()} {path} has no entry in the route-to-role table; "
            "refusing rather than defaulting open"
        ) from None
