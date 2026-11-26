-- approval-packet-v1.md Section 7: four values carried on the decision
-- that RESOLVES an approval (approve or deny), never as packet members and
-- never on the PROPOSED row that precedes that resolution (Section 7's own
-- text: "carried on the decision that resolves the approval"; commit 5
-- builds and sets them, reading tier/rule/policy_version from that
-- approval's own PROPOSED row rather than any live policy lookup).
--
-- actions_audit.packet_digest -- Section 6's digest.
-- actions_audit.packet_format -- always "onedoor-approval-packet/1" when
--     packet_digest is set, duplicated on purpose (Section 7).
-- actions_audit.basis        -- "presented" or "stated_by_caller", derived
--     from channel (approvals.py:462-476; design note Section 6).
-- actions_audit.renderer     -- "<name>/<version>" of whatever drew the
--     page the approver saw; present only when something did.
--
-- All four NULL (the default, and every row before this migration and
-- every decision that never resolves an approval at all) -- the same
-- "nothing recorded, current behaviour" fallback this engine's other
-- migrations already use, and the same reason resumes_audit_id
-- (0025_resumes_audit_id.sql) is omitted from decision_digest when unset.

ALTER TABLE actions_audit ADD COLUMN packet_digest TEXT;
ALTER TABLE actions_audit ADD COLUMN packet_format TEXT;
ALTER TABLE actions_audit ADD COLUMN basis TEXT;
ALTER TABLE actions_audit ADD COLUMN renderer TEXT;
