"""Local accounts and the append-only account-change audit (design note
014, section 3). Password hashing is ported from onetrace-console's own,
already-reviewed `accounts.py`: `hashlib.scrypt`, `hmac.compare_digest`
(checked as actually called, not merely present), and a dummy scrypt
computation on an unknown username so "no such user" and "wrong password"
cost about the same wall-clock time.
"""

from __future__ import annotations

import hmac
import inspect
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from onedoor import accounts
from onedoor.accounts import (
    MIN_PASSWORD_LENGTH,
    AccountError,
    AccountStore,
    ConcurrencyGate,
    RateLimiter,
    SetupCode,
    TooBusy,
)


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(accounts.SCHEMA_SQL)
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def store(conn: sqlite3.Connection) -> AccountStore:
    return AccountStore(conn)


def test_a_created_account_verifies_its_own_password_and_rejects_others(
    store: AccountStore,
) -> None:
    store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    assert store.verify_password("alice", b"correct horse battery staple") is not None
    assert store.verify_password("alice", b"wrong password") is None


def test_an_unknown_username_is_refused_not_an_exception(store: AccountStore) -> None:
    assert store.verify_password("nobody", b"anything") is None


def test_a_duplicate_username_is_refused(store: AccountStore) -> None:
    store.create("alice", b"first-password12", role="admin", actor="cli")
    with pytest.raises(AccountError, match="already exists"):
        store.create("alice", b"second-password12", role="admin", actor="cli")


def test_an_unknown_role_is_refused(store: AccountStore) -> None:
    with pytest.raises(AccountError, match="not a known role"):
        store.create("alice", b"a password that is long enough", role="superuser", actor="cli")


def test_stored_parameters_match_the_owasp_scrypt_recommendation(store: AccountStore) -> None:
    account = store.create("alice", b"a password12", role="admin", actor="cli")
    assert (account.n, account.r, account.p) == (2**17, 8, 1)


def test_the_salt_is_random_per_account(store: AccountStore) -> None:
    a = store.create("alice", b"same password", role="admin", actor="cli")
    b = store.create("bob", b"same password", role="viewer", actor="cli")
    assert a.salt_hex != b.salt_hex
    assert a.hash_hex != b.hash_hex


