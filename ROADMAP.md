# Roadmap

**The goal:** a governed-actuation engine that plugs into any solution — AI
gateways, agent frameworks, enterprise systems — as either an embedded library
or a self-hosted decision service, with the enterprise features expected of
infrastructure: authentication and authorization, auditability, observability,
and a scalable persistence layer. Self-hosted, open source, Apache-2.0.

**The strategy:** the moat is semantics, not surface area. The decision engine
(tiers, default-deny, reversibility-as-precondition, ordered checks) changes
rarely and carefully; enforcement surfaces and integrations grow demand-driven
— ideally contributed by the people who need them. onedoor composes with
gateways and content-safety tools; it does not compete with them.

## Where the plan actually lives

This file used to carry a release-by-release feature list. It went stale, because
the live plan moved into two working documents that are updated with every change:

| Document | Answers |
|---|---|
| **[CHANGELOG.md](CHANGELOG.md)** | What shipped, release by release, and each release's own known gaps. |
| **[CONFORMANCE.md](CONFORMANCE.md)** | What conforms to [AADP](https://datatracker.ietf.org/doc/draft-saha-aadp/) today: requirement by requirement, with the test that holds each one in place, and every gap named. |

Nothing is marked done in either without a passing test. Read those for anything
version-specific; this page deliberately carries only what does not go stale.

onedoor is the reference implementation of the AADP Internet-Draft, so
`CONFORMANCE.md` is the honest answer to "what does it actually do yet" — including
the parts that do not work. Start there.

## Non-goals

- **Not a gateway.** onedoor decides; gateways route. Compose, don't compete.
- **Not a content-safety filter.** Prompt-injection and toxicity screening
  belong to the tools built for them; onedoor governs *actions*.
- **Not an agent framework.** Bring your own agent; onedoor is the door.
- **Never clever storage.** SQLite stays the default; Postgres is an option,
  not a replacement.

## Research track (RFC, unscheduled): session-aware trust

An authorizer that remembers what an agent has done *this session* and degrades
autonomy accordingly — three denials in ten minutes should mean something; a burst
of novel action types should mean more. Open questions: which signals, what decay,
and how to keep it deterministic and auditable rather than a reputation vibe.
Design discussion happens in the issue tracker before any code. Strong disagreement
welcome; that is what RFCs are for.

## Planned for 0.16: classifying the real call, not the agent's description of it

The README's own [Limitations and non-claims](README.md#what-onedoor-does-not-cover)
section already states this plainly: onedoor decides on an action as it is
described to it, not as it actually is. A read-only investigation into an
external review raising exactly this found that the pieces already exist
on both sides of the gap — the MCP proxy already classifies `action_type`
and bounds from the real tool name and arguments, and `permit/recipient.py`
already binds a permit to a real `content_digest`, but only for policies
that opt into bound permits. The project's own ruling: this becomes a
headline release's work, alongside removing the deprecated Studio launcher
(design note 014 first set that for 0.15; both moved to 0.16, the launcher
together with the dogfooding walkthrough's move to `onedoor ui`) — classify
from the real call, refuse a mismatch
at the executor, and a red-team test suite demonstrating a lying
description still gets stopped. No design note yet.

## Next after 0.15: cloud-hosted deployment (Azure, AWS)

The planned headline for the release after 0.15 — no design note yet; it
follows 0.15's own. Recorded here, not as a dated feature, because what
it actually needs does not change between now and whenever that design
note is written.

**Known prerequisites**, none built yet:

- A non-loopback mode with TLS and sign-in — likely Entra ID / OIDC, with
  `Secure` turned on for the session cookie (design note 014, section 3
  already states this exact transition: `Secure` is off specifically
  *because* 0.14 is loopback-only, and turns on "if a later, non-loopback
  TLS mode is ever built, not before" — that door is already held open,
  not closed).
- Shared storage for multiple replicas (Postgres), or a clearly
  documented single-instance mode where that is not needed. SQLite
  staying the default is already a stated non-goal reversal risk this
  file names above ("Postgres is an option, not a replacement") — this
  is where that option would actually get exercised.
- Secrets read from Key Vault / Secrets Manager, not just environment
  variables set by hand.
- Deployment templates and runbooks, with a CI install check that
  actually reaches the running service over the network, not just a
  local `pytest` pass.

**Carried over from onetrace-console 1.1's own deploy lessons**, so they
are not relearned here: a loopback-only container image is the wrong
default for a cloud target; a first-run key step needs its own clear
story once there is no terminal to print a setup code to; readiness
checks must not silently wait on a manual step nobody is told about; AWS
ECS Exec stays off by default.

**Whether 0.14/0.15 choices close any of these doors, checked directly
against what has actually shipped so far:** nothing found that closes a
door outright, but one real prerequisite gap is worth naming now rather
than at design time: `onedoor/ui/sessions.py`'s `SessionStore` is
in-memory and per-process, with no shared backing at all. That is
correct and sufficient for 0.14's single-instance, loopback-only scope,
but it is the one piece of 0.14's own sign-in work that a multi-replica
deployment cannot use as-is — a session minted on one replica would not
be visible to another behind a load balancer, short of sticky routing. Not
a closed door (nothing about the design *requires* in-memory storage; the
`SessionStore` interface itself does not leak that choice to its
callers), but a known, named gap the 0.16 design note needs to plan for
explicitly: either a shared session backing (the same Postgres option
already needed for other reasons) or a stated single-instance limitation
for the signed-in UX specifically, distinct from the decision service's
own scaling story.

## v1.0 criterion

v1.0 is declared when the decision semantics have survived contact with three
real deployments **unchanged** — not when a feature list completes. Stability
is earned, then versioned.
