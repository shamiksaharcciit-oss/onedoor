"""The Studio **as it is actually served** (F-A, from the 0.6.0 operator validation).

**These tests reach the app the way a browser does**, through `TestClient`, and that is
the entire point of the file. `tests/studio/test_canvas.py` exercises the same code by
calling `server.view(...)` directly and passes — while `GET /` returned *Internal Server
Error* deterministically for the first operator who ran it.

The gap between those two facts is a standing law one layer up: **a gate is a command
and the world it runs in**, and here *the route function* and *the route under uvicorn's
threadpool* are different worlds. A library call happens on the calling thread; a sync
`def` route is run by FastAPI in a **threadpool**, a different thread per request — and
`sqlite3`'s default `check_same_thread=True` raises the moment a connection built at
startup is touched from one.

So the rule this file exists to enforce: **a served surface is tested through the server.**
Testing the function it calls is testing something else that happens to share a name.

Every test here fails against the code as shipped in `0.6.0`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi", reason="the Studio server needs onedoor[studio]")
from fastapi.testclient import TestClient  # noqa: E402

from onedoor.guardrail import policy_loader  # noqa: E402
from onedoor.guardrail.models import Bounds, Policy, Tier  # noqa: E402
from onedoor.studio import server  # noqa: E402
from tests.studio._signed_in import signed_in_client  # noqa: E402


@pytest.fixture
def studio_client(tmp_path: Path) -> TestClient:
    """A real Studio app over real stores, reached over HTTP like a browser reaches it."""
    enforcer = tmp_path / "onedoor.db"
    state = server.open_state(str(enforcer), str(tmp_path / "studio.db"))
    policy_loader.upsert(
        state.enforcer,
        Policy(
            action_type="demo.restore",
            tier=Tier.AUTO,
            dry_run=False,
            compensating_command="demo.restore",
            bounds=Bounds(strict_params=False),
        ),
    )
    app = server.create_app(state)
    with TestClient(app) as client:
        yield client
    state.close()


@pytest.fixture
def signed_in_studio_client(studio_client: TestClient) -> TestClient:
    """A second app over the same stores, behind sign-in and the role gate, signed in as an
    admin: the Studio as `onedoor ui` serves it."""
    state = studio_client.app.state.studio
    return signed_in_client(server.create_app(state), state)


def test_the_index_page_renders_over_http(studio_client: TestClient) -> None:
    """F-A, the blocker: `GET /` returned Internal Server Error for the first operator.

    `sqlite3.ProgrammingError: SQLite objects created in a thread can only be used in
    that same thread` — the connection is built once at startup and every route is a sync
    `def`, so FastAPI runs it in a threadpool and the connection is touched from a
    different thread than the one that made it.
    """
    response = studio_client.get("/")
    assert response.status_code == 200, (
        f"GET / returned {response.status_code}. The Studio's stores must be opened for "
        "cross-thread use and serialised, exactly as onedoor.service already does."
    )
    assert "onedoor policy studio" in response.text


def test_a_draft_can_be_created_and_viewed_over_http(studio_client: TestClient) -> None:
    """The whole canvas flow, through the server rather than through library calls."""
    created = studio_client.post("/draft", params={"title": "operator draft"})
    assert created.status_code == 200, created.text
    draft_id = created.json()["draft_id"]

    page = studio_client.get(f"/draft/{draft_id}")
    assert page.status_code == 200, page.text
    assert "operator draft" in page.text
    assert "coverage" in page.text.lower() or "problems found" in page.text


def test_repin_works_over_http(studio_client: TestClient) -> None:
    draft_id = studio_client.post("/draft", params={"title": "d"}).json()["draft_id"]
    response = studio_client.post(f"/draft/{draft_id}/repin")
    assert response.status_code == 200, response.text
    assert "base_version" in response.json()


def test_a_missing_draft_is_a_404_not_a_500(studio_client: TestClient) -> None:
    """A wrong id is the operator's mistake; a 500 would blame the server for it."""
    response = studio_client.get("/draft/does-not-exist")
    assert response.status_code == 404, response.text


