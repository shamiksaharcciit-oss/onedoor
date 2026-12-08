"""Constant-time CSRF token comparison, shared by every form handler that
compares a submitted `csrf_token` field against a stored value (a
pre-auth double-submit cookie in `onedoor.ui.auth`, or a session's own
token everywhere else). `hmac.compare_digest`, never `==` -- the same
reasoning `onedoor.accounts.AccountStore.verify_password` already gives
for comparing password hashes, applied here too on review.
"""

from __future__ import annotations

import hmac


def csrf_matches(candidate: str | None, expected: str | None) -> bool:
    """`True` iff both are present and equal, compared in constant time.
    Either side missing never matches, checked before `compare_digest` --
    which requires two actual strings, not `None` -- is ever called."""
    if candidate is None or expected is None:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))
