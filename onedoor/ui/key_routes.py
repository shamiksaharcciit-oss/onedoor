"""The key-management screen (design note 014, section 1 / slice 7):
list active and revoked keys, create a new one, or rotate/revoke an
existing one. Reached only by an admin session -- enforced by
`onedoor.ui.role_gate` against `onedoor.ui.roles.ROUTE_ROLES`, not by
anything this module checks itself.

Step-up for create and rotate: both require the signed-in admin's OWN
password, re-entered in the same form, verified again here even though
the session already proves they are signed in -- the same asymmetry the
kill switch's engage/disengage split already has (disengage needs no
step-up either). Revoke needs none: it only removes capability, never
grants it.

A created or rotated key's raw value is returned on the response page
for THAT ONE request only, never logged, never stored anywhere this
module (or `onedoor.service.key_store`) can read back -- reloading
`/keys`, or coming back to it later, never shows it again.

CSRF: every route here is reached only once a session exists, so each
form carries the session's OWN csrf_token (`onedoor.ui.sessions.Session`)
as a field, compared against the session the request's cookie names --
the same pattern `onedoor.ui.auth`'s own `/signout` route already uses,
not the pre-auth double-submit cookie `/setup` and `/signin` need before
any session exists.
"""

from __future__ import annotations

import json
import sqlite3
from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from onedoor.accounts import AccountStore, RateLimiter, TooBusy
from onedoor.service.key_store import KeyStore, KeyStoreError
from onedoor.ui import key_admin
from onedoor.ui.backoff import Backoff
from onedoor.ui.csrf import csrf_matches
from onedoor.ui.sessions import Session

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi import FastAPI

# Same reasoning as onedoor.ui.auth's own module-scope import of Request:
# `from __future__ import annotations` makes every annotation a string, and
# FastAPI resolves a route handler's annotations against the MODULE's
# globals, never an enclosing function's closure.
try:
    from fastapi import Request
except ImportError:  # pragma: no cover - exercised by the extra being absent
    Request = object  # type: ignore[assignment,misc]


def _parse_form(body: bytes) -> dict[str, str]:
    fields = parse_qs(body.decode("utf-8"))
    return {k: v[0] for k, v in fields.items() if v}


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{escape(title)}</title></head><body>{body}</body></html>"
    )


def _error_html(message: str) -> str:
    return f"<p class='error'>{escape(message)}</p>"


def _session(request: Request) -> Session | None:
    return getattr(request.state, "onedoor_session", None)


def _csrf_field(token: str) -> str:
    return f"<input type='hidden' name='csrf_token' value='{escape(token)}'>"


def _keys_page_html(
    *, key_store: KeyStore, csrf_token: str, message: str = "", revealed_raw_key: str | None = None
) -> str:
    rows = []
    for stored in key_store.list_all():
        if stored.active:
            status = "active"
            actions = (
                f"<form method='post' action='/keys/{escape(stored.key_id)}/rotate'>"
                f"{_csrf_field(csrf_token)}"
                "<label>Your password "
                "<input name='password' type='password' autocomplete='current-password'></label>"
                "<button type='submit'>Rotate</button></form>"
                f"<form method='post' action='/keys/{escape(stored.key_id)}/revoke'>"
                f"{_csrf_field(csrf_token)}"
                "<button type='submit'>Revoke</button></form>"
            )
        else:
            status = f"revoked {escape(stored.revoked_at or '')}"
            actions = ""
        rows.append(
            "<tr>"
            f"<td>{escape(stored.key_id)}</td>"
            f"<td>{escape(stored.role)}</td>"
            f"<td>{escape(stored.label)}</td>"
            f"<td>{escape(stored.principal or '')}</td>"
            f"<td>{_identity_cell(stored.agent_identity_json)}</td>"
            f"<td>{escape(stored.created_at)}</td>"
            f"<td>{status}</td>"
            f"<td>{actions}</td>"
            "</tr>"
        )
    table = (
        "<table><tr><th>id</th><th>role</th><th>label</th><th>name</th>"
        "<th>agent identity (recorded, not verified)</th><th>created</th>"
        "<th>status</th><th>actions</th></tr>" + "".join(rows) + "</table>"
    )
    revealed = ""
    if revealed_raw_key is not None:
        revealed = (
            "<p class='revealed-key'>New key (shown once, never again): "
            f"<code>{escape(revealed_raw_key)}</code></p>"
        )
    create_form = (
        "<h2>Create a key</h2>"
        f"<form method='post' action='/keys'>{_csrf_field(csrf_token)}"
        "<label>Role <select name='role'><option value='decide'>decide</option>"
        "<option value='admin'>admin</option></select></label>"
        "<label>Label <input name='label' autocomplete='off'></label>"
        "<label>Name (decide keys only; optional; set once, never changed) "
        "<input name='principal' autocomplete='off'></label>"
        "<fieldset><legend>Agent identity (decide keys only; optional; bound once, never "
        "changed). onedoor records it on every decision made with this key; it does not "
        "verify it.</legend>"
        "<label>Profile <select name='ai_profile'><option value=''>none</option>"
        "<option value='wag-02'>wag-02</option>"
        "<option value='entra-agent-id'>entra-agent-id</option>"
        "<option value='other'>other</option></select></label>"
        "<label>Issuer <input name='ai_issuer' autocomplete='off'></label>"
        "<label>Tenant (optional) <input name='ai_tenant' autocomplete='off'></label>"
        "<label>Subject <input name='ai_subject' autocomplete='off'></label>"
        "<label>On behalf of: issuer (optional) "
        "<input name='ai_obo_issuer' autocomplete='off'></label>"
        "<label>On behalf of: tenant (optional) "
        "<input name='ai_obo_tenant' autocomplete='off'></label>"
        "<label>On behalf of: subject (optional; can name a person) "
        "<input name='ai_obo_subject' autocomplete='off'></label>"
        "<label>More (optional; one name=value per line) "
        "<textarea name='ai_more'></textarea></label>"
        "</fieldset>"
        "<label>Your password "
        "<input name='password' type='password' autocomplete='current-password'></label>"
        "<button type='submit'>Create key</button></form>"
    )
    message_html = _error_html(message) if message else ""
    return (
        f"<h1>Service keys</h1>{message_html}{revealed}<h2>Existing keys</h2>{table}{create_form}"
    )


