"""The subprocess entry `onedoor ui` spawns for the management UX, wrapped
with the Host/Origin rebinding guard and (slice 3) sign-in. Runs Studio's
existing routes unchanged, with the new `/setup`/`/signin`/`/signout`
routes added onto the same app -- roles, the ratification migration, and
the key store (slices 4-7) layer onto this same entry point too, not a
new one. Never invoked directly by an operator -- `python -m
onedoor.studio` is still the documented, unaffected standalone path
(deprecated in 0.14, removed in 0.15, per the design note).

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


def main(argv: list[str] | None = None) -> int:
    import sys

    import uvicorn

    from onedoor.accounts import AccountStore, SetupCode
    from onedoor.studio.server import create_app, open_state, require_loopback
    from onedoor.ui.auth import install_auth_routes, install_pre_setup_gate
    from onedoor.ui.rebinding import install_rebinding_guard

    parser = argparse.ArgumentParser(prog="onedoor.ui._ux_entry")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--db", default="onedoor.db")
    parser.add_argument("--studio-db", default="studio.db")
    args = parser.parse_args(argv)

    require_loopback(args.host)
    state = open_state(args.db, args.studio_db, db_defaulted=False, migrate=False)
    try:
        accounts_store = AccountStore(state.studio)
        setup_code = SetupCode.generate()
        if not accounts_store.any_exist():
            print(
                f"onedoor ui: no admin account yet -- setup code: {setup_code.code}",
                file=sys.stderr,
            )

        app = create_app(state)
        install_auth_routes(
            app, port=args.port, accounts_store=accounts_store, setup_code=setup_code
        )
        install_pre_setup_gate(app, accounts_store=accounts_store)
        install_rebinding_guard(app, port=args.port)
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        state.close()
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