def test_many_sequential_requests_all_succeed(studio_client: TestClient) -> None:
    """Several requests, because the threadpool hands out **different** threads.

    A single request can pass by luck if it happens to land on the creating thread. This
    makes the cross-thread case near-certain rather than hoped for.
    """
    for _ in range(8):
        assert studio_client.get("/").status_code == 200


def test_the_studio_app_reports_the_installed_version(studio_client: TestClient) -> None:
    """F-D: a name outrunning its artifact. Derived, never typed.

    The app used to self-describe as `version="0.4.x"` — a literal that was already
    wrong when `0.5.0` shipped and had no way of ever becoming right.
    """
    import onedoor

    # Read from the app object rather than `/openapi.json`, which V8 turned off: the
    # auto-docs served Swagger UI from a CDN on a server that promises nothing leaves
    # this machine. The property F-D is about -- the version is DERIVED, never typed --
    # is unchanged and is asserted at its source.
    assert studio_client.app.version == onedoor.__version__
    assert studio_client.app.version != "0.4.x"
    assert studio_client.get("/openapi.json").status_code == 404


# --- V1: the shell's routes, held to exactly the same standard ------------------------
#
# V1 asks for the F-A regression rerun "against every new route". The reason is
# not ceremony: F-A was a *threading* fault, so it appears once a route is reached from
# a threadpool thread and never when the same code is called directly. A new route added
# without this check is a new route that has never been served.
#
# The routes are read from `shell.TABS` rather than listed here. A route added to the
# shell and forgotten here would be a route with no test, and it would look exactly like
# a route with a passing one.


def _unbuilt_paths() -> list[str]:
    from onedoor.studio import shell

    return [tab.path for tab in shell.TABS if not tab.built]


@pytest.fixture
def synthetic_unbuilt(tmp_path):
    """An app carrying one deliberately unbuilt tab.

    **Every real tab is built as of V8**, which made the three parametrised tests that
    used to live here collect an empty parameter set and skip — three guards that
    silently stopped guarding, reported as `got empty parameter set for (path)`. That is
    the shape this project distrusts most: a test still listed, still green-adjacent, and
    testing nothing.

    So the mechanism is exercised against a tab that does not exist, which keeps the
    route factory, the honest body and the F-A rerun under test for whoever adds the next
    screen. *A guard has to survive the day it has nothing real to guard.*
    """
    from onedoor.studio import server as server_module
    from onedoor.studio import shell

    real = shell.TABS
    later = shell.Tab("later", "Later", "/later", False, "V99")
    shell.TABS = (*real, later)
    try:
        state = server_module.open_state(str(tmp_path / "e.db"), str(tmp_path / "s.db"))
        with TestClient(server_module.create_app(state)) as client:
            yield client
        state.close()
    finally:
        shell.TABS = real


def test_an_unbuilt_shell_route_renders_over_http(synthetic_unbuilt: TestClient) -> None:
    """F-A, rerun for the unbuilt-section mechanism. 200 and a page, not a 500."""
    response = synthetic_unbuilt.get("/later")
    assert response.status_code == 200
    assert "onedoor" in response.text.lower()


def test_an_unbuilt_shell_route_survives_eight_sequential_requests(
    synthetic_unbuilt: TestClient,
) -> None:
    """The F-A shape specifically: the fault needs more than one request to show.

    The first request may land on the thread that opened the connection. Eight is the
    count the original regression used, kept rather than reduced because the thing being
    tested is a race, and a race tested once is a race not tested.
    """
    for i in range(8):
        assert synthetic_unbuilt.get("/later").status_code == 200, f"request {i + 1} failed"


