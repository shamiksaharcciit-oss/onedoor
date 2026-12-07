"""`onedoor ui` -- the one-command launcher (design note `docs/design/014-local-
signin-and-management-ux.md`). Slice 1: the launcher itself, spawning the
service and the management UX as two separate OS processes, with a loopback
bind refusal and a Host/Origin rebinding defense on both. Sign-in, roles,
the key store, and the engage-only kill-switch credential are later slices,
layered onto the same two child entry points this slice already spawns.
"""

from __future__ import annotations
