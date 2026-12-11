-- Known values (onedoor 0.15). A per-action-type map from a param name to
-- the values a person already expects for it; an unlisted value holds the
-- action for a person (`unlisted_value`), never denies it. Same JSON-blob
-- shape as 0033's untrusted_params_json. NULL means this action type
-- declares no known_values at all -- the opt-in default every existing
-- policy keeps.

ALTER TABLE policies ADD COLUMN known_values_json TEXT;