def test_an_unbuilt_section_says_so_rather_than_pretending(
    synthetic_unbuilt: TestClient,
) -> None:
    """A route that exists so the tab bar has somewhere to point must be honest.

    Not a 404 — the section is real and is coming — and not an empty page, which reads as
    a failure. V8(f) one layer up from the button: the *page* must not overclaim either.
    """
    text = synthetic_unbuilt.get("/later").text
    assert "not built yet" in text
    assert "nothing here yet" in text
    assert "V99" in text


def test_every_real_tab_is_built() -> None:
    """The fact that made the tests above synthetic, asserted so it stays a fact.

    If a tab is ever added unbuilt, this fails and points at the parametrised form that
    should come back — rather than leaving the synthetic fixture as the only coverage of
    a case that is real again.
    """
    from onedoor.studio import shell

    unbuilt = [t.label for t in shell.TABS if not t.built]
    assert not unbuilt, (
        f"{unbuilt} are unbuilt again: restore the parametrised served tests over "
        "`_unbuilt_paths()` so the real routes are covered, not just the synthetic one"
    )


def test_the_shell_reaches_both_stores_without_either_being_ratified(
    studio_client: TestClient,
) -> None:
    """The banner reads the enforcer store AND the Studio's log, on a threadpool thread.

    This fixture has a policy and no ratification, which is the three-outcome case that
    a two-state banner gets wrong — and it is reached here through the server, because
    the banner is the one part of the shell that touches sqlite on every request.
    """
    from onedoor.studio import shell

    text = studio_client.get("/history").text
    assert shell.NEVER_RATIFIED in text
    assert "1 policy" in text
    assert "0 effects" in text


def test_no_shell_page_reaches_off_the_machine(studio_client: TestClient) -> None:
    """The header promises nothing leaves this machine, on every page that shows it."""
    import re

    for path in ["/drafts", "/policies", "/history", "/state", "/verify"]:
        html = studio_client.get(path).text
        assert not re.findall(r"(?:href|src)\s*=\s*[\"'](?:https?:)?//", html), path


# --- V2: the Policies screen, reached the way a browser reaches it ---------------------


def test_the_policies_page_renders_over_http(studio_client: TestClient) -> None:
    """F-A rerun against V2's route. The library touches both the policy tables and the
    coverage builder, so it is the shell route with the most to go wrong on a
    threadpool thread."""
    response = studio_client.get("/policies")
    assert response.status_code == 200, f"GET /policies returned {response.status_code}"
    assert "demo.restore" in response.text


def test_the_policies_page_survives_eight_sequential_requests(studio_client: TestClient) -> None:
    for i in range(8):
        assert studio_client.get("/policies").status_code == 200, f"request {i + 1} failed"


def test_a_policy_detail_page_renders_over_http(studio_client: TestClient) -> None:
    response = studio_client.get("/policies/demo.restore")
    assert response.status_code == 200
    assert "What this rule does" in response.text
    assert "demo.restore" in response.text


def test_an_unknown_action_answers_404_in_every_channel(studio_client: TestClient) -> None:
    """Correcting V2.

    V2 answered 200 with an honest body, reasoning that the route is valid and the
    absence is a fact about the deployed system. That was ruled a defect: **the status
    code is the machine-readable verdict, and a 200 whose body says "not found" is the
    right-typed lie for machines.** Every crawler, cache, monitor and script reads the
    type and believes the page exists — the prose being honest is what makes the
    mismatch dangerous rather than harmless.

    The media type is asserted too, because the first fix broke it: raising
    `HTTPException` gives a 404 whose `content-type` is `application/json` and whose
    body is HTML, which moves the lie to a different header instead of removing it.
    """
    response = studio_client.get("/policies/nothing.here")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "denied" in response.text
    assert "only what is deployed now" in response.text
    assert response.text.lstrip().startswith("<!doctype html"), (
        "the 404 body must be the page, not a serialised error object"
    )


