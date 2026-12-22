# Dogfooding walkthrough — the Policy Studio, every screen and all three authoring paths

**For a person, on a machine that has never run this.** Twenty minutes, ending with a
receipt you verify yourself using a command that does not trust the Studio.

> **Every command below is either run or checked by
> `tests/studio/test_dogfooding.py` before anyone types it**, and each one says which.
> The test reads *this file* and extracts the commands, so a command that stops working
> fails the build rather than wasting your afternoon.
>
> **`[run]`** — executed to completion exactly as written, exit code asserted.
> **`[checked]`** — not executed, with the reason, and with whatever the command *claims*
> checked instead. Seven of the eleven are `[checked]`; none is unexamined.
>
> The distinction is the point. Saying "every command is tested" when three of them are
> validated rather than run would spend trust this walkthrough has not earned.

---

## 0. What you will end up with

A Studio running on loopback, a policy set you ratified yourself, a decision the engine
made under it, and a receipt you check with a command that reads two files and opens no
database. If the last step prints `verified`, you have done the whole loop the product
exists for.

---

## 1. Install

```shell
python -m venv .venv
```

```shell
.venv/bin/pip install -e ".[studio]"
```

**`[checked]`** — both. A test that created a virtualenv and installed from the network
would be testing pip, and would need the network CI does not give it. Checked instead:
`studio` is a declared extra in `pyproject.toml`, and every distribution it names
imports.

On Windows the second path is `.venv\Scripts\pip`. The rest of this walkthrough uses
`python` to mean *that* interpreter, and `onedoor` to mean the command that install put
beside it (`.venv/bin/onedoor`; on Windows `.venv\Scripts\onedoor`).

## 2. Check the Studio is there

```shell
onedoor ui --help
```

**`[run]`.** You should see `--db`, `--studio-db`, `--host` and `--port`. **`--host` accepts loopback
and nothing else** — there is no flag to turn that off, because a flag that turns it off
is the drift it exists to catch.

## 3. Start it

`onedoor ui` starts two processes: the decision service, and the console the Studio's
screens live in. The service loads a policy file into the store when it starts. This
walkthrough starts from nothing, so first write a policy file that puts nothing in force:

```shell
python -c "open('no-policies.yaml', 'w').write('policies: []\n')"
```

**`[run]`** — the file it writes is loaded by a test and puts zero policies in force.

```shell
onedoor ui --db onedoor.db --studio-db studio.db --policies no-policies.yaml --port 8787
```

**`[checked]`** — it serves until you stop it, so a test cannot run it to completion.
Checked instead: this exact argument list goes through the real parser, and an unknown
flag is refused rather than ignored. That the console serves is covered separately, over
real sockets.

Then open **http://127.0.0.1:8787**.

**The first time, there is no account yet.** The terminal running `onedoor ui` prints a
setup code, and the page sends you to the setup screen: enter the code and create the
admin account, then sign in with it. Every screen below is behind that sign-in.

**Name `--policies` and `--db` explicitly, exactly as above.** Without `--policies` the
service looks for `config/policies.yaml` and loads it if it is there, so a store you meant
to start empty does not; if it is not there, the service stops and `onedoor ui` with it.
`onedoor ui` hands the same `--db` to the service and to the console, so the two read one
store. If that store has never held a policy, the console says so on its face.

## 4. Walk the screens

In this order. Each is a tab.

| # | Screen | What to look for |
|---|---|---|
| 1 | **Drafts** (`/`, which redirects to `/drafts`) | The empty state offers a form *and* a `curl` line — an affordance discoverable only by the lost is no affordance. On a fresh store you should also see the empty-store warning naming both database defaults. |
| 2 | **Policies** | Empty at first, and it says *nothing is permitted* rather than showing a blank. Read the sentence about absence being denial; it is the most load-bearing fact about the engine. |
| 3 | **History** | No decisions yet. Note that filtering by API key is **not offered**, and the page says why: the ledger does not record one. |
| 4 | **Live state** | The kill switch is shown. Signed in as the admin, you are offered **Engage**, behind your password, and **never release** — release stays with the service. Do not press it now. Read what it says the switch does *not* stop. |
| 5 | **Verify** | No receipts yet. You will come back. |

## 5. Make a draft and put a rule in it

From the Drafts screen, type a title and press the button. Or, from a terminal.

A terminal line acts as you, so it carries your sign-in. In the browser's developer
tools, copy the value of the `onedoor_session_8787` cookie into an environment variable
named `ONEDOOR_SESSION`. The session is local to this machine and short-lived. Unset the
variable when you are done. Each line that changes something also sends
`Origin: http://127.0.0.1:8787`: the Origin header names the console you started; a
browser sends it by itself.

```shell
curl -X POST 'http://127.0.0.1:8787/drafts' -b "onedoor_session_8787=$ONEDOOR_SESSION" -H "Origin: http://127.0.0.1:8787" --data-urlencode 'title=first policy set'
```

**`[checked]`** — CI need not have `curl`. Checked instead: the path this line posts to
is one the app actually routes for POST, and the field name is the one the form uses. That
is the class of error that stranded this very line when Drafts moved to `/drafts`. The
cookie's name and the Origin are the ones `onedoor ui` reads.

Open the draft, then open a rule in the **editor**. Change a cap. Save from the guided
pane, then look at the raw pane — **it shows the same value**, because both are rendered
from one parsed object. Try saving nonsense in the raw pane: it refuses, says the draft is
unchanged, and writes nothing.

