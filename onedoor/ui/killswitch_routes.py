"""The engage-only kill-switch control (design note 014, section 4 / slice
8): a signed-in admin may ENGAGE the kill switch from the UX, after
re-entering their own password (the same step-up shape create/rotate on
the key-management screen already use) -- and may never disengage it from
here. Reached only by an admin session -- enforced by `onedoor.ui.role_gate`
against `onedoor.ui.roles.ROUTE_ROLES`, not by anything this module checks
itself.

Enforced TWICE, not once, matching the design note's own reasoning: this
module's one route only ever sends `engaged: true`, so there is no
"disengage" button here to misuse in the first place (layer one); and even
if that were somehow bypassed, the credential this module calls the
service WITH -- `ONEDOOR_ENGAGE_KEYS`, minted by `onedoor.ui.launcher` and
handed to both processes -- is itself incapable of disengaging, refused by
the service's own `require_kill_switch_key` for every parameter except
`engaged: true` (layer two, enforced on the other side of the process
boundary, where a compromised UX process cannot talk its way around it).

Releasing the switch stays exactly what it always was: direct access to
the service's own admin endpoint, unchanged by this control existing --
this module deliberately offers no path to it at all.

The actual engage call crosses a real process boundary over HTTP, not a
shared database connection -- the enforcer db has exactly one write path
the Studio/UX side may use (ratification), and the kill switch is not it
(`onedoor.studio.live`'s own module docstring). `urllib.request`, not
`httpx`: one POST, and `httpx` is a `[dev]`-only dependency -- the same
reasoning `onedoor.studio.live_proposer` already gives for its own,
unrelated outbound call.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs

from onedoor.accounts import AccountStore, RateLimiter, TooBusy
from onedoor.ui.backoff import Backoff
from onedoor.ui.csrf import csrf_matches
from onedoor.ui.sessions import Session

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi import FastAPI

# Same reasoning as onedoor.ui.auth/key_routes's own module-scope import of
# Request: `from __future__ import annotations` makes every annotation a
# string, and FastAPI resolves a route handler's annotations against the
# MODULE's globals, never an enclosing function's closure.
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


def _engage_via_service(
    *, service_base_url: str, engage_key: str, timeout: float = 5.0
) -> tuple[bool, str]:
    """`POST /v1/killswitch` `{engaged: true, origin: "ui"}` against the
    real service process, authenticated with the engage-only credential.
    Returns `(True, "")` on a 2xx reply, or `(False, <message>)` on
    anything else -- never raises, so the route handler below always has
    something to show rather than a bare 500.

    Carries an `Origin` header matching `service_base_url` itself. As of
    the Origin-check fix in `onedoor.ui.rebinding` (`require_origin=False`
    for the service listener), the service no longer REQUIRES one -- an
    absent `Origin` is accepted there now, since bearer-key callers like
    this one are not browsers and have no reason to send it. Sending it
    anyway stays harmless and correct: a PRESENT, mismatched `Origin` is
    still refused either way, and this process (never an operator, never
    configurable) is the one legitimate caller the launcher built this
    exact pairing for, so stating the service's own origin honestly here
    is not spoofing anything a real browser request to the same URL would
    not also carry.

    Opened through an explicit, proxy-disabled opener -- never the
    module-level `urllib.request.urlopen`, which honors `HTTP_PROXY`/
    `HTTPS_PROXY` from the environment by default. Found on review: an
    operator's shell exporting an HTTP proxy for ordinary outbound
    traffic would otherwise route this bearer-key credential and loopback
    traffic through that proxy too, for a request that is never meant to
    leave the machine at all."""
    payload = json.dumps({"engaged": True, "origin": "ui"}).encode("utf-8")
    request = urllib.request.Request(  # noqa: S310 - a loopback URL this process's own launcher built
        f"{service_base_url}/v1/killswitch",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {engage_key}",
            "Origin": service_base_url,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:  # noqa: S310 - same
            response.read()
        return True, ""
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        return False, f"the service refused ({exc.code}): {detail}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"the service did not answer: {exc}"


def install_killswitch_routes(
    app: FastAPI,
    *,
    accounts_store: AccountStore,
    service_base_url: str,
    engage_key: str | None,
    rate_limiter: RateLimiter | None = None,
    step_up_backoff: Backoff | None = None,
) -> FastAPI:
    """`engage_key` is `None` when this process was started outside
    `onedoor.ui.launcher` (every existing test that spawns this entry point
    directly, without the launcher, and does not care about the kill
    switch) -- the route below refuses cleanly in that case rather than
    ever calling the service with no credential at all.

    `rate_limiter`/`step_up_backoff`: the same two throttles
    `onedoor.ui.auth`'s own `/signin` already applies, found missing here
    on review. Pass the SAME instances `onedoor.ui.key_routes.
    install_key_routes` was given -- step-up is one throttled surface
    across both screens, not two independent budgets -- when both are
    installed together, as the launcher always does."""
    from fastapi.responses import HTMLResponse, RedirectResponse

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

    @app.post("/state/engage", response_class=HTMLResponse)
    async def state_engage(request: Request) -> Any:
        session = _session(request)
        assert session is not None  # role_gate already refused an unauthenticated request
        fields = _parse_form(await request.body())
        if not csrf_matches(fields.get("csrf_token"), session.csrf_token):
            return HTMLResponse(
                content=_page(
                    "onedoor live state", _error_html("the form expired; reload and try again")
                ),
                status_code=403,
            )
        if engage_key is None:
            return HTMLResponse(
                content=_page(
                    "onedoor live state",
                    _error_html(
                        "no engage-only credential is configured for this process; "
                        "restart with `onedoor ui` to mint one"
                    ),
                ),
                status_code=503,
            )
        step_up_error = _verify_step_up(session.username, fields.get("password", ""))
        if step_up_error is not None:
            return HTMLResponse(
                content=_page("onedoor live state", _error_html(step_up_error)),
                status_code=403,
            )
        ok, detail = _engage_via_service(service_base_url=service_base_url, engage_key=engage_key)
        if not ok:
            return HTMLResponse(
                content=_page("onedoor live state", _error_html(detail)),
                status_code=502,
            )
        return RedirectResponse(url="/state", status_code=303)

    return app