def test_a_known_action_still_answers_200(studio_client: TestClient) -> None:
    """The other direction: a fix that 404s everything would pass the test above."""
    response = studio_client.get("/policies/demo.restore")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")


def test_the_absence_is_denial_sentence_survives_the_round_trip(studio_client: TestClient) -> None:
    from onedoor.studio import library as library_model

    assert library_model.ABSENCE_IS_DENIAL in studio_client.get("/policies").text


def test_the_policies_tab_is_a_link_now_that_the_screen_exists(studio_client: TestClient) -> None:
    """`shell.TABS` is the single source; this checks the flag was flipped with the
    screen rather than before or after it."""
    assert 'href="/policies"' in studio_client.get("/policies").text


# --- V3: the History register, over HTTP ------------------------------------------------


def test_the_history_page_renders_over_http(studio_client: TestClient) -> None:
    """F-A rerun against V3's routes."""
    response = studio_client.get("/history")
    assert response.status_code == 200
    assert "History" in response.text


def test_the_history_page_survives_eight_sequential_requests(studio_client: TestClient) -> None:
    for i in range(8):
        assert studio_client.get("/history").status_code == 200, f"request {i + 1} failed"


def test_filters_travel_in_the_query_string(studio_client: TestClient) -> None:
    """An auditor must be able to paste the address of what they were looking at and
    have it mean the same thing tomorrow. A filter held in memory is a view nobody else
    can reach."""
    response = studio_client.get("/history?action=demo.restore&verdict=denied")
    assert response.status_code == 200
    assert 'value="demo.restore" selected' in response.text


def test_a_missing_history_entry_answers_404(studio_client: TestClient) -> None:
    response = studio_client.get("/history/999999")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "No decision with this id" in response.text


def test_the_history_page_states_the_filter_it_cannot_offer(studio_client: TestClient) -> None:
    from onedoor.studio import history as history_model

    assert history_model.MISSING_ACTOR_FILTER in studio_client.get("/history").text


def test_no_studio_page_reaches_off_the_machine_including_the_new_ones(
    studio_client: TestClient,
) -> None:
    import re

    for path in ["/drafts", "/policies", "/history", "/state", "/verify"]:
        html = studio_client.get(path).text
        assert not re.findall(r"(?:href|src)\s*=\s*[\"'](?:https?:)?//", html), path


# --- V4: the live room, over HTTP -------------------------------------------------------


def test_the_live_state_page_renders_over_http(studio_client: TestClient) -> None:
    """F-A rerun against V4's route."""
    response = studio_client.get("/state")
    assert response.status_code == 200
    assert "Live state" in response.text
    assert "Kill switch" in response.text


def test_the_live_state_page_survives_eight_sequential_requests(studio_client: TestClient) -> None:
    for i in range(8):
        assert studio_client.get("/state").status_code == 200, f"request {i + 1} failed"


def test_the_served_live_page_offers_no_control_it_cannot_honour(
    studio_client: TestClient,
) -> None:
    """The V8(f) property checked where it matters — on the page a browser receives."""
    html = studio_client.get("/state").text
    body = html.split("<main>")[1].split("</main>")[0]
    assert "<button" not in body
    assert "<form" not in body
    assert "cannot engage or release" in body


def test_reading_the_live_page_over_http_changes_nothing(studio_client: TestClient) -> None:
    """Read-only, asserted through the server: eight requests, and the switch and the
    counters are where they were."""
    from onedoor.guardrail import killswitch

    state = studio_client.app.state.studio
    before = (
        killswitch.is_engaged(state.enforcer),
        state.enforcer.execute("SELECT COUNT(*) AS n FROM cap_counters").fetchone()["n"],
        state.enforcer.execute("SELECT COUNT(*) AS n FROM actions_audit").fetchone()["n"],
    )
    for _ in range(8):
        studio_client.get("/state")
    after = (
        killswitch.is_engaged(state.enforcer),
        state.enforcer.execute("SELECT COUNT(*) AS n FROM cap_counters").fetchone()["n"],
        state.enforcer.execute("SELECT COUNT(*) AS n FROM actions_audit").fetchone()["n"],
    )
    assert before == after


