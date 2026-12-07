"""The subprocess entry `onedoor ui` spawns for `onedoor.service` (the PDP),
wrapped with the Host/Origin rebinding guard. Never invoked directly by an
operator -- `uvicorn onedoor.service.app:create_app --factory` is still the
documented, unaffected standalone path.
"""

from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    from onedoor.service.app import create_app
    from onedoor.ui.rebinding import install_rebinding_guard

    parser = argparse.ArgumentParser(prog="onedoor.ui._service_entry")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--db", default=None)
    parser.add_argument("--policies", default=None)
    parser.add_argument("--key-store-db", default=None)
    args = parser.parse_args(argv)

    app = create_app(db_path=args.db, policies=args.policies, key_store_db=args.key_store_db)
    install_rebinding_guard(app, port=args.port)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
