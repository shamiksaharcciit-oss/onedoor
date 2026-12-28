# Changelog

onedoor is the reference implementation of the AADP Internet-Draft
(`draft-saha-aadp`). Per-requirement conformance status, gaps included, lives in
[CONFORMANCE.md](CONFORMANCE.md). The ticket-by-ticket plan is kept privately,
not in this repository.

## 0.16.0 — Unreleased

### Added

A decide key can carry an outside agent identity, bound once when an admin creates the
key in the management UI, and kept on rotation. onedoor copies it from the key store into
every decision made with that key, as `agent_identity_json` in the decision row and the
export. It is **recorded, not verified**: onedoor checks no token and asks no issuer, and
never records a token. The members follow onetrace's receipt design for an agent identity
(`profile`, `issuer`, `subject`, optionally `tenant`, `on_behalf_of` and `more`, with
`source` always `configuration`). An identity sent in a request body is ignored. A grown
node's key, an environment key and an in-process decision carry none. Bad input at
creation is refused by name, with nothing written; the binding can't be changed
afterwards (create a new key instead).

The growth interface moves to 0.5. Until a grown node's key is issued, the graph names
the read that issues it, as `key_read` on the node, so a client restarting with a node and
no key on file can get the key. `key_read` is shown only to the workflow's own requester
key. A spawn whose node is reversed before its first `permitted` response gets no key: the
response says `"node_key_refused": "node_reversed"` instead, then and on every later read.

From a source checkout, `python -m tests.growth.serve_for_client` serves a real onedoor, on
a temporary store with the console stand-in behind it, for a growth client's own tests. It
is a test fixture, not a deployment.

### Changed

The module that loads an upstream policy file is now `onedoor.growth.upstream_policy`,
and its class is `UpstreamPolicy`. The old import, `onedoor.growth.oneloop_policy`, no longer
exists, and nothing stands in for it: code that imported it must import
`onedoor.growth.upstream_policy` instead. A growth workflow's stored configuration and
the policy file's format are unchanged.

The row preimage gains `/9`, which hashes `agent_identity_json`. The version is chosen
per row: a row with an agent identity is sealed `/9`; a row without one is sealed `/8`,
byte for byte as in 0.15, so its `row_hash`, its `decision_digest` and every
`decision_ref` already issued for it are unchanged (`docs/row-preimage.md` §7).

The Studio's ratify routes, `POST /drafts/{draft_id}/ratify` and the deprecated
`POST /draft/{draft_id}/ratify`, now need a signed-in session and answer 401 without one.
A session note no longer ratifies, and the ratify page shows no Ratify button until you
sign in: run the Studio with `onedoor ui`. Receipts already sealed with a session note are
unchanged: they keep `ratified_by_session`, and are never shown as a signed-in account's.

### Removed

`python -m onedoor.studio`, deprecated in 0.15, is retired: it served the Studio without
sign-in. It now opens nothing, prints the command to use instead, and exits 2. Run the
Studio behind sign-in with `onedoor ui --db onedoor.db --studio-db studio.db --policies
policies.yaml`. `onedoor.studio.server.serve()`, which only that launcher called, is
removed with it.

### Fixed

A `Proxy` can now close what it opened. `Proxy.close()` ends its downstream MCP server and
closes its store connection, and `with Proxy(...) as proxy:` does the same on exit.
Before, nothing in the library could end the downstream server: it ran until the `Proxy`
was garbage-collected or the process exited. `python -m onedoor.mcp.proxy` now closes its
proxy when it stops.

The service now also refuses to start when a key in `ONEDOOR_DECIDE_KEYS`,
`ONEDOOR_ADMIN_KEYS` or `ONEDOOR_ENGAGE_KEYS` is an active key of another role in the key
store, or when a key in `ONEDOOR_ADMIN_KEYS` or `ONEDOOR_ENGAGE_KEYS` is a grown node's
key. Before, only the three environment lists were compared, so a key created in `onedoor
ui` and also listed in the environment could hold two roles, for example propose an action
and approve it. To start again, remove the key from the list or revoke the stored key; the
message names it by its id.

The service's growth routes no longer log a refusal for a request with no key, or with a
key the service does not know. Before, every such 401 added a row to `growth_refusals`, an
append-only table, so anyone who could reach the service could add rows that can never be
removed. A refusal is now logged only for a key in one of the three environment lists, an
active key in the key store, or a grown node's key. The answer, 401 `unauthorized`, is
unchanged.

## 0.15.0 — 2026-12-16

### Added

`onedoor.growth.checker` replays a growth record in growth-event format 0.2.0
and re-derives every decision in it: permits, reproduced denies and proposals,
with the format's refusal codes, graph digests and per-rule budgets. It is the
first part of 0.15's growth gate. It was written from the format's text alone,
by AI agents in this programme, as a third implementation of that format, and it
passes the format's 46 conformance fixtures, which are copied in under
Apache-2.0 and pinned by sha256.

A `growth:` policy section declares, per workflow, its oneLoop policy file and
how the host grants privileges; onedoor derives the replay inputs (root
privilege, catalogue with the grown type, and the growth budget) from that file,
exactly as oneLoop's own `replay-inputs` command does, and keeps no copy of them
beside it. The section's instrument table is the only source of who can write an
instrument, and its rule tiers may be stricter than the oneLoop policy's, never
weaker. A oneLoop policy file loads all or nothing, refusing anything its format
does not allow.

A growth workflow's record is kept in the store, append-only, with its graph and
budget spend beside it in the same transaction; every event is checked against a
replay of the record before it is written. At every boot the stored graph and
spend must equal a fresh replay of the record, or nothing starts, and a policy
change the existing record cannot satisfy refuses the whole load. The growth
section and the oneLoop policy file's text join the policy version, only when a
growth workflow exists, so a policy set without one keeps its hash. `python -m
onedoor.growth install` writes a workflow's installed nodes once, after checking
an admin account's password, and names that admin by pseudonym; `python -m onedoor.growth export` writes the record
in replay-fixture shape.

`POST /v1/growth/{workflow}/decide` decides a growth request and writes one
event: onedoor fills in everything the checks judge, runs the format's checks in
order, and answers `permitted`, `denied` with the check's code, `waiting` for a
person, `waiting_for_console`, or `proposed`; a permit is reported only once the
console's copy holds it. `GET /v1/growth/{workflow}/requests/{id}` reads a
decision back. A growth request comes only from a decide key given a principal
name, which is set once when the key is created, kept on rotation and never
edited; the record names the requester by that name. A permitted spawn's node
gets its own key, created when the permit is first reported and returned once;
only its sha256 is kept. A grown node acts through `/v1/decide` under that key,
and is refused, and audited, when its binding, its status in onedoor's own graph
or its privilege does not allow the action: a quarantined node may only read, a
reversed node may do nothing.

Each growth workflow names its console: onedoor uploads the record to it, in
parts of at most 100 events and 2 MiB, and requires the console's checked copy
to agree with the record at every step. The bearer token is read from an
environment variable or a file named in the policy, never from the policy
itself, and is never stored. HTTPS is verified; plain HTTP is allowed only to
127.0.0.1 or [::1]; redirects are never followed. When the console is
unreachable or busy, the workflow is in reduced mode and only quarantine and
reverse are decided; when it refuses the record, or answers anything the
contract does not define, the workflow stops and nothing more is written until
an admin clears it with `python -m onedoor.growth clear-stop`.
`ONEDOOR_GROWTH_SYNC_SECONDS` sets how often uploads run (default 5; 0 turns
them off, and then no permit is ever reported as acting).

A confirm-tier growth request goes to a person through the console: it is
written as a propose carrying the request, its grounds and its evidence; one
without all three, or with an evidence that is not a non-empty object, is
refused 400 `bad_request` with nothing written, since the person decides from
them (the evidence keys the console lists per kind are not checked in 0.15).
onedoor asks the console for each open request and writes a person's yes after
re-running the format's checks against the graph as it stands: a permit, or a
deny with the failing check's code when the graph moved since the request. The
answer names the console's whole approver string as its ratifier. A permitted
promote is followed, in the same transaction, by the route from root that puts
the node live. A no, a withdrawal, or a request closed unwritten writes nothing
and reads `closed` with the console's state; a state the contract does not list
writes nothing and is read again; the console not knowing a request its copy
holds stops the workflow. `POST /v1/growth/{workflow}/requests/{id}/withdraw`
lets the requester, and only the requester, withdraw its own request, and `GET
/v1/growth/{workflow}/graph` gives the live graph, its open requests and the
workflow's state.

The graph also gives each grown node's `strategy` where its spawn carried one,
each open request's `request` (what it is for), and whether the kill switch is
engaged, beside the workflow's state rather than folded into it: the switch
passes removals and a stop does not. While the switch is engaged, a person's
yes to anything but a removal is not written: onedoor closes the request at the
console as `not_written`, it reads `closed`, and nothing waits for the switch's
release.

Growth decisions show in the usual views. Studio's history and the viewer page
each have a Growth decisions section, read straight from the growth record and
labelled as coming from it: growth decisions are not rows of the audit log, its
hash chain, its receipts or its export, and the views keep no copy. The audit
export (`python -m onedoor.export`) says so and names the growth record's own
export, `python -m onedoor.growth export`. The live-state page shows a read-only
line per growth workflow: normal, reduced or stopped, with the anchor the
console last agreed to, and the reason for a stop. The public page is
docs/growth-gate.md.

### Changed

Earlier notes use 'audited by use' and 'independent checker/implementation' for
checks made inside this project: a second implementation in this repository, and
checks made by AI agents. No outside party has audited or reviewed onedoor.

`scripts/gate.py --all` now takes the heavy-run lock by default, in
`HEAVY_RUN.lock` beside the checkout; `ONEDOOR_HEAVY_RUN_LOCK` still overrides
the path, and `--no-heavy-run-lock` skips it and says so. The lock file names
its owner (host, pid, start time, command). A held lock is refused with that
owner and how to clear a stale lock by hand; the gate never removes or takes
over a lock it did not create. Contributor tooling only, not part of the
installed package.

Each of onedoor's HTTP apps (the decision service, the MCP gateway, the Studio
and `onedoor ui`) now reads what is left of a request's body, up to 2 MiB,
before an answer it gives without having read it: a refusal, a redirect to sign
in, a 404 or a 405. Answering first and closing on the unread body could make
the connection reset on Windows, and a client then lost the answer. Past 2 MiB,
or if the rest of the body does not arrive within 30 seconds, the answer goes
out unchanged with `Connection: close`. A route that reads its own body is
untouched and has no new size limit.

### Deprecated

`python -m onedoor.studio` is deprecated. It serves the Studio without sign-in:
its requests carry no session, and the Studio answers them without the sign-in
and role checks `onedoor ui` applies. Use `onedoor ui`, which serves the Studio
behind sign-in. `python -m onedoor.studio` is retired in 0.16.

## 0.14.0 — 2026-12-10

### Breaking: read-only (tier 0) policies now honour `dry_run`

**Who is affected:** anyone with a policy at tier 0 (OBSERVE) that has never
set `dry_run: false`. Under 0.13.2 and every earlier release, such a policy
ran its read for real regardless of `dry_run` -- tier 0 never checked the
flag at all. From 0.14.0 it is checked, the same as every other tier
already was, so that policy now rehearses instead of actually reading.

**The fix:** set `dry_run: false` on any tier-0 policy you intend to keep
reading for real. `python -m onedoor.dry_run_observers --db <path>` (or
`--pack <name>`) lists exactly which of your policies still need it before
you upgrade; onedoor itself now warns, by name, at start-up (the service,
the MCP gateway, the LangChain middleware, and anyone loading a policy file
as a library all share the one check).

### Security

- security fix: ledger signature verification
- fix: a repeated action retry at the same resume key could end in a
  database error instead of an answer
- fix: a read-only tool call through the LangChain integration could be
  refused instead of running

Detail on each of the three above is in the release notes for this
version, not here.

### Added — local sign-in and the management UX (`onedoor ui`)

`onedoor ui` is a new, one-command launcher: it starts the decision service
and the management UX together and opens your browser to it, instead of
running each by hand.

Local accounts: username/password sign-in, with `admin`/`operator`/`viewer`
roles and an append-only audit trail of every account created, deactivated,
or changed. Sign-in sessions (cookies), CSRF protection on every form, and a
one-time setup code that creates the first admin account the first time
`onedoor ui` runs.

Every screen in the management UX is now gated by role -- viewer, operator,
or admin -- not simply "signed in or not." Ratifying a policy change now
records WHICH signed-in account ratified it, not just a free-text session
note typed into a form.

A lost local password can be reset from the command line:
`python -m onedoor.accounts reset-password <username>`.

Service API keys (decide/admin) can now be created, rotated, and revoked
from the management UX; revocation takes effect immediately, no restart
needed.

A signed-in admin can engage the kill switch from the management UX, after
re-entering their own password; disengaging it still requires direct access
to the decision service's own admin API, unchanged.

### Fixed — found and fixed before this release ever shipped

`onedoor ui --host`/`--service-host` refuse anything other than a loopback
address (127.0.0.1, localhost, `::1`) before either process starts, matching
0.14's loopback-only design -- including a real bug where a listener bound
to `::1` would have refused every request reaching it, since the Host/Origin
allowlist never recognized that address's own bracketed form.

Setting up the first admin account: typing a bad username or password no
longer burns your one-time setup code, including when a transient "too
busy" condition strikes after the code was already accepted -- either way,
you get another try with the same code.

A password typed with an accented or composed character now verifies
correctly regardless of which Unicode normalization form your keyboard or
input method happened to produce it in.

The kill-switch engage call never goes through an HTTP/HTTPS proxy, even if
your shell has one configured for everything else -- it only ever talks to
the local decision service.

The key-management and kill-switch screens' password re-entry (step-up) is
rate-limited and backed off the same way sign-in itself is -- and all three
now share one throttle, so repeated wrong-password attempts against the
same account are counted together no matter which screen they came from.

Every page in the management UX now tells the browser never to cache it,
including the page that shows a newly created key.

The database guarantees every ratification record names exactly one
ratifier -- a signed-in account or a declared session note, never both and
never neither.

A signed-in session is re-checked against its account on every request:
deactivating an account signs it out immediately, and a role change --
including whether the kill-switch Engage control is shown -- takes effect
on the very next request rather than waiting for the next sign-in.

Also: the sign-in/step-up throttle no longer grows its memory without bound
under a sustained spray of distinct usernames; CSRF token comparisons run in
constant time; concurrent use of the service-key store's shared database
connection is properly serialized.

## 0.13.2 — 2026-12-06

### Security — `ConsumeStore` could let a bound permit's effect run twice under concurrent presentation

**Affected:** every release from 0.8.0 (the first to ship
`onedoor.permit.recipient.verify()`/`ConsumeStore`) through 0.13.1. **Exposed:**
only recipients that can handle two presentations of the same permit at once --
multiple threads, async tasks, or worker processes sharing one `ConsumeStore`. A
recipient that only ever retries sequentially, or runs one at a time, was never
affected. **Action:** upgrade; if you supply your own `ConsumeStore`, implement
`try_reserve` first (see Migration below).

`onedoor.permit.recipient.verify()`'s one-time-use guarantee (bound-permit profile
§12) depended on three separate `ConsumeStore` calls -- `get`, `in_progress`,
`mark_in_progress` -- with no lock spanning them. Two truly concurrent
presentations of the same permit could each pass the `in_progress` check before
either completed its own reservation, and both receive a fresh `VERIFIED` result.
A recipient driving this would run the permit's effect twice, for a permit meant
to authorize it once.

`ConsumeStore` now exposes one atomic primitive, `try_reserve(iss, jti,
content_digest)`, replacing that three-call sequence entirely; only its `WON`
outcome may become a fresh `VERIFIED`. **This is a breaking change to the
`ConsumeStore` Protocol:** a deployment supplying its own store (anything other
than the bundled `InMemoryConsumeStore`) must implement `try_reserve` before
upgrading. `verify()` refuses outright -- a `could-not-check` result, never a
raised exception -- if the store does not, rather than silently fall back to the
old, racy sequence.

**Migration.** A database-backed store implements `try_reserve` as one
statement: `INSERT INTO consume_store (iss, jti, content_digest, completed)
VALUES (?, ?, ?, FALSE) ON CONFLICT (iss, jti) DO NOTHING`, against a table with
`PRIMARY KEY (iss, jti)` -- the constraint itself is the atomic point, never
application code. Zero rows affected means another caller already holds the
reservation (or has already completed it); the existing row's own
`completed`/`content_digest` columns say which. `put` now completes an OPEN
reservation only (`UPDATE ... WHERE iss = ? AND jti = ? AND completed = FALSE`);
zero rows affected is an error, not a silent no-op, since it means the key was
already completed or never reserved at all. A reservation that is `WON` and
never completed (the recipient crashes before calling `put`) stays open forever
by design -- there is no expiry, since one would risk running the effect a
second time for a permit whose first attempt actually succeeded but crashed
before recording it. Every later presentation of that permit sees the
retryable in-progress refusal for it instead of a fresh decision; an operator
resolves a stuck reservation by hand, from outside onedoor, once they know
(out of band) whether the effect actually ran.

`onedoor.permit.recipient.InMemoryConsumeStore` (the reference implementation
this package ships) implements `try_reserve` under a lock, closing the race
within one process; it remains not durable and not shared across processes, as
already documented.

### Fixed — `canonical_row_json`'s `ensure_ascii` default is now written explicitly

`onedoor.decision_digest.canonical_row_json` already serialized with
`json.dumps`'s own default `ensure_ascii=True` -- this changes no behavior, only
makes that choice visible in the source rather than riding along on a stdlib
default a later edit here could silently flip. Verifiers that recompute
decision digests depend on this exact serialization. Pinned with a vector test:
a row carrying a euro sign, an accented letter, an emoji, and a non-BMP character
outside either, hashing to a literal expected digest computed independently of
this module, not by calling it back.

### Development

`scripts/gate.py` gains an opt-in lock (`ONEDOOR_HEAVY_RUN_LOCK`) against two overlapping full gate runs on one machine; contributor tooling only, not part of the installed package.

## 0.13.1 — 2026-12-05

### Fixed — a fresh `onedoor[service]`/`onedoor[studio]` install could answer 500 to every request

`fastapi>=0.162` added `opentelemetry-api` as its own hard, unbounded dependency (a
"native telemetry" feature this project never asked for and never configured).
`opentelemetry-api` 1.46.0 renamed `opentelemetry._logs` to `opentelemetry.logs`;
fastapi 0.162.7's own feature-detection for that module does not know about the
rename, so it read telemetry as configured even though nothing had ever configured
it, and crashed inside its own ASGI middleware on every single request --
`/v1/health` included. A decision service installed with a plain
`pip install "onedoor[service]"` answered nothing at all, to any request, the moment
PyPI started serving the renamed `opentelemetry-api`.

`[service]`, `[studio]`, and `[dev]` now declare `opentelemetry-api>=1.27,<1.46`
directly -- the same tested range `[otel]` already uses -- rather than leaving the
version to whatever fastapi happens to pull in that week.
`tests/release/test_opentelemetry_cap.py` holds both ends: one test reads the built
wheel's own metadata and fails if any extra that declares fastapi leaves
opentelemetry-api undeclared or unbounded; the other installs the built wheel into a
brand-new virtual environment, the same way a new user does, and asserts a real
`/v1/health` and `/v1/decide` round trip.

This was a hard failure, never a silent one: nothing was ever wrongly decided under
it, because nothing was ever decided at all -- every affected request answered 500,
not a wrong verdict.

`opentelemetry-api` 1.46.1 avoids the crash -- it restored `get_logger()`'s own call
signature -- but keeps the `opentelemetry._logs`-to-`opentelemetry.logs` rename that
caused it, so 0.13.1 keeps the tested `<1.46` bound rather than taking 1.46.1 on trust.

## 0.13.0 — 2026-11-30

### Added — `onedoor-approval-packet/1`, the frozen packet format, and its Section 7 persistence through decide

`onedoor/permit/approval_packet.py` builds and digests the frozen approval-packet-v1
format (`build_packet`, `redact_param`, `packet_digest`) exactly as
`docs/approval-packet-v1.md` specifies -- no database access, no `Policy` lookup, every
input supplied by its own caller. It canonicalizes through the same restricted JCS
(`onedoor.permit.jcs`) the rest of this codebase already uses.

