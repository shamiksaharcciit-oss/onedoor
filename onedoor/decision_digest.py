"""The canonical form of one `actions_audit` row, and its digest.

One function, imported by both the decide path (`onedoor.guardrail.decision`,
to compute a `decision_ref` at the moment a row is written) and the export
(`onedoor.export`, to compute the same digest later from the same row read
back) -- so the two can never quietly diverge into two different renderings
of "the same" row. Neither module re-derives this logic; both call it.

Stdlib-only on purpose: `onedoor.decision_ref`'s checker imports this module
too, and it must stay vendorable by a consumer (a onetrace console, say)
without pulling in onedoor's own dependency tree.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping

OMIT_WHEN_NONE: tuple[str, ...] = (
    "resumes_audit_id",
    "decide_principal",
    "resume_digest_expected",
    "resume_digest_actual",
    "permit_jti",
    "untrusted_matched_json",
    "unlisted_matched_json",
    "sequence_events_considered",
    "sequence_rule_matched",
    "sequence_history_incomplete",
    "plan_ref",
    "plan_consumed_count_after",
    "plan_consumed_amount_after",
    "approvers_json",
    "escalated_to",
    "escalated_at",
    "resume_key_principal_mismatch",
    "resume_thread_id",
    "resume_tool_call_id",
    "packet_digest",
    "packet_format",
    "basis",
    "renderer",
    "agent_identity_json",
)
"""Columns omitted from `canonical_row_record` when `None`, each because a row
sealed before the column existed must not change digest the moment `ALTER
TABLE` gives it a NULL value -- see that function's own docstring. Module
level, like `preimage.EXCLUDED`/`FIELD_ORDER`, so a test can patch it to show
the omission is load-bearing rather than assume it."""


def canonical_row_record(row: sqlite3.Row | Mapping[str, object]) -> dict[str, object]:
    """Every column of an `actions_audit` row, exactly as stored -- no float ever
    allowed (E10: every numeric column on this table is an integer or an
    already-canonical decimal string inside a JSON-text column, so a float here
    is a bug in the row, not a formatting choice).

    One deliberate exception: `resumes_audit_id` (migration `0025`) is omitted
    when it is `None`. Every other column already existed when this
    function was written, so a row that predates it was never digested without
    that column present. `resumes_audit_id` is different: a row written and
    digested BEFORE migration `0025` ran gets read back afterwards with this
    column newly present (SQL NULL, from the `ALTER TABLE`) -- and this function
    reads `row.keys()` from whatever the connection hands it, so an unqualified
    inclusion would change that row's digest the moment the column existed,
    breaking "the decision_digest of every existing row is unchanged" for every
    row ever written. Omitting it when `None` makes an old row's digest and a
    new, ordinary (non-resumption) row's digest identical to what they would be
    without the column at all; a row that actually resolves a PROPOSED row --
    a genuine resumption, or (0.13) a human's approval-channel decline --
    sets a real value, which IS included, covering the new field like any
    other.

    `decide_principal` (migration `0029`) is the same exception, for the same
    reason: a row sealed before this column existed must not change digest the
    moment `ALTER TABLE` gives it a NULL value, and an ordinary in-process
    decision with no decide key to fingerprint is also legitimately `None`
    going forward, not only on an old row -- both read the same as a row with
    no such column at all. A row with a real decide key sets a real value,
    which IS included.

    `resume_digest_expected`/`resume_digest_actual` (migration `0031`) are the same
    exception again: `None` on every row before `0031`, and `None` on every row
    `0031`'s one refusal path never touches afterward -- only a `resume_request_
    mismatch` denial sets real values, which ARE included.

    `permit_jti` (migration `0032`) is the same exception again: `None` on
    every row before `0032`, and `None` on every row with no bound permit,
    before or after -- only a row that actually issued one sets a real value,
    which IS included (and tampering with it moves the digest, same as any
    other column).

    `untrusted_matched_json` (migration `0034`) is the same exception again:
    `None` on every row before `0034`, and `None` on every row whose policy
    carries no `untrusted_params` block at all, before or after -- a row
    whose policy DOES declare one sets a real value (including an empty list,
    when nothing matched), which IS included.

    `sequence_events_considered`/`sequence_rule_matched`/`sequence_history_incomplete`
    (migration `0037`) are the same exception again: `None` on every row before
    `0037`, and `None` on every row whose policy carries no `sequence` block,
    before or after -- a row whose policy DOES declare one sets real values
    (including zero/False, when nothing matched), which ARE included.

    `plan_ref`/`plan_consumed_count_after`/`plan_consumed_amount_after`
    (migration `0039`) are the same exception again: `None` on every row
    before `0039`, and `None` on every decision a plan did not satisfy,
    before or after -- only a row a plan match actually produced sets real
    values, which ARE included.

    `approvers_json`/`escalated_to`/`escalated_at` (migration `0041`) are the
    same exception again: `None` on every row before `0041`, and `None` on
    every decision that did not resume an approval at all, before or after --
    only a row that DID resume one sets a real value for `approvers_json`
    (even `[]`, for a mandate-only resumption with no approver), which IS
    included.

    `resume_key_principal_mismatch` (migration `0051`) is the same exception
    again: `None` on every row before `0051`, and `None` on every row a
    resume-by-key lookup finds no differently-principaled row at, before or
    after -- only the one row that lookup actually finds such a mismatch for
    sets a real value (`True`, never `False`), which IS included.

    `resume_thread_id`/`resume_tool_call_id` (migration `0054`) are the same
    exception again: `None` on every row before `0054`, and `None` on every
    `exec_intent` row no caller gave a resume key for, before or after --
    only a row a caller DID give one for sets real values, which ARE
    included.

    `packet_digest`/`packet_format`/`basis`/`renderer` (migration `0056`,
    approval-packet-v1.md Section 7) are the same exception again: `None`
    on every row before `0056`, and `None` on every decision that never
    resolves an approval at all, before or after -- only the decision that
    DOES resolve one (approve or deny) sets real values for the first three
    (`renderer` stays `None` even then, unless something actually drew a
    page), which ARE included.

    `agent_identity_json` (migration `0065`, onedoor 0.16) is the same exception
    again: `None` on every row before `0065`, and `None` on every row whose
    decide key has no agent identity bound, before or after -- only a row made
    with a bound key sets a real value, which IS included (and tampering with
    it moves the digest, same as any other column).
    """
    keys = row.keys()
    record: dict[str, object] = {}
    for key in keys:
        if key in OMIT_WHEN_NONE and row[key] is None:
            continue
        value = row[key]
        if isinstance(value, float):
            row_id = row["id"] if "id" in keys else "?"
            raise TypeError(
                f"actions_audit.{key} carries a float ({value!r}) on row id={row_id!r}; "
                "onedoor forbids floats on the evaluation path (E10) and this digest "
                "refuses to hash one into a decision record"
            )
        record[key] = value
    return record


def canonical_row_json(record: Mapping[str, object]) -> bytes:
    """RFC-8785-adjacent, but only as far as this table's own values need:
    sorted keys, no floats (checked by `canonical_row_record` before this ever
    runs), tight separators, non-ASCII escaped -- exactly what
    `python -m onedoor.export` writes for one line.

    `ensure_ascii=True` is written explicitly, not left to `json.dumps`'s own
    default: onetrace 0.12 depends on this exact form, so the choice must
    stay visible in the source rather than ride along on a stdlib default
    that a future change here could silently flip.
    """
    return json.dumps(
        dict(record), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


def decision_digest(row: sqlite3.Row | Mapping[str, object]) -> str:
    """`sha256:<hex>` of the canonical JSON of one `actions_audit` row.

    Works whether chaining is on or off: chaining's own columns
    (`prev_hash`/`seq`/`row_hash`/`sig`/`key_id`/`alg`) are ordinary columns
    on this table like any other, NULL when chaining is not enabled -- this
    function renders whatever the row actually holds, never branching on
    whether chaining happens to be configured.
    """
    record = canonical_row_record(row)
    digest = hashlib.sha256(canonical_row_json(record)).hexdigest()
    return f"sha256:{digest}"
