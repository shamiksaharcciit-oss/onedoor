"""`python -m onedoor.growth install|export` -- a growth workflow's admin commands.

`install --workflow <id> --db <service db> --studio-db <studio db> --admin <username>`
asks for the admin's password with `getpass` (never on the command line), checks the
account is an active admin, and writes the workflow's installed nodes.

`export --workflow <id> --db <service db> --out <record.json> [--catalogue-out <file>]`
writes the record in the replay-fixture shape, after checking it against a fresh replay.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from collections.abc import Callable
from pathlib import Path

from onedoor.growth import admin, record
from onedoor.guardrail import policy_loader
from onedoor.service import keys
from onedoor.store.db import Database


def _write_json(path: Path, value: object) -> None:
    path.write_bytes((json.dumps(value, sort_keys=True, indent=1) + "\n").encode("utf-8"))


def main(
    argv: list[str] | None = None, *, read_password: Callable[[str], str] = getpass.getpass
) -> int:
    parser = argparse.ArgumentParser(prog="python -m onedoor.growth")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", help="write a workflow's installed nodes, once")
    install.add_argument("--workflow", required=True)
    install.add_argument("--db", required=True, help="the decision service's database")
    install.add_argument("--studio-db", required=True, help="the database holding the accounts")
    install.add_argument("--admin", required=True, help="the admin account running the command")
    clear = commands.add_parser("clear-stop", help="clear a stopped workflow, once resolved")
    clear.add_argument("--workflow", required=True)
    clear.add_argument("--db", required=True, help="the decision service's database")
    clear.add_argument("--studio-db", required=True, help="the database holding the accounts")
    clear.add_argument("--admin", required=True, help="the admin account running the command")
    export = commands.add_parser("export", help="write a workflow's record in fixture shape")
    export.add_argument("--workflow", required=True)
    export.add_argument("--db", required=True)
    export.add_argument("--out", required=True, type=Path)
    export.add_argument("--catalogue-out", type=Path)
    args = parser.parse_args(argv)

    database = Database(args.db)
    database.init()
    conn = database.connect()
    try:
        if args.command == "export":
            fixture, catalogue = admin.export(conn, args.workflow)
            _write_json(args.out, fixture)
            if args.catalogue_out is not None:
                _write_json(args.catalogue_out, catalogue)
            print(f"exported {len(fixture['events'])} event(s) of {args.workflow!r}")
            return 0

        from onedoor.accounts import AccountStore
        from onedoor.studio.store import open_store

        studio = open_store(args.studio_db, check_same_thread=False)
        try:
            password = read_password(f"Password for {args.admin}: ").encode("utf-8")
            account = AccountStore(studio).verify_password(args.admin, password)
        finally:
            studio.close()
        if account is None or account.role != "admin":
            print("refused: not an active admin account, or a wrong password", file=sys.stderr)
            return 1
        version = policy_loader.current_version(conn)
        if version is None:
            print("refused: no policy version is recorded in this store", file=sys.stderr)
            return 1
        if args.command == "clear-stop":
            from onedoor.guardrail import killswitch

            written = admin.clear_stop(
                conn,
                args.workflow,
                admin_username=args.admin,
                secret=keys.load_secret(args.db),
                policy_version=version,
                kill_switch=killswitch.is_engaged(conn),
            )
            print(f"cleared the stop on {args.workflow!r}")
            for event_id in written:
                print(f"  quarantined a grown node blocked while stopped: {event_id}")
            return 0
        written = admin.install(
            conn,
            args.workflow,
            admin_username=args.admin,
            secret=keys.load_secret(args.db),
            policy_version=version,
        )
        print(f"installed {args.workflow!r}: {len(written)} event(s) written")
        return 0
    except (admin.GrowthAdminError, record.GrowthRecordError) as refused:
        print(f"refused: {refused}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":  # pragma: no cover - the entry point
    raise SystemExit(main())
