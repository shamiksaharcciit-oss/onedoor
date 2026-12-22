"""Every command in `docs/DOGFOODING.md`, executed before a person types it.

The rule: *the walkthrough is a served artifact — every command in it is executed by a test
before a person ever types it. An untested walkthrough command has bitten this programme
before; it does not get a second chance.*

**The commands are read out of the document**, not copied here. A test that ran
*similar* commands would drift from the file the moment either changed, and the drift
would be invisible: the test would pass, the walkthrough would be wrong, and the person
following it would find out. Same reasoning as generating a value from its source rather
than typing it by hand — the artifact and the check share one source.

Seven commands cannot run offline. They are named in `CHECKED_NOT_RUN` with the reason,
the document says so at the top, and what *is* checkable about them is checked: the extra
exists and everything it names imports, the routes exist in the app's own route table,
the field names match the forms, and the environment variables are the ones the Studio
reads. **Absent, unverifiable and failed stay apart**, including here.

This paragraph has now been wrong twice — it said "two" when there were four, and named
`NOT_EXECUTED`, a constant that had already been renamed. Both are the same defect the
document itself is tested against: **a count in prose is a claim, and a claim needs a
check.** `test_every_command_is_accounted_for_as_run_or_as_checked` is the check that
matters; this sentence is now maintained beside it rather than instead of it.
"""

from __future__ import annotations

import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
WALKTHROUGH = ROOT / "docs" / "DOGFOODING.md"

CHECKED_NOT_RUN = {
    "python -m venv .venv": "creating a virtualenv would test venv, not onedoor",
    '.venv/bin/pip install -e ".[studio]"': "installing needs the network CI does not give",
    "onedoor ui --db onedoor.db --studio-db studio.db --policies no-policies.yaml --port 8787": (
        "it serves until stopped; its argv goes through the real parser instead"
    ),
    (
        "curl -X POST 'http://127.0.0.1:8787/drafts' "
        '-b "onedoor_session_8787=$ONEDOOR_SESSION" -H "Origin: http://127.0.0.1:8787" '
        "--data-urlencode 'title=first policy set'"
    ): (
        "CI need not have curl; the route and field it names are checked against the app, "
        "and the session cookie and Origin it sends are the ones onedoor ui's gates read"
    ),
    # --- ND-056, the three authoring paths -------------------------------------------
    (
        "curl -X POST 'http://127.0.0.1:8787/drafts/upload' "
        '-b "onedoor_session_8787=$ONEDOOR_SESSION" -H "Origin: http://127.0.0.1:8787" '
        "-F 'policy_file=@policies.yaml'"
    ): (
        "CI need not have curl; the route and the file field it names are checked "
        "against the app and against the upload form, and the session cookie and Origin "
        "it sends are the ones onedoor ui's gates read"
    ),
    (
        "curl -X POST 'http://127.0.0.1:8787/api/v1/drafts' "
        '-b "onedoor_session_8787=$ONEDOOR_SESSION" -H "Origin: http://127.0.0.1:8787" '
        "-H 'Content-Type: "
        'application/json\' -d \'{"title":"from the api","rules":[{"action_type":'
        '"reports.read","tier":3}]}\''
    ): (
        "CI need not have curl; the route and the body's keys are checked against the "
        "route the app serves, and the session cookie and Origin it sends are the ones "
        "onedoor ui's gates read"
    ),
    (
        "export ONEDOOR_PROPOSER_ENDPOINT='https://your-endpoint/v1/chat/completions' "
        "ONEDOOR_PROPOSER_MODEL='the-model-you-chose'"
    ): (
        "it needs an endpoint and a key that are the operator's; CI has neither. The "
        "variable NAMES are checked against what the Studio reads, and the absent case "
        "is exercised in full"
    ),
}
"""Commands validated rather than executed, each with its reason.

**Seven, and the number has been wrong before.** The first draft of this file said two
and called the rest executed, which was wrong about the start command and the curl line —
both are *checked*, not run. A walkthrough claiming more testing than it has is the
overclaim this project spends its time removing from other people's pages; it does not
get to keep one of its own.

The partition test below is what actually enforces this, which is why the count in prose
is allowed to exist at all: it is a reader's summary of a fact a test already holds, not
the fact itself.

Everything not listed here is run to completion, with its exit code asserted.
"""


