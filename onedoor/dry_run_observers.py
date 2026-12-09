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
import sqlite3
import sys
import urllib.parse
from pathlib import Path

from onedoor.guardrail.models import Policy
from onedoor.guardrail.policy import PolicyStore, dry_run_observer_message, dry_run_observers
from onedoor.store.clock import now_utc
from onedoor.store.db import Connection

EXIT_USAGE_ERROR = 64
"""The `sysexits.h` convention `onedoor.decision_ref` already uses, for the same
reason: distinct from the ordinary 0/1 this command's own finding uses."""


def _open_readonly(path: Path) -> sqlite3.Connection:
    """Open `path` so that a write -- not just none this module's own code
    happens to issue, but one from ANYWHERE touching this connection --
    is refused by SQLite itself. `onedoor.store.db.connect`'s own
    `PRAGMA journal_mode=WAL` is a write (it would raise against `mode=ro`
    the moment a page actually needed writing); this never calls it, and
    never runs a migration, because `Database.init()` does both.

    `immutable=1` ONLY when `<path>-wal` is absent. `immutable=1` tells
    SQLite the file will not change for the life of this connection and
    skips the WAL-index machinery entirely (so no `-shm`/`-wal` sidecar is
    ever created) -- but that is exactly what makes it the wrong choice
    while a `-wal` already exists: `immutable=1` reads only the base file,
    so a write already committed into the WAL by another connection (the
    service, running, between its own checkpoints) would be silently
    invisible, and this command could report "none" while a tier-0 policy
    that will rehearse sits one checkpoint away from existing. Without
    `immutable=1`, a plain `mode=ro` open correctly consults whatever
    `-wal`/`-shm` are already there -- and because they already exist,
    opening them does not create anything new either; the read-only promise
    holds either way, by different means depending on what is actually
    there to read.

    `urllib.parse.quote` on the POSIX-form path, not the raw string: a SQLite
    URI filename is parsed like one, so a path holding a space, `#`, or `?`
    (ordinary on a user's own filesystem, read-only here regardless) must be
    escaped the same way any other URI component would be.
    """
    quoted = urllib.parse.quote(path.resolve().as_posix())
    wal_path = path.with_name(path.name + "-wal")
    suffix = "" if wal_path.exists() else "&immutable=1"
    conn = sqlite3.connect(f"file:{quoted}?mode=ro{suffix}", uri=True, factory=Connection)
    conn.row_factory = sqlite3.Row
    return conn


def _from_db(path: Path) -> list[Policy]:
    conn = _open_readonly(path)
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
            "Read-only. The WAL is checked once, at the start of this read -- a write "
            "committed by another process after that check, before this one finishes, "
            "can still be missed. For a guaranteed reading against --db, stop the "
            "service (or whatever else holds the database open) first."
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
