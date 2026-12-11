"""Reading onedoor's own mandate reference on the recipient side.

A bound permit onedoor issues may carry a `mandate` claim `{type, id, digest}`
of type `onedoor/mandate-core-digest/1` (bound-permit-next.md, "The mandate
reference"). That type is onedoor's own, deliberately not `aae`: the digest is
onedoor's own `core_digest`, not an AAE mandate digest. This module tells a
recipient what such a reference says, so its `MandateEvaluator` can decide:

- `id == digest`: the mandate layer was consulted and answered PERMIT; no
  ratification was needed ("consulted, no ratification").
- `id == "approval:<n>"`: the mandate layer deferred, and its authority
  ratified approval `<n>` before the action resumed.

What a recipient does with either is its own policy. Like the rest of
`onedoor.permit`, this module imports nothing from the engine; the type string
and the `approval:` prefix are kept in step with `onedoor.guardrail.mandate`
by a test, not by an import.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ONEDOOR_MANDATE_TYPE = "onedoor/mandate-core-digest/1"
RATIFIED_ID = re.compile(r"approval:([1-9][0-9]*)")


class MalformedMandateReference(ValueError):
    """A reference of onedoor's own type whose fields do not read as either shape."""


@dataclass(frozen=True)
class OnedoorMandateReference:
    digest: str
    ratified_approval_id: int | None
    """`None` when the mandate layer was consulted and permitted with no
    ratification; otherwise the approval its authority ratified."""

    @property
    def consulted_without_ratification(self) -> bool:
        return self.ratified_approval_id is None


def read(reference: dict[str, object]) -> OnedoorMandateReference | None:
    """`None` when the reference is not onedoor's own type (another evaluator's
    business). Raises `MalformedMandateReference` when it is onedoor's type but
    its `digest` is missing or blank, or its `id` is neither the digest itself nor
    `approval:<n>`."""
    if reference.get("type") != ONEDOOR_MANDATE_TYPE:
        return None
    digest = reference.get("digest")
    ident = reference.get("id")
    if not isinstance(digest, str) or not digest.strip():
        raise MalformedMandateReference("an onedoor mandate reference needs a digest")
    if ident == digest:
        return OnedoorMandateReference(digest=digest, ratified_approval_id=None)
    if isinstance(ident, str):
        match = RATIFIED_ID.fullmatch(ident)
        if match is not None:
            return OnedoorMandateReference(digest=digest, ratified_approval_id=int(match.group(1)))
    raise MalformedMandateReference(
        f"an onedoor mandate reference's id must be its digest or approval:<n>, got {ident!r}"
    )
