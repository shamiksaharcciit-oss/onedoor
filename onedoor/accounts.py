"""Local accounts and the append-only account-change audit (design note 014,
section 3). Both live in the Studio database (`--studio-db`), as a new
table each -- never the enforcer database, which has exactly one write
path (ratification) the Studio side may use; an account table there would
open a second one.

Password hashing is ported from onetrace-console's own, already-reviewed
`accounts.py` essentially unchanged: stdlib-only scrypt (`hashlib.scrypt`),
OWASP's Password Storage Cheat Sheet's first listed row (`N=2**17` / 128
MiB, `r=8`, `p=1`), `hmac.compare_digest` for the comparison (never `==`),
and a dummy scrypt computation against fixed parameters when the username
does not exist, so "no such user" and "wrong password" cost about the
same wall-clock time.

Every account mutation (create, deactivate, change role) writes its own
account and its own audit row inside ONE SQL transaction against this
single database file -- not two ordered writes a crash between them could
invert, because there is nothing for a crash to invert: either both rows
exist or neither does. (Slice 7's key store needs the ordered, two-step
form instead, because its key row and its audit row live in two different
SQLite files that cannot share one transaction -- this module's own rows
never face that problem.)

A per-username backoff (slice 3) throttles repeated guesses against ONE
account, but it does nothing against a caller who tries many DISTINCT
usernames once each -- including usernames that do not exist, since
`verify_password`'s own timing defense runs a full dummy hash for those
too. Each `scrypt` call costs 128 MiB regardless of which path it is on,
so that spray's real cost is memory, not attempts-per-account, and nothing
about per-username bookkeeping bounds it. `_HASH_GATE` below bounds how
many of those calls may be computing at once, process-wide, which bounds
the memory directly rather than inferring a bound from a request rate.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import sys
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from onedoor.store.db import tx

SCRYPT_N = 2**17
"""OWASP's Password Storage Cheat Sheet's first listed scrypt row:
`N=2**17` (128 MiB), `r=8` (1024 bytes), `p=1` -- equivalent security to
the other rows it lists, trading memory for parallelism; this one needs no
tuning for a host with many processors."""
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 64
SALT_BYTES = 16

MIN_PASSWORD_LENGTH = 12
"""OWASP's own minimum-length recommendation for a user-chosen password --
no composition rules (no forced digit/symbol), since length is the
recommendation, not a checklist of character classes."""

ROLES = ("viewer", "operator", "admin")
"""Design note 014, section 3. `admin` includes every other role and no
other nesting; the route-to-role table that enforces that lives with the
role check itself (slice 4), not here."""

_USERNAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")


class TooBusy(RuntimeError):
    """Refused: a global capacity or rate limit is already exhausted. A
    caller sees this instead of waiting indefinitely -- an unbounded wait
    queue is itself a memory-exhaustion path, just one hop further out."""


class ConcurrencyGate:
    """Bounds how many callers may be inside the guarded section at once,
    process-wide. A caller beyond `capacity` waits up to `timeout` seconds
    for a slot to free, then is refused rather than queued indefinitely."""

    def __init__(self, capacity: int, *, timeout: float) -> None:
        self._sem = threading.BoundedSemaphore(capacity)
        self.capacity = capacity
        self.timeout = timeout

    @contextmanager
    def acquire(self) -> Iterator[None]:
        if not self._sem.acquire(timeout=self.timeout):
            raise TooBusy(
                f"refused: {self.capacity} already in flight and no slot freed within "
                f"{self.timeout}s"
            )
        try:
            yield
        finally:
            self._sem.release()


@dataclass
class RateLimiter:
    """A global token bucket: at most `capacity` calls may succeed in any
    rolling `period`-second window, shared across every caller and every
    username -- the thing a per-username backoff structurally cannot
    provide, since a spray across many distinct usernames never repeats
    one of them often enough for a per-username counter to see it coming.
    """

    capacity: int
    period: float
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _hits: deque[float] = field(default_factory=deque)

    def allow(self, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            cutoff = now - self.period
            while self._hits and self._hits[0] < cutoff:
                self._hits.popleft()
            if len(self._hits) >= self.capacity:
                return False
            self._hits.append(now)
            return True


_HASH_GATE_CAPACITY = 2
"""At most this many `scrypt` calls compute at once, process-wide --
bounding peak memory to `_HASH_GATE_CAPACITY * 128 MiB` regardless of how
many distinct usernames (real or nonexistent) are presented concurrently."""
_HASH_GATE_TIMEOUT = 2.0
"""How long a caller waits for a hashing slot before being refused. Short
on purpose: this is a loopback desktop tool with normally at most a
handful of concurrent sign-in attempts, so a slot should free almost
immediately in ordinary use; a caller still waiting after two seconds is
far more likely to be part of the spray this gate exists to stop than an
unlucky legitimate one."""
_HASH_GATE = ConcurrencyGate(_HASH_GATE_CAPACITY, timeout=_HASH_GATE_TIMEOUT)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS accounts (
    username   TEXT PRIMARY KEY,
    salt_hex   TEXT NOT NULL,
    hash_hex   TEXT NOT NULL,
    n          INTEGER NOT NULL,
    r          INTEGER NOT NULL,
    p          INTEGER NOT NULL,
    dklen      INTEGER NOT NULL,
    role       TEXT NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

-- Append-only: no code path in this module ever issues an UPDATE or a
-- DELETE against this table, only INSERT -- one row per account created,
-- deactivated, or role-changed.
CREATE TABLE IF NOT EXISTS account_audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    username   TEXT NOT NULL,
    event      TEXT NOT NULL,
    actor      TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class AccountError(RuntimeError):
    """An account operation refused: a bad username, a duplicate, a bad
    password, an unknown role, or similar."""


@dataclass(frozen=True, slots=True)
class Account:
    username: str
    salt_hex: str
    hash_hex: str
    n: int
    r: int
    p: int
    dklen: int
    role: str
    active: bool
    created_at: str


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _scrypt(password: bytes, salt: bytes, *, n: int, r: int, p: int, dklen: int) -> bytes:
    """Every call -- the real hash on create/verify, and the dummy hash on
    an unknown or inactive username alike -- goes through `_HASH_GATE`
    first, so the 128 MiB this costs is bounded process-wide no matter how
    many distinct usernames are presented at once."""
    with _HASH_GATE.acquire():
        return hashlib.scrypt(
            password, salt=salt, n=n, r=r, p=p, maxmem=200 * 1024 * 1024, dklen=dklen
        )


def _normalized_password(password: bytes) -> str:
    """Validated and NFC-normalized. Counted in Unicode code points after
    NFC normalization -- never raw bytes, and never raw (pre-normalization)
    code points either -- so a password's own encoding never changes
    whether it passes."""
    try:
        text = password.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AccountError(f"password is not valid UTF-8: {exc}") from None
    normalized = unicodedata.normalize("NFC", text)
    if len(normalized) < MIN_PASSWORD_LENGTH:
        raise AccountError(
            f"password is {len(normalized)} characters (after NFC normalization); a "
            f"minimum of {MIN_PASSWORD_LENGTH} is required (OWASP Password Storage "
            "Cheat Sheet's own length recommendation). No other composition rule is "
            "enforced."
        )
    return normalized


def _normalize_for_hash(password: bytes) -> bytes:
    """The bytes actually hashed: NFC-normalized UTF-8, so the same password
    typed as NFD (some keyboard layouts and input methods produce that form,
    not NFC) verifies the same as its NFC form -- found on review: `create`
    and `reset_password` validated the password as NFC via
    `_normalized_password` but then hashed the ORIGINAL, pre-normalization
    bytes anyway, so an NFD-typed password at sign-in never matched an
    NFC-typed one at creation even though both are, by every ordinary
    definition, the same password. Invalid UTF-8 hashes unchanged rather
    than raising -- `verify_password` must never raise on a bad candidate,
    only return `None`, so this never raises either."""
    try:
        text = password.decode("utf-8")
    except UnicodeDecodeError:
        return password
    return unicodedata.normalize("NFC", text).encode("utf-8")


def validate_new_account(username: str, password: bytes) -> None:
    """Raises `AccountError` for a bad username or a bad password -- every
    check `create()` itself applies EXCEPT the duplicate-username lookup,
    which needs the same database round trip `create()` already makes
    right before its own write. Exists so a caller with an irreversible
    side effect of its own to sequence around (burning a one-time setup
    code, say) can validate first and act on the result before that side
    effect happens, rather than after."""
    if not _USERNAME_RE.match(username):
        raise AccountError(
            f"{username!r} is not a usable username: lowercase letters, digits, "
            "'_' or '-', starting with a letter, 2-64 characters."
        )
    _normalized_password(password)


def _row_to_account(row: sqlite3.Row) -> Account:
    return Account(
        username=row["username"],
        salt_hex=row["salt_hex"],
        hash_hex=row["hash_hex"],
        n=row["n"],
        r=row["r"],
        p=row["p"],
        dklen=row["dklen"],
        role=row["role"],
        active=bool(row["active"]),
        created_at=row["created_at"],
    )


class AccountStore:
    """Accounts and their audit trail, bound to the Studio database's own
    connection -- never a second store of its own, and never the enforcer
    database."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def any_exist(self) -> bool:
        return self._conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone() is not None

    def get(self, username: str) -> Account | None:
        row = self._conn.execute(
            "SELECT * FROM accounts WHERE username = ?", (username,)
        ).fetchone()
        return None if row is None else _row_to_account(row)

    def create(self, username: str, password: bytes, *, role: str, actor: str) -> Account:
        validate_new_account(username, password)
        if role not in ROLES:
            raise AccountError(f"{role!r} is not a known role: {ROLES}")
        if self.get(username) is not None:
            raise AccountError(f"an account named {username!r} already exists")
        salt = secrets.token_bytes(SALT_BYTES)
        digest = _scrypt(
            _normalize_for_hash(password),
            salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            dklen=SCRYPT_DKLEN,
        )
        now = _now_iso()
        with tx(self._conn):
            self._conn.execute(
                "INSERT INTO account_audit (username, event, actor, created_at) "
                "VALUES (?, 'created', ?, ?)",
                (username, actor, now),
            )
            self._conn.execute(
                "INSERT INTO accounts "
                "(username, salt_hex, hash_hex, n, r, p, dklen, role, active, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (
                    username,
                    salt.hex(),
                    digest.hex(),
                    SCRYPT_N,
                    SCRYPT_R,
                    SCRYPT_P,
                    SCRYPT_DKLEN,
                    role,
                    now,
                ),
            )
        account = self.get(username)
        if account is None:  # pragma: no cover - the insert above just committed
            raise AccountError(f"account {username!r} vanished immediately after creation")
        return account

    def verify_password(self, username: str, password: bytes) -> Account | None:
        """The matching `Account` iff it exists, is active, and the
        password matches -- `None` otherwise. A missing or inactive account
        still runs one dummy scrypt computation against fixed parameters,
        so "no such user" and "wrong password" cost about the same
        wall-clock time."""
        account = self.get(username)
        if account is None or not account.active:
            _scrypt(
                _normalize_for_hash(password),
                b"\x00" * SALT_BYTES,
                n=SCRYPT_N,
                r=SCRYPT_R,
                p=SCRYPT_P,
                dklen=SCRYPT_DKLEN,
            )
            return None
        computed = _scrypt(
            _normalize_for_hash(password),
            bytes.fromhex(account.salt_hex),
            n=account.n,
            r=account.r,
            p=account.p,
            dklen=account.dklen,
        )
        if hmac.compare_digest(computed, bytes.fromhex(account.hash_hex)):
            return account
        return None

    def deactivate(self, username: str, *, actor: str) -> None:
        if self.get(username) is None:
            raise AccountError(f"no account named {username!r} exists")
        now = _now_iso()
        with tx(self._conn):
            self._conn.execute(
                "INSERT INTO account_audit (username, event, actor, created_at) "
                "VALUES (?, 'deactivated', ?, ?)",
                (username, actor, now),
            )
            self._conn.execute("UPDATE accounts SET active = 0 WHERE username = ?", (username,))

    def set_role(self, username: str, role: str, *, actor: str) -> None:
        if role not in ROLES:
            raise AccountError(f"{role!r} is not a known role: {ROLES}")
        if self.get(username) is None:
            raise AccountError(f"no account named {username!r} exists")
        now = _now_iso()
        with tx(self._conn):
            self._conn.execute(
                "INSERT INTO account_audit (username, event, actor, created_at) "
                "VALUES (?, ?, ?, ?)",
                (username, f"role changed to {role}", actor, now),
            )
            self._conn.execute("UPDATE accounts SET role = ? WHERE username = ?", (role, username))

    def reset_password(self, username: str, password: bytes, *, actor: str) -> None:
        """A lost password's recovery path (design note 014, section 3):
        `python -m onedoor.accounts reset-password <username>` is the one
        caller, and `actor` is always its own fixed `"cli"` marker there --
        "possession of the box" is the recovery credential, same as every
        other loopback-only surface in this engagement, not a second
        sign-in step."""
        if self.get(username) is None:
            raise AccountError(f"no account named {username!r} exists")
        _normalized_password(password)  # validated here; the hash below uses the NFC form
        salt = secrets.token_bytes(SALT_BYTES)
        digest = _scrypt(
            _normalize_for_hash(password),
            salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            dklen=SCRYPT_DKLEN,
        )
        now = _now_iso()
        with tx(self._conn):
            self._conn.execute(
                "INSERT INTO account_audit (username, event, actor, created_at) "
                "VALUES (?, 'password reset', ?, ?)",
                (username, actor, now),
            )
            self._conn.execute(
                "UPDATE accounts SET salt_hex = ?, hash_hex = ?, n = ?, r = ?, p = ?, "
                "dklen = ? WHERE username = ?",
                (salt.hex(), digest.hex(), SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DKLEN, username),
            )


