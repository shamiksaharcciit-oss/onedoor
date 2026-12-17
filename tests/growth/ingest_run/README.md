# An earlier ingest demo's growth record

`ingest-run.json` is the growth record of a real run of a small document-ingest pipeline,
from an earlier demo. It spawns grown chunkers as type `chunker` and budgets the rule
`R-specialise`. It is replayed under its own `catalogue.json` and its own `budgets`,
unchanged, as a conformance fixture, and must give the result in `replay.json`.

It is not evidence for deriving replay inputs from an upstream policy file; that derivation
is tested separately.

These three files are copied byte for byte from the growth gate's brief for onedoor 0.15,
and match that pack's own checksums. They are pinned by sha256 in
`tests/growth/test_checker_conformance.py`.

| File | sha256 |
|---|---|
| `catalogue.json` | `3243c01c797dcaaa56cea2927a636c14cdebed77f7a37eaa72f41caf428db1ac` |
| `ingest-run.json` | `43cf2e8b6d58ae42dcc8caa146ebcc26a5a09c907ec1ff5e38fd77b1b9174931` |
| `replay.json` | `9c055d82404106be628f04ab28ef3f9b6d682f1c9d37104e8e6486ba677baf12` |
