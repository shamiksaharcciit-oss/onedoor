-- approval-packet-v1.md Section 7: "All four live beside request_digest/
-- approval_ref_status wherever those already travel: the approvals row,
-- each decision row the approval reaches, ... and the export." Migration
-- 0056 covers the decision rows (actions_audit); this covers the
-- approvals row itself, the same way request_digest (migration 0030)
-- does -- approval_ref_status does NOT live on approvals (it is an
-- actions_audit-only column, migration 0013), so this migration is not
-- "the same precedent as both named fields," only as request_digest.
--
-- approvals.packet_digest/.packet_format/.basis/.renderer -- set only on
-- the call to cas_approve/deny that actually resolves the approval
-- (approve or deny), never on a vote that still leaves it pending
-- (NeedsMoreApprovers). All four NULL (the default, and every row before
-- this migration, and every approval not yet resolved) -- the same
-- "nothing recorded, current behaviour" fallback this engine's other
-- migrations already use.

ALTER TABLE approvals ADD COLUMN packet_digest TEXT;
ALTER TABLE approvals ADD COLUMN packet_format TEXT;
ALTER TABLE approvals ADD COLUMN basis TEXT;
ALTER TABLE approvals ADD COLUMN renderer TEXT;