_IDENTITY_FIELDS = {
    "ai_profile": "profile",
    "ai_issuer": "issuer",
    "ai_tenant": "tenant",
    "ai_subject": "subject",
}
_OBO_FIELDS = {"ai_obo_issuer": "issuer", "ai_obo_tenant": "tenant", "ai_obo_subject": "subject"}


def identity_from_form(fields: dict[str, str]) -> dict[str, object] | None:
    """The agent identity the create form gives, or None when every identity field is
    blank. Any other `ai_` field is passed through under its own name, so the binding's
    validation refuses it by name (`ai_tokens` as `tokens`, `ai_source` as `source`)."""
    given = {k: v.strip() for k, v in fields.items() if k.startswith("ai_") and v.strip()}
    if not given:
        return None
    identity: dict[str, object] = {}
    obo: dict[str, object] = {}
    for name, value in given.items():
        if name in _IDENTITY_FIELDS:
            identity[_IDENTITY_FIELDS[name]] = value
        elif name in _OBO_FIELDS:
            obo[_OBO_FIELDS[name]] = value
        elif name == "ai_more":
            more: dict[str, str] = {}
            for line in value.splitlines():
                if line.strip():
                    key, sep, val = line.partition("=")
                    more[key.strip()] = val.strip() if sep else ""
            identity["more"] = more
        else:
            identity[name[len("ai_") :]] = value
    if obo:
        identity["on_behalf_of"] = obo
    return identity


def _identity_cell(agent_identity_json: str | None) -> str:
    if agent_identity_json is None:
        return ""
    entry = json.loads(agent_identity_json)[0]
    parts = [f"{entry['profile']}: {entry['issuer']}"]
    if "tenant" in entry:
        parts.append(f"tenant {entry['tenant']}")
    parts.append(f"subject {entry['subject']}")
    if "on_behalf_of" in entry:
        parts.append("on behalf of someone")
    return escape(", ".join(parts))


