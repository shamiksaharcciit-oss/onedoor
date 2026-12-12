-- The growth gate (onedoor 0.15), continued: the key each grown node acts under, and the
-- refusals the growth route answers before any check.

-- One row per node whose key has been issued. The key itself is never stored: only its
-- sha256, written in the same transaction that marks it issued, at the moment onedoor
-- builds the first response that reports the node's spawn permitted. Until then the node
-- has no key and nothing can act as it. A reversed node keeps its row: its key stays
-- bound to it, and is refused.
CREATE TABLE growth_node_keys (
    workflow    TEXT NOT NULL,
    node_id     TEXT NOT NULL,
    key_sha256  TEXT NOT NULL UNIQUE,
    issued_at   TEXT NOT NULL,
    PRIMARY KEY (workflow, node_id)
);

CREATE TRIGGER growth_node_keys_set_once BEFORE UPDATE ON growth_node_keys
BEGIN SELECT RAISE(ABORT, 'a node key binding is written once'); END;
CREATE TRIGGER growth_node_keys_kept BEFORE DELETE ON growth_node_keys
BEGIN SELECT RAISE(ABORT, 'a node key binding is never removed'); END;

-- A growth request refused before any check: an unknown rule or instrument, R-install
-- asked for, the workflow in reduced mode or stopped, the kill switch, or the caller's
-- own fault (a malformed body, an owned field, an unknown key). Nothing reaches the
-- record for these. `caller` is the principal name when the key had one, otherwise the
-- key's keyed fingerprint; never any part of a key. Append-only.
CREATE TABLE growth_refusals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow    TEXT NOT NULL,
    caller      TEXT NOT NULL,
    status      INTEGER NOT NULL,
    reason      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TRIGGER growth_refusals_append_only_update BEFORE UPDATE ON growth_refusals
BEGIN SELECT RAISE(ABORT, 'growth_refusals is append-only'); END;
CREATE TRIGGER growth_refusals_append_only_delete BEFORE DELETE ON growth_refusals
BEGIN SELECT RAISE(ABORT, 'growth_refusals is append-only'); END;