@dataclass
class SetupCode:
    """A one-time code for creating the first admin account (design note
    014, section 3) -- generated with `secrets`, lives in memory only, and
    is never persisted anywhere. Expires on process stop (nothing to
    restore it from) or after `TTL_SECONDS`, whichever comes first; the
    recovery for an expired code is restarting `onedoor ui`, which mints a
    fresh one.
    """

    TTL_SECONDS = 15 * 60

    _code: str
    _minted_at: float
    _consumed: bool = False

    @classmethod
    def generate(cls) -> SetupCode:
        return cls(_code=secrets.token_urlsafe(16), _minted_at=time.monotonic())

    @property
    def code(self) -> str:
        return self._code

    def expired(self) -> bool:
        return time.monotonic() - self._minted_at > self.TTL_SECONDS

    def consume(self, candidate: str) -> bool:
        """`True` exactly once, iff `candidate` matches, is not expired,
        and has not already been redeemed -- `False` every time after,
        including a correct candidate presented again."""
        if self._consumed or self.expired():
            return False
        if not hmac.compare_digest(candidate.encode("utf-8"), self._code.encode("utf-8")):
            return False
        self._consumed = True
        return True

    def restore(self) -> None:
        """Undo a `consume()` that already returned `True` -- the one
        legitimate use: the caller consumed the code, then the account
        create it was gating raised `TooBusy` before writing anything to
        the database at all, so no account exists and a second attempt
        with the SAME code is not a reuse of anything -- it is the first
        attempt that actually succeeds. Never called after `create()`
        itself has written: `AccountError` (duplicate, bad input) means
        setup is done or was never going to succeed with this candidate
        either way, not a reason to hand the code back."""
        self._consumed = False