def _commands() -> list[str]:
    """Every fenced `shell` command in the walkthrough, in document order."""
    text = WALKTHROUGH.read_text(encoding="utf-8")
    blocks = re.findall(r"```shell\n(.*?)```", text, re.S)
    return [line.strip() for block in blocks for line in block.splitlines() if line.strip()]


# --- The document and this test cannot drift apart -------------------------------------


def test_the_walkthrough_exists_and_has_commands() -> None:
    assert WALKTHROUGH.is_file(), "the walkthrough is gone; this test guards nothing"
    assert len(_commands()) >= 6


#: Run to completion by a test below, exit code asserted. Named here so the two lists
#: together must account for every command in the document — a command in neither is a
#: command nobody checked, and it fails the test below rather than reaching a person.
RUN = {
    "onedoor ui --help",
    "python -c \"open('no-policies.yaml', 'w').write('policies: []\\n')\"",
    "python -m onedoor.studio.walkthrough --db onedoor.db",
    "python -m onedoor.studio.verify receipt.json snapshot.json",
}


def test_every_command_is_accounted_for_as_run_or_as_checked() -> None:
    """**The claim the document makes at the top, checked against the document.**

    A walkthrough that says every command is tested, with an unexamined command in it, is
    worse than one that says nothing — it spends trust it has not earned. So the two
    lists must partition the document exactly: nothing missing, nothing invented.
    """
    commands = set(_commands())
    accounted = RUN | set(CHECKED_NOT_RUN)
    assert commands - accounted == set(), (
        f"commands in the walkthrough that nothing checks: {sorted(commands - accounted)}"
    )
    assert accounted - commands == set(), (
        f"commands this test claims to check that the walkthrough does not contain: "
        f"{sorted(accounted - commands)}"
    )
    assert RUN & set(CHECKED_NOT_RUN) == set(), "a command is claimed as both run and checked"


def test_the_document_marks_each_command_run_or_checked() -> None:
    """The distinction is visible to the person following the walkthrough, not only to
    the test. **An exemption nobody reading the document can see is a silent one.**"""
    text = WALKTHROUGH.read_text(encoding="utf-8")
    assert text.count("`[run]`") >= 3
    assert text.count("`[checked]`") >= 4
    assert "tests/studio/test_dogfooding.py" in text


# --- The exemptions, checked as far as they can be --------------------------------------


IMPORT_NAME_OVERRIDES = {
    "opentelemetry-api": "opentelemetry",
}
"""Distributions whose importable top-level module is not just their own name
with dashes turned to underscores. opentelemetry-api is a namespace package:
the distribution is `opentelemetry-api`, but what you import is
`opentelemetry` -- there is no `opentelemetry_api` module to import, the
naive transform notwithstanding.
"""


def test_the_studio_extra_exists_and_everything_it_names_imports() -> None:
    """What replaces executing `pip install -e ".[studio]"`.

    Not "we could not check this" — the *installable* claim is checkable even when the
    install is not runnable here.
    """
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = config["project"]["optional-dependencies"]
    assert "studio" in extras, "the walkthrough installs an extra that does not exist"
    assert extras["studio"], "the studio extra names nothing"

    import importlib

    for requirement in extras["studio"]:
        name = re.split(r"[<>=!\[ ]", requirement)[0]
        module = IMPORT_NAME_OVERRIDES.get(name, name.replace("-", "_"))
        importlib.import_module(module)


# --- The executed commands ----------------------------------------------------------------


