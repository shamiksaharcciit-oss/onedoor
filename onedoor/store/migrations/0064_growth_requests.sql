-- The growth gate (onedoor 0.15), continued: what the console last answered about each
-- confirm-tier request, so onedoor can say `closed` (with the console's state) for a request
-- a person declined or that was withdrawn, and can tell a request whose last answer it did
-- not recognise. The record itself writes nothing for a no, a withdrawal or a request
-- closed after its grounds changed; this table is a reading of the console's answers, never
-- a second record. One row per request, replaced on each new answer.
CREATE TABLE growth_request_states (
    workflow       TEXT NOT NULL,
    request_id     TEXT NOT NULL,
    console_state  TEXT NOT NULL,
    final          INTEGER NOT NULL CHECK (final IN (0, 1)),
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (workflow, request_id)
);
