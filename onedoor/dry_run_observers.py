"""Which OBSERVE (tier 0) policies, in a database or a shipped pack, are
still rehearsing rather than actually reading -- because `dry_run` has
never been set to false on them. Read-only: nothing here opens a
connection for writing, runs a migration, or changes a policy.

    python -m onedoor.dry_run_observers --db <path to an onedoor database>
    python -m onedoor.dry_run_observers --pack <a name from onedoor.templates.PACKS>

0.14.0 is why this exists: before it, tier 0 ran for real regardless of
`dry_run`; from 0.14.0 it honours the flag the same as every other tier
always has. `dry_run` defaults true, so a policy written before 0.14.0,
and never given `dry_run: false`, is about to start rehearsing instead of
reading on upgrade -- this names exactly which ones, before that happens,
rather than after a read silently stops.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from onedoor.guardrail.models import Policy
from onedoor.guardrail.policy import PolicyStore, dry_run_observer_message, dry_run_observers
from onedoor.store.clock import now_utc
from onedoor.store.db import Database

EXIT_USAGE_ERROR = 64
"""The `sysexits.h` convention `onedoor.decision_ref` already uses, for the same
reason: distinct from the ordinary 0/1 this command's own finding uses."""


def _from_db(path: Path) -> list[Policy]:
    conn = Database(str(path)).connect()
    try:
        return PolicyStore().all(conn)
    finally:
        conn.close()


def _from_pack(name: str) -> list[Policy]:
    from onedoor.templates import PACKS

    for pack in PACKS:
        if pack.name == name:
            policies, _effects = pack.load()
            return policies
    known = ", ".join(sorted(p.name for p in PACKS))
    print(f"usage error: no shipped pack named {name!r} -- known packs: {known}", file=sys.stderr)
    raise SystemExit(EXIT_USAGE_ERROR)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m onedoor.dry_run_observers",
        description=(
            "List every OBSERVE (tier 0) policy, in a database or a shipped pack, "
            "that is still rehearsing because dry_run has never been set to false. "
            "Read-only."
        ),
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--db", type=Path, help="an onedoor database file")
    source.add_argument("--pack", help="a shipped pack's name, e.g. payments")
    args = parser.parse_args(argv)

    if args.db is not None:
        if not args.db.is_file():
            print(f"usage error: no database at {args.db}", file=sys.stderr)
            return EXIT_USAGE_ERROR
        policies = _from_db(args.db)
    else:
        policies = _from_pack(args.pack)

    observers = dry_run_observers(policies, now_utc())
    if not observers:
        print("none -- every OBSERVE policy here already has dry_run: false")
        return 0
    for policy in observers:
        print(dry_run_observer_message(policy))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