Note the ND-054 note at the decimal fields. It describes what the engine does **today**.

## 6. Ratify it

From the draft, choose **Review and ratify**. The ceremony page is a page before it is an
action: it shows what will be in force, what changes, and what ratifying does not undo.
Read that last sentence — it does not say the change cannot be undone, because that would
be false. Confirm: nothing further is asked of you, and the receipt names the account you
signed in as.

You now have a receipt.

## 7. Make a decision happen

Run something through the engine so History has a row. The smallest honest way is a
decision through the library:

```shell
python -m onedoor.studio.walkthrough --db onedoor.db
```

**`[run]`.** Then reload **History**. Your decision is there, numbered by the chain. Open it and use
**re-evaluate under version** — pick another version and see whether the answer would have
been different. Note both versions named in the same breath, and the sentence saying this
is what *would have* happened, not what will.

## 8. Verify the receipt yourself

Go to **Verify**, open your receipt, and follow the page. Save the two files it shows as
`receipt.json` and `snapshot.json`, then:

```shell
python -m onedoor.studio.verify receipt.json snapshot.json
```

**`[run]`** — all three of its outcomes are, against files this test produced itself.

`verified` and exit `0` means the receipt matches its own digest and the snapshot hashes
to the version that receipt ratified. `failed` and exit `1` means one of those did not
hold. `unreadable` and exit `2` means a file could not be read — **that is not a failed
check; it is a check that never ran.**

That command reads two files and opens no database. Copy them to another machine and it
gives the same answer, which is the entire point: **the Studio showed you a verification
and told you how to repeat it without trusting the Studio.**

---

## 9. The other two ways to write a policy

Section 5 used the editor. There are two more, and both land in the same place: a draft,
which changes nothing until you ratify it.

### Upload a file

On **Drafts**, use *From a file*. Or, from a terminal:

```shell
curl -X POST 'http://127.0.0.1:8787/drafts/upload' -b "onedoor_session_8787=$ONEDOOR_SESSION" -H "Origin: http://127.0.0.1:8787" -F 'policy_file=@policies.yaml'
```

**`[checked]`** — CI need not have `curl`. Checked instead: the route this line posts to
is in the app's POST table, the field name it sends is the one the upload form
declares, and the cookie's name and the Origin are the ones `onedoor ui` reads.

Try it with a file you know is wrong — a Tier 2 rule with no `compensating_command`, say.
**You still get a draft**, and the draft shows what the loader would refuse, at which
stage, and where in the file. That is the point of the whole track: *nothing the loader
would refuse at boot is first discovered at boot.*

Look at the two lists on that page and note that they are two:

- **The loader would refuse this** — what fails at startup.
- **Once in force, these rules will…** — how a rule that loads *fine* will behave when a
  request arrives, each line naming the reason code the engine will record.

A euro cap with no `cost_param` appears in the second list, never the first. It loads; it
denies at decision time with `cost_unknown`. If you ever see it in the first list, that is
a bug worth writing down.

### Use the API

```shell
curl -X POST 'http://127.0.0.1:8787/api/v1/drafts' -b "onedoor_session_8787=$ONEDOOR_SESSION" -H "Origin: http://127.0.0.1:8787" -H 'Content-Type: application/json' -d '{"title":"from the api","rules":[{"action_type":"reports.read","tier":3}]}'
```

**`[checked]`** — same reason as above. Checked instead: the route exists in the app's
POST table, and the keys this body sends are the ones the route reads. This line is also
sent, as written, to the app `onedoor ui` serves, with an admin signed in: it creates the
draft, and the same request without the Origin, or without the cookie, is refused.

Then `GET /api/v1/drafts/<id>/validation` for both lists as data, and
`POST /api/v1/drafts/<id>/submit` to mark it as awaiting a human. **Submit approves
nothing** — it moves no version pointer and writes no receipt. It returns the URL of the
ceremony page, which is where a person ratifies.

The schema is at `/api/v1/openapi.json`.

## 10. Propose a draft from a description (only if you configured a model)

This is off unless you turn it on, and when it is off there is no **Propose** tab at all.
To turn it on, before starting `onedoor ui`:

```shell
export ONEDOOR_PROPOSER_ENDPOINT='https://your-endpoint/v1/chat/completions' ONEDOOR_PROPOSER_MODEL='the-model-you-chose'
```

**`[checked]`** — it needs an endpoint and a key that are yours, and CI has neither.
Checked instead: these are exactly the variable names the Studio reads, and with them
unset the feature is absent rather than broken.

With them set, **Propose** appears. Describe what the agent may do in plain words. What
comes back is a draft like any other, and the things to look at are:

- **Where this draft came from** — the model, the endpoint host, and a digest of the
  prompt. Not the key; that is never recorded.
- **Mentioned, and not covered by any rule** — what your description named that got no
  rule, quoting *your* words.
- The rules themselves, which are what the parser read, not what the model said it did.

Give it a description you expect it to get wrong, and see whether it says so. Then feed it
something that produces invalid YAML if you can: you should get the refusal and the model's
raw output side by side, with nothing repaired.

---

## What to write down

Anything that surprised you, in your words, including things that merely felt wrong. The
findings that shaped this Studio most all came from someone using it and saying what
happened, not from a test.