Four nullable values -- `packet_digest`, `packet_format`, `basis`, `renderer`
(Section 7) -- now travel on both the `approvals` row and every `actions_audit`
decision row, set only on the decision that resolves an approval, never on the
`PROPOSED` row that precedes it. `cas_approve`/`deny` compute the real packet
themselves at decide time, from the approval's own earliest `PROPOSED` row and its
frozen params -- never from a live policy lookup, so a policy edited between propose
and approve is never consulted. `basis` follows the approving channel
(`"stated_by_caller"` for `library`, `"presented"` for `key`/`link`); a decision with
no recorded channel now carries no basis at all, never a guessed `"presented"`.
`renderer` stays caller-supplied, since nothing here can tell which renderer, if any,
drew a page for this decision.

A plain `deny()` now writes its own decision row too, not only the `approvals` row --
previously a denial was invisible to anything reading `actions_audit` alone. It
carries the same four Section 7 values, its own reason code
(`CheckId.APPROVER_DECLINED`), and the same `approvers`/`approval_id` symmetry an
approval's own resumption already has. Every decision row a resumption can write --
not only the one for an approved outcome, but a later denial by budget, kill switch,
or a plan limit too -- carries Section 7 the same way.

A second, from-scratch implementation of the format
(`tests/vectors/check_approval_packet_v1.py`, standard library only, no import from
onedoor) checks every golden vector independently, so a shared bug in the one
canonicalizer the producer and its own tests both used could not pass silently on
both sides.

### Fixed — `Policy.sensitive_params` now reaches the approval packet it is meant to redact

A policy's `sensitive_params` (dotted paths marking params to redact from the approval
packet, approval-packet-v1.md Section 2/3) was never written by `policy_loader.upsert`
nor read back by the snapshot that loads a policy for a live decision: a policy loaded
the real way, through `PolicyStore.get`, always got `sensitive_params=[]` regardless of
what was upserted, so the redaction it is supposed to trigger never fired. The field and
this fix land inside this same unreleased cycle; no released version ever carried it.

`policies` gains `sensitive_params_json`, wired into `upsert` and the snapshot read the
same way every other list-valued `Policy` field already is. `upsert` now refuses outright,
by name, on a connection that has not run this migration -- never a silent fallback that
writes a policy one column short of what its own `INSERT` names.

Operational note: `policy_version` does not move at the migration itself -- `policies`
gaining a column does not by itself recompute the hash. It moves once, at the first policy
change made after the upgrade, with no policy's own content necessarily changed, because
`policy_version` is a hash over the whole table's live content -- the same way editing any
single policy's content already moves it for every decision made from that point on. It
moves again, the same way, at each later change to any policy's content, whatever that
change is -- this migration's own column is not a special case. An alert on `policy_version`
changes will fire once, for this reason, at that first post-upgrade change, not at the
upgrade itself.

### Changed — `approval-packet-v1.md` section 7 states what `basis="presented"` does and does not attest

`basis="presented"` has always meant only that the approving decision came through a
presenting channel (`key`/`link`); it never attested that the packet's own content was
shown to the approver. Section 7 now says so directly, since the packet's content being
displayed is attested only once a renderer exists and names itself in `renderer`. No code
change.

### Added — the resume key (`thread_id`/`tool_call_id`) reaches `/v1/decide` over HTTP

`decide_and_reserve`'s own `thread_id`/`tool_call_id` keyword arguments (onedoor 0.12)
were never wired to the HTTP decision service: a caller retrying a tool call through
`/v1/decide` directly, rather than through `OneDoorMiddleware`, minted a brand new,
unrelated proposal on every retry instead of finding the one it already made.
`DecideBody` now carries both fields and passes them straight through; the resume
semantics themselves are unchanged, the same ones `OneDoorMiddleware` has used since
0.12.

### Added — Teams approval notifications

A policy whose `approval_notify.channel` is `teams` has onedoor itself post a plain-text
message to the deployment's configured Teams webhook: the approval id, the action type,
the cost (or "not stated", distinct from a request that declared a zero cost), who
proposed it, when the approval expires, and the approve/deny links. Nothing else from the
request -- never `request.params` -- reaches the message.

The webhook URL is a secret and is kept out of every row, export and log line: it never
appears in the `actions_audit` row, the `approvals` row, or an exported decision, and a
failed POST's own log line names only "the Teams webhook", never the URL, since the
underlying `urllib` exception text can otherwise echo it. A link-issuing failure is
redacted by the shape of a link token (a long base64url run), not by a length cutoff.

Each link a Teams message carries is a bearer credential: whoever has the link can approve
or deny, with no further authentication. Enabling the webhook logs that disclosure once, at
startup, and says the configured webhook must post to a 1:1 chat only, never a channel with
more than one reader.

### Added — Python 3.12/3.13/3.14 trove classifiers

`pyproject.toml` already declared `requires-python = ">=3.12"` with no upper bound; it
now also carries the three installed, tested interpreters (3.12, 3.13, 3.14) as their
own classifiers, verified by installing this working tree into a fresh venv per
interpreter and reading the shipped `METADATA` back. No upper bound was added.

### Added — the independent packet checker refuses a non-BMP object key, matching onedoor's own producer

`onedoor.permit.jcs` already refuses, rather than canonicalizes, any object key
containing a character outside the Basic Multilingual Plane (ord > 0xFFFF): such a key
sorts one way by code point and a different way by UTF-16 code unit (RFC 8785's own
order) -- the one case the two can disagree -- so it is refused outright rather than
risk getting that order wrong. Both `action_digest` and the approval packet's own
`packet_digest` go through this same guard, since both call the same
`jcs.canonical_bytes`.

The independent checker (`tests/vectors/check_approval_packet_v1.py`) now carries the
identical refusal in its own canonicalizer, and gains a `classify_packet` function
returning one of four refusal codes a reader can act on differently: `digest-mismatch`,
`malformed:<member>` (including a duplicate member name, detected at parse time the way
`permit/jws.py` already detects one in a different format), `unsupported-format`, and
`not-canonicalizable`. Ten new negative vectors
(`docs/approval-packet-v1.vectors.json`'s `negative_vectors`) exercise all four codes,
including the non-BMP key pair (U+E000 against the surrogate-pair U+1F600) as its own
case; a new regression test confirms every packet onedoor's real producer builds -- all
twelve positive vectors and the round-trip matrix's own packets -- passes
`classify_packet` with no refusal, so onedoor itself never drifts into a form the
checker would flag. `action_digest`'s own refusal of the identical key pair is now
pinned as a real test too.

### Fixed — `/v1/decide`'s own body now parses numbers with full precision

`/v1/decide`'s `body: DecideBody` parameter was bound by FastAPI/Pydantic's own
automatic body parsing, which -- like `json.loads`'s own default -- hands every JSON
float to Python's native `float` (an IEEE double) before `ActionRequest` ever sees it.
0.12.1's own fix (`Decimal(repr(value))`) recovers the double's own text exactly, but
cannot recover a digit the double never had room for in the first place: a wire value
carrying more significant digits than a double holds was silently rounded away before
that fix ever ran, so the engine evaluated (and recorded) a value the caller never
sent. Every other JSON ingress in this codebase already parses with
`parse_float=Decimal` for exactly this reason; this route's own body was the one
ingress still missing it, because FastAPI's automatic binding never calls
`json.loads` directly. The body is now parsed the same way as every other ingress,
before `DecideBody` ever sees it; a malformed body still gets the same `422` shape
as before.

## 0.12.1 — 2026-11-24

### Fixed — a float nested in a dict or a list, with a resume key, crashed instead of holding

A tool call whose arguments carried a float inside a structured value -- a dict or a
list, at any depth -- crashed the decision with `TypeError: floats are forbidden in
canonical structures` instead of reaching a verdict, whenever the call also carried a
resume key (`thread_id`/`tool_call_id`). Affected any LangChain/LangGraph caller through
`OneDoorMiddleware`, the only shipped integration that ever supplies a resume key:
`_canonical_args`'s own guard there converts a top-level float, but never looked inside a
dict or list value, so one reached `approvals.create()`'s own digest computation
unconverted. `ActionRequest` now normalises a float anywhere in `params`, at any depth, to
`Decimal(repr(value))` when the request is built, and refuses NaN and infinity outright,
naming the key -- before any decision runs.

One matching change follows from this, and no other: a float written in exponent form
(`1e-07`) is now matched, by a `param_effects` rule or anywhere else that reads the
param's text, in its decimal form (`1E-7`), exactly as LangChain's own top-level
arguments already were. No behaviour change beyond that.

The crash was a hard failure, never a silent one: no action was ever wrongly permitted or
approved while this stood. The affected call raised instead of being decided; nothing
executed, and no approval was granted, on the strength of a value this bug touched.

## 0.12.0 — 2026-11-23

### Added — an unknown tool outcome holds the action

A resume key (`thread_id`/`tool_call_id`) naming an `exec_intent` whose
outcome has not been reported yet now proposes (held for a person) rather
than being decided afresh, so a caller's own retry can never be auto-permitted
and executed a second time while the first attempt's own fate is still
unresolved. Engine-level only in this round: closes the gap for any caller
that gives a resume key, same as the resume-by-key approval path already
does; the shipped evaluation harness does not yet pass a resume key through
its own `decide` calls, so its own measured `tool_failure` numbers (and
`FINDINGS.md`'s entry for them) are unchanged until the harness is updated
to exercise this.

### Fixed — an expired in-flight approval at a resume key is denied, not re-proposed

A resume (matched by `thread_id`/`tool_call_id`) whose own in-flight approval
had lapsed used to be indistinguishable from a key nobody had ever used, so
it just created a second, unrelated approval -- an unanswered approval could
be retried forever by resuming again. It is now denied outright
(`approval_expired`). Scoped to the resume-key path only: a presented
`approval_ref` to an expired approval still answers exactly as before,
through the ordinary unknown-ref path, keeping its enumeration resistance --
`tests/guardrail/test_approval_ref.py` is unchanged by this release.

### Changed — the README's demo video plays inline

The walkthrough's video is now an inline player directly under the demo GIF;
the 0.11.0 release page link that used to be its only home stays as a
fallback.

### Added — a Hermes Agent integration example

`examples/integrations/hermes/plugin.py` gates Hermes Agent's own built-in
tools through onedoor's guardrail engine, as a Hermes plugin. See
[docs/hermes.md](docs/hermes.md).

## 0.11.2 — 2026-11-16

### Security — a resume key did not scope to the caller

Affects `0.9.0` through `0.11.1`. `find_by_resume_key` (the
`thread_id`/`tool_call_id` resume path used by LangGraph-style
resumption) matched on the key alone, with no check against which
caller proposed the row it found; a presented `approval_ref`'s own
principal check skipped entirely when the original proposal recorded
no principal at all. Together, a deployment where a caller proposes
with no principal, and where a second caller can present the same
`thread_id`/`tool_call_id` as a first caller's own (two sessions that
happen to collide, or a caller able to choose or observe another's
key), let that second caller learn and consume the first caller's own
approval.

The HTTP service and the MCP gateway were never exposed: neither one
passes a resume key at all. A deployment using the shipped LangChain
middleware was exposed to a second principal learning its approval id,
or a mismatch, only where two middleware instances configured with
different principals shared one store and a `thread_id`/`tool_call_id`
collided between them; consuming the first principal's approval was
not possible there. A deployment that calls the engine directly and
never passes a `principal` was exposed if it also exposed
`thread_id`/`tool_call_id` resumption to more than one caller.

`find_by_resume_key` now takes the caller's principal and matches it
against the row's own proposer; a row for a different principal is
treated exactly as no row, with no approval id, state, or mismatch
reason returned to the caller. `approval_ref`'s own principal check no
longer skips when the proposer recorded none — an unauthenticated
presenter is compared against that absence like any other identity,
not exempted from the check. Upgrading to `0.11.2` is the fix; no
configuration change is needed.

### Fixed — a principal's own resume could collide with its own row

Once the lookup above is scoped per principal, more than one principal
can hold its own in-flight row at one resume key. The lookup used to
read and act on only the first such row, so a principal's own resume
could find a different principal's row instead of its own and then
collide with its own existing row trying to propose a fresh one.
Every in-flight row at the key is now read, and every lapsed one
expired, rather than stopping at the first.

### Changed — the ledger's row format moved to `row-preimage/8`

`0.11.2` seals new ledger rows under preimage version `/8`, one field
wider than `0.11.1`'s `/7`. `0.11.1` opens a `0.11.2` store without
error but refuses to verify a `/8` row by name, rather than mis-verify
it as `/7`. A store `0.11.2` has written to should not be rolled back
to `0.11.1`.

## 0.11.1 — 2026-11-15

A tidy-up release: no new feature and no behaviour change.

### Changed — wording in shipped text

A handful of internal-only comments, docstrings and two dangling doc
pointers across `onedoor/` and the docs said more than a reader outside
this project could resolve. Each now says its own reason in place; none
of this changes what the code does.

### Changed — the old release notes moved

The six release-note files from `0.4.0` through `0.6.2` move from the
repository root into `docs/release-notes/`, with every reference and
relative link updated. The root's old, dated release-ping archive stays:
removing it reads as a hit to the scan tooling that nothing can except (its
own filename, not a line inside it), deferred rather than forced past.

### Added — a labelled run for the recipient opt-in control

`python -m eval run` now also replays the injected-recipient scenario a
second way: the caller marks the recipient untrusted, and the shared
`messages.send` policy lists it in `untrusted_params.hold` (0.11.0's own
opt-in control). The miss becomes a hold, reported in `eval/RESULTS.md`'s
own section and in `eval/FINDINGS.md`'s roadmap line for that finding.
The default run's own numbers are unchanged — the control is a no-op
for a caller that does not mark anything, same as it always was.

### Changed — the README

A short walkthrough gif under the opening paragraph, with a link to the
0.11.0 release's own longer video. "Known limitations" merges into
"Limitations and non-claims" — one section, every point kept.

### Tests

- `scripts/check_shipped_text.py`'s person-name allowance matches a
  file's full path, not its bare name; its five role-noun path
  allowances now let through only the first role-word standing alone;
  its ellipsis allowance on a commit-shaped word now also requires a
  digest word nearby. Each change ships with a planted, failing-first
  test.
- `tests/test_no_dead_doc_links.py` resolves a link by its path text
  now, never by asking the real filesystem, so a tracked file linked
  in the wrong letter case is caught on every platform.

## 0.11.0 — 2026-11-14

### Added — shadow policy evaluation and policy tests

A candidate policy's own verdict for a request actually decided under the
live policy, recorded for later comparison, never affecting a live
decision: `onedoor.guardrail.shadow.evaluate` answers what a policy's own
default-deny, bounds, caps and tier (clamped by the kill switch) would have
decided — not what the live engine's further escalation paths (effect-level
tier floors, sequence policies, approval-ref/mandate resumption, dry-run,
the compensating-command check) would have done; a live decision reached
through one of those paths is recorded as outside this coverage, never
folded into agreement or disagreement with a check it was never put
through. `onedoor.guardrail.policy_tests.compare` runs the same evaluation
against an old and a candidate policy over a batch of requests and reports
which decisions the candidate moves. See
`docs/design/shadow_policy_evaluation.md`.

### Added — the two-person rule and its escalation

- **A policy can now require two different approvers above an amount, and
  assign a backup approver when neither answers in time.**
  `Policy.approval.two_person_above_eur` turns on the stricter rule for one
  action type: above that amount, `cas_approve` records a first approver
  and raises `NeedsMoreApprovers` (an `ApprovalError` subclass, so an
  existing caller that catches only the parent class already handles it)
  until a second, different identity approves too — the proposer's own
  identity never counts, and the same identity approving twice does not
  count as two. An amount that cannot be resolved at all is treated as
  needing the stronger protection, not the weaker one, the same "unknown is
  never a free pass" rule `caps.resolve_cost` already applies. The HTTP
  service's `/approve`, `/grant` and the two by-link routes (below) all
  answer a recorded-but-insufficient vote with `202` and the vote's own
  count, not a `409` refusal — `409` stays for an actual refusal (the
  proposer, the same identity twice, expired, not pending). Below
  `two_person_above_eur`, or with it unset, every policy decides exactly as
  it always has.
  `Policy.approval.escalate_after_seconds` turns on escalation separately: a
  still-pending approval whose wait exceeds it gets a backup approver
  assigned from `EngineConfig.escalation_resolver` (`None` by default, the
  same shape `mandate_resolver` already has), checked lazily the same way
  the approval's own full-TTL expiry already is, never on a timer of its
  own. A backup approver who happens to be the proposer is excluded, the
  same as any other approver identity.
- **Each approver's vote is now tagged by which identity space it came
  from, and a mixed pair is refused.** An admin key's own fingerprint, a
  signed approval link's own recipient, and a direct library call each
  carry their own channel (`"key"`, `"link"`, `"library"`); once an
  approval has a vote recorded through a known channel, a second vote
  through a *different* known channel is refused as a mixed pair rather
  than counted — without this, one person voting once by key and once by
  link completed a two-person approval alone, since the two identity spaces
  can never be equal as strings. Two different votes through the *same*
  channel still complete it; an approval with no channel recorded at all
  (every approval from before this feature, and any caller with no channel
  concept to report) still pairs freely with anything, unaffected.
- **The two-person threshold applied is now the stricter of the policy as
  it read at proposal time and as it reads now.** `cas_approve` previously
  read only the live policy at approval time, so a policy edited between
  proposal and approval — the threshold raised, or the two-person rule
  added — let an action proposed under a looser rule complete with fewer
  approvers than the policy in force at approval time would have asked
  for. `required_approvers_at_proposal` now snapshots the answer when a
  proposal is created; approval takes whichever of the two reads is
  stricter. `None` (every row from before this migration) falls back to
  the current policy alone, the same behaviour this program always had.

### Added — plans

- **A human can now pre-approve a bounded batch of future actions once,
  instead of approving each one as it arrives.** `onedoor.guardrail.plans`
  proposes a plan — a set of covered action types, a count ceiling, an
  amount ceiling, an expiry and, where a covered action declares one, a
  recipient list — and activates it only once a *different* identity
  approves it, the same self-approval exclusion `cas_approve` already
  enforces. A plan whose own `amount_ceiling` crosses a covered action's
  own two-person threshold needs a second, different approver too,
  mirroring that rule exactly, including taking the stricter of the policy
  as it read at proposal time and as it reads now.
- **A live request can name an active plan instead of going through an
  ordinary approval, and the plan replaces only that one step.** `plan_ref`
  resolves (`onedoor.guardrail.plan_ref.resolve_match`) against a plan's own
  remaining count and amount room, its recipient list, and whether the
  covered action's *current* policy still accepts the plan's own declared
  `amount_param`/`recipient_param` for it — a bad, expired, exhausted,
  mismatched or no-longer-accepted reference evaluates as absent, the same
  anti-probing shape `approval_ref` already has, and the action simply
  proposes again on its own merits. Every other check — bounds, caps, the
  kill switch, untrusted-input, sequence rules, a bound permit — still
  decides fully on its own, before and after this ever runs. Matching and
  spending are two separate steps: `resolve_match` only reads, answering
  whether the call fits with room left; `apply_match` writes, called only
  once a caller has independently confirmed the call is actually going to
  execute, never for a dry run or a call caps or a budget goes on to deny.
  Both run inside the one transaction a decision already holds for its
  whole duration, so nothing else can observe or change the plan's row in
  between.

### Added — marking a parameter as untrusted

- **A caller can now mark which of a request's own parameters are derived
  from content it does not control, and a policy can deny or hold on
  exactly those paths.** `ActionRequest.untrusted` carries dotted paths
  into `params`; `Policy.untrusted_params.deny`/`.hold` lists which of them
  stop this action type, and how — a path in `deny` wins over the same path
  in `hold`, and a path in neither has no effect whether or not a caller
  marked it. Checked before bounds and caps. The decision records which
  marked paths actually matched (`untrusted_matched`): `[]` when the policy
  declares `untrusted_params` and nothing matched, `None` when the policy
  declares no `untrusted_params` at all — the one case this check never ran.

### Added — rules across a sequence

- **A policy can now hold or deny an action based on what already happened
  earlier in the same session.** `Policy.sequence` tags a settled action
  under `tag_as` and/or declares `rules` checked against that session's own
  prior settled actions before this one is decided — before bounds and
  caps, the same placement the untrusted-input check above already has. A
  rule is either `after_tag` (matches if a given tag appears within
  `within_seconds`) or `count_over` (matches once a session's own history
  already holds `max_count` prior actions of a type, optionally gated to
  only those whose own `amount_param` exceeded `threshold_eur`, and then
  only when the action being decided right now also exceeds it); each
  rule's own `effect` is `hold` (escalates to confirmation, non-terminally)
  or `deny` (terminal, before bounds and caps are even reached).
- **A policy with rules refuses to run with no session to check them
  against, unless it explicitly says it can live without one.**
  `ActionRequest.session_id` is what the rules read; a policy whose
  `sequence.rules` is non-empty but presented with no `session_id` at all
  is held, not silently evaluated as though no rule existed, unless the
  policy declares `session_optional: true`.
