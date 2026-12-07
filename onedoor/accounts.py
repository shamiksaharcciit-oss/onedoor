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
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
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
    return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, maxmem=200 * 1024 * 1024, dklen=dklen)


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
        if not _USERNAME_RE.match(username):
            raise AccountError(
                f"{username!r} is not a usable username: lowercase letters, digits, "
                "'_' or '-', starting with a letter, 2-64 characters."
            )
        if role not in ROLES:
            raise AccountError(f"{role!r} is not a known role: {ROLES}")
        if self.get(username) is not None:
            raise AccountError(f"an account named {username!r} already exists")
        _normalized_password(password)  # validated; the hash is computed from the raw bytes
        salt = secrets.token_bytes(SALT_BYTES)
        digest = _scrypt(password, salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN)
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
                password,
                b"\x00" * SALT_BYTES,
                n=SCRYPT_N,
                r=SCRYPT_R,
                p=SCRYPT_P,
                dklen=SCRYPT_DKLEN,
            )
            return None
        computed = _scrypt(
            password,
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
