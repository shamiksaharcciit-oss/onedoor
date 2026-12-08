-- ND-058 (design note 014, section 5): the authenticated ratifier,
-- `onedoor/ratification/2`'s own new field. `ratifications.ratified_by_session`
-- was declared NOT NULL by 0017; a new ratification made through the
-- signed-in UX has no declared session string at all (there is no
-- declared-string fallback inside that launcher, at any point), so the
-- column has to become able to hold that absence honestly, and SQLite's
-- `ALTER TABLE` cannot relax an existing column's `NOT NULL` -- only
-- `ADD COLUMN`, `RENAME COLUMN`, `DROP COLUMN` and `RENAME TABLE` are
-- supported. The table is rebuilt instead: every existing row's own
-- column values are copied verbatim, in the same order, nothing
-- recomputed and nothing reinterpreted -- the house rule against history
-- rewrites binds VALUES, not whether the schema can later express a
-- shape an old row never needed. `ratified_by_user` is the new,
-- independently-nullable column; an old row gets NULL in it, exactly as
-- absent as it has always truthfully been.

-- Found on review: exactly one of the two columns must be set, on every
-- row -- `onedoor.studio.ratify.ratify()` already refuses both-set and
-- neither-set with a `TypeError` before this table is ever reached, but
-- that is Python-side defense only. Any other write path (there is
-- exactly one meant to exist, but the table itself did not say so) could
-- otherwise insert a row this schema never should have allowed. `(a IS
-- NULL) <> (b IS NULL)` is exactly XOR over the two booleans SQLite
-- evaluates `IS NULL` to (0 or 1): true when exactly one side is NULL.
CREATE TABLE ratifications_0059_rebuild (
    ratification_digest TEXT PRIMARY KEY,
    from_version        TEXT,
    to_version          TEXT NOT NULL,
    candidate_digest    TEXT NOT NULL,
    backtest_digest     TEXT,
    kill_switch_engaged INTEGER NOT NULL,
    ratified_by_session TEXT,
    ratified_by_user    TEXT,
    body_json           TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    CHECK ((ratified_by_session IS NULL) <> (ratified_by_user IS NULL))
);

INSERT INTO ratifications_0059_rebuild (
    ratification_digest, from_version, to_version, candidate_digest, backtest_digest,
    kill_switch_engaged, ratified_by_session, ratified_by_user, body_json, created_at
)
SELECT
    ratification_digest, from_version, to_version, candidate_digest, backtest_digest,
    kill_switch_engaged, ratified_by_session, NULL, body_json, created_at
FROM ratifications;

DROP TABLE ratifications;

ALTER TABLE ratifications_0059_rebuild RENAME TO ratifications;

CREATE INDEX IF NOT EXISTS ratifications_to_version ON ratifications(to_version);

CREATE TRIGGER IF NOT EXISTS ratifications_no_update
BEFORE UPDATE ON ratifications
BEGIN SELECT RAISE(ABORT, 'ratifications is append-only'); END;

CREATE TRIGGER IF NOT EXISTS ratifications_no_delete
BEFORE DELETE ON ratifications
BEGIN SELECT RAISE(ABORT, 'ratifications is append-only'); END;