def install_key_routes(
    app: FastAPI,
    *,
    accounts_store: AccountStore,
    key_store: KeyStore,
    audit_conn: sqlite3.Connection,
    rate_limiter: RateLimiter | None = None,
    step_up_backoff: Backoff | None = None,
) -> FastAPI:
    from fastapi.responses import HTMLResponse, RedirectResponse

    app.state.ui_key_store = key_store

    # Found on review: step-up re-verifies a password the same way
    # `onedoor.ui.auth`'s own `/signin` does, but with neither of that
    # route's two complementary throttles -- no global `RateLimiter` (a
    # spray across many distinct usernames) and no per-username `Backoff`
    # (repeated guessing against one). Shared with `onedoor.ui.killswitch_
    # routes`'s own step-up check when both are installed through the
    # launcher, since "step-up password checks" is one throttled surface,
    # not two independent ones with two independent budgets.
    rate_limiter = (
        rate_limiter if rate_limiter is not None else RateLimiter(capacity=20, period=1.0)
    )
    step_up_backoff = step_up_backoff if step_up_backoff is not None else Backoff()

    def _verify_step_up(username: str, password_field: str) -> str | None:
        """`None` on success, else the error message to show."""
        if not rate_limiter.allow():
            return "too many attempts; try again shortly"
        if not step_up_backoff.ready(username):
            return "too many attempts; try again shortly"
        try:
            account = accounts_store.verify_password(username, password_field.encode("utf-8"))
        except TooBusy:
            return "too busy right now; try again shortly"
        if account is None:
            step_up_backoff.record_failure(username)
            return "wrong password"
        step_up_backoff.record_success(username)
        return None

    @app.get("/keys", response_class=HTMLResponse)
    def keys_page(request: Request) -> Any:
        session = _session(request)
        assert session is not None  # role_gate already refused an unauthenticated request
        return HTMLResponse(
            content=_page(
                "onedoor service keys",
                _keys_page_html(key_store=key_store, csrf_token=session.csrf_token),
            )
        )

    @app.post("/keys", response_class=HTMLResponse)
    async def keys_create(request: Request) -> Any:
        session = _session(request)
        assert session is not None
        fields = _parse_form(await request.body())
        if not csrf_matches(fields.get("csrf_token"), session.csrf_token):
            return HTMLResponse(
                content=_page(
                    "onedoor service keys", _error_html("the form expired; reload and try again")
                ),
                status_code=403,
            )
        step_up_error = _verify_step_up(session.username, fields.get("password", ""))
        if step_up_error is not None:
            return HTMLResponse(
                content=_page(
                    "onedoor service keys",
                    _keys_page_html(
                        key_store=key_store, csrf_token=session.csrf_token, message=step_up_error
                    ),
                ),
                status_code=403,
            )
        try:
            _stored, raw_key = key_admin.create_key(
                audit_conn=audit_conn,
                key_store=key_store,
                role=fields.get("role", ""),
                label=fields.get("label", ""),
                actor=session.username,
                principal=fields.get("principal", "").strip() or None,
                agent_identity=identity_from_form(fields),
            )
        except KeyStoreError as exc:
            return HTMLResponse(
                content=_page(
                    "onedoor service keys",
                    _keys_page_html(
                        key_store=key_store, csrf_token=session.csrf_token, message=str(exc)
                    ),
                ),
                status_code=400,
            )
        return HTMLResponse(
            content=_page(
                "onedoor service keys",
                _keys_page_html(
                    key_store=key_store, csrf_token=session.csrf_token, revealed_raw_key=raw_key
                ),
            )
        )

    @app.post("/keys/{key_id}/rotate", response_class=HTMLResponse)
    async def keys_rotate(request: Request, key_id: str) -> Any:
        session = _session(request)
        assert session is not None
        fields = _parse_form(await request.body())
        if not csrf_matches(fields.get("csrf_token"), session.csrf_token):
            return HTMLResponse(
                content=_page(
                    "onedoor service keys", _error_html("the form expired; reload and try again")
                ),
                status_code=403,
            )
        step_up_error = _verify_step_up(session.username, fields.get("password", ""))
        if step_up_error is not None:
            return HTMLResponse(
                content=_page(
                    "onedoor service keys",
                    _keys_page_html(
                        key_store=key_store, csrf_token=session.csrf_token, message=step_up_error
                    ),
                ),
                status_code=403,
            )
        existing = key_store.get(key_id)
        if existing is None:
            return HTMLResponse(
                content=_page(
                    "onedoor service keys",
                    _keys_page_html(
                        key_store=key_store,
                        csrf_token=session.csrf_token,
                        message=f"no key {key_id!r} exists",
                    ),
                ),
                status_code=404,
            )
        try:
            _stored, raw_key = key_admin.rotate_key(
                audit_conn=audit_conn,
                key_store=key_store,
                key_id=key_id,
                role=existing.role,
                label=existing.label,
                actor=session.username,
            )
        except KeyStoreError as exc:
            return HTMLResponse(
                content=_page(
                    "onedoor service keys",
                    _keys_page_html(
                        key_store=key_store, csrf_token=session.csrf_token, message=str(exc)
                    ),
                ),
                status_code=400,
            )
        return HTMLResponse(
            content=_page(
                "onedoor service keys",
                _keys_page_html(
                    key_store=key_store, csrf_token=session.csrf_token, revealed_raw_key=raw_key
                ),
            )
        )

    @app.post("/keys/{key_id}/revoke", response_class=HTMLResponse)
    async def keys_revoke(request: Request, key_id: str) -> Any:
        session = _session(request)
        assert session is not None
        fields = _parse_form(await request.body())
        if not csrf_matches(fields.get("csrf_token"), session.csrf_token):
            return HTMLResponse(
                content=_page(
                    "onedoor service keys", _error_html("the form expired; reload and try again")
                ),
                status_code=403,
            )
        try:
            key_admin.revoke_key(
                audit_conn=audit_conn, key_store=key_store, key_id=key_id, actor=session.username
            )
        except KeyStoreError as exc:
            return HTMLResponse(
                content=_page(
                    "onedoor service keys",
                    _keys_page_html(
                        key_store=key_store, csrf_token=session.csrf_token, message=str(exc)
                    ),
                ),
                status_code=404,
            )
        return RedirectResponse(url="/keys", status_code=303)

    return app
