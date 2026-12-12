-- The growth gate (onedoor 0.15). One workflow's growth record, its graph and its budget
-- counter, written in the same transaction; the workflow's console state; and an
-- append-only log of the admin commands run against a workflow. A store with no growth
-- workflow has these tables empty and behaves exactly as before.

-- The `growth:` policy section, as loaded: one row per workflow. `config_json` is the
-- workflow's canonical configuration, including the oneLoop policy file's text and its
-- sha256 and the replay inputs derived from it; it is part of the policy-version
-- snapshot whenever any row exists.
CREATE TABLE growth_policies (
    workflow     TEXT PRIMARY KEY,
    config_json  TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

-- The record: one row per event, in chain order. `event_json` is the event's canonical
-- form (sorted keys, ASCII-only); `event_digest` is its digest without the record
-- block, the value the next event carries as `record.chain`.
CREATE TABLE growth_events (
    workflow      TEXT NOT NULL,
    position      INTEGER NOT NULL,
    event_id      TEXT NOT NULL,
    kind          TEXT NOT NULL,
    rule_id       TEXT NOT NULL,
    verdict       TEXT NOT NULL,
    event_json    TEXT NOT NULL,
    event_digest  TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (workflow, position),
    UNIQUE (workflow, event_id)
);

CREATE TRIGGER growth_events_append_only_update BEFORE UPDATE ON growth_events
BEGIN SELECT RAISE(ABORT, 'growth_events is append-only'); END;
CREATE TRIGGER growth_events_append_only_delete BEFORE DELETE ON growth_events
BEGIN SELECT RAISE(ABORT, 'growth_events is append-only'); END;

-- The graph's live state, rewritten from the replay of the record each time an event is
-- written; checked against a fresh replay of the record at start-up.
CREATE TABLE growth_nodes (
    workflow           TEXT NOT NULL,
    node_id            TEXT NOT NULL,
    node_type          TEXT NOT NULL,
    privilege_json     TEXT NOT NULL,
    birth_event        TEXT NOT NULL,
    birth_rule         TEXT NOT NULL,
    birth_ceiling_json TEXT NOT NULL,
    parent             TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('live', 'quarantine', 'reversed')),
    PRIMARY KEY (workflow, node_id)
);

CREATE TABLE growth_edges (
    workflow     TEXT NOT NULL,
    edge_id      TEXT NOT NULL,
    from_node    TEXT NOT NULL,
    to_node      TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('spawn', 'route', 'observe')),
    birth_event  TEXT NOT NULL,
    PRIMARY KEY (workflow, edge_id)
);

-- Each rule's budget spend; checked against the spend recomputed from the record.
CREATE TABLE growth_spend (
    workflow  TEXT NOT NULL,
    rule_id   TEXT NOT NULL,
    spent     INTEGER NOT NULL CHECK (spent >= 0),
    PRIMARY KEY (workflow, rule_id)
);

-- The workflow's state towards the console: normal, reduced (console unreachable) or
-- stopped (the console refused the record, or a fault). The anchor is the last one the
-- console returned that matched this record; NULL until the first upload.
CREATE TABLE growth_workflow_state (
    workflow             TEXT PRIMARY KEY,
    state                TEXT NOT NULL CHECK (state IN ('normal', 'reduced', 'stopped')),
    anchor_events        INTEGER,
    anchor_last_event_id TEXT,
    anchor_chain         TEXT,
    stopped_reason       TEXT,
    updated_at           TEXT NOT NULL
);

-- Every admin command run against a workflow (install, and later clearing a stop),
-- whether it wrote anything or was refused. Append-only.
CREATE TABLE growth_admin_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow    TEXT NOT NULL,
    command     TEXT NOT NULL,
    actor       TEXT NOT NULL,
    outcome     TEXT NOT NULL,
    detail      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TRIGGER growth_admin_log_append_only_update BEFORE UPDATE ON growth_admin_log
BEGIN SELECT RAISE(ABORT, 'growth_admin_log is append-only'); END;
CREATE TRIGGER growth_admin_log_append_only_delete BEFORE DELETE ON growth_admin_log
BEGIN SELECT RAISE(ABORT, 'growth_admin_log is append-only'); END;
