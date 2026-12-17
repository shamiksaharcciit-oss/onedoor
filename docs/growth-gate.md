# The growth gate

New in 0.15. A workflow that grows (adds, promotes, removes or re-qualifies its own components) can ask onedoor whether each growth step is allowed. onedoor writes the answer into a record in growth-event format 0.2.0. Anyone holding the record can replay it and re-derive every decision.

onedoor's checker for that format was written from the format's text alone, by AI agents in this programme, and it passes the format's 46 conformance fixtures. No outside party has audited or reviewed onedoor.

## What the gate decides

A request goes to `POST /v1/growth/{workflow}/decide`. It names a rule (`R-grow`, `R-promote`, `R-remove`, `R-requalify`) and what it would change. onedoor fills in everything the checks judge, runs the format's checks in order, and answers with one of:

| Answer | Meaning |
|---|---|
| `permitted` | The event is written. A spawn also carries `node_id`, `edge_id` and, once only, the new node's key. |
| `denied` | The event is written, with the format's refusal code. |
| `waiting` | The rule is at `confirm`; the request is with a person, through the console. |
| `waiting_for_console` | Written, but the console's copy of the record does not hold it yet. |
| `proposed` | The rule is at `observe` or `shadow`; nothing changed. |
| `closed` | The person said no, or the request was withdrawn or never written. `console_state` says which. |

A permit is only reported as acting once the console's checked copy holds it. A permitted promote is followed, in the same transaction, by the route from the root that puts the node live; its answer carries both events as `events`.

A request onedoor refuses before any check writes nothing:

