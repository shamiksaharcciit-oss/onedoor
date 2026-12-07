"""In-memory sessions for the signed-in UX (design note 014, section 3).

Never persisted -- a restart signs everyone out, which is correct for
state deliberately not part of onedoor's own audit trail (the same
reasoning onetrace-console's own `sessions.py` states for itself). A
fresh session id is minted only *after* a password check succeeds, never
reused from before sign-in -- the defense against session fixation.
Idle timeout ~30 minutes, absolute timeout ~12 hours, whichever comes
first.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass

IDLE_TIMEOUT_SECONDS = 30 * 60
ABSOLUTE_TIMEOUT_SECONDS = 12 * 60 * 60


@dataclass(frozen=True, slots=True)
class Session:
    session_id: str
    username: str
    role: str
    csrf_token: str
    """Embedded in every authenticated page's forms; an authenticated POST
    carries this back and the handler compares it against the session's
    own stored value -- the "session's own CSRF token" the design note
    describes, replacing the pre-auth double-submit cookie once a session
    exists."""
    created_at: float
    last_seen: float


class SessionStore:
    """In-memory, process-wide, keyed by session id. Thread-safe: FastAPI
    runs sync route handlers on a threadpool."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def create(self, *, username: str, role: str, now: float | None = None) -> Session:
        now = time.monotonic() if now is None else now
        session = Session(
            session_id=secrets.token_urlsafe(32),
            username=username,
            role=role,
            csrf_token=secrets.token_urlsafe(32),
            created_at=now,
            last_seen=now,
        )
        with self._lock:
            self._sessions[session.session_id] = session
        return session

    def get(self, session_id: str, *, now: float | None = None) -> Session | None:
        """`None` if the session does not exist, or has aged out of either
        timeout -- which also evicts it, so an expired session never
        lingers to be found again by its old id. Touches `last_seen` on a
        hit, which is what makes the idle timeout a sliding window rather
        than a fixed one."""
        now = time.monotonic() if now is None else now
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if now - session.created_at > ABSOLUTE_TIMEOUT_SECONDS:
                del self._sessions[session_id]
                return None
            if now - session.last_seen > IDLE_TIMEOUT_SECONDS:
                del self._sessions[session_id]
                return None
            touched = Session(
                session_id=session.session_id,
                username=session.username,
                role=session.role,
                csrf_token=session.csrf_token,
                created_at=session.created_at,
                last_seen=now,
            )
            self._sessions[session_id] = touched
            return touched

    def remove(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)
