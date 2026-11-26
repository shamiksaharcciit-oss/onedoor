-- `deny` gains the same `channel` `cas_approve` already has
-- (0048_approval_channel.sql) -- "key" | "link" | "library", naming which
-- identity space refused the approval. A denial is a single, terminal
-- decision with no accumulation across approvers, so this is its own
-- column rather than a JSON list like approver_channels_json: one value,
-- not a parallel array.
--
-- approvals.decided_channel -- NULL (the default, and every row from
--     before this migration, and every call that omits `channel`) means no
--     channel is known for this decision -- the same "nothing recorded,
--     current behaviour" fallback this engine's other migrations already
--     use.

ALTER TABLE approvals ADD COLUMN decided_channel TEXT;
