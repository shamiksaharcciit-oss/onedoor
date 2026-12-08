"""`csrf_matches` (review ask: `hmac.compare_digest`, never `==`, for
every CSRF comparison) -- correctness here; the constant-time property
itself is not something a unit test can observe, the same reason
`test_accounts.py`'s own `test_password_check_goes_through_compare_digest`
checks that `hmac.compare_digest` was actually CALLED rather than timing
anything.
"""

from __future__ import annotations

import pytest

from onedoor.ui import csrf


def test_matching_tokens_match() -> None:
    assert csrf.csrf_matches("abc123", "abc123") is True


def test_different_tokens_do_not_match() -> None:
    assert csrf.csrf_matches("abc123", "xyz789") is False


def test_different_length_tokens_do_not_match() -> None:
    assert csrf.csrf_matches("short", "a-lot-longer-token") is False


def test_either_side_missing_never_matches() -> None:
    assert csrf.csrf_matches(None, "abc123") is False
    assert csrf.csrf_matches("abc123", None) is False
    assert csrf.csrf_matches(None, None) is False


def test_goes_through_compare_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    real = csrf.hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(csrf.hmac, "compare_digest", spy)
    assert csrf.csrf_matches("abc123", "abc123") is True
    assert len(calls) == 1
    assert calls[0] == (b"abc123", b"abc123")
