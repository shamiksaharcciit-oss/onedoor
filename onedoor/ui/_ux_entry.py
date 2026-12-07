"""The subprocess entry `onedoor ui` spawns for the management UX, wrapped
with the Host/Origin rebinding guard. Runs Studio's existing app unchanged
for now -- sign-in, roles, the ratification migration, and the key store
(slices 2-7) layer onto this same entry point, not a new one. Never invoked
directly by an operator -- `python -m onedoor.studio` is still the
documented, unaffected standalone path (deprecated in 0.14, removed in
0.15, per the design note).

Opens the enforcer db with `migrate=False`: the supervisor
(`onedoor/ui/launcher.py`) migrates it exactly once, before spawning either
child, so this process never writes to the enforcer db outside of
ratification.
"""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    from onedoor.studio.server import create_app, open_state, require_loopback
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
        app = create_app(state)
        install_rebinding_guard(app, port=args.port)
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        state.close()
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