def main(argv: list[str] | None = None) -> int:
    """`python -m onedoor.accounts reset-password <username>` (design note
    014, section 3): the one CLI-only recovery path for a lost password,
    run from the same machine -- "possession of the box" is the recovery
    credential. The new password is read with `getpass` (never a CLI
    argument: a password on argv sits in shell history and in every other
    process's view of this one's command line), asked twice and compared
    before anything is written.

    `onedoor.studio.store` is imported here, not at module scope: that
    module itself imports `onedoor.accounts` (for `accounts.SCHEMA_SQL`,
    concatenated into its own schema) -- a top-level import in the other
    direction would be a real circular import, not just an unused one.
    """
    import argparse
    import getpass

    from onedoor.studio.store import open_store

    parser = argparse.ArgumentParser(prog="python -m onedoor.accounts")
    subparsers = parser.add_subparsers(dest="command", required=True)
    reset = subparsers.add_parser(
        "reset-password", help="reset a local account's password from the command line"
    )
    reset.add_argument("username")
    reset.add_argument("--studio-db", default="studio.db", help="path to the Studio database")
    args = parser.parse_args(argv)

    conn = open_store(args.studio_db, check_same_thread=False)
    try:
        store = AccountStore(conn)
        if store.get(args.username) is None:
            print(f"no account named {args.username!r} exists", file=sys.stderr)
            return 1
        password = getpass.getpass("New password: ").encode("utf-8")
        confirm = getpass.getpass("Confirm new password: ").encode("utf-8")
        if password != confirm:
            print("the two entries did not match; nothing was changed", file=sys.stderr)
            return 1
        try:
            store.reset_password(args.username, password, actor="cli")
        except AccountError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"password reset for {args.username!r}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":  # pragma: no cover - exercised via the console script
    raise SystemExit(main())
