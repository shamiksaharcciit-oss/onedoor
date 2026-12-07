"""Session and CSRF cookie naming and flags (design note 014, section 3 /
v2's correction, v3's port-isolation amendment).

`HttpOnly` and `SameSite=Strict` always; never `Secure` on a loopback
listener -- 0.14 is loopback-only, and `Secure` is unreliable over plain
HTTP to loopback across browsers, notably Safari/WebKit, so setting it
would risk breaking sign-in rather than hardening it. The port is folded
into each cookie's OWN NAME, not just its value: cookies are scoped by
host, never by port, so every local service on `127.0.0.1` shares one
cookie jar, and naming each cookie `..._<port>` keeps two different local
onedoor instances (or anything else guessing a fixed name) from reading
or overwriting each other's cookie under the same literal name. It does
not by itself make a stolen cookie safe to use from another port -- the
Host/Origin check in `onedoor.ui.rebinding` is what actually does that
(section 4's own threat model), named here only as a reminder that this
module's naming and that module's checking are two halves of one story.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - resolved by the type checker, not at runtime
    from fastapi.responses import Response


def session_cookie_name(port: int) -> str:
    return f"onedoor_session_{port}"


def csrf_cookie_name(port: int) -> str:
    """The PRE-AUTH double-submit cookie only (setup/signin forms, before
    any session exists). Once signed in, CSRF goes through the session's
    own token (`onedoor.ui.sessions.Session.csrf_token`) instead -- no
    separate cookie for that case."""
    return f"onedoor_csrf_{port}"


def set_auth_cookie(
    response: Response, name: str, value: str, *, max_age: int | None = None
) -> None:
    response.set_cookie(
        key=name,
        value=value,
        httponly=True,
        samesite="strict",
        secure=False,
        max_age=max_age,
        path="/",
    )


def clear_auth_cookie(response: Response, name: str) -> None:
    response.delete_cookie(key=name, path="/", httponly=True, samesite="strict", secure=False)