def test_password_check_goes_through_compare_digest(
    store: AccountStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    calls = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(accounts.hmac, "compare_digest", spy)
    assert store.verify_password("alice", b"correct horse battery staple") is not None
    assert store.verify_password("alice", b"wrong") is None
    assert len(calls) == 2


def test_an_unknown_username_still_computes_a_dummy_hash_with_the_same_parameters(
    store: AccountStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    calls = []
    real = accounts._scrypt

    def spy(password: bytes, salt: bytes, *, n: int, r: int, p: int, dklen: int) -> bytes:
        calls.append((n, r, p, dklen))
        return real(password, salt, n=n, r=r, p=p, dklen=dklen)

    monkeypatch.setattr(accounts, "_scrypt", spy)
    assert store.verify_password("alice", b"correct horse battery staple") is not None
    assert store.verify_password("nobody-at-all", b"anything") is None
    assert len(calls) == 2
    assert calls[0] == calls[1], "the known and unknown paths used different scrypt parameters"


def test_a_deactivated_account_is_refused_like_an_unknown_one(store: AccountStore) -> None:
    store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    store.deactivate("alice", actor="bob")
    assert store.verify_password("alice", b"correct horse battery staple") is None


def test_a_password_shorter_than_the_minimum_is_refused(store: AccountStore) -> None:
    with pytest.raises(AccountError, match=str(MIN_PASSWORD_LENGTH)):
        store.create("alice", b"short11char", role="admin", actor="cli")
    assert len(b"short11char") == MIN_PASSWORD_LENGTH - 1
    store.create("bob", b"exactly12chr", role="admin", actor="cli")
    assert store.verify_password("bob", b"exactly12chr") is not None


def test_password_length_is_characters_after_nfc_not_bytes(store: AccountStore) -> None:
    """`"e" + COMBINING ACUTE ACCENT` normalizes to one character; 11
    repetitions is under the minimum after NFC even though it is 22 raw
    code points and 33 raw bytes (either raw measure would wrongly accept
    it); 12 repetitions must be accepted."""
    e_acute_decomposed = "é"
    eleven = (e_acute_decomposed * 11).encode("utf-8")
    twelve = (e_acute_decomposed * 12).encode("utf-8")
    assert len(eleven) == 33 and len(twelve) == 36
    assert len(eleven.decode("utf-8")) == 22
    with pytest.raises(AccountError, match="11 characters"):
        store.create("alice", eleven, role="admin", actor="cli")
    store.create("bob", twelve, role="admin", actor="cli")
    assert store.verify_password("bob", twelve) is not None


def test_a_password_verifies_the_same_whether_typed_nfc_or_nfd(store: AccountStore) -> None:
    """Review ask: hash the NFC-normalized password's UTF-8 bytes, not the
    raw ones. Before this fix, `create`/`reset_password` validated the
    password as NFC (`_normalized_password`) but then hashed the
    ORIGINAL, pre-normalization bytes anyway -- so a password created in
    one Unicode normalization form never verified when typed in the
    other, even though both are the same password by any ordinary
    definition. `"\\u00e9"` is the single, precomposed NFC code point for
    "e with an acute accent"; `"e\\u0301"` is the same character
    decomposed into "e" plus a combining acute accent, NFD -- different
    code points, same rendered password, and a real difference a
    keyboard layout or input method can actually produce."""
    nfc_password = ("é" * 12).encode("utf-8")
    nfd_password = ("é" * 12).encode("utf-8")
    assert nfc_password != nfd_password

    store.create("alice", nfc_password, role="admin", actor="cli")
    assert store.verify_password("alice", nfd_password) is not None
    assert store.verify_password("alice", nfc_password) is not None


def test_reset_password_also_hashes_the_nfc_normalized_form(store: AccountStore) -> None:
    nfc_password = ("é" * 12).encode("utf-8")
    nfd_password = ("é" * 12).encode("utf-8")
    store.create("alice", b"the-original-password12", role="admin", actor="cli")
    store.reset_password("alice", nfc_password, actor="cli")
    assert store.verify_password("alice", nfd_password) is not None


def test_any_exist_is_false_until_the_first_account_then_true(store: AccountStore) -> None:
    assert store.any_exist() is False
    store.create("alice", b"correct horse battery staple", role="admin", actor="cli")
    assert store.any_exist() is True


def test_create_writes_exactly_one_audit_row_naming_the_actor(
    store: AccountStore, conn: sqlite3.Connection
) -> None:
    store.create("alice", b"correct horse battery staple", role="admin", actor="setup")
    rows = conn.execute(
        "SELECT event, actor FROM account_audit WHERE username = 'alice'"
    ).fetchall()
    assert [(r["event"], r["actor"]) for r in rows] == [("created", "setup")]


def test_deactivate_and_set_role_each_write_their_own_audit_row(
    store: AccountStore, conn: sqlite3.Connection
) -> None:
    store.create("alice", b"correct horse battery staple", role="viewer", actor="setup")
    store.set_role("alice", "admin", actor="bob")
    store.deactivate("alice", actor="bob")
    events = [
        r["event"]
        for r in conn.execute(
            "SELECT event FROM account_audit WHERE username = 'alice' ORDER BY id"
        ).fetchall()
    ]
    assert events == ["created", "role changed to admin", "deactivated"]
    account = store.get("alice")
    assert account is not None
    assert account.role == "admin"
    assert account.active is False


def test_reset_password_changes_which_password_verifies(store: AccountStore) -> None:
    store.create("alice", b"the original password", role="admin", actor="setup")
    store.reset_password("alice", b"a brand new password", actor="cli")
    assert store.verify_password("alice", b"the original password") is None
    assert store.verify_password("alice", b"a brand new password") is not None


def test_reset_password_on_an_unknown_username_is_refused(store: AccountStore) -> None:
    with pytest.raises(AccountError, match="no account named"):
        store.reset_password("nobody", b"a brand new password", actor="cli")


def test_reset_password_rejects_a_too_short_password_and_changes_nothing(
    store: AccountStore,
) -> None:
    store.create("alice", b"the original password", role="admin", actor="setup")
    with pytest.raises(AccountError, match=str(MIN_PASSWORD_LENGTH)):
        store.reset_password("alice", b"short11char", actor="cli")
    assert store.verify_password("alice", b"the original password") is not None


def test_reset_password_writes_exactly_one_audit_row(
    store: AccountStore, conn: sqlite3.Connection
) -> None:
    store.create("alice", b"the original password", role="admin", actor="setup")
    store.reset_password("alice", b"a brand new password", actor="cli")
    events = [
        (r["event"], r["actor"])
        for r in conn.execute(
            "SELECT event, actor FROM account_audit WHERE username = 'alice' ORDER BY id"
        ).fetchall()
    ]
    assert events == [("created", "setup"), ("password reset", "cli")]


def test_the_audit_table_has_no_update_or_delete_code_path(conn: sqlite3.Connection) -> None:
    """Structural, not behavioral: the module's own source must never issue
    an UPDATE or a DELETE against `account_audit` -- insert-only by what
    the code can even do, not by convention."""
    source_upper = inspect.getsource(accounts).upper()
    assert "UPDATE ACCOUNT_AUDIT" not in source_upper
    assert "DELETE FROM ACCOUNT_AUDIT" not in source_upper


class _FlakyConnProxy:
    """Forwards every call to a real connection except `execute` with a SQL
    string matching `boom_on`, which raises instead -- a real
    `sqlite3.Connection`'s methods cannot be monkeypatched on the instance
    (they are read-only attributes of a C type), so this stands in for one
    just for the one call this test needs to fail."""

    def __init__(self, real: sqlite3.Connection, *, boom_on: str) -> None:
        self._real = real
        self._boom_on = boom_on
        self.calls = 0

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        if self._boom_on in sql:
            self.calls += 1
            raise sqlite3.OperationalError("simulated crash between the two writes")
        return self._real.execute(sql, *args)


def test_create_is_atomic_the_account_row_never_exists_without_its_audit_row(
    conn: sqlite3.Connection,
) -> None:
    """Both rows are written inside one SQL transaction, so a failure
    between the two INSERTs must leave neither behind, not an audit row
    with no account or an account with no audit row."""
    proxy = _FlakyConnProxy(conn, boom_on="INSERT INTO accounts")
    flaky_store = AccountStore(proxy)  # type: ignore[arg-type]

    with pytest.raises(sqlite3.OperationalError):
        flaky_store.create("alice", b"correct horse battery staple", role="admin", actor="setup")

    assert proxy.calls == 1
    real_store = AccountStore(conn)
    assert real_store.get("alice") is None
    assert conn.execute("SELECT COUNT(*) AS n FROM account_audit").fetchone()["n"] == 0


def test_setup_code_is_at_least_128_bits_of_entropy() -> None:
    code = SetupCode.generate()
    # secrets.token_urlsafe(16) encodes 16 random bytes (128 bits).
    import base64

    padded = code.code + "=" * (-len(code.code) % 4)
    assert len(base64.urlsafe_b64decode(padded)) >= 16


def test_setup_code_consumes_exactly_once() -> None:
    code = SetupCode.generate()
    assert code.consume(code.code) is True
    assert code.consume(code.code) is False, "a redeemed code must not redeem again"


def test_setup_code_rejects_a_wrong_candidate() -> None:
    code = SetupCode.generate()
    assert code.consume("not-the-code") is False
    # still redeemable afterward -- a wrong guess does not burn the real code
    assert code.consume(code.code) is True


def test_setup_code_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    code = SetupCode.generate()
    future = time.monotonic() + SetupCode.TTL_SECONDS + 1
    monkeypatch.setattr(time, "monotonic", lambda: future)
    assert code.expired() is True
    assert code.consume(code.code) is False


def test_setup_code_restore_lets_the_same_code_consume_again() -> None:
    code = SetupCode.generate()
    assert code.consume(code.code) is True
    code.restore()
    assert code.consume(code.code) is True, "restored, the same code must consume once more"


# --- the global hashing-memory DoS defenses (ruled on review) -------------------------


def test_a_spray_of_many_distinct_unknown_usernames_never_exceeds_the_hash_gate_cap() -> None:
    """A per-username backoff does nothing here: every username below is
    different, and each one still runs a full dummy scrypt hash. What
    actually bounds concurrent memory is `_HASH_GATE` inside `_scrypt`
    itself -- a MODULE-LEVEL gate shared by every `AccountStore`
    regardless of which connection it uses, instrumented here by wrapping
    the real `hashlib.scrypt` to record how many calls are in flight at
    once, with a short sleep forcing genuine overlap between threads
    rather than hoping for it. Each thread gets its own fresh in-memory
    connection -- a real `sqlite3.Connection` is not safe to call
    concurrently from multiple threads without its own lock, which is a
    different concern than the one this test is about."""
    lock = threading.Lock()
    state = {"current": 0, "max_seen": 0}
    real_scrypt = accounts.hashlib.scrypt

    def tracking_scrypt(*args: object, **kwargs: object) -> bytes:
        with lock:
            state["current"] += 1
            state["max_seen"] = max(state["max_seen"], state["current"])
        try:
            time.sleep(0.05)  # force genuine overlap between concurrent callers
            return real_scrypt(*args, **kwargs)  # type: ignore[arg-type]
        finally:
            with lock:
                state["current"] -= 1

    def verify_with_a_fresh_connection(username: str) -> accounts.Account | None | TooBusy:
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.executescript(accounts.SCHEMA_SQL)
        try:
            return AccountStore(c).verify_password(username, b"anything")
        except TooBusy as exc:
            # A spray deep enough to outlast the gate's own short timeout is
            # refused, not silently granted a slot anyway -- exactly the
            # "queued with a short timeout, or refused" shape this gate
            # promises, and an acceptable outcome here, not a test failure.
            return exc
        finally:
            c.close()

    usernames = [f"nobody-{i}" for i in range(12)]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(accounts.hashlib, "scrypt", tracking_scrypt)
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(verify_with_a_fresh_connection, usernames))

    for result in results:
        assert result is None or isinstance(result, TooBusy), (
            f"every call must either complete (None, unknown username) or be refused "
            f"(TooBusy) -- got {result!r}"
        )
    assert state["max_seen"] <= accounts._HASH_GATE_CAPACITY, (
        f"{state['max_seen']} scrypt calls ran at once; the cap is {accounts._HASH_GATE_CAPACITY}"
    )
    assert state["max_seen"] >= 2, "the test never actually forced two calls to overlap"


def test_concurrency_gate_refuses_rather_than_queuing_indefinitely() -> None:
    """A fresh, tiny gate -- deterministic and isolated from the module's
    own shared `_HASH_GATE` -- proves the refusal path itself: a second
    caller beyond capacity, with no slot freed inside the timeout, gets
    `TooBusy`, not an indefinite wait."""
    gate = ConcurrencyGate(1, timeout=0.05)
    released = threading.Event()

    def hold_it() -> None:
        with gate.acquire():
            released.wait(timeout=2.0)

    holder = threading.Thread(target=hold_it)
    holder.start()
    try:
        time.sleep(0.02)  # let the holder actually acquire first
        with pytest.raises(TooBusy):
            with gate.acquire():
                pass
    finally:
        released.set()
        holder.join(timeout=2.0)


def test_rate_limiter_allows_up_to_capacity_then_refuses_within_the_window() -> None:
    limiter = RateLimiter(capacity=3, period=10.0)
    now = 1000.0
    assert [limiter.allow(now=now) for _ in range(3)] == [True, True, True]
    assert limiter.allow(now=now) is False, "a 4th call inside the same window must be refused"


def test_rate_limiter_allows_again_once_the_window_rolls_forward() -> None:
    limiter = RateLimiter(capacity=1, period=10.0)
    assert limiter.allow(now=0.0) is True
    assert limiter.allow(now=5.0) is False
    assert limiter.allow(now=10.1) is True, "the first hit should have aged out of the window"
