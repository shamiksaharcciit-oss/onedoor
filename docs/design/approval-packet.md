# The approval packet: what the approver saw

An approval today proves possession of the approval link
(`onedoor/guardrail/approval_link.py`'s `LinkClaims`, verified by
`approval_link.verify()`) and, once acted on, that the request named by the
link still matches what was proposed (`LinkClaims.request_digest`, checked
against `approvals.resume_digest(action_type, params)` at
`service/app.py:862-869`). It does not prove what the approver was *shown*
when they acted — no code path today renders a page, records what it
rendered, or checks that the POST which decided the action still answers for
the same content. `GET /v1/approvals/by-link/{token}` returns `valid`,
`action` and `approval_id` (`app.py:750-786`); the admin routes
(`/approve`, `/grant`, `/deny`, `app.py:685-746`) take no body at all beyond
the path parameter. This note proposes a new surface, not an enhancement of
an existing one: nothing here is built yet.

## 1. The approval packet

A packet holds everything an approval page would show and nothing else:

- `action_type` and `params` — a param the policy marks sensitive appears
  only as its own digest, not its value (see *Open question A*: this needs
  a new policy concept; `onedoor` has no notion of "sensitive" today, only
  `untrusted_params`, a differently-shaped, differently-purposed list used
  by the eval's recipient opt-in control, not by policy enforcement itself);
- `tier` and the rule that held it — `approvals.create()` already computes
  both to decide whether an approval is needed at all
  (`approvals.py:145-214`); the packet states what it already knew;
- who asked — `proposed_by`, already a stored column (`approvals.py:145-214`);
- `requested_at`/`expires_at` — already stored the same way;
- the policy version — reuse `policy_loader.py`'s existing `version_hash`
  outright. This is not a new concept: a policy version is already stamped
  onto audit rows (`guardrail/audit.py:551,707`) and already a bound-permit
  claim (`policy_version`, see §4). The packet's own member is the same
  value, not a second scheme.

Each member is named and typed in a table, same as `bound-permit-next.md`'s
own claim tables, once this note is accepted and a schema is drafted
alongside the code.

**The digest.** `onedoor` already has two canonicalization schemes, and
they disagree, which is the sharpest open question this note raises:

- `onedoor/_vendor/canonical.py` implements what its own docstring calls
  "ACJ v2" — sorts keys by code point, explicitly skips Unicode
  normalization, is *not* RFC 8785. It backs `resume_digest`,
  `mandate.core_digest`, receipts and the Merkle layer — an internal,
  audit-side convention.
- `onedoor/permit/jcs.py` implements genuine restricted RFC 8785: it sorts by
  code point and refuses every key outside the Basic Multilingual Plane, so
  its bytes agree with RFC 8785's UTF-16-code-unit order (§3.2.3) wherever it
  produces any at all. It also forbids floats, and domain-tags its output
  (`DOMAIN_TAG = b"aadp:action:v1"`) before hashing. It backs the bound
  permit's own `action_digest` — the external, AADP-interoperable
  convention.

This item's brief names RFC 8785 explicitly, which is `permit/jcs.py`, not
`_vendor/canonical.py`. **Open question B:** does the packet digest need a
*new* domain tag (e.g. `b"aadp:approval-packet:v1"`), parallel to and
distinct from `action_digest`'s own, so the two can never collide on
similar-shaped JSON? I think yes — domain separation is the whole point of
the tag `permit/jcs.py` already carries — but the tag itself is new and
needs naming alongside `action_digest`'s own registry, if there is one.

The packet's own format gets a name and a version (e.g.
`onedoor-approval-packet-v1`), stated beside the digest, the same way a
permit states its own `typ`.

## 2. The page is drawn from the packet alone

No other data reaches the approval page; it shows the packet and the first
12 hex characters of its digest, plus the renderer's own version recorded
beside it. There is no renderer today — `GET /v1/approvals/by-link/{token}`
returns JSON (`valid`, `action`, `approval_id`), not a page, and does not
record a digest of what it returned. Building this is net-new work, not a
change to that route's existing shape (which other callers may already
depend on).

## 3. The digest goes there and back

- **Stored at request time.** `approvals.create()` (`approvals.py:145-214`)
  gains a `packet_digest` column alongside `request_digest`, computed once,
  at creation, from the packet it can already assemble from its own inputs.
- **Carried on the POST.** `/approve`, `/grant` and `/deny` take no body
  today (`app.py:685-746`) — each gains one, carrying the digest the page
  showed. `POST /v1/approvals/by-link/{token}` already carries a body
  (`LinkClaims`) and already does exactly this kind of check for
  `request_digest` at `app.py:862-869` — that is the direct template for
  the packet-digest check, not a new pattern.
- **The refusal.** `onedoor` has two parallel refusal vocabularies today,
  not one: `ApprovalRefStatus` (`approval_ref.py:46-76` —
  `ABSENT/HONORED/EXPIRED/CONSUMED/UNKNOWN/ACTION_MISMATCH/PRINCIPAL_MISMATCH`,
  evidence-only, never raised as an error) and `cas_approve`/`deny`'s own
  ad hoc `ApprovalError` strings, surfaced as a 409 with the string as
  `detail` (e.g. `app.py:697,748`). A packet-digest mismatch at the admin
  routes should raise a new `ApprovalError` message in that same ad hoc
  convention ("the approval was not recorded; look again" or similar,
  exact wording deferred to the code); at the by-link route it should
  reuse the existing generic 409 ("link can't be used") already used for
  `request_digest` mismatches at the same site. Neither route should gain a
  *third* vocabulary.
