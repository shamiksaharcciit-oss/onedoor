# oneLoop policy format "0.1": policies and their derived replay inputs

These files are copied byte for byte from the oneloop-policy-format pack written for
onedoor 0.15 (pack zip sha256 `ff3632506dc28eb331be2f1a59fe5a8fbc476dcb03ede4131caa1b2639fd5040`,
its SHA256SUMS sha256 `d6f8af6a4b12ea7cef0b0511a534bd2dd8113eac0fa9a08656f2b31bedf1a545`).
They are licensed under the Apache License, Version 2.0, as oneLoop is (the same licence
as onedoor; see `LICENSE` at the repository root).

- `policies/ingest-growth.yaml`: the ingest pipeline's growth policy, unchanged.
- `policies/claims-growth.yaml`: a second policy whose narrowed ceiling is not empty.
- `golden/<policy>-tools-are-privileges.json` and `golden/<policy>-tools-not-privileges.json`:
  what oneLoop's own `replay-inputs` command prints for each policy under each flag.

`onedoor/growth/upstream_policy.py` derives the replay inputs from the policy format's
text alone, written by AI agents in this programme, never from oneLoop's code.
`tests/growth/test_upstream_policy.py` pins every file below by sha256 and requires the
derivation to give all four golden files, compared as parsed JSON. `.gitattributes`
keeps git from rewriting their line endings.

| File | sha256 |
|---|---|
| `golden/claims-tools-are-privileges.json` | `9fa0b4b015ed28dce140f7acfe7fa00d8691e3d970f6f408920f5e2377eb9078` |
| `golden/claims-tools-not-privileges.json` | `ca7da01d750afbc2229972bbe216edd9c7fd4c9aed7ff8ba15753c3093432ecf` |
| `golden/ingest-tools-are-privileges.json` | `4fe752a3a44239b850d1b4a54596f0fdd89159fdf1fcc817447a9075db4a29c4` |
| `golden/ingest-tools-not-privileges.json` | `aa98f23a745318f1eec9cb689a267027b8ac6b0b17c0a463dfe7a54ecc873d3f` |
| `policies/claims-growth.yaml` | `07ef4360ff41620ccd68a95318a469e5328fd8996176bd98025e076bfd8b2326` |
| `policies/ingest-growth.yaml` | `51968b860546d28de5e0fae4c781da3bbd4e179eb5b5c36752c8be8a98d7552e` |