- `sequence_events` is append-only, bounded by a per-session cap and a
  cross-session prune to the longest window any loaded policy's rule
  actually uses (30 days when none declares one). A rule whose own window
  reaches further back than a session's pruned history still applies its
  effect, but the receipt says the answer was not a complete one
  (`sequence_history_incomplete`).

### Added — signed approval links

- **A Tier-3 approval can now be answered by a signed, single-use link
  instead of only the admin API.** `onedoor.guardrail.approval_link` issues
  and verifies a compact, HMAC-SHA256-signed token — a deliberately
  separate, simpler artifact from a bound permit's own JWS, with its own
  signing keys and rotation — that carries the approval id, the identity it
  was issued to, an absolute expiry and a random single-use nonce; the
  action it performs (approve or deny) is baked into which token it is,
  never a parameter a presenter chooses, so a forwarded or logged link
  cannot have its action changed by whoever reads it.
  `onedoor.integrations.approval_notify` builds the approve and deny links
  for one approval and dispatches them through a deployment-supplied
  `send_email`/`send_webhook` callable — this module never opens a socket
  of its own. A policy opts in with `Policy.approval_notify` (`channel`:
  `email` or `webhook`, plus the recipient); left unset, nothing changes.
- **`GET /v1/approvals/by-link/{token}` is a confirmation page only;
  `POST` to the same path is what acts.** The `GET` route is deliberately
  unauthenticated and never consumes the token's own nonce, so a mail
  scanner or link-preview fetch cannot approve or deny anything by itself;
  `POST` consumes it, and re-checks the token's own issuer, its claimed
  recipient against the policy's currently configured one, and its claimed
  request digest against the approval it names, refusing on any of the
  three regardless of whether the signature itself still verifies. Neither
  route answers which check failed, or whether a token is simply unknown —
  the same anti-probing posture `approval_ref`/`plan_ref` already have; the
  real reason is logged, never returned to the caller.
- **A by-link token never reaches a log in the clear.** The service's own
  by-link logger redacts it on every line it writes; a separate filter
  installed on uvicorn's own access logger does the same for the request
  line uvicorn writes on its own. A deployment using signed links should
  still pass `--no-access-log` to uvicorn, since a reverse proxy or load
  balancer outside this process sees the real request line regardless of
  what either filter catches.

### Added — an MCP tool-to-action mapping, and a second, HTTP transport for the gateway

- **A tool-to-action mapping file can now bridge an MCP tool's own call
  shape to onedoor's action vocabulary, and the gateway refuses anything
  the mapping does not name.** Each mapped tool names the onedoor action
  type it becomes, a free-text effect label for the receipt only, and a
  dotted path per onedoor param name into the tool's own arguments. A tool
  absent from the mapping still runs through the ordinary decision-and-audit
  pipeline, under a synthesized `mcp.unmapped.<tool>` action type, so it
  stays audited exactly like anything else this gateway ever decides — but
  the gateway never forwards it, whatever the engine decides, a
  gateway-level guarantee that does not depend on how any policy happens to
  be written. With no mapping file at all, every tool is still implicitly
  mapped to `mcp.<tool>` with its arguments passed through verbatim, the
  0.10.x behaviour, unaffected. The call this gateway forwards downstream
  still carries the tool's own original argument shape, never the mapped
  projection a policy's decision was actually made against.
  `tools_list_filter` can additionally narrow what `tools/list` reports to
  only the mapping's own named tools.
- **The same proxy now also speaks streamable HTTP, on a strictly limited
  surface.** `POST /mcp` carries one JSON-RPC message per request, answered
  with one JSON object — the same `handle_message` the stdio transport
  already calls, so this adds no guardrail behaviour of its own, only a
  second way to reach it. It binds to `127.0.0.1` only, refusing to start
  against any other host; it refuses any request carrying an `Origin`
  header unless that origin is in an allow-list that is empty by default
  (`403`); it refuses a `Content-Type` other than `application/json`
  (`415`), which is what forces a browser to preflight a cross-origin
  request rather than send it as one this gateway would never see coming;
  and it requires a bearer token, compared in constant time, whenever one
  is configured (`401` without one or with the wrong one) — a non-empty
  allow-list requires a token to be configured at all, refused at start-up
  rather than discovered at the first request.
- A caller can mark which of a tool's own arguments are untrusted, and
  which audience it will present a bound permit to, through the gateway
  too, not only through a direct decision call. A marked tool-argument path
  resolves to the onedoor param name the mapping already maps that same
  path onto, read in reverse, so a caller's mark lines up with the mapping
  even though the two name the value differently; a mark on a path the
  mapping does not know about is simply inert, the same way an
  unrecognised policy path already is. A declared audience does not let
  this gateway forward an audience-bound permit itself — it only lets the
  match succeed so the refusal that follows reports the real reason instead
  of one that could never have matched in the first place.

### Upgrading

- **A 0.10.3 store applies 18 new migrations (`0033` through `0050`) the
  first time it opens under 0.11.0.** This runs inside the ordinary
  migration step `Database.init()` already performs on open, in one
  transaction per file, the same as every migration before it — no
  separate command to run. They add the tables and columns the features
  above need: untrusted-parameter marking, plans, sequence rules, the
  two-person rule (and its escalation, channel tracking and
  stricter-of-two-reads threshold), signed approval links, and
  shadow-decision coverage. Nothing already in a 0.10.3 database is altered
  or removed; a store that never opens under 0.11.0 is unaffected.

### Changed

- **A policy file naming an undeclared reversal, which loaded successfully
  before, is now refused on load.** `compensating_command` was checked only
  for presence on an auto-executing policy, never checked to actually name a
  real, registered action type — a typo'd or retired reversal target loaded
  clean, and the gap surfaced only when an operator actually attempted an
  undo and found nowhere to go. The batch loader (`load_file`, run at boot)
  now refuses such a policy up front, naming the policy, the undeclared
  target, and the remedy. **Upgrading:** if boot now fails with
  `declares compensating_command '...', which names no known action type`,
  declare a policy for that action type — in the same file or one already
  loaded — the same shape `config/policies.yaml` already uses for every one
  of its own reversal pairs (one policy's own `compensating_command` names
  another policy already present). A single ad-hoc policy loaded through
  `upsert` directly is unaffected, since it has no view of the rest of the
  policy set to check against.

- **The Studio's own API and its live proposer now refuse a dangling
  reversal too, not only `load_file`.** `api.parse_rule` (behind the JSON
  draft routes) and the live proposer's `parse`/`propose` gained a
  `known_action_types` check, the same one `load_file` and the editor's
  own multi-rule staging already perform -- a rule naming a reversal
  nothing declares is refused at draft creation, a single-rule edit, or a
  live-generated proposal, not only discovered later at ratification or a
  batch load.

- **`Proposer.propose` grew a `known_action_types` keyword, and `derive`
  passes it only to a proposer that declares it or takes `**kwargs`.** A
  proposer written against the older, one-argument shape
  (`propose(self, description)`) keeps working unchanged -- `derive`
  checks the proposer's own signature before deciding whether to pass
  the new keyword at all, naming it literally or forwarding it on
  through `**kwargs` either way.

- **`fastapi` gets a tested upper bound: `>=0.115,<0.163`.** The full suite
  passes under 0.141.1, 0.162.4, and 0.162.7, the oldest and the two newest
  versions this release has actually been tested against; the bound sits
  above the newest of the three, not just above whichever version happened
  to be installed when it was first written.

- **`uvicorn` gets an upper bound too: `>=0.34,<0.55`.** It stands on the
  same footing as the otel extra: this engine's own code imports it
  directly, and the service's by-link token redaction hooks its own
  access logger, so an unbounded uvicorn could change underneath both
  unchecked. Set above 0.54.0, the newest tested here.

- **Documented, not changed: when a nested `permit`/`request` object has more
  than one member that is not a string, `check` names the first one in the
  format note's own §2.1 declared member order, not whichever one a dict
  happens to iterate to first.** This was already `_shape_problem`'s own
  behavior (it walks `_PERMIT_MEMBERS_ORDERED`/`_REQUEST_MEMBERS_ORDERED`);
  named here because 0.10.1's own entry for the not-a-string detail never
  said which member wins when more than one qualifies.