- **A GET still never approves or denies.** Already true everywhere today;
  nothing here changes it.

## 4. Where the digest is kept

- the approval's own row (`approvals` table, alongside `request_digest`);
- each decision row the approval reaches (wherever `request_digest` or
  `approval_ref_status` already travels downstream — `guardrail/audit.py`,
  `decision_digest`);
- the signed permit, as a new claim. Bound permit claims today are flat
  snake_case — `action_digest, alg, aud, authorization_details, cnf,
  currentness, effective, exp, iat, iss, jkt, jti, kid, nbf, nominal,
  permit, policy_version, sub, tier, typ, type, verdict`
  (`guardrail/bound_permit.py`). `action_digest` is the direct naming
  precedent; **this note proposes `packet_digest`** as the new claim name,
  matching it. `policy_version` and `tier` already exist as claims, so the
  packet's own copies of those values need not be re-asserted there — only
  the digest itself is new;
- the export. `onedoor/export.py` exports `actions_audit` rows, not
  `approvals` rows directly; an audit row already carries `approval_id`
  and `approval_ref_status` (`docs/EXPORT.md:61,76`). `resumes_audit_id`
  (`EXPORT.md:79`) is the exact precedent for how a new field should be
  added: versioned into `decision_digest`'s own version, **omitted, not
  null, when unset** — the packet digest follows the same rule.

Each place is named in the eventual schema change, not invented ad hoc per
site.

## 5. Notifications

This item's brief says "each email, webhook or chat message." Checked
against the code: exactly two channels exist, **email and webhook**
(`service/notify.py:24-68`; `LinkClaims.link_channel` is typed
`Literal["email","webhook"]`) — there is no chat channel today. I'm flagging
this rather than silently writing a third channel into the note: either a
channel this note should also propose adding, or "chat" was shorthand for
"whatever channel" and only the two real ones apply. Open question C.

Neither existing channel shows packet content today —
`approval_notify.notify()` (`approval_notify.py:71-175`) sends an email body
that is literally `f"Approve: {url}\nDeny: {url}"` and a webhook payload of
`{"approval_id", "approve_url", "deny_url"}`. Both already thread
`request_digest` into the link tokens the messages carry
(`approval_notify.py:104-126`), so the mechanical path exists; it has just
never carried the broader packet digest, or a digest of the message body
itself, which this item also requires ("the digest of its own body as
sent"). Both would be added fields on the existing notify call, not a new
code path.

## 6. Approvals made in a caller's own interface

`cas_approve` already takes a `channel: str | None` parameter with three
recognized values — `"key" | "link" | "library"` (`approvals.py:465-472`).
`"library"` is exactly the case this item describes: no onedoor page, the
caller's own interface. The caller states the packet's digest; it is
recorded with `basis = "stated_by_caller"` wherever `channel == "library"`,
versus `basis = "presented"` for `"key"`/`"link"`, so the two are told apart
everywhere the digest appears — the row, the audit trail, the permit claim,
the export. `deny` takes no `channel` parameter today and would need one to
make the same distinction on the deny path.

## 7. What it never claims

- that the approver read or understood the packet;
- who the approver is, beyond possession of the link (unchanged from
  today: an approval link proves possession, not identity, and this note
  does not touch that);
- anything about a packet onedoor did not draw itself — a caller-stated
  digest (§6) is recorded as stated, never as presented, and nothing
  infers content from it.

## 8. AADP

I don't have the AADP draft's current "approval evidence" text in hand. The
only draft material I could find locally,
`draft_01_section10.md` ("draft-saha-aadp-bound-permit, -01"), is §10's
Recipient Confirmation — a recipient's signed record of acting on a bound
permit, a different kind of "approval" than a human approver's decision.
It's a useful precedent for *form* (RFC 9530 structured-field digests,
explicit domain tags, "REQUIRED once step N has passed" presence rules,
`crit`-list discipline for anything a verifier must understand) but it
isn't the section this item asks about.

In principle: yes, the draft's approval evidence should gain a reference to
the packet digest, for the same reason §10.3 domain-tags `action_digest` —
without it, "the approval decided this" and "the approver saw this" are
different claims that nothing ties together. But I'm not proposing specific
replacement text against a section I haven't read. If there's a file or
path for the base draft's approval-evidence section, point me to it and
I'll draft the text; otherwise this stays an open item.

## 9. Tests the code will carry (listed here, not written yet)

- the page renders nothing that isn't in the packet;
- a parameter changed after the page was drawn is refused at the POST —
  the mismatch-refusal path from §3, exercised with a param that differs
  from what was hashed;
- a POST with no digest is refused — same path, absent rather than wrong;
- each notification channel records its digests — scoped to the two real
  channels (§5) pending a decision on the third;
- a caller-stated digest is never shown as presented — `basis` stays
  `stated_by_caller` through row, audit, permit claim and export;
- the export carries the digest — `resumes_audit_id`'s own precedent
  (present only when set);
- a GET changes nothing — already true; a regression test for it, not new
  behavior.

## Open questions

**A.** "Sensitive" params: no such policy concept exists today. The
closest existing shape is `untrusted_params` (a dotted-path list, used by
the eval's recipient opt-in control, not by policy enforcement). A new
`sensitive_params` would model itself on that list's shape, but it's a new
enforcement concept, not a renaming of an existing one — worth confirming
before the code, since it changes what the policy schema can express.

**B.** Domain tag for the packet digest (§1) — new tag, or reuse
`action_digest`'s? I think new; needs a name.

**C.** Chat as a notification channel (§5) — doesn't exist today. Add it,
or was "chat" shorthand for "whichever channels exist"?

No code for this before this note is accepted.
