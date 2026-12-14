"""The subprocess entry `onedoor ui` spawns for the management UX, wrapped
with the Host/Origin rebinding guard, sign-in (slice 3), and the route
role gate (slice 4). Runs Studio's existing routes unchanged, with the
new `/setup`/`/signin`/`/signout` routes added onto the same app -- the
ratification migration, the key store, and the engage-only kill-switch
control (slices 5-8) all layer onto this same entry point too, not a new
one. Never invoked directly by an
operator -- `python -m onedoor.studio` is still the documented,
unaffected standalone path (deprecated in 0.14, removed in 0.15, per the
design note).

Opens the enforcer db with `migrate=False`: the supervisor
(`onedoor/ui/launcher.py`) migrates it exactly once, before spawning either
child, so this process never writes to the enforcer db outside of
ratification.

The setup code is generated HERE, not by the launcher: this process
already owns the Studio database connection `AccountStore.any_exist()`
needs, and the launcher's own stdout/stderr are inherited straight
through to this child's (no pipe `_spawn` could relay through), so
printing it here reaches the same terminal the launcher prints the UX's
URL to, with no cross-process code-sharing needed at all.
"""

from __future__ import annotations

import argparse
import os


def main(argv: list[str] | None = None) -> int:
    import sys

    import uvicorn

    from onedoor.accounts import AccountStore, RateLimiter, SetupCode
    from onedoor.asgi_body import install_drain_unread_body
    from onedoor.service import keys as key_fingerprint
    from onedoor.service.key_store import KeyStore
    from onedoor.service.key_store import open_store as open_key_store
    from onedoor.studio.server import create_app, open_state, require_loopback
    from onedoor.ui.auth import install_auth_routes, install_pre_setup_gate
    from onedoor.ui.backoff import Backoff
    from onedoor.ui.cache_control import install_no_store_headers
    from onedoor.ui.key_routes import install_key_routes
    from onedoor.ui.killswitch_routes import install_killswitch_routes
    from onedoor.ui.rebinding import install_rebinding_guard
    from onedoor.ui.role_gate import install_role_gate
    from onedoor.ui.sessions import SessionStore

    parser = argparse.ArgumentParser(prog="onedoor.ui._ux_entry")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--db", default="onedoor.db")
    parser.add_argument("--studio-db", default="studio.db")
    parser.add_argument("--key-store-db", default=None)
    parser.add_argument("--service-host", default="127.0.0.1")
    parser.add_argument("--service-port", type=int, default=8099)
    args = parser.parse_args(argv)

    require_loopback(args.host)
    state = open_state(args.db, args.studio_db, db_defaulted=False, migrate=False)
    # Defaults to a sibling of `--db` rather than one fixed literal name --
    # the same reason `onedoor.service.app.EngineState` derives its own
    # default from `db_path` rather than a shared constant: every caller
    # that never heard of this argument (including every existing test
    # that spawns this entry point directly) would otherwise share, and
    # leave behind, the very same stray file.
    key_store_db_path = args.key_store_db or args.db + ".keys"
    key_store_conn = open_key_store(key_store_db_path, check_same_thread=False)
    try:
        accounts_store = AccountStore(state.studio)
        setup_code = SetupCode.generate()
        # Same secret-derivation convention as `onedoor.service.app`'s own
        # EngineState: a secret file beside this store's own db path, never
        # the enforcer db's fingerprint secret -- two different files.
        key_store = KeyStore(key_store_conn, secret=key_fingerprint.load_secret(key_store_db_path))
        if not accounts_store.any_exist():
            print(
                f"onedoor ui: no admin account yet -- setup code: {setup_code.code}",
                file=sys.stderr,
            )

        sessions = SessionStore()
        # Shared across EVERY password check this process makes --
        # `/signin` itself, step-up on the key-management screen, and
        # step-up on the kill-switch engage control. Found on review:
        # `/signin` had its own `RateLimiter`/`Backoff`, separate from
        # step-up's own pair added for the previous round's review --
        # two independent budgets for the SAME password-guessing surface,
        # so failures split across signin and step-up (fail at /signin,
        # then immediately retry the same username at step-up) never
        # added up against either throttle alone. ONE global `RateLimiter`
        # (a spray across many distinct usernames) and ONE per-username
        # `Backoff` (repeated guessing against one), shared by all three
        # routers below.
        password_rate_limiter = RateLimiter(capacity=20, period=1.0)
        password_backoff = Backoff()
        app = create_app(state)
        install_auth_routes(
            app,
            port=args.port,
            accounts_store=accounts_store,
            setup_code=setup_code,
            sessions=sessions,
            signin_backoff=password_backoff,
            rate_limiter=password_rate_limiter,
        )
        # Middleware order matters here: the LAST one installed runs FIRST on
        # an incoming request (each wraps the ones already there). role_gate
        # must run only once pre_setup_gate has already had its chance to
        # redirect everything to /setup when no account exists at all --
        # otherwise an unauthenticated request to a protected route would hit
        # role_gate first and redirect to /signin instead, before the "no
        # account yet" case was ever considered. So role_gate is installed
        # FIRST (innermost), pre_setup_gate SECOND, rebinding_guard LAST
        # (outermost, running before either -- the Host/Origin check is the
        # most fundamental boundary and should see every request first).
        install_key_routes(
            app,
            accounts_store=accounts_store,
            key_store=key_store,
            audit_conn=state.studio,
            rate_limiter=password_rate_limiter,
            step_up_backoff=password_backoff,
        )
        # The engage-only kill-switch credential (slice 8): read from THIS
        # process's own environment, never from a CLI argument -- the same
        # convention `ONEDOOR_DECIDE_KEYS`/`ONEDOOR_ADMIN_KEYS` already use
        # on the service side. `onedoor.ui.launcher` is what actually sets
        # it, in both children's environments; a direct invocation of this
        # entry point outside the launcher (every existing test that
        # doesn't care about the kill switch) simply has none, and the
        # engage control is omitted from `/state` rather than ever crashing
        # on its absence.
        engage_key = (os.environ.get("ONEDOOR_ENGAGE_KEYS") or "").split(",")[0].strip() or None
        install_killswitch_routes(
            app,
            accounts_store=accounts_store,
            service_base_url=f"http://{args.service_host}:{args.service_port}",
            engage_key=engage_key,
            rate_limiter=password_rate_limiter,
            step_up_backoff=password_backoff,
        )
        install_role_gate(app, port=args.port, sessions=sessions, accounts_store=accounts_store)
        install_pre_setup_gate(app, accounts_store=accounts_store)
        install_rebinding_guard(app, port=args.port)
        # Outermost of all: every response, success or refusal, gets
        # `Cache-Control: no-store` -- found on review, nothing set it at
        # all, and this screen's raw key reveal and every form's CSRF token
        # both went out with no cache directive.
        install_no_store_headers(app)
        # Outermost of all, over every gate above: an early answer goes out only once
        # the request's body is read or found over the limit (onedoor.asgi_body).
        install_drain_unread_body(app)
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        key_store_conn.close()
        state.close()
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