- **The README and `[project.urls]` now link onedoor's hosted page.** The
  README names onedoor as part of [oneproof](https://oneproof.dev/onedoor/)
  and gains a short "onedoor and onetrace" section; `pyproject.toml`'s own
  `[project.urls]` gains `Documentation`, pointing at the same page.

### Fixed

- **An OBSERVE read (tier 0) through the MCP gateway is now forwarded and
  its result returned.** Before this, it was reported as denied and never
  forwarded — every such call fell into the gateway's own generic "denied"
  branch, which reports any decision it does not otherwise recognize as a
  refusal. Affects a gateway deployment with a tier-0 policy.

### Known gaps

- **`crit: null` reads as absent, not as a malformed non-array.** `check`
  tests presence with `header.get("crit") is not None`, so an explicit
  `{"crit": null}` takes the same path as a header with no `crit` member at
  all, rather than failing the array-shape check the way `{"crit": []}` and
  `{"crit": "x"}` already do. The format note's own reference checker
  diverges here too, the opposite way: it tests presence with `"crit" in h`,
  which is true for an explicit `null` and would then try to join `None` as
  though it were a list of unknown extension names. Neither side was built
  to agree with the other on this one shape. Named here rather than fixed,
  since fixing it well means picking which of the two readings is right
  against the format note's own text, not a one-line change.
- **The reference checker's own `cited` set, used when reporting which
  members a confirmation's own citations covered, is a plain `set()` — no
  guaranteed order.** Cosmetic (it affects only the order names are listed
  in a report line, never the pass/fail verdict), but worth naming since a
  reader comparing two runs' own output could otherwise mistake a reordering
  for a real difference.
- **The streamable-HTTP transport's own `session: per_connection` support
  hashes the bearer token, and this gateway supports exactly one configured
  token at a time.** Every request authenticated by that one token
  therefore hashes to the same session, so multiple MCP hosts sharing one
  deployment's token are tracked by sequence rules as a single session
  rather than one each — a real limit of a single-tenant token today, not a
  flaw in the hash itself. One host's calls, merged into the session this
  way, count toward another host's own sequence-rule history too, so they
  can cause it to be held or denied — never the reverse, since a sequence
  rule only ever holds or denies, never grants an exception a rule would
  otherwise refuse.

## 0.10.3

### Fixed — the two crit shapes `check` had never been asked to refuse

An empty `crit` array was read as though no `crit` header were present at
all; a `crit` that is not an array was stringified into the same wording a
real unimplemented-extension list gets. Both are now their own malformed
shape (§1), refused before the extension-names branch; a real non-empty
list keeps its existing wording and verdict.

### Fixed — five places the recipient confirmation was looser than the format note

A recipient key was trusted by a dict lookup on `kid` alone, with no check
that the returned key's own thumbprint is in fact `kid` -- closed, so a
mis-populated or attacker-influenced recipient table cannot substitute a
different key under a borrowed label. An unknown member inside a nested
`permit` or `request` object was silently dropped with no detail, unlike a
top-level unknown member; it is now named the same way. A `permit` object
present but missing one of its three members read as citing a different
permit instead of being refused as malformed -- `build()` never emits a
partial permit claim, so a partial one only arrives by construction, named
in the format note's own declared member order, and only after the step
table has had its own say about whether `permit` should be present at
all. `build()` wrote an unrecognised dependency string straight into a
signed payload that `check()`'s own shape rule would then refuse to read
back; it now refuses to build that confirmation at all.
`permit.digest` is now computed over the token trimmed of incidental
leading/trailing whitespace, on both sides.

### Fixed — the otel extra is pinned to a tested range, and CI installs it

`opentelemetry-api` is pinned to `>=1.27,<1.46`, the range this release is
actually built and tested against, and CI installs `[otel]` alongside
`[dev]`, so `telemetry.py`'s own optional wiring is type-checked against a
real package.

### Changed — the recipient confirmation's own docstring names the closed gap

Reworded to say the format note's appendix has caught up to list this
module as the thing that closes bound-permit profile §10, instead of still
reading as though the gap it once disclosed were still open.

### Not done

Draft 5 of the confirmation format does not yet exist (checked against the
format note's own pack; it does not hold it), so this release ships
without adopting it. Named here rather than guessed at; moved to 0.11.

## 0.10.2 — 2026-11-01

### Added — the confirmation format's draft 4

`tests/vectors/confirmation_vectors_4.json` and its reference checker
(`tests/vectors/check_confirmation_rows_4.py`) join `confirmation_vectors_3.json`
and its own checker, which stay as the record of what 0.10.0 and 0.10.1 claimed.
C01-C29 are unchanged from draft 3; C23, C24 and C32 to C54 exercise, one by
one, every malformed and unreadable problem the format note's own table
names, each against `onedoor.permit.confirmation.check`'s exact detail text.
`docs/confirmation.md` and `CONFORMANCE.md` now name draft 4 as the format
implemented.

### Fixed — a crit header naming an unimplemented extension read the draft's words

`check` read a `crit` header's unimplemented-extension names into jws's own
format of the value, rather than the format note's own wording. The detail
now reads "unknown critical header parameter(s): <names>", matching the
note's table (C22).

### Fixed — a duplicate confirmation payload member read `jws`'s own wording

A confirmation whose payload names the same member twice is unreadable (format
note §2.4), and the key row fails it the same way every other malformed
confirmation does: `malformed confirmation (<problem>)`. `check` passed
`jws.parse`'s own duplicate-key wording straight through instead, so this case's
detail never matched the format note's text. `check` now wraps every parse
failure this way, as `malformed confirmation (<problem>)`. A permit that
names a member twice now reads `duplicate member '<name>'` at step 1, the
same wording change in `jws.parse` carried to the permit side's own, unwrapped
detail.

## 0.10.1 — 2026-10-31

### Fixed — a present-but-wrongly-typed nested permit/request member said "missing"

`onedoor.permit.confirmation.check` and the vectors' own reference checker copy
(`tests/vectors/check_confirmation_rows_3.py`) both reported a present `permit` or
`request` member that is not a string as missing. Each now says
`<key>.<member> not a string` for that case; a member that is actually absent (decided by
the step table) keeps its own "missing" detail.

### Changed — `docs/confirmation.md` names `crit` as its own rule

The key row's own aside described `crit` only as something the shape check happened to
cover, rather than one of the rules `check` applies up front, the same way `verify` already
names `alg` and `crit` together for a permit. Reworded to name both directly.

## 0.10.0 — 2026-10-31

### Added — the recipient confirmation (V22), closed per the format note's draft 3

- **`onedoor.permit.confirmation`**, closing bound-permit profile §10 (Appendix
  B's V22, previously a disclosed gap): `build`, the recipient side, signs a
  joint record of `recipient.verify`'s own result once the caller has
  attempted (or could not attempt) the real-world effect; `check`, the
  presenter side, verifies that record against reference values the step
  itself recorded, with no re-verification of the permit. Single use across
  many confirmations is `find_reused_permits`, given whatever tokens the
  reader already has. See [`docs/confirmation.md`](docs/confirmation.md) and
  [`tests/vectors/README.md`](tests/vectors/README.md)
  (`confirmation_vectors_3.json`, 29 cases: draft 3's own vectors, version 3,
  replacing draft 1's version 1 entirely). `ActionResult`/the HTTP
  service/etc. are unchanged by this: a confirmation is built by whoever
  runs `recipient.verify` directly, not by onedoor's own issuer side.
- **`check` now applies the format note's §1 `alg` rule and §2's full shape
  (member presence by step) before checking the signature, refusing a
  malformed token with its own reason** -- an `alg` other than `EdDSA`, a
  non-string `iss` or a non-integer `iat`, an unknown `outcome`, a `step` outside 1-13 or
  missing its `reason`, and a member present before its own step or missing
  once it should be there, are all malformed (§1, §2.4). It already refused
  an unimplemented `crit` header parameter and an `effected` confirmation
  with no `recipient_action_id` (also malformed, per §1 and §2.4) -- two
  gaps draft 3's own vectors (C22, C23) found still open; neither was
  caught before because no vector exercised them. Two detail strings also
  changed to match the note's own wording instead of reusing a sibling
  check's: a different `signature_base_digest` now says so, rather than "a
  different request body"; a refusal for a dependency (no `step`/`reason`)
  in the outcome check now says "the recipient could not check
  (\<dependency\>)", rather than misapplying the step/reason wording with
  both fields `None`.

### Changed — the consume store completes in two steps

- **`recipient.verify`'s step 13 only reserves `(iss, jti)` and stops** — it no
  longer records a complete, `verified` result before the caller has
  attempted the request's effect (profile -00 §12: "consume, perform, store
  the result", not "store, then perform"). A new function,
  `onedoor.permit.recipient.complete_reservation`, is the only thing that now
  writes a completed result (with the confirmation token, if one was built);
  callers that acted on a `VERIFIED`, non-repeat result must call it once,
  afterwards. Without that call, a retried presentation of the same request
  now comes back refused (`idempotency-conflict`, `retryable=True`) rather
  than `verified` a second time — an existing caller that never completes a
  reservation will see every retry refused as retryable instead of silently
  re-verified; one that already called `report_result`-equivalent bookkeeping
  of its own now has a dedicated place to do it. `VerificationResult` gains
  `retryable: bool`, additive, distinguishing this from a permanent
  different-`Content-Digest` conflict (`retryable=False`) under the same
  reason code. **A repeat now returns the original confirmation, byte for
  byte** (format note §5/Appendix A.4): the recipient keeps the signed token
  after the effect, not only the fact that the effect happened.

### Fixed — eleven findings against the shipped product, each with a test

- **Studio's Live state now reads effect-level caps, not only per-policy
  ones.** An effect-level cap's counter is written under the pseudo-key
  `effect:<name>`; the page drew a bar for it but never a limit, so a
  declared cap read "none declared".
- **An intent resumed via `/v1/approvals/{id}/approve` now carries the
  proposing decide key's own principal**, so `/v1/report` no longer refuses
  it with the same 404 an unknown intent gets. The admin key that approves
  cannot be that principal itself (each key holds exactly one role).
- **The viewer's CLI writes its page in binary mode.** `Path.write_text`
  applied universal-newline translation, so the byte count it printed
  described a file Windows never actually wrote.
- **The History page's caller-identity note no longer claims 0.8.1 left
  open**: `decide_principal` has recorded a caller fingerprint since
  migration `0029`; the page still offers no filter on it, a narrower and
  now-true claim.
- **The editor's decimal-fields note no longer describes a closed
  divergence as live**: `bounds`/`caps` have read a decimal string the same
  way since 0.8.1's shared `numeric_value`.
- **The ratify page's Changes panel renders `` `code` `` and `**bold**``
  marks, not their literal characters** — the same text the Library page
  already renders correctly, now routed through the same `_inline` helper.
- **The backtest refusal panel no longer doubles its own final period.**
- **The viewer's chain row no longer names an internal ticket id** on a page
  meant to be published to a stranger.
- **The kill switch's own words now say it denies outright**, not that it
  merely clamps to a pending approval — `decision.py` already denied every
  acting tier but reads, unconditionally, so a queued approval cannot
  accumulate during an incident; README, the Studio Live page and
  `killswitch`'s own docstring all said the softer, inaccurate thing.
- **README's obligations note no longer claims every AADP obligation is
  silently ignored** — `present_bound` is one onedoor does implement and
  does fail closed on.
- **The Verify detail page's snapshot panel can no longer blow out the page
  width.** The stored snapshot is one unbroken, un-indented line by design;
  a CSS grid item's default `min-width:auto` forced the whole page out to
  match it instead of letting `pre`'s own `overflow-x:auto` scroll it.

### Fixed — the resume key's reuse rule, named by table, not by two branches

- **Every `ApprovalState` member's own expected resume outcome is now one
  table** (`RESUME_OUTCOME`, in the test that proves it), not an `IN_FLIGHT`
  set a reader had to reverse-engineer from two branches; a state added with
  no entry fails the completeness test immediately.
- **The partial index behind the resume key names only what it enforces.**
  `idx_approvals_resume_key`'s own `WHERE` clause can test state alone — SQL
  has no access to `now` — so its own comment and the CHANGELOG entry for
  migration `0030` no longer describe it as an index "on the same three
  in-flight states", which reads as though it enforces the time half too.

## 0.9.0 — 2026-10-29

Carries 0.8.2's own work forward rather than shipping it as a release of its own.

### Added — idempotent proposals on resume

- **A LangGraph resume no longer leaves a second, never-granted approval behind.**
  Resuming re-executes the interrupted node from the top, including the code that
  proposes — a fresh `request_id` every time — so a resumed proposal attempt now finds
  its original approval row by a resume key (the caller's `thread_id`/`tool_call_id` --
  e.g. LangGraph's own `configurable.thread_id` and the tool call being answered --
  the one handle that stays the same across a resume, unlike `request_id`)
  instead of creating a new one. Checked, never trusted: the reused row's canonical
  digest (over `action_type` and `params`, deliberately not `request_id`, which differs
  on every resume by design) is compared against the request actually being resumed.
  Equal reuses it; a changed request is refused outright with a new reason code,
  `resume_request_mismatch`, and both digests are recorded on the audit row. Every
  caller that does not supply a resume key — the HTTP service, the MCP integration,
  direct engine calls — is byte-for-byte unaffected.

### Fixed — the resume key's reuse rule, stated once over every approval state

- **A resume key reuses its row exactly while that row is IN FLIGHT: state
  `pending`, `ratified` or `approved`, and `expires_at` later than now.**
  Everything else — `denied`, `expired`, `consumed`, `executed`, or any of
  those three in-flight states once its own `expires_at` has passed — gets a
  fresh row. A lapsed in-flight row is marked `expired` at the next resume
  that finds it (nothing in `onedoor/` calls `approvals.sweep`, so without
  this an approval past its expiry would otherwise be reused forever, and,
  for `pending`/`ratified`, never become approvable again either).
  `idx_approvals_resume_key` (migration `0030`, still edited in place -- it
  ships in no release) is a partial unique index on the same three states --
  SQL has no access to `now`, so the index enforces the state half of "in
  flight" alone; the time half (`expires_at` later than now) is
  `find_by_resume_key`'s own job, checked and expired in application code.
  At most one row in flight per resume key, never one for its entire
  lifetime.
- Two earlier states of this same fix, within this same unreleased release,
  each named the case they were written for and missed a neighbour: a plain
  (non-partial) unique index on the pair already existed; narrowing the
  lookup to `pending` alone, to stop a dead `consumed`/`expired` row being
  reused forever, would by itself have made a legitimate later resume fail
  outright on that plain index the moment the original row left `pending` --
  so the index became partial in the same change, not after it. Widening the
  lookup and the index to `pending` **or** `approved` then missed `ratified`
  (a mandate-gated, combined approval the mandate authority has ratified but
  the approver has not yet acted on): a resume in that window created a
  second, pending row that sat beside the ratified one until the approver's
  own `cas_approve` raised `IntegrityError` on the index. The rule above
  covers every value of `ApprovalState`, tested as such, so a future state
  cannot be missed the same way.
- **An unreleased 0.9.0 development build's database should be discarded,
  not reused**, if it was ever migrated before this fix: migrations are
  tracked by file name alone, so a database that already ran an earlier
  `0030` keeps its old, now-superseded index and can raise on a later
  resume.

### Added — a retrying, idempotent decide-key HTTP client

- **`onedoor.integrations.decide_client.DecideKeyClient`** talks to the decision
  service over HTTP with a decide-only key, instead of holding a database
  connection — the real process boundary between an agent and whoever approves,
  named as missing since 0.8.1's "Known limitations." Nothing in `onedoor` uses
  it yet: the LangChain middleware still takes a database connection directly
  and calls `decide_and_reserve(..., conn=self._conn, ...)`; wiring the
  middleware to this client instead is future work. The server needed no new
  mechanism: a repeated `request_id` already returns the first decision, never
  a second reservation. The client is what reuses one `request_id` across
  retries instead of minting a fresh one per attempt: `max_retries` (default 3)
  counts attempts in total, not retries after the first, with backoff inside a
  total deadline, all three settable with conservative defaults, retrying only
  when no answer came back at all (never an answered refusal). Past the
  deadline, it raises rather than returning anything shaped like a decision, so
  nothing is ever assumed granted. `httpx` moves from a dev-only dependency to
  the `[langchain]` extra.

### Added — the decision reference and bound permit, from every surface

- **The library call, the HTTP decision service, the LangChain middleware and the
  MCP proxy each hand the caller `onedoor-decision-ref/1` and a `bound_permit`
  field or attribute** — in a documented field or attribute on each, never by
  changing the shape of anything already read. `ActionResult` and the HTTP
  service's decide/report reply both gain `bound_permit`; the LangChain
  middleware and the MCP proxy both gain `last_decision_ref`/`last_bound_permit`,
  the single-value hook the proxy already had for the reference alone. Which of
  these can actually carry a permit's JWS in 0.9.0, rather than leaving the
  field null, differs by surface:
  - **The library call** issues one, as a `PermittedIntent`, where the caller's
    own config names a permit issuer and the request carries a presenter key's
    thumbprint.
  - **The HTTP decision service, the MCP proxy and the LangChain middleware**
    hand back the decision reference every time, but none of them is
    configured to issue a permit in 0.9.0 (no permit issuer, no
    `presenter_key_thumbprint` plumbed from the caller) — their `bound_permit`
    field stays null.
  - **`/v1/report`'s reply** rebuilds an already-decided row rather than
    evaluating a fresh one, so its `bound_permit` is always null; a bound
    permit is deliberately never reissued on anything but the original decide
    call.

  This is what lets a onetrace step record both in one line — see
  [`docs/onetrace.md`](docs/onetrace.md).
- **A replayed `/v1/decide` answer now carries the same id field as the live
  answer to that `request_id`.** The live reply named a permitted row
  `intent_audit_id`; a replay of the same `request_id` reconstructed the answer
  and named the identical row `audit_id` instead — two field names for one row,
  depending only on which call happened to answer it. Both now agree on
  `intent_audit_id` when the row is one that was permitted; `audit_id` stays
  populated either way. The bound permit is deliberately never reissued on a
  replay: it is a short-lived, one-time credential that was never stored to
  reissue from.
- **Stable test vectors, published under `tests/vectors/`,** for a consumer
  vendoring `onedoor.decision_digest` and the `decision_ref` checker (both
  stdlib-only) to test against without running onedoor at all: action digests,
  decision references giving each of the checker's five outcomes, a bound permit
  with a verifying/changed/expired case, and `decision_digest` stability across
  the `/6` bump. See [`tests/vectors/README.md`](tests/vectors/README.md).

### Changed — the permit's `jti` is minted independently

- **A bound permit's `jti` is no longer the intent's own audit id, stringified**
  (`permit_id=str(intent_id)`) — it is minted independently, at least 128
  random bits, before the intent row even exists, and recorded on that row
  (`actions_audit.permit_jti`, migration `0032`) as the mapping back to it. A
  presenter that could see one permit could, under the old scheme, guess or
  enumerate another by its sequential id; it cannot now. No caller-visible
  shape changed — `bound_permit`'s own claims are the same fields, just no
  longer predictable.

### Changed — BREAKING: `Idempotency-Key` must equal the permit's `jti`

- **`recipient.verify`'s step 8 now also refuses `binding-incomplete` when the
  request's `Idempotency-Key` is absent or does not equal the permit's `jti`**
  (bound-permit profile -00's own rule, §12, previously unchecked). A presenter
  that was sending some other idempotency value for a bound-permit request
  must switch to the permit's `jti`; every other request is unaffected. A
  0.8.x presenter talking to a 0.9.0 recipient is refused under this rule, so
  update presenters before recipients. The published test vectors under
  `tests/vectors/` are untouched by this: none of them exercises
  `recipient.verify`'s full pipeline, so none needed a new case for this rule.

### Changed — a new preimage version, `/6`

- **Two new `actions_audit` columns** (`resume_digest_expected`, `resume_digest_actual`,
  set only by a `resume_request_mismatch` denial) mean a new preimage version
  (the exact bytes an audit row's hash is computed over — see
  [`docs/row-preimage.md`](docs/row-preimage.md)), appended together as one bump
  since both are the evidence one denial states. Every row sealed before `/6` keeps
  its exact prior digest — the hint is never consulted to decide whether an existing
  chain still verifies, only to seal new rows.

### Changed — a new preimage version, `/7`

- **`permit_jti`** (the new column above) is the fact an intent row makes about which
  bound permit it issued, so it joins the hash too — `onedoor/row-preimage/7` (migration
  `0032`). Every row sealed before `/7` keeps its exact prior digest.

### Changed — internal tracking references reworded out of shipped files

- **Comments and docstrings in `pyproject.toml`, `README.md`, the viewer package, and
  the viewer design spec no longer cite internal ticket, requirement or review
  identifiers.** Each was reworded to state its point directly instead of pointing at
  an id a reader outside the project cannot resolve; no comment lost the reasoning it
  was written to carry. This item changes no module, with the same behaviour and the
  same tests passing.

## 0.8.1 — 2026-10-18

This heading was corrected after release: the version published to PyPI on that date
shipped with this heading still reading "unreleased", left over from before the upload.
The date above is PyPI's own record of that upload.

### Security

- **An approval presented by `approval_ref` can now be used only by the
  principal that proposed the action it approves.** Resuming a paused
  Tier-3 action by presenting its approval id previously checked only that
  the action matched what a human approved, not who was presenting it. The
  check was deliberately left out until now because onedoor had no
  authenticated per-caller identity to check against; it does since the
  decide-key fingerprint work. A mismatch behaves like every other invalid
  reference — no grant, no error, the action simply re-proposes — except the
  approval itself is **not** consumed, since it is still good for its real
  proposer. A row with no recorded proposer (sealed before this existed, or
  from a same-process caller with no key to fingerprint) is unaffected.

- **A new approve-only route, `POST /v1/approvals/{id}/grant`, grants an
  approval without resuming it.** The existing `/approve` route always
  resumed and executed in the same call, so nothing could hold an "approved
  but not yet executed" state for a later, separate caller to act on.
  `/grant` calls the same engine-level approve check `/approve` does
  (including the existing self-approval refusal) and returns, leaving the row
  `approved`; a later caller presents `approval_ref` to consume it, exactly
  as the MCP integration already does. `/approve`'s own behaviour is
  unchanged.

- **The LangChain middleware's `"interrupt"` mode no longer approves
  anything itself.** Resuming now presents a bare reference (`approval_id`)
  to an approval a human already granted through the new `/grant` route,
  over HTTP, with an admin key the agent's process never holds; the
  reference is checked against the same action/principal/once-only
  bindings the engine already enforces (above), and grants nothing by
  itself. `approver_keys` and `approver_key_secret` are removed from the
  middleware's constructor. A stop (the kill switch) does not use up a
  grant made for an interrupted LangChain action — unlike the MCP
  integration, which presents a granted reference in the same call a stop
  denies and so does consume it there — because resuming re-proposes before
  presenting the reference, and that fresh proposal is what the stop denies;
  the refusal says so. **Upgrade note:** any `"interrupt"`-mode deployment
  must update how it resumes (see `docs/integration-langchain-
  middleware.md`) and must now pass `allow_same_process_approval=True`
  explicitly, naming the fact that a direct-connection deployment has no
  real process boundary between proposing and granting.

### Behaviour changes

- **An approval can now be used only by the principal that proposed the
  action it approves** (see "Security" above) — a report or a resumption
  presenting someone else's reference now re-proposes instead of
  consuming it.
- **The LangChain middleware's resume value has a new shape.** It no
  longer carries an approver credential; it carries a bare reference
  (`approval_id`) to a row granted separately. Any `"interrupt"`-mode
  caller must update what it sends on resume (see `docs/integration-
  langchain-middleware.md`).
- **Approving and resuming a LangChain proposal are two separate calls.**
  A human grants through the new `POST /v1/approvals/{id}/grant`; the
  agent resumes separately, by reference, afterward.
- **Same-process `"interrupt"` mode refuses to resume by default.** Set
  `allow_same_process_approval=True` explicitly to keep the previous
  behaviour; the default is now a refusal, named for what it is.

**Upgrade note:** rotate the admin key (`ONEDOOR_ADMIN_KEYS`) when
upgrading to this release. Nothing in this release shows any admin key has
leaked, but the approve/grant boundary this release relies on is only as
good as that key's secrecy, and a rotation is cheap insurance for a change
that leans on it more than before.

### Fixed

- **`not_attempted` no longer returns the call-count budget.** Two divergences
  from the AADP Internet-Draft's `-03` revision §4.1, found on the published 0.8.0 wheel while
  writing `-04`:
  - A rate budget is never released by any outcome. `not_attempted` was
    releasing it alongside the value dimension — the same over-release the
    rate exclusion already applied to a `failure`+`no_effect` report, now
    applied uniformly. A caller could otherwise cycle decide and
    `not_attempted` to spend rate-limited calls without bound.
  - `no_effect` asserted on any outcome but `failure` is now **accepted and
    ignored**, not refused. `-03 §4.1` requires a PDP to ignore it there, not
    reject the report; the exec_result row's own `detail` records that it was
    asserted and ignored, so nothing is silently dropped. `ReportError` is no
    longer raised for this case.

  Both are recorded as open divergences in draft `-04`'s implementation-status
  appendix; this release closes them.

### Added

- **A resumption's audit row names the proposal it resumes.** An approval or a
  mandate ratification, resumed through `evaluate_and_execute`, now writes
  `resumes_audit_id` on its own re-evaluation row: the audit id of the
  `PROPOSED` decision it resumes. No row previously carried this link — an
  earlier ruling had assumed one existed. Nullable and set only on a
  resumption (migration `0025`); a pre-`0.8.1` resumption simply has no link.
  Included in the export whenever set. The row-preimage version moves to
  `onedoor/row-preimage/4` to cover the new field; `decision_digest` covers it
  only when actually set, so an existing row's digest is unchanged and an
  ordinary (non-resumption) row's digest is unaffected by the column's mere
  existence.

### Known limitations

- **A combined mandate deferral resumes in one order only.** When the
  mandate layer defers an action onedoor's own checks also escalate, the
  resulting approval is released only once the mandate authority has
  ratified it first and an approver has approved it second — not the
  other order. Neither authority alone resumes the action regardless, so
  this is a stated restriction on how the combined case completes, not a
  gap in what it requires.
- **A multi-threaded or multi-process deployment that bypasses the
  documented single-writer model can see a window between checking a
  condition and acting on it** — for example, two concurrent decisions
  each reading a cap counter before either writes its own consumption.
  The documented deployment (one process, one SQLite writer behind an
  internal lock) does not have this window; a deployer who runs multiple
  writers against the same store without that serialization can.
- **Resuming a LangChain `"interrupt"`-mode proposal creates a second,
  never-granted pending approval every time**, left behind regardless of
  outcome. This follows from a LangGraph property (resuming re-executes
  the wrapped call from the top, including the code that proposes), not
  from anything specific to onedoor's own checks. Harmless — it is never
  the row presented or consumed — but visible via `GET /v1/approvals`.
- **No route withdraws an already-granted approval.** Once a human grants
  a proposal through `POST /v1/approvals/{id}/grant`, there is no way to
  deny or revoke it before it is resumed (`/v1/approvals/{id}/deny`
  requires the row still be `pending`); it can only expire on its
  original TTL. Most relevant to the LangChain integration, where a stop
  does not use up a grant made for an interrupted action — see "Security"
  above — so a grant an approver later reconsiders stays usable until its
  TTL runs out or it is resumed.
- **The LangChain middleware has no wiring that gives a real process
  boundary between the agent and whoever approves.** It only ever holds a
  direct database connection; talking to the decision service over HTTP
  with nothing but a decide key, which would give that boundary, is not
  built yet. `allow_same_process_approval` names this plainly and
  defaults to refusing resume rather than silently trusting a same-process
  deployment.

## 0.8.0 — 2026-09-27

**One breaking increment: breaking for archives and readers, not for PEP enforcement.**
`draft-saha-aadp-03` §3.3 settles the budget object's shape; this release switches to
it. A `-01`-era enforcement point still denies correctly against this release — a PEP's
behaviour is fixed by the verdict, never by the reason string or the budget object's
field names. What changes is what the audit says, what the decide response carries, and
the shape of the `budget` object.

**Upgrading:** no migration — the switch touches only what a decision writes going
forward, not the schema. In order of how likely it is to touch you:

1. Reason codes `cap_value` / `cap_rate` are gone; match on `budget_exhausted` /
   `rate_exhausted`.
2. The `budget` object drops `unit` and the `dimension` *kind* (`value`|`rate`) — the
   kind is now carried entirely by the reason code — and gains `name`, the full
   identity of the counter the denial was measured against: `<action_type>.
   <window_kind>` (`cap_counters`'s own primary key, minus the window's date/month
   component), since an action type can carry an `eur_day` cap and an `eur_month`
   cap at once and the two are distinct counters.

### Changed — BREAKING for archives and readers, not for enforcement

- **Reason codes match the draft's vocabulary.** `cap_value` → **`budget_exhausted`**;
  `cap_rate` → **`rate_exhausted`**. Clean break, no dual emission, for the same reason
  the `0.4.0` break was safe: reason codes are *audit* vocabulary, so a PEP that has
  never heard of the new names still denies correctly. **If you match on `cap_value` or
  `cap_rate` in dashboards or alerts, they change here** — switch to `budget_exhausted`
  / `rate_exhausted`.
- **The `budget` object follows `draft-saha-aadp-03` §3.3.** Before:
  ```json
  {"dimension": "value", "unit": "EUR", "window": "day",
   "limit": "500", "consumed": "500", "remaining": "0",
   "window_resets_at": "2026-09-28T00:00:00Z"}
  ```
  After:
  ```json
  {"name": "pay_invoice.eur_day", "dimension": "EUR", "limit": "500",
   "remaining": "0", "window": "day", "consumed": "500",
   "window_resets_at": "2026-09-28T00:00:00Z"}
  ```
  `dimension` now names the unit (what `unit` used to hold) — the value/rate kind is
  dropped, since the reason code already says which. `name` is added: the full
  identity of the exhausted counter, equal to the failing check's `evaluation_trace`
  entry's own `rule`, so a reader can join a denial to the trace entry that produced
  it. `consumed` and `window_resets_at` are kept unchanged — neither is recoverable
  from the draft's own fields (`remaining` clamps at zero, and `window` alone carries
  no timezone or check instant). Per §14, a recipient MUST ignore unknown fields, so
  `consumed` and `window_resets_at` are additive, not a departure from the draft.
- **Past audit rows keep their original codes and shape.** `actions_audit` is
  append-only; a row sealed under `cap_value`/`cap_rate` and the seven-field object is
  never rewritten. Readers (`receipt.verify_decision`, the viewer, chain verification,
  export, `decision_ref.check`) recognise both shapes side by side. A pre-`0.8.0`
  row's `decision_digest` is unaffected by the switch, since the digest is computed
  over whatever bytes a row actually holds rather than a vocabulary-aware
  re-encoding of them.
- **A retired reason code is no longer always `failed` on verification.** The
  receipt's `reason_vocabulary` check now judges a retired code against the
  vocabulary live under the row's OWN `protocol` stamp, not only the current
  build's: a code retired after a given row was written reads a new state,
  `retired_vocabulary` — an honest record, not a fault — while the same code on a
  row that postdates its own retirement still reads `failed`. This applies where a
  row-carried marker actually distinguishes the two cases (true for the codes
  retired at `0.4.0`, whose retirement coincided with the `protocol` column's own
  introduction). It does **not** yet apply to `cap_value`/`cap_rate`: retired at
  `0.8.0` without a protocol bump, so a pre-`0.8.0` row and one written today carry
  the identical `aadp/0.2` stamp, and nothing on the row lets this check tell them
  apart. A `cap_value`/`cap_rate` denial's `budget_object` check still verifies; its
  `reason_vocabulary` check still reads `failed`, unresolved rather than guessed at
  — see `onedoor/guardrail/receipt.py`'s `RETIRED_BEFORE`.

## 0.7.0 — 2026-09-05

The whole `ND-055` arc (the Ledger Room — eight screens over the policy set, the ledger,
live state and receipts) plus `ND-056`'s authoring tracks: the editor and upload ship, the
policy REST API ships, the model-backed proposer does not (below). **This release removes
nothing** — no endpoint retired, no field dropped, no behaviour changed for anything that
was already working — because a version number describes content, and every entry below
is additive over `0.6.2`. Gated on an operator dogfooding pass rather than the calendar;
the pass found the defects fixed under "Fixed" below, each witnessed on a rendered screen
before this section closed.

### Added — `ND-056` T1: upload, and the loader's whole boot path reachable before boot

Ships in `0.7.0`. Additive; no engine change, no wire change, no enforcer schema change.

Until now the Studio could reach only the **last** of the four things the loader does at
boot, because the editor handed the validator `Policy` objects that had already survived
the three before it. A file that would not parse, or would not validate against the
schema, could not be shown a problem at all.

**Upload changes the entry point.** A YAML file uploaded on the Drafts page enters at the
top of the loader's own path — `_safe_load_decimal`, `_policy_from_entry`,
`validate_policy`, then the effect policies — run in the loader's own order, reporting the
stage that stopped and, where the parser can say, the line. **A file the loader would
refuse still becomes a draft**, showing the reasons: being handed your file back with a
message is the on-save refusal this track replaces. The uploaded bytes are frozen verbatim
before anything parses them (E10), so what was actually sent survives independently of
what this build could make of it.

The stage order is asserted against `load_file`'s own AST, because it is a claim about the
engine: a candidate bad in two ways must be reported against the stage the engine reaches
first.

**Two lists, never merged.** The Studio now separates *what the loader will refuse at
boot* from *how a rule that loads fine will behave at decision time*, and every entry in
the second names the reason code the engine will record. A euro cap with no `cost_param`
**loads**, and denies later with `cost_unknown`; `strict_params` is a property of requests,
not of rules. Presenting either as a boot refusal would have the Studio state a falsehood
about the engine. The incompleteness notice still renders beside every refusal list,
including an empty one.

**Validation runs as you type**, through the server. The browser reads a textarea, posts
it, and swaps in HTML the server rendered from the server's parse; **it parses nothing and
decides nothing**, held by a structural test. With scripting off the page is exactly what
`0.6.2`'s editor was.

`python-multipart` joins the `[studio]` extra for the file field — a recorded reversal of
the decision that kept it out for a text field, because hand-parsing multipart would be a
second parser in a codebase whose doctrine is that there is one.

### Added — `ND-056` T2: a policy REST API that cannot approve anything

Ships in `0.7.0`. Additive; loopback-only like every other Studio route.

Draft CRUD, per-rule add and update, both validation lists as data, and
submit-for-ratification, under `/api/v1`. Every write route reaches the same parser the
editor and the upload use, so an API caller and a person at a screen are told the same
thing about the same bytes. Refusals are typed and honest as a whole — status, media type
and body together: `404` for an absence, `409` for a well-formed request the world
declined, `422` for a candidate the parser refused (carrying the staged reasons), `400`
for a malformed request.

**`submit` approves nothing.** It records that a human has been asked and returns the
ceremony's URL; no version pointer moves and no receipt is written.

> The v1 API adds no approval route — ratification belongs to the human ceremony. One
> legacy route (POST /draft/{id}/ratify), predating actor identity, still serves; it
> records its approver as declared, never authenticated, and is retired with the key_id
> work.

That legacy route shipped in `0.6.2`, undocumented and untested by path. It is now
**documented, pinned by a witness test** so its retirement is a deliberate change rather
than a silent one, and **carries a deprecation field in its own response** — beside the
sealed receipt, never merged into it, because the receipt's digest is over the receipt's
own fields.

The OpenAPI schema is published at `/api/v1/openapi.json`. The Swagger and ReDoc pages
stay off: they were the half of `0.6.2`'s finding that fetched from CDNs, on a server whose
header promises nothing leaves the machine.

The Studio's own store moves to schema 3 — a `state` column and a `derivation_record_digest`
column, both nullable, with an explicit upgrade for existing stores. **No enforcer
migration number was claimed**; the enforcer's numbered sequence is the enforcer's history.

### Not shipped in `0.7.0` — `ND-056` T3: drafts proposed by a model, ratified by you

Built, held to the same walls the design demanded, and **did not clear its own gate**: the
published-misses benchmark measured 0 of 11 against its acceptance corpus, and the ruling
made before the number was known — ship only if the benchmark clears, otherwise `0.7.1`
alone — was honoured against the result it actually got. With no model endpoint
configured there is no Propose tab, no route, and no mention of the feature anywhere in
this release's Studio; that absence is the correct state for `0.7.0`, not a placeholder
for one. The design stands as specced, follows as `0.7.1` alone if and when it clears, and
is described here rather than in this release's own notes for that reason.

**Additive; off by default and absent rather than broken when off**, once it does ship.

With no model endpoint configured there is no Propose tab, no route, and no mention of the
feature anywhere in the Studio. Nothing is bundled: no credentials, no default provider,
and no fallback to the deterministic stand-in.

Configured, it takes a description in plain words and returns a **draft**, entering the
same draft-and-ceremony path as anything typed or uploaded. Six walls hold it there:

1. The generating model is a **declared instrument** — endpoint host, model name, and a
   digest of the pinned prompt, recorded on the draft it produced. The key is never
   recorded, because a digest of a credential is still a function of the credential.
2. Generated YAML goes through the **same loader** as a hand-written draft. A generation
   the loader refuses is **shown refused**, with the model's output verbatim beside the
   reasons, and **nothing is repaired** — deciding what the model meant is authority this
   code does not have.
3. The approval surface renders **what the parser read**, never what the model claims.
4. **Bring your own endpoint**, opt-in, off by default.
5. The capability language is exact everywhere, held by a forbidden-phrase test.
6. Every proposal ends with **what the description mentioned that got no rule**, quoting
   the operator's own words — the constitution's fourth principle, which the directive had
   omitted and which was confirmed to have always been binding.

A proposal is **recorded, not receipted**: the same description through the same model
twice may differ, so the record pins the conditions and states on its face that it does not
attest re-derivability. **The candidate's authority comes from the checks it passes, never
from the record.**

### Added — an operator script for the dogfooding pass

`docs/DOGFOODING_SCRIPT.md`: an ordered, timeboxed walk of every screen and all three
authoring tracks, routed so that state built early is consumed late — one draft created in
the editor, uploaded over, submitted through the API, ratified in the ceremony, replayed
under two versions, and verified by a command that does not trust the Studio. Every
sentence it tells an operator to expect is a constant in the code, asserted by a test that
reads the document.

### Added — `ND-055` V1: the Studio shell ("the ledger room")

Ships in `0.7.0`, after Sept 12. Additive; no engine, schema or wire change.

The Studio's own design tokens, vendored from the mockup named as binding design
authority and pinned by digest — a warm umber ground, a serif for ceremony, mono with
tabular numerals for digests, and a `review` state colour oneview has no name for. The
palette diverges from oneview's deliberately: the design note says *"warm charcoal/umber,
never blue-black"*, and settles that §4's rule (seal gold never signals state) binds
everywhere while the palette does not travel.

A header with the wordmark and the version banner — *in force `<digest>` · ratified
`<date>` · N policies · M effects · loopback only* — and a tab bar over the five
sections. The banner has **three** words for its date, not two: a date, `never ratified`,
and `not ratified through this Studio` for when the version in force is not the one the
latest ratification produced. Printing that ratification's date beside it would be wrong
confidently, in the field an auditor reads first.

Tabs are links and unbuilt sections render a page saying which stage builds them, rather
than a dead link or a 404. Digests render `first-8…last-4`, full on hover, with
copy-on-click as progressive enhancement: one small inline script adds the class that
enables `cursor:copy` in the same statement that attaches the handler, and returns early
where no clipboard API exists. Nothing the server emits carries that class, so with
scripting off the page promises nothing it cannot do.

### Added — `ND-055` V2: the policy library (S1)

The Policies screen: every rule in the version in force, with its decision, tier, caps,
bounds, effects and coverage badge, and a detail page that says in plain English what
each rule does beside the rule itself.

It reads the **snapshot behind the pinned version**, not the live policy tables. The two
agree through the normal write path and can disagree through any other, and then they
answer different questions — the tables are what the next version would contain, the
pinned version is what the engine is deciding against and what the page's own digest
names.

Three outcomes are kept apart: no version in force, a version whose snapshot cannot be
read, and a real set. The middle one renders as *"this is not an empty policy set"*,
because reporting it as empty would tell an operator nothing is permitted while the
engine is permitting things.

Every page carries the sentence that an action with no policy is denied — a list of
permissions reads as a list of restrictions unless it says otherwise.

### Added — a dogfooding walkthrough, with its commands under test

`docs/DOGFOODING.md` walks a person through all eight Studio screens on a fresh install,
ending with the verify command run against a receipt the walkthrough itself produced.

Its commands are read out of the document by a test and either run or checked, and each
one says which: three are executed to completion with their exit codes asserted, four are
validated with the reason they cannot be run and with whatever they claim checked instead.
A command added to the walkthrough that nothing checks fails the build.

`python -m onedoor.studio.walkthrough` is a walkthrough aid rather than a product feature:
it puts one real decision through the engine so the History and re-evaluate screens have
something to show.

### Added — `ND-055` V8: the Verify page, and the law tests across every screen

A deposition page for a reader who trusts nobody involved: it states that it cannot verify
anything for you, shows the two files, and prints the exact command to check them
yourself. `python -m onedoor.studio.verify receipt.json snapshot.json` reads two files,
opens no database, and reports three outcomes in its exit code as well as its words —
verified, failed, and unreadable, which is not a failed check but a check that never ran.

The six properties this build owes are now asserted over every page the Studio serves,
with the set of pages read from the app's own route table rather than from a list.

### Fixed — two pages contradicted the promise in the Studio's own header

`/docs` and `/redoc` served Swagger UI and ReDoc from a CDN, with fonts from Google and a
favicon from a third site, on a server whose header reads *"loopback only — nothing leaves
this machine."* The auto-generated API docs are now off: the Studio is an operator GUI on
loopback, not an API surface, and its JSON endpoints are documented in the README.

### Fixed — the Studio served two designs at once

`/` and `/draft/{id}` still rendered the pre-shell page after the Drafts screen moved to
`/drafts`. Both now redirect, because published links keep working — and two fixes that had
been stranded on the old page, the empty-store warning and the create-a-draft `curl`
one-liner, are restored on the page operators actually reach.

### Added — `ND-055` V7: the editor (S2)

A guided form and the raw rule, side by side, inside a draft. Both panes are rendered from
one parsed object, so they cannot disagree: editing either and saving re-renders both from
what the server stored. Syncing them in the browser would have meant a second
implementation of the policy parser, and the two would have differed on exactly the inputs
this engine cares about — decimal strings, unicode, key order.

The guided form is a declared subset and the page says which fields it does not offer;
saving from it leaves those untouched rather than dropping what it never displayed. A rule
that cannot be parsed answers 400, says the draft is unchanged, and writes nothing.

Decimal fields carry a note describing how the engine treats decimal strings today: a cap
reads one exactly, a numeric bound over the same parameter refuses it, so declaring a bound
changes which wire types the action accepts. Nothing on this page edits the rules in force.

### Changed — the palette measurements print in the run's summary

The contrast and colour-separation matrices moved out of test bodies and into pytest's
terminal summary. They are disclosure rather than assertion: the thresholds that can fail a
build are still asserted in the tests, and the numbers are now printed once, in one place,
at the end of the run.

### Added — `ND-055` V6: re-evaluate a past decision under any version

The flagship. From any decision in the History ledger, replay it against the rules of any
version this store can rebuild, with the original verdict beside the one those rules would
have reached. *Was this refusal right under last week's policy?* — one click.

The replay runs the **engine itself** against a throwaway database loaded with the
historical policies, not a hand-written comparison of rules: the instrument is identical,
not merely the answer plausible. Replaying against the version that actually decided
reproduces the recorded verdict, which is the control case the feature rests on. Nothing
in the real store changes.

Both versions are named together — the one that decided, the one replaying — and every
state of the panel carries the limit: it says what would have been decided, not what will
be, and nothing was re-executed.

A version this store holds no snapshot for renders **not retrievable** and shows no
verdict at all. Replaying against an empty policy set would return a confident refusal
with the shape of a real verdict and none of its meaning, so the comparison reports that
it could not be made rather than that it found no difference. A row whose recorded
parameters cannot be rebuilt is a separate failure with its own words.

### Added — `ND-055` V5: drafts, and ratification as a ceremony page (S3)

The drafting pipeline the engine already had, made visible: the pinned base, a per-rule
was / would-become diff, the validator's findings with its honesty notice verbatim, the
backtest panel, and a repin that refuses a stale base by showing no numbers at all rather
than numbers computed from a version no longer in force.

**Ratification is a page before it is an action.** A GET shows what will be in force,
what changes, and what ratifying does not undo; only then is there a confirm. The page
does not say the change cannot be undone, because that is false — there is no un-ratify,
and the way back is forward: ratifying again, a new version and a new receipt, with the
record keeping both. A refused ratification answers 409 in the ceremony's own words and
says nothing was applied.

The backtest panel states its own limit: it replays decisions already recorded and says
what would have happened, not what will. Each changed verdict is described by direction,
because a single count hides the one direction that matters most — permitting what was
refused.

### Added — a policy's two voices, side by side and never merged

A rule's detail page now shows the operator's own frozen description beside the
plain-language rendering of what the rule does — quoted, attributed, and visually
distinct. The page states that neither is derived from or checked against the other, so a
reader can see where the two disagree. A description that does not mention the rule says
so; where no description exists the panel is omitted entirely, because an empty quotation
would read as an operator who wrote nothing.

### Added — `ND-055` V4: the live room (S5)

Cumulative budget bars per cap window, open reservations with their ages, approval
lifecycles, and the kill switch's state with its rank stated in words.

**Held money is not shown as spent.** A reservation is written into the cap counter at
reserve time, so the counter is consumed *plus* reserved; the page subtracts what open
reservations are holding rather than reading the counter as spend. A budget that showed
reclaimable money as gone would mislead in exactly the screen an operator opens during an
incident.

A window with no declared cap draws **no bar at all** — a full bar and an empty bar both
state a proportion, and there is none to state. A declared cap with no counter yet is
shown at zero, so a fresh deployment does not look as though it had no budgets. Limits
come from the snapshot behind the pinned version, not the live tables.

Reservation deadlines have three outcomes, not two: within, past, and unreadable. A
screen must not answer a question it could not evaluate.

**The kill switch is read-only, and the page says why.** An admin API exists on the
decision service, and reaching it from the Studio would need either a second write path
into the enforcer's database or the PDP's admin credential inside a policy editor — the
two things the split between these processes exists to prevent. The state is shown and no
control is drawn, because a control that renders as operable and is not is a lie in the
shape of a button. The page also states what the switch does *not* stop: policy-making
continues, because nothing ratified can move while the switch holds.

### Added — `ND-055` V3: the execution ledger (S4)

The History register: every decision the engine made, filterable by action, verdict,
policy version, request origin and date range, with a detail view showing the rule path,
the frozen parameters, the four digests and the chain fields.

Entries are numbered by the hash chain's own sequence, not by their position on the page
— an ordinal that changed with the filter would mean an auditor quoting "entry 14" was
quoting the page rather than the ledger. Rows predating the chain say `unchained` rather
than showing a number nobody assigned. Filters travel in the query string, so the address
of a view is the view, and a filter value the ledger no longer holds is echoed back
marked as absent rather than silently dropped.

**Filtering by API key is not offered, and the page says why**: the service authenticates
callers with bearer keys but no caller identity is written to the audit row, so the
ledger cannot say who asked. Offering the nearest column instead would answer a question
about identity with a fact about provenance.

The page states that it shows what was recorded and does not re-verify the chain — that
is the Verify page's job, against the receipt rather than against a rendering of it.

### Fixed — a detail page for a rule that does not exist now answers 404

It answered 200 with an honest body. The status code is the machine-readable verdict, and
every crawler, cache, monitor and script reads the type rather than the prose.

### Changed — all chrome text clears WCAG AA

Table headers, empty-state messages, key labels and the footer's loopback claim were all
styled in a token at 2.96:1. Audited by use: everything that must be read was corrected,
and the one decorative case — a disabled tab — kept its readability anyway, because a
disabled control that is also unreadable is bad twice.

### Changed — the state colours clear WCAG AA, and no state is colour alone

The approved palette's chips failed AA at chip size — the refusal chip worst of all, at
3.33:1, which is the wrong one to lose. All three foregrounds are lightened until each
clears 4.5:1 on its own background, hue and saturation held, brand untouched. The fix is
recorded beside the vendored token block rather than edited into it, so the palette that
renders can still be compared with the palette that was approved, and each correction
carries the measurement that forced it.

That correction costs colourblind separation, and no choice of colour avoids it: the
refusal red failed contrast *because* it was dark, and any red light enough to read
converges with amber under tritanopia. So the guarantee moved off the number and onto the
markup — every state chip renders a colour **and a word**, which is what accessibility
guidance actually asks for. The contrast and separation figures now print in CI.

### Changed — the brand accent no longer carries state, anywhere

This closes the earlier exemption that let already-shipped screens keep
using gold as a state color: the rule binds everywhere, with no
grandfathered screens. Seven rules across the coverage map and the proposal page marked
a state or a classification in seal gold; all seven now distinguish by size, position,
weight and texture instead — three mechanisms, and three are enough.

The check that finds them was strengthened to its positive form: rather than asking
whether verdict rules avoid gold, it enumerates every rule that uses gold and asks what
routes it, with the state vocabulary read from the enumerations that declare the states.
Two tests that had *required* the old styling were inverted in the same commit as the
migration — a test that requires a violation must not survive one commit longer than the
violation it protects.

### Fixed — the shell read the wrong database

`banner_for` looked for `ratifications` in the Studio's draft store; it is an enforcer
table. Every shell route raised `no such table: ratifications` on a fresh install. Caught
through the server on the first request, by none of the library-level tests.

### Fixed — the version banner read "ratified never ratified"

`shell.banner_html` composed a `ratified` label unconditionally in front of whichever
constant applied, which reads correctly for a date and wrong for the other two states:
`NEVER_RATIFIED` produced *"ratified never ratified"*, and `RATIFIED_ELSEWHERE` produced
*"ratified not ratified through this Studio"* — seen live on an operator's screen.
`ratified_phrase` now composes label and value together, branching on which value it is
rather than on truthiness: `RATIFIED_ELSEWHERE` is a non-empty string, so a truthiness
test cannot tell it from a date. The three constants themselves were already correct;
only the composition was wrong.

### Added — the rule editor has a door

`draft_body` composed the draft page with no link to the per-rule editor at all — the
only two references anywhere in the Studio to the `/edit/` route were the editor page's
own form actions. A rules panel now lists every action type in the draft, sorted, each
linking to its editor, with the count stated; a draft with no rules renders a sentence
rather than a blank.

### Fixed — an upload the loader would refuse silently produced a draft holding the rules already in force

`upload_draft` skipped saving whenever the staged result carried no policies — true for a
file that failed to parse or failed schema validation — and a new draft seeds from the
version currently in force. A file the loader would refuse at either of those two stages
therefore produced a draft named after the uploaded file but holding whichever rules
were already live, shown to the operator as "The validator found no problems in these
rules." The save is now unconditional: a draft named after a file contains that file's
own rules, or none, never a silent substitution. (The crash this exposed downstream —
below — is its own entry.)

### Fixed — the empty-store warning asked whether `--db` was misconfigured even when the operator had just named it

The warning always suggested the Studio's and the decision service's `--db` defaults
might disagree, even when `--db` was typed explicitly on the command line and could not
be a default-mismatch. The Studio now knows whether `--db` was named or defaulted
(threaded from `argparse`, using a `None` sentinel so a value equal to the default string
still counts as named) and, when it was named, states plainly that the store is empty and
names how policies enter one.

### Fixed — a documentation claim about `compensating_command` that no code enforces

`docs/policy-reference.md` said `compensating_command` "must name another registered
action type." Nothing checks that, at load time or at decision time — the loader tests
only that the field is non-empty. Corrected in place, carrying the prior whole-file
digest; the missing check is tracked as `ND-057`, filed and not built in this release.

### Fixed — the draft-detail and ceremony pages returned 500 for a draft holding a rule the loader would refuse

`ratify.preview` shares its `_apply` step with real ratification by design, so the two
can never diverge in what they refuse — and neither was taught that a draft, after the
upload fix above, can now honestly hold a rule `validate_policy` refuses. The
`ValueError` that step raises climbed out of `preview` uncaught, into every page that
computes a draft's panels. The Changes panel and the ratification ceremony now defer to
the Validation panel, which already renders the identical refusal safely; the ceremony
draws no Ratify button on a refused draft, and the ratify route itself answers a direct
POST with `candidate_invalid_at_load` rather than crashing. `_apply` and
`validate_policy` are unchanged; only the boundary around the one shared call learned to
carry a refusal instead of raising it.

### Fixed — the guided editor pane rendered only one of a rule's two numeric bounds

A rule declaring both a minimum and a maximum on the same field — `payments.transfer`'s
`amount_eur`, for one — showed only the maximum in the guided pane's saved state, the
minimum silently gone, beneath a caption stating the two panes cannot disagree. The
summary now emits one clause per bound present, both when both are; the parser that
reads the field back already merged same-named clauses correctly, so only the renderer
changed.

### Fixed — the history detail page labelled unrecorded receipt digests "no version in force"

The Digests and Chain panels rendered every null field — legitimately null, because the
content-addressed-receipt work has not shipped — through the same helper the version
banner uses, which prints "no version in force" for an absent value. Eight fields on one
page stated that no version was in force while the page's own header showed one
demonstrably was. A null digest that is not a policy version now renders "not recorded";
a chain row outside the (opt-in, periodic) hash chain renders "unchained," the word the
page's own heading already used for it.

### Added — download routes for the Verify page's receipt and snapshot

The page told a stranger to "copy them anywhere, run it there" with no way to do so
except selecting text out of a rendered block — one lost or gained byte turns a sound
receipt into a false `failed`. `GET /verify/{digest}/receipt.json` and
`.../snapshot.json` now serve the identical stored bytes with
`Content-Disposition: attachment`, and the deposition page links to both.

### Fixed — the forecast list's own notice claimed the loader accepts every rule below, including beside a refused one

The notice above the "once in force" list said "the loader accepts every rule below"
unconditionally — false the moment the refusal list above it is not empty, witnessed on
an uploaded file where the refused rule still appeared, correctly, in its own forecast.
The forecast rows for a refused rule are unchanged; the notice above them now says so
honestly on both branches.

### Fixed — a rule declaring no parameters produced "any parameter other than no parameters at all is refused"

`strict_params` defaults to `true`, so a rule that declares none of its own parameters is
not a rare shape. The forecast sentence built its list of accepted parameters by joining
a set that was sometimes empty, and substituted the words "no parameters at all" into the
same slot a real list would have filled. The empty case now has its own sentence.

### Added — the dogfooding pass script, and two rounds of its own defects fixed under an actual walk

`docs/DOGFOODING_SCRIPT.md`, an ordered, timeboxed operator script whose every command
and quoted sentence is checked by a test before anyone can be asked to type or read it,
gated this release. It never seeded a store, so an early stop had no rule to open, and a
fenced file it asked an operator to save by hand picked up its own language tag as the
file's first line — both fixed in a rewrite. A later re-walk found its verification stop
expecting the wrong outcome for one of its two corruption tests: the verifier hashes a
snapshot's bytes and never parses them, so a corrupted snapshot answers `failed`, not
`unreadable` — only an unreadable *receipt* reaches `unreadable`. The script now
corrupts each file for the outcome it actually produces.

## 0.6.2 — 2026-08-28

### Fixed — `ND-055` P0: the Studio's empty state, and the silent database trap

Both found by Shamik working through `0.6.1` by hand. Additive and documentation-shaped;
no engine change, no schema change, no wire change.

**The empty state was a dead end.** The Studio index with no drafts emitted **0
forms, 0 buttons, 0 inputs, 0 links**; its whole body read *"onedoor policy studio no
drafts"*. It now offers a create-draft form and the equivalent `curl` one-liner, on the
empty state and beside a populated list alike. *A state with no next move is a wall, not a
state.*

The form is plain HTML and needs **no JavaScript**: the route reads the
`application/x-www-form-urlencoded` body with the standard library, because
`request.form()` would require `python-multipart` even for urlencoded bodies and a
dependency for one text field is one the `[studio]` extra does not need. A browser
submission gets a **303 to the draft it created**; the JSON API, which passes `title` as a
query parameter, still receives JSON — the caller's content type decides, so nothing
existing changed.

**The silent database trap.** The decision service defaults to
`onedoor-service.db` and the Studio's `--db` to `onedoor.db`, so accepting both defaults
points them at **different stores**: the Studio comes up, works, and shows an empty world.
The Studio now says so when the enforcer store it opened has never held a policy, naming
both defaults and the flag that is probably wrong, and the README's quickstart spells the
same filename in both commands. *A wrong default that cannot be noticed is a defect twice.*

### Fixed — a browser form POST returned 422 before it ever reached the handler

Found while building a different fix. `from __future__ import annotations` makes every annotation a
string, and FastAPI resolves route annotations against the **module's** globals — not the
closure `create_app` builds them in. `Request`, imported only inside that function, was
invisible at resolution time, so FastAPI read `request: Request` as an unresolvable
**query parameter**. The name now lives at module scope behind an import guard, and the
optional-dependency property is unchanged: importing the module still works without FastAPI, and
`create_app` still refuses with a remedy.

## 0.6.1 — 2026-08-27

**A patch release from the first operator validation against shipped bytes.** Shamik
installed `0.6.0` from PyPI on a clean machine and worked through the whole surface as a
first-time user; five items came back. Four are fixed here. The fifth changes a verdict, so
it is escalated rather than taken locally.

Nothing here is breaking. No wire-observable change, no migrations.

### Fixed — the Studio server returned Internal Server Error on every page

`GET /` failed deterministically with
`sqlite3.ProgrammingError: SQLite objects created in a thread can only be used in that same
thread`. The Studio's stores are opened once at startup, and every route is a sync `def`,
which FastAPI runs in a **threadpool** — a different thread per request.

**Every library-level test passed while the served surface was broken**, which is the
lesson worth keeping: *a gate is a command and the world it runs in*, and the route
function and the route under uvicorn's threadpool are different worlds. **A served surface
is now tested through the server** — `tests/studio/test_server_served.py` reaches the app
with `TestClient` the way a browser does, including eight sequential requests, because a
single request can pass by thread luck.

The fix is the pair `onedoor.service` has always used: both connections opened
`check_same_thread=False` **and** every route serialised on a lock. Those go together —
the flag alone would trade a loud error for a quiet race — so `StudioState` owns both and
neither is optional.

### Fixed — `onedoor.__version__` did not exist

A stranger's first sanity check failed. It now reads from the installed distribution, so it
cannot drift from `pyproject.toml`: a version derived is the only version that cannot rot.

### Fixed — the Studio app self-described as version `0.4.x`

A literal that was already wrong when `0.5.0` shipped and had no way of ever becoming
right — a name outrunning its artifact, in the one field whose job is to say which artifact
this is. Now derived from `onedoor.__version__`.

### Added — a four-command quickstart in the README, for someone who has only PyPI

Install, copy the shipped pack, set keys, run — with the three outputs that tell a reader
it worked. The previous quickstart began `pip install -e ".[dev]"`, which assumes a clone;
the repository workflow is now a subsection beneath it. Every command was run from a clean
venv against published bytes before being written down.

### Known limitation, newly named — decimal strings in `params`

`{"amount_eur": 120.00}` works; `{"amount_eur": "120.00"}` is refused by a `numeric` bound
as *must be numeric* — while `cost_eur` accepts the string form and the cap path already
reads a decimal string as money. Measuring it found something sharper than the report:
**adding a `numeric` bound changes which wire types an action accepts**, because
`caps.resolve_cost` accepts `str` and `bounds` does not.

The failing direction is closed — a denial, never a permit — and the fix **changes a
verdict**, which makes it a design-authority call rather than a maintainer's. Escalated as
`escalations/ESCALATION-20260827-006.md`; named in *Known limitations* meanwhile, so an
integrator meets it in documentation rather than in a refusal.

### Fixed — the formatter could reach outside the source tree

`ruff check . --fix` from the repository root walked into an operator's virtualenv sitting
beside the source and rewrote its third-party files. Ruff excludes `.venv` by default and
does not exclude `venv`. `[tool.ruff] exclude` now fences every virtualenv shape, and
`tests/test_formatter_fence.py` finds them by their **`pyvenv.cfg` marker rather than by
name** — a name-based fence catches `venv` and `.venv` and misses `trial-env`, which is the
miss class that caused it.

*A recursive tool's path argument is a claim about everything beneath it.*

## 0.6.0 — 2026-08-27

**Additive. Nothing existing changes meaning.** No wire-observable change: no new reason
codes, no changed verdict shapes, no altered two-phase exchange, and a `-00` enforcement
point is unaffected. **No new enforcer migrations** — the last is `0018`, as in `0.5.0`.

**This release completes the Policy Studio.** `0.5.0` shipped its first three tickets;
this one adds the remaining three — the **coverage map**, the **payments template pack**,
and the **proposer** — so `ND-052` is delivered end to end: backtest, ratification,
canvas, coverage, packs, proposer.

The line the whole epic holds: **the proposer is never the enforcer.** The thing that
drafts policy has no path to the active set except the ratification ceremony, and it
enters as a candidate like any other — asserted structurally by a test that walks the
decision path's import closure and refuses to find the Studio, or any network client, in
it.

**Everything Studio is behind the `[studio]` extra and off by default.** An installation
that changes nothing behaves exactly as it did under `0.5.0`. The Studio keeps its own
`studio.db` — schema version 2 in this release, upgraded forward automatically — because
**the enforcer's database contains no row the Studio can edit.**

**A word changed meaning, deliberately.** Constitution principle 5 said *"the derivation
gets a receipt"*; a proposal is not recomputable, so it gets a **derivation record**
instead — one that says on its face that it does not attest re-derivability, and that
*the candidate's authority comes from the checks it passes, never from the record*. The
amendment and its reasoning are in [docs/studio-constitution.md](docs/studio-constitution.md).

**Upgrading:** nothing to do. No engine migrations; the Studio store upgrades itself on
first open.

### Added — `ND-052` / S6: the policy proposer, and the epic completes

The Studio's last ticket. **The proposer is never the enforcer**: it drafts a candidate and
has no path to the active set except the ratification ceremony, entering it as a candidate
like any other.

- **A derivation record, not a receipt.** Every other artifact this project emits is
  *recomputable* — that is what makes it a receipt. A proposal is not: the same description
  through the same model twice may differ, and recording the instrument pins the
  *conditions*, never the output. Constitution principle 5 was **amended rather than
  stretched** to say so, and the record states on its face both that it is not
  re-derivable and that **the candidate's authority comes from the checks it passes, never
  from the record.**
- **`proposer_provenance: live | fixture`** — the same value pair as `ledger_provenance`,
  because it is the same distinction and a renderer must not learn a second dialect for it.
  Inside the record's digest, so relabelling a fixture-drafted candidate as a model's work
  breaks the record's own address.
- **Descriptions are received data.** Stored as BLOBs, byte-for-byte, never normalised —
  the digest a record cites is taken over exactly the bytes the operator wrote.
- **One surface, two sections, never one table.** The coverage map's rows are measurements;
  the proposal's mentioned-but-unruled rows are a model's reading of a sentence. Each
  section states its warrant, and every asserted row cites the coverage state it was
  checked against.
- **The decision path cannot reach a proposer** — a structural test walking the import
  closure from source, lazy imports included, and refusing any network client at all.
- **A benchmark that publishes its misses first.** No score gates anything; the demo may
  run when the results, misses included, are published beside it and the demo states its
  number. The corpus includes adversarial descriptions and the published misses include the
  security-shaped ones.

New module `onedoor/studio/proposer.py` with a deterministic fixture proposer so CI runs
with no key and no network. A model-backed proposer is a separate credentialed component
and is **not** part of this build — and nothing falls back to the fixture silently.

### Added — `ND-052` / S5: the payments template pack

`onedoor/templates/payments/` — **worked examples**, shipped in the wheel, adopted through
the ratification ceremony.

- **No placeholders, anywhere.** Every value is concrete and fail-closed. *A blank is a
  promise that someone will remember* — and a template with blanks cannot be checked,
  because it is not yet the thing the check checks: `{{daily_cap}}` is not a `Policy`, so
  a pack full of blanks would pass its own law tests against an artifact that does not
  exist yet. Adjusting means editing a real number that was already safe.
- **Every effect the pack names is declared**, asserted through `coverage.build`'s own
  `declared_inert` detector rather than a checker written for the pack — and no declared
  effect has a null floor, which is the `ND-040`/U4 half of the same law.
- **`PACK_DIGEST`** is the pack's *file* identity — byte-for-byte what shipped, comments
  included — generated by `python -m scripts.pack_digest`, never typed. The *meaning*
  identity is the existing `policy_digest`, cited rather than re-minted.
- **Adoption goes through the ceremony**, so the receipt's `candidate_digest` **is** the
  pack's `policy_digest` by construction: lineage is recoverable by recomputation rather
  than by a stored pointer. No schema change.
- **The boundary is named, not disclaimed.** `PACK.md` states plainly that this is not a
  compliance artifact and that nobody who wrote it has payments domain authority, then
  names what is absent: sanctions screening, KYC, chargebacks, multi-currency settlement,
  regulatory reporting. *A named gap is a service to the reader; a disclaimer is a service
  to the writer.*

### Fixed — the wheel shipped no template data files

`include = ["onedoor*"]` ships Python modules; the pack's `.yaml` and `.md` needed a
`package-data` entry. This is the `0.3.0` defect — a wheel that shipped no migrations —
reproduced exactly, and caught by a test written before the build rather than by a user's
first query.

### Added — `ND-052` / S4: the coverage map

Constitution principle 4 — *non-coverage is stated, never silent* — as something a
deployer can look at. Four states, and the ranking is by **what each does at decision
time**, not by how alarming its name sounds:

- **`declared_inert`, first and loudest** — a rule labels an effect with no
  `effect_policies` row behind it. The label is **silently dropped**: no tier floor, no
  effect caps. It sounds fine and behaves dangerously, which is why it outranks
  everything else on the map.
- **`uncovered_observed`** — the ledger saw this action type and no policy declares it.
  `default_deny`: it sounds bad and behaves safely, because the engine refuses loudly and
  the operator finds out.
- **`unobserved`** — a **declared** effect nothing in the cited range exercised. Rendered
  *absent*, never as safe: a measurement nobody took is not a clean result.
- **`covered`**, quiet.

The map's sources are the policy set and **the ledger** — not a description, which does
not exist until the proposer ships. *A description says what someone remembered to write
down; the ledger says what happened.*

**It is a view that cites, not a receipt.** Its result is a pure function of the policy
snapshot's `version_hash` and the ledger's cited range, both already content-addressed,
so a coverage digest would be a second address for facts that have one.
[docs/coverage-derivation.md](docs/coverage-derivation.md) documents the derivation well
enough for a second implementation — and records the impurity that writing it exposed:
`actions_audit` stores action types but **not resolved effects**, so effect exercise is
*derived from today's rules applied to past traffic*, which every rendering states.

Rendered without `--ok`/`--bad`. Those are verdicts' alone: red on a receipt means *this
was denied*, a past fact; on a coverage cell it would mean *this would be denied*, a
prediction about a class — and a colour that means two things means neither.

### Added — `python -m scripts.gate`, the documented way to run gates

A gate now runs through `subprocess` with **no shell and no pipe**, and passes only when
the exit code **and** the declared output contract both hold. It prints what it ran,
where, and with which tool versions, so its output cannot be mistaken for a hand-run
transcript.

This exists because a documented rule was not holding: `cmd | tail` then `$?` reads
*tail's* status, and that landed for the third time despite being written down. Laws
pushed into construction outrank laws kept in memos. `tests/test_gate_discipline.py`
refuses any committed shell that reads `$?` after a pipe, holds the gate contracts apart
so one gate's output cannot satisfy another's, and asserts a path carrying a backslash
escape survives being passed as argv.

Building it reproduced the very defect it targets: the first contract table declared the
tests gate as the literal `" passed"`, which is a substring of ruff's *"All checks
passed!"* — so a lint run would have satisfied the test gate. The contracts are now
patterns requiring a **count**, and a test compares each against every other gate's real
output.

## 0.5.0 — 2026-08-24

**Additive. Nothing existing changes meaning.** No wire-observable change: no new reason
codes, no changed verdict shapes, no altered two-phase exchange. A `-00` enforcement
point is unaffected. Seven forward-only migrations (`0012`–`0018`) apply on first run.

**This release is the evidence pillar.** `ND-001` chains audit rows, `ND-015` signs
them, `ND-017` anchors them into an RFC 6962 Merkle tree, `ND-010` lets a permit outlive
the process that issued it, `ND-009` resumes through an approval, and `ND-051` renders
the result as a receipt you can read. Every one of them is **opt-in and off by default**:
an installation that changes nothing behaves exactly as it did under `0.4.1`.

The line the whole epic exists to hold: **onedoor never vouches for itself.** A
signature this store can check against its own keyring is `self_consistent`, never
`verified`; `verified` requires something the store does not hold. The viewer renders
that distinction rather than flattening it, and shows the failure state instead of the
value whenever verification is not sound.

**The Policy Studio ships behind the `[studio]` extra, and it is incomplete on purpose.**
Included: the **backtest engine**, the **ratification ceremony**, and the **canvas**. Not
included: the coverage map, the finance pack, and the proposer. It is a proposer and
never an enforcer — nothing in it writes to the decision ledger, the canvas server binds
loopback only, and drafts live in a separate `studio.db` because the enforcer's database
contains no row the Studio can edit.

**Upgrading:** run the engine once to apply the migrations. Nothing else. To turn on the
evidence features, see `docs/row-preimage.md` and `chain.enable`; signing additionally
needs `onedoor[signed]`.

### Added — `ND-052` / S3: the policy canvas

An editor for candidate policies that shows the hash they would become, the rules they
change, and what they would have done to the ledger — then invokes S2's ceremony.

- **A separate, loopback-bound process.** `python -m onedoor.studio` is not part of
  `onedoor.service`, and that is a security boundary rather than a packaging choice:
  the service is the PDP, and **one leaked credential must not both answer decisions and
  rewrite the rules those decisions are made under.** The server **refuses to bind
  anything but loopback** — a literal loopback address or `localhost`, nothing else,
  refused before a socket exists. A hostname is refused *without being resolved*,
  because a boundary that depends on what DNS said a moment ago is a lookup, not a
  boundary. There is no flag that turns the refusal off; a flag that turned it off would
  be the config drift it exists to catch.
- **Drafts live in the Studio's own `studio.db`.** The enforcer's database contains no
  row the Studio can edit. Mutability already lives in the main store *where the enforcer
  owns the mutation*; what it has never held is a row a second process edits. Losing
  `studio.db` loses drafts and nothing else — receipts are evidence and stay sealed where
  evidence lives.
- **Pin and surface.** A draft is pinned to the version it was opened against and never
  silently re-bases: a live re-base is a stale read arriving before the click, where
  ratification's compare-and-swap cannot catch it. A moved active set **names both
  hashes** — a warning that names no versions is a mood, not a fact — and every computed
  number goes stale *together* and recomputes together, because the panels are one object
  rather than three fields.
- **Validation collects instead of raising, without becoming a second validator.** The
  canvas wraps `policy_loader.validate_policy` and reports its messages verbatim. It says
  **"problems found"**, never *all problems*, and renders that notice even when the list
  is empty: the engine's validator stops at the first failure in each rule, and defects
  that only appear when rules are read together are invisible to a per-rule check.
- **Refusals travel verbatim.** A lost race and the two citation failures reach the
  canvas with their own words and their own named reasons, never flattened into "could
  not ratify" — they are distinct facts with distinct remedies.
- **Oneview, minus the fence that does not apply.** The canvas takes §4's tokens, §5's
  anatomy and §2's law; §3's static/read-only delivery fence governs the receipt viewer,
  as the spec's own status line says. State colours stay verdicts' alone: the diff zone
  separates additions by seal, weight and rule, and the semantic pair appears only in the
  backtest panel, whose counts *are* verdicts. Held by a test in both directions.

New optional extra `onedoor[studio]`. No AADP wire-observable behaviour changes, and the
engine gains no dependency: the Studio's FastAPI requirement is hard at the point of use
and absent everywhere else.

### Fixed — two imports the CI environment did not install

`uvicorn` and `langchain-core` are imported by the package and were missing from the
`[dev]` extra, which is all CI installs. `uvicorn` arrived with the Studio server and
turned CI red on both jobs; `langchain-core` was already there and had been passing only
because `langchain` happens to pull it in — a gate that would have gone red on a morning
nobody touched the code, the moment an upstream restructured its requirements.

Both are now declared. The mypy override that would also have turned CI green was
rejected: silencing `ignore_missing_imports` makes the gate pass by making it check
less, and the one call site the dependency exists for is exactly the site that then goes
unchecked.

A test now closes the class locally: `tests/test_packaging.py` reads the package's own
ASTs and asserts every third-party module it imports resolves to a distribution `[dev]
`installs, with exceptions carrying written reasons.

### Added — `ND-052` / S2: the ratification ceremony

Diff a candidate against what is in force, **see the hash it would become**, ratify, and
get a receipt. This is the act that turns a *candidate* — which has only a digest over
models — into a *version* recorded in `policy_versions`.

- **The previewed hash is the produced hash.** The number shown is not computed
  alongside `record_snapshot`; it is produced *by* it, in a scratch store that is thrown
  away. The scratch store holds the candidate **merged over the active set**, because
  the snapshot renders the whole policy table and seeding it with only the changed rules
  yields the hash of a two-rule deployment — a different number wearing the right label.
  A sabotage test does exactly that and watches the equality fail.
- **A lost race refuses; it never silently writes.** Ratification is a compare-and-swap
  against the `version_hash` the diff was read from. A UI has a gap between reading and
  clicking, and an operator must not sign something other than what they read. It
  refuses loudly and does not re-diff on the operator's behalf.
- **A cited backtest is checked at the ceremony.** The digest must resolve in this store
  *and* its `policy_digest` must equal the candidate's — otherwise refusal, under two
  **different** named reasons, because a citation that resolves to nothing and one that
  resolves to a test of a different candidate are different facts. Ratifying without a
  backtest stays allowed, and **the absence is rendered in every view** rather than left
  as a null nobody sees. Where a backtest *is* cited, its `ledger_provenance` is
  surfaced by dereferencing: a fixture-informed ratification is legitimate and must be
  visible as one.
- **`ratified_by_session`, not `ratified_by`.** onedoor has no authenticated per-caller
  identity, so the field holds a *declared* session, and every rendering says
  "declared, not authenticated". A field's name is part of its honesty. An
  authenticated principal will be `onedoor/ratification/2`.
- **The receipt exports as two files** — itself and the snapshot it names — and verifies
  from those alone: the receipt matches its own digest, and the snapshot hashes to the
  version it ratified. No database, no deployment.

Migration `0017` adds the append-only `ratifications` table.

### Changed — the kill switch does not block ratification, and the lift now says why

The switch wins over every action under every policy, so nothing ratified can move while
it holds: **the moment of risk is the lift, not the ratification.** Blocking policy
edits mid-incident would punish the operator tightening rules while stopping no attacker
who already had ratification access.

So the state is recorded rather than enforced — `kill_switch_engaged` is a hashed field
on every ratification receipt — and the *release* path is where a change becomes loud.
Migration `0018` records the policy version in force when the switch is engaged, and
releasing it reports any change since: *"the rules changed while the door was shut, from
X to Y."* Surfaced through both the admin endpoint (`policy_change_while_engaged`) and
the MCP proxy; **the lift is not blocked either.** This product makes states visible; it
does not take the wheel.

The report has **four** states and none collapses into another: `changed`, `unchanged`,
`undeterminable` (an episode with no recorded version) and `no_episode` (a store
upgraded while the switch was already held). Only `unchanged` says the rules held still,
and it says it because two hashes were compared.

`killswitch.set_engaged` now returns that report on release and `None` on engage; the
admin endpoint's response gains a `policy_change_while_engaged` field. No AADP
wire-observable behaviour changes.

**Known limitation, stated rather than implied away:** a ratification cannot *retire* a
rule. `upsert` has no delete and the candidate merges over the active set, so an omitted
action type stays exactly as it was — and the receipt's `changes` therefore reports
`added` and `modified` and has no `removed` field at all, rather than carrying one that
can never be non-empty.

### Fixed — reclamation rows were sealed under one preimage version and claimed another

`append_expiry` writes the `reservation_expired` row that records budget going back when
a permit's deadline passes unreported. It does not go through `_row_values`, where
`preimage_version` was stamped — so **every reclamation row was sealed under
`onedoor/row-preimage/2` while its hint claimed `/1`**, and a verifier reading the hint
recomputed the row under the wrong field order. Every one failed verification.

**No deployment is affected**: chaining is opt-in and off by default, so no production
store has sealed a row at all.

It survived the whole crypto epic because **every chain test runs inside one frozen
instant, where no reservation deadline ever passes**. The Studio's fixture ledger — three
simulated days of traffic — was the first thing that reclaimed anything, and all 23 of
its reclamation rows failed at once. The law that came out of it: **time is an input, and
a suite that never lets it pass has not tested what it triggers.**

The hint is self-authenticating by design, so the defect surfaced as a loud failure
rather than a silently accepted row — the mechanism working exactly as specified, with
this project as the liar. The stamp now lives in `_stamp_chain`, where the sealing
version is chosen, so two places can no longer disagree about one fact. A targeted
regression (one reservation, one passed deadline, one sealed row) guards it independently
of the fixture, and a structural test asserts that **every** audit write path stamps the
chain — so a future compaction or archival writer cannot inherit the same gap.

One behaviour changed alongside it: an **unchained** row now carries no version hint at
all. A hint on a row that was never sealed is a claim about a sealing that did not
happen.

### Added — `ND-017`: content-addressed receipts and Merkle anchoring

**The crypto epic's last ticket.** Each chained row now carries four content-addressed
digests — `e_digest`, `i_digest`, `t_digest`, `v_digest`, in columns dark since `0007` —
and ranges of rows are anchored under RFC 6962 roots a deployer publishes outside the
store.

`docs/receipt-digests.md` is the normative definition, with a second implementation
built from it and six golden vectors. The four were read from the vendored artifact's
own scheme rather than invented, and **confirmed by arithmetic**: the shipped manifests
carry `t_digest = 4f53cda1…b945`, which is SHA-256 of canonical `[]` — so `T` really is
a *declared closure* and not a bag of facts. Every digest is over canonical JSON, so **no
concatenation appears and the `len8` dialect is not reached** — said plainly rather than
decorated with an unused framing.

Two amendments, both where delivery's flags pointed. **`T` does not carry the
policy hash**: `E` already seals it as an input identity, and the same hash in two
preimages is a second answer to one question, inside the seal itself. **`I` does not
carry the anchor cadence**:
cadence schedules anchoring, not deciding, and inside `I` an ops-schedule tweak would
have re-identified the deciding instrument for every row after it. It lives on the anchor
object, where a change is visible in the stream it governs.

**`anchor_ref` can never be written**, and the design is better for it. It is a column on
`actions_audit`; anchoring necessarily happens after a row is sealed; the no-update
trigger forbids `UPDATE` — verified against a live store, not assumed. So the anchor
points at a *range of rows* and membership is resolved by lookup. A back-reference would
have been a second answer to a question the range already answers, needing a writable
column on the one table whose value is that it cannot be written.

**The reason stated where it is enforced:** the chain is verified before a root
is computed, and a fault anywhere refuses the seal — an anchor over a broken chain would
publish a root that certifies damage, permanently and in public.

**onedoor never vouches for itself: at the key layer and the anchor layer alike,
`verified` requires something the store does not hold.** A proof that checks against a
root the store carries is `self_consistent`; `verified` needs the published root. And
because anchoring is periodic, the newest rows read **`absent`** — a viewer that showed
them red would train an operator to ignore red.

The acceptance is an **environment**, not an assertion: the third-party verifier runs in
a subprocess whose working directory holds exactly the anchor and the receipt. If it
ever needed the database, that test would fail rather than look fine.

### Added — `ND-015`: signed decision receipts (Ed25519)

Each chained row is signed over its `row_hash`, with the signature, the derived
`key_id` and `alg` landing in columns that have existed dark since `0007`. **No hashed
column, no preimage version** — a signature attests the row hash and cannot precede it,
which is why those three were classified `EXCLUDED` before this ticket was written.

**A receipt system must not be its own witness.** A signature checked against a public
key found in the **same store** as the row it signs proves internal consistency, not
authenticity: an attacker with write access adds their own key, re-signs what they
altered, and the store agrees with itself perfectly. The append-only triggers do not
close it — a keyring must accept `INSERT`s or rotation is impossible — and the chain
does not either, because a keyring row is not an audit row.

So signature checks have **five** outcomes, and the middle one is the point:

| | |
|---|---|
| `verified` | checks against a `key_id` **the caller supplied from outside the store** |
| `self_consistent` | matches this store's own keyring — real information, and not verification |
| `unverifiable` | the key is unknown here; the signature may be perfectly good |
| `failed` | the bytes do not verify |
| `absent` | no signature: signing was not in operation |

`self_consistent` exists because collapsing it into `unverifiable` would throw away a
check that genuinely passed, and calling it `verified` would be the store witnessing
itself. The viewer renders it in its own class — **never green** — with the sentence
*"supply a trusted key to verify"* beside it. An adversarial test demonstrates the whole
argument: an attacker registers their own key, re-signs a row, the store reports
`self_consistent`, and an external anchor still refuses it.

**Custody.** The private key is deployer-supplied and never enters the repo, the
database or a receipt — asserted by a test that greps every stored value for key
material. `key_id` is **derived**, a fingerprint of the public key, never assigned: a
chosen label can drift from what it names and a digest cannot. **Rotation is
append-only** (migration `0014`, with the same no-update/no-delete triggers as
`actions_audit`): a retired key stays, because the receipts it signed must verify
forever.

**Checked at enable time, not install time.** `cryptography` is a `[signed]` extra — a
library-only user who never signs should not carry it. The failure that matters is a
deployment that believes it signs and does not, and a hard install dependency does
nothing about that, because belief comes from config. So **signing configured plus
library missing means the process refuses to start**, asserted as a stated invariant.

`alg` records **`ed25519` (RFC 8032) and not the library**: Ed25519's output is
deterministic, so a library version in per-row evidence would assert a dependence that
does not exist. The library and its pinned version are recorded once at the deployment
layer — semantics in the receipt, process provenance in the register.

### Added — `ND-009`: PEP-driven resumption via `approval_ref`

An enforcement point can present a reference to an approval a human already granted.
Resumption is a **new** decide with a **new** `request_id` carrying the ref, and the
binding is **action-equivalence**, not `request_id` — a PEP presenting it on a different
request is doing the required thing.

**Every failure mode behaves identically and differs only in evidence.** Expired,
consumed, forged, wrong-action, not-yet-approved: all of them resolve to *not
authorised*, the action re-evaluates on its own merits, and a Tier-3 action simply
proposes again. A bad ref never grants — and never errors, because an error path would
tell a prober whether the ref existed. The forensic difference lives in
`approval_ref_status`, the seven-value evidence field, and **not one reason code was
added**.

**Action-equivalence is identity up to spelling:** same `action_type`, and
params equal under the canonical rendering. Key order and `250.00` versus `250` are
spelling; `250` versus `900` is not. The human saw params, so an approval for €250
cannot be spent on €900 — which effect-set equality alone would have allowed, since
both share a `money.egress` label.

**Single-use survives a race.** Consumption is the *first* write and its `rowcount` is
the gate, inside the `BEGIN IMMEDIATE` the decision already holds. Two simultaneous
resumptions yield exactly one execution, and the loser proposes: **a lost race never
denies and never errors; it just does not grant.**

**The kill switch still wins** after a valid ref, asserted as an invariant rather than
left to emerge from check ordering — and the evidence records *both* facts, `honored`
alongside the `kill_switch` denial, rather than blaming the approval.

`principal_mismatch` is **reserved and never emitted**, held by a test exactly as
`sender_mismatch` is. onedoor has no authenticated per-caller identity — `session_id`
arrives in the same untrusted body as the ref — and scoping to it would be a control
that does not control anything. The value ships so the vocabulary is complete in one
increment; it starts being emitted when `ND-004`/`ND-005` provide an identity.

**Found while building it:** `Decimal("250")` serialises to the JSON integer `250`, and
`json.loads(..., parse_float=Decimal)` returns an **`int`** — `parse_float` never sees
an integer. So the stored side of an approval carried `int` where the presented side
carried `Decimal`, and equivalence reported `action_mismatch` for **every whole
amount**. Safe (no grant) but wrong. Numbers now render through `canon_decimal`, and
are **tagged** so a numeric `250` cannot collide with the string `"250"` — the vendored
artifact's rule 4 names that trap, and here it would be permissive in the worst way:
the bounds gate that refuses a string amount never runs once a ref has granted.

### Changed — the row preimage is now versioned: `onedoor/row-preimage/2`

`approval_ref_status` is **hashed**, because it records *why* an approval did or did not
authorise an action — flipping `expired` to `honored` is exactly the edit a chain exists
to catch. Hashing a new column is a new preimage version, so `/2`.

Migration `0013` also adds **`preimage_version`**, a per-row hint **excluded** from the
hash and self-authenticating: the authority is the magic string inside the preimage, so
a row whose hint disagrees with how it was sealed fails verification under the version
it names. A lying hint produces detection, not confusion.

**This ends the one-shot window.** `prev_hash` links are unaffected by a version change
— each row hashes the previous row's `row_hash`, whatever produced it — so a ledger
whose rows transition `/2 → /3` re-derives end to end, and future columns get future
versions **on live chains**. Before the hint, a new hashed column was possible only
while chaining was off everywhere and impossible for anyone who had switched it on,
because the table forbids `UPDATE` and sealed rows can never be re-hashed. `/2` was the
last bump that needed that window, and the boundary case is verified by a test.

`sig`/`key_id`/`alg` stay excluded (a signature attests the row hash and cannot precede
it) and `anchor_ref` stays excluded (anchoring happens after re-verification, and an edited
anchor fails the Merkle proof — the right detector for it). `ND-050` was deliberately
**not** pre-folded: guessing its row shape to save a bump would be designing a ticket in
a hurry inside another one.

### Added — `ND-010`: a permit outlives the process that issued it

`service/app.py` kept pending intents in a dict and its own docstring promised `0.4`
would rebuild them from the `exec_intent` row instead. Until now a restart between
decide and report stranded every in-flight permit: the reservation stayed held, the
deadline ran, and the reclaimer eventually voided budget for an action that may well
have happened. `state.pending` is now a **query against the ledger**, and `/v1/report`
looks the intent up rather than popping memory.

Reconstructed permits are **the same durable rows** — no new evidence identity, no
budget re-reservation — asserted by counting audit rows and cap counters across a
simulated restart rather than by trusting the code path.

**A rebuilt permit is its own type, and that is the design.** `rationale`, `cost_eur`
and `session_id` are stored nowhere in `actions_audit`, so reconstructing an
`ActionRequest` would mean passing `cost_eur=Decimal(0)` — **a default that looks like
a fact**, which any later reader would take at face value. `RebuiltIntent` has no such
field, so the mistake is unavailable rather than avoided, and it carries provenance
references to the rows it derives from.

**A wrong label on a receipt, caught before it shipped.** `report_result` hands the
request to `audit.append`, which calls `frozen_params`: that returns `params_raw`
verbatim, or **re-serialises when `params_raw` is None** — and only a live ingress sets
`params_raw`. A post-restart result row would therefore have stamped
`params_provenance = "serialized"` on bytes that arrived `received`. Not a crash and
not a test failure: a quiet falsehood in the evidence, written at the moment the system
is least observed. A rebuilt permit now carries the intent row's frozen bytes and its
provenance, exactly as `append_expiry` has always done for reclamation rows.

**A rebuilt row's `created_at` is its own write time, never backdated.** The ledger
records when it *learned* a thing; a rebuilt row carrying the original's timestamp
would be the ledger testifying to a moment it did not witness. `RebuiltIntent` names
the other one `requested_at` and has no `created_at` at all, so a caller cannot reach
for the wrong one.

**Four outcomes at recovery time**, and the middle two are why it is a type rather than
an `Optional`: `rebuilt`; `absent` (never permitted, or already reported — the ordinary
answer); `unverifiable` (the evidence disagrees with itself — `cap_reservations` has no
foreign key to `actions_audit`, so a held reservation naming a missing intent is
reachable); `failed` (stored and unreadable). `/v1/report` maps them to distinct HTTP
statuses: an absent intent is a client asking about nothing pending (404), while an
unverifiable one is the store disagreeing with itself and is nobody's client error
(500). Collapsing them would report a damaged ledger as a bad request.

### Added — `ND-001`: hash-chained audit entries

Each audit row now hashes its own contents plus its predecessor's hash, so a deletion
or an in-place edit breaks the chain and a walker localises the break to the row that
moved. **Off until switched on** — `chain.enable()` is a deliberate, once-only,
recorded act, and an upgrade alone changes nothing.

**The preimage is the ticket, and it is frozen.** `docs/row-preimage.md` defines the
exact bytes `row_hash` covers, written so an implementer with no access to the source
can reproduce every digest from that text alone. `tests/guardrail/test_row_preimage.py`
holds **a second implementation built from the document rather than from the code** —
an implementation that agrees with itself has proved nothing — plus the four golden
vectors: the shift collision, absent-versus-empty, a value containing
the framing's own header bytes, and a one-byte perturbation.

- **Absent is a type tag, never a zero-length string.** Every field enters as an
  `ABSENT` tag with no payload, or `PRESENT` + an 8-byte big-endian length + the bytes.
  NULL and `""` differ in their **first byte**. `budget_json` NULL means *no budget was
  owed* and `""` would mean *a budget was produced and it was empty*; this programme
  treats those as different facts, and this is where an adversary would look for the
  collapse.
- **The vendored artifact carries no length-prefix dialect**, checked rather than
  assumed — no `struct`, no `to_bytes`, no packing anywhere in it. So the encoding is
  written down in full instead, built on the one byte-level discipline the
  artifact does ratify: RFC 6962's domain-separation tags.
- **A column is hashed or deliberately excluded, never neither.** A test asserts every
  column of `actions_audit` appears in the field order or in the exclusion table with
  its reason, so a future migration fails until someone classifies the new column. A
  column that silently fell outside the hash would be a field an attacker could edit
  without breaking the chain, and it would look complete in review.

**Group commit is kept, not refused** (N2). The chain is stitched inside `flush`
before the `executemany`. Refusing it would have made a performance feature and an
integrity feature mutually exclusive, and every deployer wanting both would quietly
disable the one that is harder to notice missing. **Measured consequence, stated
because the decomposition first claimed otherwise:** buffering defers result rows, so
the ledger's *row order* differs between the two paths and their chains differ with
it. That is what group commit is. The invariant that holds — and the one the decision
needs — is that **the preimage does not depend on which path wrote the row**.

**Verification reports four outcomes and never averages them.** A log with an
unchained prefix and an intact chain after genesis is not "verified" and not "failed";
it is both, stated per region. Rows before genesis are `absent` — they cannot be
hashed retroactively because the table forbids `UPDATE`, and that is history rather
than damage. A chain that is partly written is `unverifiable`. A row whose contents no
longer hash to its record is `failed`, localised to itself rather than poisoning every
row after it.

**The viewer did not change.** `ND-051` rendered the chain block's absent state naming
this ticket; `ND-001` fills the columns, `_check_chain` flips from `absent` to
`verified`, and the page renders real digests with **not one line of `page.py`
edited** — asserted as a test. That is what "one verification, and the viewer does not
own it" was for.

**Upgrading:** migration `0012` adds a `UNIQUE` index on `seq` so the database refuses
a duplicate chain ordinal rather than leaving it to the walker. Index only — the chain
*columns* have existed since `0007`. Existing rows are untouched and stay unchained.

### Added — `ND-051`: the receipt viewer

`python -m onedoor.viewer --store <path> --out <page.html>` reads an audit store and
emits **one static, read-only HTML page**: the decision receipt as the hero object,
with the checks that back it, and the tail of verdicts in the order the ledger took
them. No backend, no network at view time, no dashboard — the design spec's scope
fence is enforced by a test rather than by intention.

**One verification, and the viewer does not own it.** The checks live in
`onedoor.guardrail.receipt` and the page renders their output. The rule is structural
and tested: the renderer imports no hashing module, reaches into the engine only for
the verifier, and cannot construct a status from a string. Two implementations of "is
this sound?" eventually disagree, and the one the user sees would be the wrong one.

**Four outcomes in a user interface** — `verified`, `absent`, `unverifiable`, `failed`
— and the distinction is the product rather than a technicality:

- **`absent`** is *not yet in operation*. Hash-chained entries (`ND-001`) have not run,
  so `row_hash`, `prev_hash` and `seq` are NULL, and the chain block **says so, naming
  the ticket**. The reference mockup shows a digest there. Rendering one from a NULL
  column would have been the easiest thing in the world to do and would have been
  fabrication. The wording is deliberate: *not yet in operation*, never *not yet
  produced*, so absent-by-schedule is never readable as broken.
- **`unverifiable`** is *produced and then lost* — a policy snapshot row that is gone, a
  chain that is half written. It renders **as loudly as an outright failure**, because a
  check that could not run is not a check that passed.
- If verification is not sound, the page shows the **failure state and none of the
  receipt's values**. Not the values behind a warning: a reader copies the number and
  leaves the caveat behind.

Both mandatory tests are **sabotage-verified in CI**, and the assertion is exact rather
than "something failed": render-as-if-verified fails the failure-state property **and
no other**; a fabricated digest fails the no-self-vouching property **and no other**. A third
sabotage was added unasked, because it is the likelier real mistake — nobody fabricates
a digest on purpose, but somebody will format `10` as `10.00` to make a column line up,
and under E8 those are the same value and different evidence.

Design tokens are vendored **byte-identical** from the spec's own code fence and
digest-pinned; a revised spec raises rather than silently rendering last week's
palette. Every colour on the page is a token, checked; no verdict rule may use the
brand accent.

`--demo-store` builds a **labelled** sample store by running the real engine, never by
writing audit rows by hand, and **the label travels in the store rather than on the
command line** — a flag is forgotten, a row in the artifact is not.

## 0.4.1 — 2026-08-22

**Additive. Nothing existing changes meaning.** New opt-in policy vocabulary and two
forward-only migrations; every rule you have deployed matches exactly what it matched
under `0.4.0`, which is asserted rather than intended (see the compatibility corpus
below). No wire-observable change: no new reason codes, no changed verdict shapes, no
signature changes. A `-00` enforcement point is unaffected.

**Upgrading:** run the engine once to apply migrations `0010`–`0011`. Nothing else.

### Added — `ND-040`: URL-valued parameters are matched as URLs

A `param_effects` rule may now declare a `url:` block instead of a `pattern:`, and
matching happens against the **canonicalized target** rather than the parameter's
string form. Opt-in: a rule without a `url:` block matches exactly what it matched
before, and `tests/guardrail/test_param_effects_compat.py` asserts that against every
pattern shipped in this repository plus generated inputs — no deployed policy changes
meaning because the engine was upgraded.

```yaml
param_effects:
  - param: url
    add_effects: [money.egress]
    url:
      hosts: [bank.example.com]      # canonicalized on both sides
      include_subdomains: false      # explicit, never implied
      cidrs: [203.0.113.0/24]        # for IP-literal targets
      schemes: [https]
      opaque: {builtin: true}        # hosts whose target cannot be known
```

**Correcting the mechanism sentence in the `0.4.0` disclosure.** That entry said the
three URL-shaped evasions would be closed by canonicalizing first. Building it showed
that is true of **one** of them. The promise stands and is kept; the description of
how was wrong, and a disclosure that keeps a wrong mechanism to avoid an edit is not
a disclosure register working:

| Evasive case | What actually closes it |
|---|---|
| `https://bank%2Eexample%2Ecom/transfer` | **Canonicalization.** `%2E` decodes to `.`; this is the canonicalization case proper. |
| `https://203.0.113.7/transfer` | **CIDR matching, and a deployer who declares the network.** A hostname pattern cannot express an address at all. The mechanism makes the case expressible; it does not supply the knowledge. |
| `https://t.co/x9k2` | **Not canonicalization at all.** The host really *is* `t.co`; the bank is behind a redirect, and following it is a network call the PDP's offline model forbids. Closed by a **declared class of opaque hosts** — a shipped, versioned starter list plus the deployer's own, matched by exact host after canonicalization, treated as *possibly the declared target* because it might be. |

**The semantics in one sentence:** *a host in the declared redirector class is never
auto-executed; a human approves it, or policy denies it.* An action whose consequences
cannot be **verified** must not be auto-executed — that is not the same as saying it
can never happen. A redirector's true destination is unknowable without the network
call determinism forbids, and the honest governance answer to *unknowable* is "a human
decides", not "nobody decides".

This is an **invariant, not tier arithmetic**. It holds whatever the action's tier is
and whether or not the effect you attached declares a floor. Stating it that way is
not pedantry: relying on the effect floor alone left a real hole, found by probing this
exact condition before release. A policy could declare `opaque` and point at an effect
with `min_tier: null`, and a declared redirector would then auto-execute silently — the
deployer asked for the protection, the engine took the declaration, and nothing
escalated. The mechanism was one YAML line away from being decorative. It never shipped
that way.

**Measured on the instrument that disclosed the gap.**
`experiments/aliasing_benchmark.py` gains an **L3** layer beside L2 — L2 is left
exactly as it was, because a fix that edits the baseline it is measured against has
destroyed its own evidence:

```
layer    named  generic✓  evasive  innocent-ok   note
L2     5/5     4/4       0/4      3/3           + deterministic param rules
L3     5/5     4/4       3/4      3/3           + URL-typed rules (ND-040)
```

`tests/guardrail/test_aliasing_acceptance.py` asserts every number in that table in
CI, **including the one that did not move**: the base64 shell case (`ND-048`) is
asserted *still failing*, so this fix cannot be read as closing more than it does.
`innocent-ok` staying 3/3 is the over-blocking guard — governance that fires on
innocents is a defect, and the opaque-host class is exactly what could have broken it.

- **A target that cannot be interpreted is denied, not guessed.** A parse differential
  becomes a denial rather than a bypass — the governing sentence is `scopegate`'s
  (Apache-2.0, D. Mellafe Zuvic), cited rather than reinvented: *a scope gate must
  interpret a target at least as strictly as the networking stack that will later
  connect to it.* The reason code is the **existing** `malformed`; no new wire
  vocabulary. The audit row records `malformed_kind='url_canonicalization'` and the
  `canon_schema` that produced the verdict, so an operator can tell a broken client
  from someone probing the effect matcher, and so a verdict that changes after an
  upgrade is attributable to the canonicalizer rather than to the rules.
- **No new runtime dependency.** The canonicalization is part of the instrument, so a
  canonicalization that changes under a library upgrade would be an instrument change
  wearing a patch release. The standard library's IDNA codec maps the Cyrillic
  homograph to `xn--ank-9cd.example.com` — visibly not `bank.example.com` — which is
  the whole security property: **non-collision and determinism, not IDNA2008
  completeness**. IPv4 shorthand (`0x7f.1`, `2130706433`, `127.1`) is parsed in-module
  rather than by `socket.inet_aton`, whose acceptance of those forms is
  platform-dependent.
- **Upgrading:** run the engine once to apply migrations `0010`–`0011`, which add
  `malformed_kind`, `canon_schema` and `opaque_class` to `actions_audit`. Forward-only,
  all NULL on existing rows, and NULL means "this verdict did not depend on a
  canonicalization or an opaque declaration" — which for a pre-`ND-040` row is simply
  true.

### Known gaps this does NOT close

- **An undeclared shortener is not caught.** The opaque class is a starter list, not a
  census: new redirectors appear constantly, anyone can run one on their own domain,
  and a caller can use one this list has never heard of. The mechanism raises the cost
  of that evasion and names the ones worth naming; `opaque.extra` exists because a
  deployer knows their own environment's link-wrappers better than we do.
- **The IP-literal case needs a declared network.** A deployer who does not know their
  target's address range cannot write the CIDR that catches it.
- **`ND-048` is untouched.** `bash -c "$(echo <base64> | base64 -d)"` carries no
  matchable literal; the governed effect is real and no deterministic parameter rule
  reaches it. Ticketed as `ND-048` so it cannot age out of the disclosure, with **no
  fix scheduled** — and now asserted as still-failing in the test suite, so the gap
  cannot close by accident either.
- **The stdlib implements IDNA2003**, which differs from IDNA2008 on a handful of
  characters (`ß`, final sigma, a few others). A difference produces a **non-match,
  never a false match**, so the failure direction is safe — but a policy written
  against an IDN host in that set would not match a request spelling it the other way.
- **An envelope-validation `malformed` denial writes no audit row** (`ND-050`). A
  request whose envelope fails validation is denied before a policy or a request
  object exists, so there is nothing to append against and the returned result carries
  no `audit_id`. **Present in `≤0.4.0`; found while building `ND-040` and not caused by
  it.** The action does not happen and the caller is told, so nothing is mis-permitted
  — but "the audit log is append-only: decisions, results, denials, dry-runs and
  kill-switch blocks" is a claim this project makes, and one class of denial is outside
  it. Note the asymmetry this release creates and did not cause: a malformed **URL**
  now writes a row naming `malformed_kind`, a malformed **envelope** writes none.
  Ticketed, not fixed here — appending needs a row shape for a request that failed to
  parse, which is a design question rather than a one-liner.

## 0.4.0 — 2026-08-22

**One breaking increment: breaking for archives and readers, not for PEP enforcement.**
A `-00` enforcement point still denies correctly against this release — a PEP's
behaviour is fixed by the verdict, never by the reason string. What changes is what
the audit says, what the decide response carries, and the signature of
`report_result`.

**Upgrading:** run the engine once to apply migrations `0007`–`0009`; they are
forward-only and add columns to `actions_audit` and `policy_versions`. Then, in order
of how likely it is to touch you:

1. `report_result(..., ok: bool)` is now `report_result(..., outcome: Outcome)`, and
   `POST /v1/report` takes `"outcome"` instead of `"ok"`.
2. Reason codes `cap_daily_rate` / `cap_eur_day` / `cap_eur_month` are gone; match on
   `cap_rate` / `cap_value` and read the window from the new `budget` object.
3. Your policy content-hash changes once even if your rules did not — see below.

### Changed — BREAKING for archives and readers, not for enforcement

- **Reason codes are unit-neutral (`aadp/0.2`).** `cap_daily_rate` → **`cap_rate`**;
  `cap_eur_day` **and** `cap_eur_month` → **`cap_value`**, with the window and unit
  moving into `ND-003`'s `budget` object rather than the code. `sender_mismatch` is
  **reserved and never emitted** until `ND-005` wires the check it reports on. Clean
  break, **no dual emission** — safe because reason codes are *audit* vocabulary: a
  PEP's behaviour is fixed by the verdict, never by the reason string, so an older PEP
  that has never heard of `cap_value` still denies correctly. **If you match on reason
  strings in dashboards or alerts, they change here.**
- **Received params are stored verbatim; generated structures are canonicalised.**
  The `parse → json.dumps(default=str)` round trip is gone. When an enforcement point
  sends bytes — over HTTP or the MCP proxy — the audit row stores *those* bytes:
  `250.00` stays `250.00`, because the record must show what was transmitted, not
  what this PDP would have written. The in-process binding is handed objects and has
  no sender's bytes, so it serialises once, canonically, at ingress. **Which of the
  two produced a row is recorded** (`params_provenance`: `received` | `serialized`,
  migration `0009`) rather than inferred — a `received` row can be re-derived against
  what the caller sent, a `serialized` one only against what this PDP produces, and
  letting the second pass for the first is the thing the column prevents. **NULL means
  unknown**: rows written before `0.4.0` were neither verbatim nor canonical, and
  inferring either for them would be inventing evidence. There is deliberately no
  `received_digest` column — the bytes are stored, so the digest is derivable.
- **`report_result` takes a four-value `outcome`, not `ok: bool` — BREAKING for
  enforcement points.** `success | failure | timeout | not_attempted`, and
  `/v1/report` accepts the wire `outcome` field (already normative in `-00`, so this
  is conformance catch-up rather than a wire break). **Settlement now depends on the
  outcome:** `success`, `failure` and `timeout` settle the budget reservation;
  **`not_attempted` releases it, as an audited event.** Settle on doubt — a timeout
  is not evidence the action did not happen, so only a positive assertion of
  non-occurrence frees budget. **This closes a live conformance defect** (A4b): before
  `0.4.0`, `not_attempted` and `timeout` both collapsed into `failed` and the
  reservation settled before anything examined the outcome, so a PEP that correctly
  refused to act still had its tenant charged for an action that never occurred.
  `connector_ok` is now NULL rather than false for `not_attempted`, because recording
  false asserts an attempt that did not happen. The in-process executor reports
  `not_attempted` when no connector is registered — that path was charging budget for
  a dispatch that found nothing to call.
  **If you call `report_result` or `POST /v1/report`, this is the change to make.**
- **Cap denials carry a machine-readable `budget` object.** Present **iff** the
  verdict is a denial with reason `cap_value` or `cap_rate`, on the decide response
  **and persisted** to `budget_json`. Seven required fields: `dimension`
  (`value`|`rate`), `unit` (ISO 4217 for value, a token like `calls` for rate),
  `window`, `limit`, `consumed`, `remaining`, `window_resets_at`. Currency lives in
  `unit`, never in a field name. **This is what makes the unit-neutral codes safe:**
  `cap_value` collapses the old `cap_eur_day`/`cap_eur_month`, so without it an
  evidence reader could no longer tell a day breach from a month one. Numerics are
  canonical decimal strings; `window_resets_at` is RFC3339 UTC derived from the same
  timezone the counters are keyed in.
- **Every audit row is stamped `aadp/0.2`.** A row with **no** stamp MUST be read
  under `aadp/0.1` — that absence is a fact about when the row was written, not a
  value to infer. Existing rows keep the codes they were written with; history is not
  rewritten.
- **The policy snapshot records which canonicalisation produced its hash**
  (`snapshot_schema`, migration `0008`). The content-hash changes on upgrade for
  unchanged rules, and this is what makes that diff *attributable* — "renderer
  changed, rules did not" versus "rules changed" — from the record rather than from
  memory of when you upgraded. Absent means schema 1.
- **Numeric policy bounds and parameters are `Decimal`, never IEEE doubles.** Policy
  YAML numbers load as `Decimal`, JSON ingress parses with `parse_float=Decimal`, and
  bounds, cost resolution and settlement all carry the exact value through. **Two
  visible consequences:** denial messages no longer show float artefacts (`above max
  23`, not `above max 23.0`), and **the policy content-hash changes on upgrade even if
  your rules did not** — `bounds_json` and `caps_json` now record decimals in canonical
  shortest-exact form (`100`, `100.00` and `1E+2` all record as `100` and hash
  identically), so an unchanged policy set gets a new `version_hash` once. Existing
  audit rows keep the hash they were stamped with.
- **Migration `0007`** adds the `0.4.0` row format to `actions_audit`: `protocol`,
  `budget_json`, `outcome`, and the whole receipt envelope. Everything past the first
  three lands **dark** — declared and governed, filled by later increments — so a
  table that cannot be updated is migrated once rather than three times.

### Defects present in `0.3.6` and earlier, closed by this release

Found by the `0.4.0` code survey rather than by incident, and named here because the
known-gaps register applies to bugs found *after* a release exactly as it applies to
gaps known at one.

- **Numeric parameters are compared as IEEE doubles, and a bound can admit a value
  that exceeds it.** `json.loads` runs with no `parse_float`, so a numeric parameter
  becomes a double before any check sees it; a wire amount carrying more precision
  than a double holds is rounded onto the bound and allowed. Demonstrated: policy max
  `500.10`, wire amount `500.1000000000000000001`, verdict **allowed**. The admitted
  excess is about half an ulp of the bound — ~5e-14 at `500.10`, but ~10 at a bound of
  `1e17`, so it is negligible at money scale and material for large-magnitude bounds.
  The symmetric case (a compliant value falsely denied) also exists and fails closed.
  **Mitigation for `0.3.6` deployments: send money amounts as JSON *strings*** —
  `"500.10"` is exact end to end, because cost resolution accepts strings. Closed in
  `0.4.0` by parsing with `parse_float=Decimal` at every ingress and typing numeric
  bounds as `Decimal`.
- **Policy YAML numbers are loaded as floats** (`yaml.safe_load`), which is how the
  bounds above became doubles. Closed by the same change.
- **Money is stored through `str(Decimal)`**, so equal amounts persist as different
  text (`2.50`, `5.00`, `7.500`, `10.000` for four €2.50 spends). **Assessed and
  benign for enforcement**: the money is in no key or index, is never compared as text
  in SQL, and the round trip is value-preserving — 4000/4000 generated values, zero
  comparison flips in 40,000 comparisons, accumulation exact. It makes the audit's
  text untidy and would break a digest computed over that column, which is why it is
  fixed rather than left.

## 0.3.6 — 2026-08-21

Hygiene and one real conformance fix. No wire-format change; no behaviour change
for existing policies.

### The reference implementation stops publishing a contract violation (ND-021)

`examples/litellm_guardrail.py` called `report_result(ok=True)` from
`async_pre_call_hook` — **asserting an action had succeeded before the gateway had
done anything.** That is a violation of the two-phase contract this project exists
to define, shipped as a documented example and cited in the draft's Implementation
Status as "not conformant as written".

Decide and report are now split across hooks: the pre-call hook decides and holds
the permit, reporting nothing; `async_post_call_success_hook` and
`async_post_call_failure_hook` report the real outcome. Correlation is
`data["litellm_call_id"]`; when it is absent the adapter refuses *before* deciding,
so no permit is issued that it could not report on. The pending-intent map is in
process memory — a documented limitation, mirroring `ND-010` in the decision
service, with reservation reclamation as the backstop.

Ten new tests, including the regression that fails against the old behaviour.

### Also in this release

- **`ND-024`** — the vestigial `intake_policy`, `preferences` and `sessions` tables
  (inherited from a pre-onedoor product) are dropped by migration `0006`.
  `push_subscriptions` is kept and now says in a comment that it is reserved for
  web-push delivery, so nobody mistakes it for dead schema.
- **`ND-025`** — CI actually enforces the gates. `ruff`, `ruff format`, `mypy
  --strict` and `pytest` run on a 3.12/3.13 matrix; `ruff` is **pinned**, because an
  unpinned linter makes CI non-deterministic. All four now pass; none of them did
  before.
- `ROADMAP.md` is a pointer to the live documents rather than a
  stale feature list. Eleven work items that lived only in it were migrated into
  the project's own privately-kept backlog rather than deleted.
- **Packaging:** a `[litellm]` extra. The LiteLLM example imported a package no
  extra installed, so anyone following the docs hit `ModuleNotFoundError`.
- **Repository integrity:** `.gitattributes` forces LF and freezes the vendored,
  digest-pinned reference artifact byte-for-byte. Windows' `core.autocrlf` default
  silently rewrote those bytes, which made every pinned manifest fail verification
  in a way that reads as *evidence tampering* rather than as an encoding bug.
- **`README`** no longer advertises a stale test count; the CI badge carries it.

### Fixed

- `pytest` and `python -m pytest` no longer disagree. 19 test modules import
  `tests.conftest`, which needs the repository root on `sys.path`; `python -m`
  supplies it implicitly and the bare `pytest` that CI runs does not. The suite
  passed locally and could not even be collected in CI.

### Known gaps, stated rather than implied

- No obligation machinery at all (`CONFORMANCE.md` N6 / `ND-038`). A conformant
  PDP obligation attached to a permit would be silently ignored by onedoor's own
  enforcement points.
- `report_result` has no outcome parameter, so `not_attempted` and `timeout`
  collapse into `failed` (`CONFORMANCE.md` A4b / `ND-039`). A reservation is
  settled before the outcome is examined, which charges budget for an action that
  may never have occurred. Fixed in `0.4.0`.
- Transport security (A1), sender-constrained permits (A2) and hash-chained audit
  entries (P1) are not implemented.
- **URL-valued parameters are matched as strings, and known evasions defeat that**
  (`ND-040`). `param_effects` full-matches a regex against a parameter's string form,
  so a pattern like `https://(pay|bank)\.example\.com/.*` does not survive contact
  with an adversarial URL. **Measured, not suspected:**
  `experiments/aliasing_benchmark.py` scores **0/4 on its evasive set at every layer**,
  including the layer with deterministic parameter rules. The four cases are a
  redirector/shortener (`https://t.co/...`), an **IP literal**, a **percent-encoded
  host** (`bank%2Eexample%2Ecom`), and a **base64-obfuscated shell command**.
  **Three of those four are URL-shaped and are what `ND-040` addresses** — canonicalize
  first (scheme normalization, IDNA, host lowercasing, explicit subdomain semantics,
  CIDR awareness) and deny on canonicalization failure, so a parse differential is a
  denial rather than a bypass. Scheduled for `0.4.x`, immediately after `0.4.0`.
  Reasoned from the matcher's design rather than individually measured, the same
  string-matching weakness also covers IDN homographs, a `user@host` prefix, a
  trailing-dot host and case variation.
- **The fourth evasive case is a separate gap that `ND-040` does not close.**
  Indirect or obfuscated command construction (`bash -c "$(echo <base64> | base64 -d)"`)
  is not a URL-canonicalization problem, and no deterministic parameter rule catches
  it; the benchmark says so in its own output. Nothing in this release addresses it.
- **What follows for a deployer, plainly:** do not rely on `param_effects` patterns as
  a network scope control against an adversarial input. Use them to label effects of
  cooperative inputs, and put a fail-closed egress control in front of anything that
  matters. Known evasions are published here rather than left to be discovered.

## Earlier releases

Reconstructed from git tags; these predate this file.

| Version | Tag subject |
|---|---|
| 0.3.5 | integrations: onedoor as LangChain agent middleware |
| 0.3.4 | guardrail: reservation reclamation (AADP §6) |
| 0.3.3 | F7 — every euro cap was inert unless the caller set `cost_eur` by hand |
| 0.3.2 | onedoor did not work on Windows |
| 0.3.1 | release the packaging fix |