| Status | `reason` | When |
|---|---|---|
| 400 | `bad_request` | A malformed body. Also a request at `confirm` tier without `payload.request`, `payload.request_grounds` and a non-empty `payload.evidence` object: the person decides from the grounds and the evidence. |
| 400 | `owned_field` | A field onedoor fills in itself was sent. |
| 400 | `bad_extra_field` | An extra field that is not a non-blank string, or a list or object whose leaves all are. |
| 400 | `bad_escalate` | `escalate` set to anything but `confirm`. |
| 409 | `growth_unknown_rule`, `growth_unknown_instrument`, `growth_install_not_requestable` | The rule or instrument is not the workflow's, or `R-install` was asked for. |
| 409 | `growth_reduced_mode`, `growth_stopped`, `growth_killswitch` | See [Reduced mode, stopped, and the kill switch](#reduced-mode-stopped-and-the-kill-switch). |

## Following a request

- `GET /v1/growth/{workflow}/requests/{request_id}` answers as the table above, for the request or the event a decide returned.
- `POST /v1/growth/{workflow}/requests/{request_id}/withdraw`, with `{"reason": "..."}`, withdraws a request that is still open. Only its requester may; onedoor closes it at the console and it reads `closed`.
- `GET /v1/growth/{workflow}/graph` gives the live graph:
  - each node's `node_id`, `node_type`, `status`, `privilege`, and, where its spawn carried them, its `installed` name, the class it `specialises` and its `strategy`;
  - (interface 0.5) for a grown node whose key isn't issued yet, `key_read`: the id whose `GET .../requests/{id}` issues the key. That is the `request_id` a confirm-tier spawn's permit answers, or an automatic spawn's own permit `event_id`. It is absent once the key is issued, and never on an installed node. A client restarting with a grown node and no key on file reads it there. `key_read` appears only in this graph, read with the workflow's own requester key: never to another workflow's key or to a caller with no key, and in no wider view, export or log;
  - the open requests at `confirm` tier, with `request_id`, `kind`, `node_id`, `request` (what it is for) and `request_grounds`;
  - the workflow's `state` and, beside it, `kill_switch`.

  A spawn's open request carries the `node_id` onedoor assigned when it wrote the request. That id is the request's, never the node's: a yes writes a new event, and the node takes its own id from that event. A spawn waiting for a person appears only under the open requests. An automatic spawn is in the nodes, in quarantine, from the moment its permit is written. Match a waiting spawn by its `request_id`.

## Where growth decisions show

Growth decisions show in the usual views, beside the actions: Studio's history and the viewer page each have a **Growth decisions** section. Every entry there is labelled `growth record`, because that is where it is read from: growth decisions are not rows of the audit log, its hash chain, its receipts or its export, and the views keep no copy of them. Each entry gives the time, the workflow and the event's position in its record, the kind, the verdict, the refusal code if any, the tier, the ratifier and the event id.

The audit export (`python -m onedoor.export`) does not contain growth decisions. Their source is the growth record, exported by `python -m onedoor.growth export` (see [Other admin commands](#other-admin-commands)).

## Who may ask: named decide keys

A growth request comes only from a **decide key with a principal name**:

- An admin gives the name once, when creating the key in the management UI.
- The name is kept when the key is rotated and is never edited.
- The record names the requester by that name.

Names use lowercase letters, digits and `. _ : -`, start with a letter or digit, and are at most 64 characters. They may not start with `policy:`, `principal:console:`, `principal:onedoor-admin:` or `key-hmac:`, which other parts of a record already use.

The workflow's `requesters` list in the policy names the principals that may ask. The same rule holds on every growth route: deciding, reading a request, withdrawing it and reading the graph.

| Caller | Answer |
|---|---|
| No bearer, or an unknown key | 401 `unauthorized` |
| A key from `ONEDOOR_DECIDE_KEYS` (environment keys carry no name) | 403 `workflow_not_allowed` |
| A stored decide key without a principal name | 403 `workflow_not_allowed` |
| A named key not in the workflow's `requesters` | 403 `workflow_not_allowed` |
| An unknown workflow | 403 `workflow_not_allowed`, the same answer, so a key learns nothing about workflows it cannot use |
| A grown node's own key, on any growth route | 403 `node_key_not_allowed` |

## A grown node's key

When a spawn is first reported as `permitted`, onedoor creates a key for the new node:

- The key is returned **once**, in that response. Later reads of the same request say `node_key_issued` and carry no key.
- onedoor keeps only the key's sha256, bound to the workflow and node, written in the same transaction that marks it issued. The key itself is never stored, logged, exported or written into the record.
- If the response carrying it is lost, there is no second key, and nothing can act as that node. Reverse the node and grow a new one.
- (interface 0.5) If the node is reversed before its first `permitted` response, no key is issued: the response still says `permitted` (the spawn was), with `"node_key_refused": "node_reversed"` in place of `node_key`, and nothing is stored. Every later read says the same. A client stores nothing and wires nothing for it.

The node acts through `/v1/decide` under its key, sending its `node_id`. onedoor checks every action against the node's status in onedoor's own graph:

| Node status | What it may do |
|---|---|
| `quarantine` | Read only (tier 0), within its privilege |
| `live` | Act up to its privilege |
| `reversed` | Nothing |

A key used for another node's id is refused and audited.

The node reports the outcome of an action it was permitted on `/v1/report`, under the same key, and nothing else: a report from another node's key or from a decide key on that action is refused. A node reversed after its permit can still report that earlier action. A report writes nothing to the growth record.

## The console

Each growth workflow names one console in its policy (`console.url`, plus `token_env` or `token_file`; never the token itself). onedoor:

- uploads its record to the console;
- requires the console's checked copy to agree at every step;
- reads confirm answers from it and from nowhere else.

There is no onedoor approval link or admin key for growth.

## Reduced mode, stopped, and the kill switch

| State | Cause | What happens | How it ends |
|---|---|---|---|
| reduced | The console is unreachable or busy (429) | Only `quarantine` and `reverse`, which shrink the graph, are decided. Other requests get 409 `growth_reduced_mode`; confirm requests wait. | By itself, when the console answers again |
| stopped | The console refuses the record, or answers anything the contract does not define (including `unknown` for a request within the agreed record) | Nothing more is written; every request gets 409 `growth_stopped` | An admin, once the cause is resolved: `python -m onedoor.growth clear-stop --workflow <id> --db <service db> --studio-db <accounts db> --admin <username>` |

`clear-stop` asks for the admin's password (never on the command line). If the kill switch is engaged at that moment, it also quarantines every live grown node in the record, as that admin.

**Kill switch.** While onedoor's kill switch is engaged:

- growth requests other than `quarantine` and `reverse` get 409 `growth_killswitch`, and nothing is written;
- a person's yes to anything but a removal is not written: onedoor closes the request at the console as `not_written`, and it reads `closed`. Nothing waits for the switch's release; ask again afterwards if the grounds still hold;
- the graph shows `kill_switch: true` beside the workflow's `state`. The two are kept apart because the switch passes removals and a stop does not.

## Other admin commands

- `python -m onedoor.growth install --workflow <id> --db <service db> --studio-db <accounts db> --admin <username>` writes the workflow's installed nodes, once.
- `python -m onedoor.growth export --workflow <id> --db <service db> --out <record.json> [--catalogue-out <file>]` writes the record in replay-fixture shape, after checking it against a fresh replay.

`ONEDOOR_GROWTH_SYNC_SECONDS` sets how often uploads run (default 5). 0 turns uploads off, and then no permit is ever reported as acting.

## A real onedoor for a client's own tests

`python -m tests.growth.serve_for_client --port N [--grow confirm|auto]`, run from a checkout of this repository with the `[dev]` extra installed, serves a real onedoor on `127.0.0.1:N`, on a temporary store, with the console stand-in (`tests/growth/console_standin.py`) behind it. It prints its `base_url`, the test `workflow` and a `decide_key`, and serves until stopped. Every value is made fresh at each start, and none is a real key. A person's answer to a waiting request goes on its standard input: `yes <request_id>` or `no <request_id>`. It is a test fixture, never a deployment.

## Limits in 0.15

- No budget over a time window, and no cap across all rules.
- Conditions are judged by `writable_by` only.
- Evidence keys are not checked per kind; `evidence` must be a non-empty object of strings.
- One console per workflow and one onedoor instance per workflow.
- No growth controls in the management UI beyond a read-only status line.
- onedoor does not register workflows with the console; an admin does that with the console's own command.
- A node key that is lost is not re-issued.