# --- V5: drafts and the ceremony, over HTTP ---------------------------------------------


def _open_draft(client: TestClient) -> str:
    response = client.post(
        "/drafts",
        content=b"title=over+http",
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return response.headers["location"].rsplit("/", 1)[-1]


def test_the_drafts_page_renders_over_http(studio_client: TestClient) -> None:
    """F-A rerun against V5's routes."""
    response = studio_client.get("/drafts")
    assert response.status_code == 200
    assert "Drafts" in response.text


def test_the_drafts_page_survives_eight_sequential_requests(studio_client: TestClient) -> None:
    for i in range(8):
        assert studio_client.get("/drafts").status_code == 200, f"request {i + 1} failed"


def test_a_browser_form_opens_a_draft_and_lands_on_it(studio_client: TestClient) -> None:
    """F-G's content-type dispatch, unchanged: a browser gets a redirect to the thing it
    made, and the JSON caller is untouched."""
    draft_id = _open_draft(studio_client)
    page = studio_client.get(f"/drafts/{draft_id}")
    assert page.status_code == 200
    assert "over http" in page.text


def test_the_json_caller_still_gets_json(studio_client: TestClient) -> None:
    response = studio_client.post("/drafts?title=api")
    assert response.status_code == 200
    assert "draft_id" in response.json()


def test_the_ceremony_is_a_page_before_it_is_an_action(studio_client: TestClient) -> None:
    """A GET that changes nothing. Splitting the reading from the doing is the whole
    reason this is a page and not a button."""
    draft_id = _open_draft(studio_client)
    before = studio_client.app.state.studio.enforcer.execute(
        "SELECT version_hash FROM policy_current WHERE id=1"
    ).fetchone()["version_hash"]
    response = studio_client.get(f"/drafts/{draft_id}/ratify")
    assert response.status_code == 200
    after = studio_client.app.state.studio.enforcer.execute(
        "SELECT version_hash FROM policy_current WHERE id=1"
    ).fetchone()["version_hash"]
    assert before == after, "reading the ceremony page ratified something"


def test_ratifying_without_a_signed_in_session_is_refused_even_with_a_note(
    studio_client: TestClient,
) -> None:
    """onedoor 0.16: a session note no longer ratifies. Without a signed-in session the
    ceremony answers 401 and applies nothing, whatever note is sent."""
    draft_id = _open_draft(studio_client)
    enforcer = studio_client.app.state.studio.enforcer
    sealed_before = enforcer.execute("SELECT COUNT(*) FROM ratifications").fetchone()[0]
    response = studio_client.post(
        f"/drafts/{draft_id}/ratify",
        content=b"session=tester",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 401
    assert "Nothing was applied" in response.text
    assert "signed-in session" in response.text
    assert enforcer.execute("SELECT COUNT(*) FROM ratifications").fetchone()[0] == sealed_before


def test_the_ceremony_page_without_a_signed_in_session_offers_no_ratify(
    studio_client: TestClient,
) -> None:
    """The page still shows what would be ratified, read-only, and offers no way to send a
    ratification without a signed-in session."""
    import html

    from onedoor.studio import drafts

    draft_id = _open_draft(studio_client)
    page = studio_client.get(f"/drafts/{draft_id}/ratify")
    assert page.status_code == 200
    text = html.unescape(page.text)
    assert "Ratifying needs a signed-in session" in text
    assert drafts.IRREVERSIBLE in text
    assert f'action="/drafts/{draft_id}/ratify"' not in text
    assert 'name="session"' not in text


def test_a_receipt_sealed_with_a_session_note_still_shows_it_after_c3(
    studio_client: TestClient, signed_in_studio_client: TestClient
) -> None:
    """A receipt sealed with a session note, as a 0.15 store holds them, is unchanged from
    0.16 on: its receipt page, signed in or not, shows the note it recorded and never
    shows it as a signed-in account's."""
    import html

    state = studio_client.app.state.studio
    draft_id = _open_draft(studio_client)
    outcome = server.ratify_draft(state, draft_id, session="desk-1")
    assert outcome.ratified, outcome.message
    digest = outcome.receipt.sealed()["ratification_digest"]

    for client in (studio_client, signed_in_studio_client):
        page = client.get(f"/verify/{digest}")
        assert page.status_code == 200
        text = html.unescape(page.text)
        assert '"ratified_by_session": "desk-1"' in text
        assert '"ratified_by_user": null' in text
        assert "signed in as" not in text


def test_a_refused_ratification_answers_409_and_says_why(
    signed_in_studio_client: TestClient,
) -> None:
    """Status, media type and body are one statement. A refusal is not a server
    error and not a success -- the request was well-formed and the engine declined it.
    """
    from onedoor.guardrail import policy_loader
    from onedoor.guardrail.models import Bounds, Policy, Tier

    draft_id = _open_draft(signed_in_studio_client)
    policy_loader.upsert(
        signed_in_studio_client.app.state.studio.enforcer,
        Policy(
            action_type="moved.the.base",
            tier=Tier.OBSERVE,
            dry_run=False,
            compensating_command="",
            bounds=Bounds(strict_params=False),
        ),
    )
    response = signed_in_studio_client.post(
        f"/drafts/{draft_id}/ratify",
        content=b"",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 409
    assert response.headers["content-type"].startswith("text/html")
    assert "Nothing was applied" in response.text


def test_a_repin_recomputes_and_lands_back_on_the_draft(studio_client: TestClient) -> None:
    from onedoor.guardrail import policy_loader
    from onedoor.guardrail.models import Bounds, Policy, Tier

    draft_id = _open_draft(studio_client)
    policy_loader.upsert(
        studio_client.app.state.studio.enforcer,
        Policy(
            action_type="moved.again",
            tier=Tier.OBSERVE,
            dry_run=False,
            compensating_command="",
            bounds=Bounds(strict_params=False),
        ),
    )
    stale = studio_client.get(f"/drafts/{draft_id}")
    assert "no longer in force" in stale.text

    response = studio_client.post(f"/drafts/{draft_id}/repin", follow_redirects=False)
    assert response.status_code == 303
    assert studio_client.get(f"/drafts/{draft_id}").status_code == 200
    assert "no longer in force" not in studio_client.get(f"/drafts/{draft_id}").text


def test_an_unknown_draft_answers_404_on_every_route(studio_client: TestClient) -> None:
    for path in ("/drafts/nope", "/drafts/nope/ratify"):
        response = studio_client.get(path)
        assert response.status_code == 404, path
        assert response.headers["content-type"].startswith("text/html"), path


def test_the_honesty_footnote_survives_the_round_trip(studio_client: TestClient) -> None:
    from html import escape

    from onedoor.studio import validate

    draft_id = _open_draft(studio_client)
    for path in (f"/drafts/{draft_id}", f"/drafts/{draft_id}/ratify"):
        assert escape(validate.INCOMPLETE_NOTICE) in studio_client.get(path).text, path


# --- V6: the flagship, over HTTP ---------------------------------------------------------


def _one_decision(client: TestClient) -> tuple[int, str, str]:
    """Decide once under a tight cap, then loosen it. Returns (row id, tight, loose)."""
    from uuid import uuid4

    from onedoor.guardrail import policy_loader
    from onedoor.guardrail.decision import decide_and_reserve
    from onedoor.guardrail.models import ActionRequest, Bounds, Caps, Policy, Source, Tier
    from onedoor.store.clock import now_utc

    state = client.app.state.studio

    def capped(eur_day: str) -> str:
        policy_loader.upsert(
            state.enforcer,
            Policy(
                action_type="payments.transfer",
                tier=Tier.AUTO_CAPPED,
                dry_run=False,
                compensating_command="payments.reverse",
                cost_param="amount_eur",
                caps=Caps(eur_day=eur_day),
                bounds=Bounds(required=["amount_eur"], strict_params=False),
            ),
        )
        return policy_loader.current_version(state.enforcer)

    tight = capped("100.00")
    request = ActionRequest(
        request_id=uuid4(),
        action_type="payments.transfer",
        params={"amount_eur": "400.00"},
        source=Source.LLM,
        rationale="served",
        created_at=now_utc(),
    )
    decide_and_reserve(request, conn=state.enforcer, config=state.config, now=request.created_at)
    loose = capped("5000.00")
    row_id = int(
        state.enforcer.execute(
            "SELECT id FROM actions_audit WHERE kind='decision' ORDER BY id DESC LIMIT 1"
        ).fetchone()["id"]
    )
    return row_id, tight, loose


def test_the_flagship_appears_on_the_history_detail_page(studio_client: TestClient) -> None:
    """V6: *put it where nobody can miss it.*"""
    row_id, _tight, _loose = _one_decision(studio_client)
    response = studio_client.get(f"/history/{row_id}")
    assert response.status_code == 200
    assert "Re-evaluate under version" in response.text


def test_re_evaluating_over_http_shows_the_answer_changing(studio_client: TestClient) -> None:
    """The one click the product is sold on."""
    row_id, _tight, loose = _one_decision(studio_client)
    response = studio_client.get(f"/history/{row_id}?against={loose}")
    assert response.status_code == 200
    assert "the answer would have changed" in response.text
    assert "Decided then" in response.text and "Would be now" in response.text


def test_re_evaluating_under_the_deciding_version_agrees(studio_client: TestClient) -> None:
    row_id, tight, _loose = _one_decision(studio_client)
    response = studio_client.get(f"/history/{row_id}?against={tight}")
    assert "the answer would have been the same" in response.text


def test_the_served_page_names_both_versions(studio_client: TestClient) -> None:
    """Both versions named, checked on the bytes a browser receives."""
    from onedoor.studio import shell as shell_module

    row_id, tight, loose = _one_decision(studio_client)
    text = studio_client.get(f"/history/{row_id}?against={loose}").text
    assert shell_module.short_digest(tight) in text
    assert shell_module.short_digest(loose) in text


def test_the_served_page_wears_the_would_have_sentence(studio_client: TestClient) -> None:
    from html import escape

    from onedoor.studio import reevaluate as reevaluate_module

    row_id, _tight, loose = _one_decision(studio_client)
    for query in ("", f"?against={loose}"):
        text = studio_client.get(f"/history/{row_id}{query}").text
        assert escape(reevaluate_module.WOULD_HAVE) in text, query


def test_an_unretrievable_version_over_http_shows_no_verdict(studio_client: TestClient) -> None:
    row_id, _tight, _loose = _one_decision(studio_client)
    text = studio_client.get(f"/history/{row_id}?against={'de' * 32}").text
    assert "not retrievable" in text
    assert "would have been the same" not in text
    assert "would have changed" not in text


def test_re_evaluating_over_http_writes_nothing(studio_client: TestClient) -> None:
    """The flagship runs a decision function. Eight requests must leave the ledger, the
    counters and the version pointer exactly where they were."""
    from onedoor.guardrail import policy_loader

    row_id, _tight, loose = _one_decision(studio_client)
    state = studio_client.app.state.studio

    def snapshot() -> tuple:
        return (
            state.enforcer.execute("SELECT COUNT(*) AS n FROM actions_audit").fetchone()["n"],
            state.enforcer.execute("SELECT COUNT(*) AS n FROM cap_counters").fetchone()["n"],
            policy_loader.current_version(state.enforcer),
        )

    before = snapshot()
    for _ in range(8):
        assert studio_client.get(f"/history/{row_id}?against={loose}").status_code == 200
    assert snapshot() == before


# --- V7: the editor, over HTTP ------------------------------------------------------------


def _post(client: TestClient, path: str, body: str, **kw):
    return client.post(
        path,
        content=body.encode("utf-8"),
        headers={"content-type": "application/x-www-form-urlencoded"},
        **kw,
    )


def test_the_editor_page_renders_over_http(studio_client: TestClient) -> None:
    """F-A rerun against V7's routes."""
    draft_id = _open_draft(studio_client)
    response = studio_client.get(f"/drafts/{draft_id}/edit/demo.restore")
    assert response.status_code == 200
    assert "Guided" in response.text and "The rule" in response.text


def test_the_editor_page_survives_eight_sequential_requests(studio_client: TestClient) -> None:
    draft_id = _open_draft(studio_client)
    for i in range(8):
        assert studio_client.get(f"/drafts/{draft_id}/edit/demo.restore").status_code == 200, (
            f"request {i + 1} failed"
        )


def test_saving_from_the_form_updates_both_panes(studio_client: TestClient) -> None:
    """The round trip that makes "always in sync" true: one parse, two renderings."""
    draft_id = _open_draft(studio_client)
    saved = _post(
        studio_client,
        f"/drafts/{draft_id}/edit/demo.restore",
        "pane=form&action_type=demo.restore&tier=3&caps.eur_day=750.00",
        follow_redirects=False,
    )
    assert saved.status_code == 303
    text = studio_client.get(f"/drafts/{draft_id}/edit/demo.restore").text
    assert text.count("750") >= 2, "the two panes do not both show the saved value"


def test_a_bad_raw_pane_answers_400_and_writes_nothing(studio_client: TestClient) -> None:
    """The operator's text is not silently dropped and the draft is not half-saved."""
    from onedoor.studio import store as store_module

    draft_id = _open_draft(studio_client)
    state = studio_client.app.state.studio
    before = store_module.load(state.studio, draft_id).policies

    response = _post(studio_client, f"/drafts/{draft_id}/edit/demo.restore", "pane=raw&raw=%7Bnope")
    assert response.status_code == 400
    assert "not saved" in response.text
    assert "The draft is unchanged" in response.text
    assert store_module.load(state.studio, draft_id).policies == before


def test_editing_a_draft_never_touches_the_rules_in_force(studio_client: TestClient) -> None:
    """Fence post one, checked through the server: the enforcer store is untouched by
    every route on this page."""
    from onedoor.guardrail import policy_loader

    draft_id = _open_draft(studio_client)
    state = studio_client.app.state.studio
    before = (
        policy_loader.current_version(state.enforcer),
        state.enforcer.execute("SELECT caps_json FROM policies").fetchone()[0],
    )
    _post(
        studio_client,
        f"/drafts/{draft_id}/edit/demo.restore",
        "pane=form&action_type=demo.restore&tier=3&caps.eur_day=9999.00",
        follow_redirects=False,
    )
    after = (
        policy_loader.current_version(state.enforcer),
        state.enforcer.execute("SELECT caps_json FROM policies").fetchone()[0],
    )
    assert before == after


def test_the_nd054_note_survives_the_round_trip(studio_client: TestClient) -> None:
    from html import escape

    from onedoor.studio import editor as editor_module

    draft_id = _open_draft(studio_client)
    text = studio_client.get(f"/drafts/{draft_id}/edit/demo.restore").text
    assert escape(editor_module.DECIMAL_DIVERGENCE) in text


def test_a_rule_the_draft_does_not_have_answers_404(studio_client: TestClient) -> None:
    draft_id = _open_draft(studio_client)
    response = studio_client.get(f"/drafts/{draft_id}/edit/nothing.here")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