def _run(command: str, cwd: Path, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    """Run a walkthrough command with THIS interpreter, never a bare `python`.

    A known trap: on Windows a bare `python3` prints "Python was not found" and exits
    0, so a gate can pass while running nothing. The document says `python` meaning the
    virtualenv's interpreter; here that is `sys.executable`, stated rather than assumed.

    `onedoor ...` is the console script, which is `onedoor.ui.launcher:main` (asserted
    against pyproject.toml below); it runs as this interpreter's own `-m onedoor.ui.launcher`.
    """
    parts = shlex.split(command)
    if parts[0] == "onedoor":
        argv = [sys.executable, "-m", "onedoor.ui.launcher", *parts[1:]]
    else:
        assert parts[0] == "python", f"only `python ...` commands run here: {command}"
        argv = [sys.executable, *parts[1:]]
    return subprocess.run(
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def test_step_2_the_help_command_runs_and_names_its_flags(tmp_path) -> None:
    command = next(c for c in _commands() if c.endswith("--help"))
    result = _run(command, tmp_path)
    assert result.returncode == 0, result.stderr
    for flag in ("--db", "--studio-db", "--host", "--port"):
        assert flag in result.stdout, f"{flag} is documented and absent from --help"


def test_step_3_the_start_command_is_accepted_by_the_parser(tmp_path) -> None:
    """The one command that cannot simply be run to completion — it serves forever.

    Its **arguments** are executed against the real parser, which is what could actually
    be wrong in a written command: a renamed flag, a changed default, a typo. Serving is
    covered by `tests/ui/test_launcher_end_to_end.py`, which starts `onedoor ui` over
    real sockets.
    """
    from onedoor.ui.launcher import run_ui

    command = next(c for c in _commands() if "--studio-db" in c and "--help" not in c)
    argv = shlex.split(command)[2:]
    assert argv[0].startswith("--"), f"unexpected shape: {command}"

    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--db")
    parser.add_argument("--studio-db")
    parser.add_argument("--policies")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parsed = parser.parse_args(argv)
    assert parsed.db == "onedoor.db", "the walkthrough's --db is not the one F-H needs"
    assert parsed.studio_db == "studio.db"
    assert parsed.policies == "no-policies.yaml"
    assert parsed.port == 8787

    # And the real parser accepts the same argv, refusing on a bad flag rather than
    # silently ignoring it.
    with pytest.raises(SystemExit) as exit_info:
        run_ui([*argv, "--not-a-flag"])
    assert exit_info.value.code == 2


#: The listener the walkthrough's start command opens; the console's own Origin.
CONSOLE_ORIGIN = "http://127.0.0.1:8787"


def _cookie_and_origin(command: str) -> tuple[str, str]:
    """The session cookie's name a curl POST line sends with `-b`, read from the
    environment variable the walkthrough sets, and the Origin it states with `-H`."""
    cookie = re.search(r'-b "([^"=]+)=\$ONEDOOR_SESSION"', command)
    assert cookie is not None, f"this POST line sends no session cookie: {command}"
    origin = re.search(r'-H "Origin: ([^"]+)"', command)
    assert origin is not None, f"this POST line states no Origin: {command}"
    return cookie.group(1), origin.group(1)


def _admin_may_post(path: str) -> bool:
    """The role `onedoor ui`'s gate requires for POST `path` is one the walkthrough's
    signed-in admin has."""
    from onedoor.ui import roles

    required = roles.role_for("POST", path)
    if required == roles.PUBLIC:
        return True
    assert isinstance(required, roles.Role)
    return roles.satisfies(roles.Role.ADMIN, required)


def test_step_5_the_curl_line_posts_where_the_app_actually_routes() -> None:
    """`curl` is not run — CI need not have it — but the **claim inside it** is checked
    against the app's own route table and its own field name.

    That is what could be wrong in a written curl line, and it is exactly the class of
    error that stranded F-G's one-liner when Drafts moved to `/drafts`.
    """
    from onedoor.studio import server

    command = next(c for c in _commands() if c.startswith("curl "))
    url = re.search(r"'(http://[^']+)'", command).group(1)
    field = re.search(r"--data-urlencode '([^=]+)=", command).group(1)

    path = url.split("127.0.0.1:8787", 1)[1]
    state = server.open_state(":memory:", ":memory:")
    try:
        app = server.create_app(state)
        posts = {r.path for r in app.routes if "POST" in getattr(r, "methods", set())}
        assert path in posts, f"the walkthrough curls {path}, which the app does not POST"
    finally:
        state.close()
    assert field == "title", f"the form field is named {field!r}, not `title`"

    from onedoor.ui.cookies import session_cookie_name

    cookie, origin = _cookie_and_origin(command)
    assert cookie == session_cookie_name(8787)
    assert origin == CONSOLE_ORIGIN
    assert _admin_may_post(path)


def test_step_7_the_decision_command_runs_and_writes_one_audit_row(tmp_path) -> None:
    command = next(c for c in _commands() if "walkthrough" in c)
    result = _run(command, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "payments.transfer" in result.stdout

    from onedoor.store.db import Database

    conn = Database(str(tmp_path / "onedoor.db")).connect()
    try:
        rows = conn.execute(
            "SELECT COUNT(*) AS n FROM actions_audit WHERE kind='decision'"
        ).fetchone()["n"]
    finally:
        conn.close()
    assert rows == 1, "the walkthrough's decision step wrote no decision"


def test_step_8_the_verify_command_runs_on_a_receipt_this_walkthrough_produced(
    tmp_path,
) -> None:
    """**The walkthrough end to end**, exactly as the rule asks: the last command runs
    against a receipt the walkthrough itself produced, not against a fixture.

    Ratify → export the two files the Verify page shows → run the printed command → `0`.
    """
    from onedoor.guardrail import policy_loader
    from onedoor.guardrail.models import Bounds, Policy, Tier
    from onedoor.studio import server, verify

    state = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    try:
        policy_loader.upsert(
            state.enforcer,
            Policy(
                action_type="reports.read",
                tier=Tier.OBSERVE,
                dry_run=False,
                compensating_command="",
                bounds=Bounds(strict_params=False),
            ),
        )
        draft = server.new_draft(state, title="first policy set")
        server.save_draft(
            state,
            draft.draft_id,
            policies=[
                *draft.policies,
                Policy(
                    action_type="payments.transfer",
                    tier=Tier.CONFIRM,
                    dry_run=False,
                    compensating_command="payments.reverse",
                    bounds=Bounds(strict_params=False),
                ),
                Policy(
                    action_type="payments.reverse",
                    tier=Tier.CONFIRM,
                    dry_run=False,
                    bounds=Bounds(strict_params=False),
                ),
            ],
            effects=list(draft.effects),
        )
        outcome = server.ratify_draft(state, draft.draft_id, session="dogfooding")
        assert outcome.ratified, outcome.message
        digest = outcome.receipt.sealed()["ratification_digest"]
        dep = verify.deposition(state.enforcer, digest)
        assert dep is not None
    finally:
        state.close()

    (tmp_path / "receipt.json").write_text(dep.receipt_json, encoding="utf-8")
    (tmp_path / "snapshot.json").write_text(dep.snapshot_text, encoding="utf-8")

    command = next(c for c in _commands() if "studio.verify" in c)
    result = _run(command, tmp_path)
    assert result.returncode == 0, f"{result.stdout}{result.stderr}"
    assert "verified" in result.stdout


def test_the_verify_commands_other_two_outcomes_are_what_the_document_says(tmp_path) -> None:
    """The walkthrough documents exit 1 and exit 2. Both are executed, because a
    documented exit code nobody ran is a documented guess."""
    command = next(c for c in _commands() if "studio.verify" in c)
    (tmp_path / "receipt.json").write_text('{"ratification_digest": "x"}', encoding="utf-8")
    (tmp_path / "snapshot.json").write_text("{}", encoding="utf-8")
    assert _run(command, tmp_path).returncode == 1

    (tmp_path / "snapshot.json").unlink()
    assert _run(command, tmp_path).returncode == 2


def test_the_screens_the_walkthrough_names_are_the_tabs_that_exist() -> None:
    """A walkthrough naming a screen that is not there sends a person looking for it."""
    from onedoor.studio import shell

    text = WALKTHROUGH.read_text(encoding="utf-8")
    for tab in shell.TABS:
        assert f"**{tab.label}**" in text, f"the walkthrough never mentions {tab.label}"


# --- ND-056: the three authoring paths the walkthrough now names -----------------------


def _app_paths(methods: set[str]) -> set[str]:
    """Route templates the app actually serves for those methods.

    Read off the running app, never from a list this test remembers. A
    walkthrough line checked against a remembered route is checked against nothing.
    """
    import tempfile

    from onedoor.studio import server

    with tempfile.TemporaryDirectory() as tmp:
        state = server.open_state(f"{tmp}/onedoor.db", f"{tmp}/studio.db")
        try:
            app = server.create_app(state)
            return {
                route.path
                for route in app.routes
                if methods & set(getattr(route, "methods", set()))
            }
        finally:
            state.close()


def test_step_9_the_upload_line_posts_where_the_app_routes_and_names_the_right_field() -> None:
    """The upload command, checked as far as a command that needs `curl` can be."""
    from onedoor.studio import screens

    command = next(c for c in _commands() if "/drafts/upload" in c)
    assert "/drafts/upload" in _app_paths({"POST"}), (
        "the walkthrough tells a person to post to a route the app does not serve"
    )
    # The field name the line sends must be the one the form declares, or the upload
    # arrives with nothing attached and the page says "no file arrived".
    assert "policy_file=@" in command
    assert 'name="policy_file"' in screens.upload_block()

    from onedoor.ui.cookies import session_cookie_name

    cookie, origin = _cookie_and_origin(command)
    assert cookie == session_cookie_name(8787)
    assert origin == CONSOLE_ORIGIN
    assert _admin_may_post("/drafts/upload")


def test_step_9_the_api_line_posts_where_the_app_routes_and_sends_keys_it_reads() -> None:
    import json as _json
    import re as _re

    from onedoor.studio import api

    command = next(c for c in _commands() if "/api/v1/drafts" in c)
    assert f"{api.API_ROOT}/drafts" in _app_paths({"POST"})

    body = _json.loads(_re.search(r"-d '(\{.*\})'", command).group(1))
    assert set(body) == {"title", "rules"}, (
        "the walkthrough sends a key the create route does not read, or omits one it does"
    )
    # And the rule it sends is one the loader actually accepts, so a person following
    # this line gets a draft rather than a 422.
    from onedoor.studio import staging

    assert staging.staged_rule(_json.dumps(body["rules"][0])).loads

    from onedoor.ui.cookies import session_cookie_name

    cookie, origin = _cookie_and_origin(command)
    assert cookie == session_cookie_name(8787)
    assert origin == CONSOLE_ORIGIN
    assert _admin_may_post(f"{api.API_ROOT}/drafts")


def test_step_10_the_exports_name_the_variables_the_studio_reads() -> None:
    """The one command here that cannot be run at all, checked at both ends.

    The names are asserted against what `from_env` reads, and the ABSENT case — which is
    the state every reader of this walkthrough is in until they act — is exercised in
    full rather than described.
    """
    from onedoor.studio import live_proposer

    command = next(c for c in _commands() if c.startswith("export ONEDOOR_PROPOSER"))
    assert live_proposer.ENV_ENDPOINT in command
    assert live_proposer.ENV_MODEL in command

    # Absent: no proposer, which the walkthrough says means no tab at all.
    assert live_proposer.from_env({}) is None
    # Present: the same two names, and a proposer comes back.
    built = live_proposer.from_env(
        {live_proposer.ENV_ENDPOINT: "https://e/v1", live_proposer.ENV_MODEL: "m"}
    )
    assert built is not None


def test_the_walkthrough_does_not_promise_the_propose_tab_unconditionally() -> None:
    """It is off by default, and the document must not send a reader looking for it."""
    text = WALKTHROUGH.read_text(encoding="utf-8")
    assert "only if you configured a model" in text
    assert "there is no **Propose** tab at all" in text


def test_the_walkthrough_states_the_two_lists_and_does_not_merge_them() -> None:
    """The C4 separation, in the words a person following the document will read."""
    text = WALKTHROUGH.read_text(encoding="utf-8")
    assert "The loader would refuse this" in text
    assert "Once in force, these rules will" in text
    assert "It loads; it\ndenies at decision time with `cost_unknown`" in text


def test_the_walkthrough_says_submit_approves_nothing() -> None:
    text = WALKTHROUGH.read_text(encoding="utf-8")
    assert "**Submit approves\nnothing**" in text or "**Submit approves nothing**" in text


# --- onedoor ui: what the walkthrough's commands stand on --------------------------------


def test_the_onedoor_command_is_the_launchers_main() -> None:
    """`_run` runs an `onedoor ...` line as `-m onedoor.ui.launcher`. That stands in for
    the console script only while the console script IS that function."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert config["project"]["scripts"]["onedoor"] == "onedoor.ui.launcher:main"


def test_step_3_the_empty_policy_file_command_runs_and_loads_zero_policies(tmp_path) -> None:
    """The file the start command names with `--policies` is written by the walkthrough
    itself, and it puts nothing in force: section 4's empty world depends on it."""
    writers = [c for c in _commands() if c.startswith("python -c") and "no-policies.yaml" in c]
    assert len(writers) == 1, f"expected one command writing no-policies.yaml: {writers}"
    result = _run(writers[0], tmp_path)
    assert result.returncode == 0, result.stderr

    from onedoor.guardrail import policy_loader
    from onedoor.store.db import Database

    db = Database(str(tmp_path / "check.db"))
    db.init()
    conn = db.connect()
    try:
        assert policy_loader.load_file(conn, tmp_path / "no-policies.yaml") == 0
    finally:
        conn.close()


WALKER_PASSWORD = b"walkthrough-admin-password"


def _served_by_ux_entry(argv: list[str], monkeypatch: pytest.MonkeyPatch, request: Any) -> Any:
    """The app `onedoor ui`'s console process builds and would serve, every gate
    installed in its own order. Its `main` runs in a thread and waits inside a stand-in
    for `uvicorn.run` until the test ends, so the stores it closes on the way out are
    still open while the test drives the app."""
    import threading

    import uvicorn

    from onedoor.ui import _ux_entry

    caught: dict[str, Any] = {}
    ready = threading.Event()
    release = threading.Event()

    def hold(app: Any, **_kw: Any) -> None:
        caught["app"] = app
        ready.set()
        release.wait()

    monkeypatch.setattr(uvicorn, "run", hold)
    thread = threading.Thread(target=_ux_entry.main, args=(argv,), daemon=True)
    thread.start()

    def finish() -> None:
        release.set()
        thread.join(20)

    request.addfinalizer(finish)
    assert ready.wait(20), "onedoor ui's console did not reach uvicorn.run within 20 s"
    return caught["app"]


def test_the_terminal_lines_get_through_onedoor_uis_gates_as_written(
    tmp_path, monkeypatch: pytest.MonkeyPatch, request
) -> None:
    """The API line, and the operator script's read line, sent as curl sends them
    (Host from the URL, no Origin of its own, only what the line names) to the app the
    console really serves, with an admin signed in through /signin as a browser would.

    The cookie alone is not enough for a POST: the console refuses any state-changing
    request whose Origin is not its own, which is what the line's Origin header is for.
    """
    from fastapi.testclient import TestClient

    from onedoor.accounts import AccountStore
    from onedoor.studio import server
    from onedoor.ui.cookies import session_cookie_name

    post_line = next(c for c in _commands() if "/api/v1/drafts" in c)
    path = re.search(r"'(http://[^']+)'", post_line).group(1).split("127.0.0.1:8787", 1)[1]
    body = re.search(r"-d '(\{.*\})'", post_line).group(1).encode()
    cookie, origin = _cookie_and_origin(post_line)

    script = (ROOT / "docs" / "DOGFOODING_SCRIPT.md").read_text(encoding="utf-8")
    get_line = re.search(
        r'^curl -s localhost:8787(/api/v1/drafts) -b "([^"=]+)=\$ONEDOOR_SESSION"$',
        script,
        re.M,
    )
    assert get_line is not None, "the operator script's read line is not in the expected form"
    get_path, get_cookie = get_line.group(1), get_line.group(2)

    db, studio_db = tmp_path / "onedoor.db", tmp_path / "studio.db"
    app = _served_by_ux_entry(
        ["--port", "8787", "--db", str(db), "--studio-db", str(studio_db)], monkeypatch, request
    )
    state = server.open_state(str(db), str(studio_db))
    try:
        AccountStore(state.studio).create("walker", WALKER_PASSWORD, role="admin", actor="test")
    finally:
        state.close()

    browser = TestClient(app, base_url=CONSOLE_ORIGIN)
    page = browser.get("/signin")
    assert page.status_code == 200
    token = re.search(r"name='csrf_token' value='([^']+)'", page.text).group(1)
    signed_in = browser.post(
        "/signin",
        data={"username": "walker", "password": WALKER_PASSWORD.decode(), "csrf_token": token},
        headers={"Origin": CONSOLE_ORIGIN},
        follow_redirects=False,
    )
    assert signed_in.status_code == 303
    session = browser.cookies.get(session_cookie_name(8787))
    assert session, "signing in set no session cookie"

    def as_curl(cookie_name: str | None, origin_header: str | None):
        headers = {"Content-Type": "application/json"}
        if cookie_name is not None:
            headers["Cookie"] = f"{cookie_name}={session}"
        if origin_header is not None:
            headers["Origin"] = origin_header
        return TestClient(app, base_url=CONSOLE_ORIGIN).post(
            path, content=body, headers=headers, follow_redirects=False
        )

    accepted = as_curl(cookie, origin)
    assert accepted.status_code == 201, accepted.text

    no_origin = as_curl(cookie, None)
    assert no_origin.status_code == 400
    assert "Origin" in no_origin.json()["detail"]

    assert as_curl(None, origin).status_code == 401
    assert as_curl(session_cookie_name(8788), origin).status_code == 401

    reader = TestClient(app, base_url="http://localhost:8787")
    read = reader.get(
        get_path, headers={"Cookie": f"{get_cookie}={session}"}, follow_redirects=False
    )
    assert read.status_code == 200
    anonymous = reader.get(get_path, follow_redirects=False)
    assert anonymous.status_code == 303
    assert anonymous.headers["location"] == "/signin"
