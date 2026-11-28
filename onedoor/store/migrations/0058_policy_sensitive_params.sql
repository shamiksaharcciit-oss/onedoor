-- Policy.sensitive_params (onedoor 0.13, models.py) has existed as a model
-- field since it was added but was never a column on this table: upsert()
-- never wrote it and the snapshot read never read it back, so a policy
-- configured with it, once it went through the real store, always came
-- back with sensitive_params=[] -- the field's own pydantic default,
-- silently reinstated on every read. Never released: added and fixed
-- inside the same unreleased cycle.
--
-- policies.sensitive_params_json -- a JSON array of dotted paths, the same
--     shape and the same NOT NULL DEFAULT '[]' effects_json/
--     param_effects_json already use for a plain list field (0002) --
--     never a nullable sub-object the way untrusted_params_json is, since
--     this field is never optional itself, only ever empty.

ALTER TABLE policies ADD COLUMN sensitive_params_json TEXT NOT NULL DEFAULT '[]';
