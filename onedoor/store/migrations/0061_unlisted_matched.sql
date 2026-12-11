-- Known values (onedoor 0.15). Which of this action type's own
-- `known_values` params carried a value outside its list -- a receipt
-- member, not part of the cryptographic preimage (the same treatment as
-- 0034's untrusted_matched_json), and omitted from the decision digest when
-- NULL. NULL for every row written before this migration, and for a row
-- whose policy declares no known_values at all.

ALTER TABLE actions_audit ADD COLUMN unlisted_matched_json TEXT;
