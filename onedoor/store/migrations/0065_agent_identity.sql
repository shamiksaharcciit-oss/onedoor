-- An outside agent identity bound to the decide key (onedoor 0.16): the identity an
-- admin registered for the key when it was created, copied into each decision row from
-- the key store at decide time, never from the request. Recorded, not verified: onedoor
-- checks no token and asks no issuer.
--
-- NULL on every row before this migration, and on every row whose key has no binding.
-- A row carrying it is sealed under row preimage /9; a row without it is sealed /8,
-- exactly as before, so its row_hash and decision_digest are unchanged.
ALTER TABLE actions_audit ADD COLUMN agent_identity_json TEXT;
