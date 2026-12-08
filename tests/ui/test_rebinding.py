"""The Host/Origin DNS-rebinding defense `onedoor ui` installs on both of its
listeners (design note 014, section 4 / v3 amendment 1): a wrong `Host`
refuses outright, and a state-changing request (POST) additionally needs a
matching `Origin` -- a cookie tossed by another process sharing this same
loopback cookie jar can never forge that header, only the cookie.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from onedoor.ui.rebinding import expected_hosts, expected_origins, install_rebinding_guard

PORT = 8787


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/write")
    def write() -> dict[str, bool]:
        return {"ok": True}

    install_rebinding_guard(app, port=PORT)
    return app


def test_expected_hosts_names_all_three_loopback_forms() -> None:
    assert expected_hosts(PORT) == {
        f"127.0.0.1:{PORT}",
        f"localhost:{PORT}",
        f"[::1]:{PORT}",
    }


def test_expected_origins_is_http_only_for_each_expected_host() -> None:
    assert expected_origins(PORT) == {
        f"http://127.0.0.1:{PORT}",
        f"http://localhost:{PORT}",
        f"http://[::1]:{PORT}",
    }


def test_ipv6_loopback_is_accepted_the_same_as_the_other_two_forms() -> None:
    """Review ask: `require_loopback` and this guard must agree on `::1`
    -- `onedoor.studio.server.require_loopback` already accepts it as a
    bind choice, but this guard's own `Host`/`Origin` allowlist never
    did, so a listener actually bound to `::1` would have refused every
    real request reaching it (a browser connecting to
    `http://[::1]:<port>/` sends `Host: [::1]:<port>`, the bracketed
    form, which never matched anything here before this fix)."""
    client = TestClient(_app())
    get_resp = client.get("/ping", headers={"host": f"[::1]:{PORT}"})
    assert get_resp.status_code == 200

    post_resp = client.post(
        "/write",
        headers={"host": f"[::1]:{PORT}", "origin": f"http://[::1]:{PORT}"},
    )
    assert post_resp.status_code == 200


def test_the_legitimate_same_origin_get_passes() -> None:
    client = TestClient(_app())
    r = client.get("/ping", headers={"host": f"127.0.0.1:{PORT}"})
    assert r.status_code == 200


def test_localhost_is_also_accepted_on_the_same_port() -> None:
    client = TestClient(_app())
    r = client.get("/ping", headers={"host": f"localhost:{PORT}"})
    assert r.status_code == 200


def test_a_forged_host_header_is_refused() -> None:
    client = TestClient(_app())
    r = client.get("/ping", headers={"host": "evil.example"})
    assert r.status_code == 400


def test_a_host_naming_the_right_name_but_wrong_port_is_refused() -> None:
    client = TestClient(_app())
    r = client.get("/ping", headers={"host": "127.0.0.1:9999"})
    assert r.status_code == 400


def test_a_post_with_the_right_host_and_a_cross_origin_origin_is_refused() -> None:
    client = TestClient(_app())
    r = client.post(
        "/write",
        headers={"host": f"127.0.0.1:{PORT}", "origin": "http://attacker.example"},
    )
    assert r.status_code == 400


def test_a_post_with_a_missing_origin_is_refused() -> None:
    client = TestClient(_app())
    r = client.post("/write", headers={"host": f"127.0.0.1:{PORT}"})
    assert r.status_code == 400


def test_a_post_with_the_matching_host_and_origin_passes() -> None:
    client = TestClient(_app())
    r = client.post(
        "/write",
        headers={"host": f"127.0.0.1:{PORT}", "origin": f"http://127.0.0.1:{PORT}"},
    )
    assert r.status_code == 200


def test_a_get_needs_no_origin_at_all() -> None:
    """Only state-changing methods carry the Origin requirement -- a GET
    from the legitimate origin, with no Origin header at all (as a plain
    top-level navigation sends), still passes on Host alone."""
    client = TestClient(_app())
    r = client.get("/ping", headers={"host": f"127.0.0.1:{PORT}"})
    assert r.status_code == 200
    assert "origin" not in r.request.headers


# --- require_origin=False: the bearer-key service's own, looser rule ---------


def _app_require_origin_false() -> FastAPI:
    """The service's own wiring (`onedoor.ui._service_entry`): Host is
    still checked unconditionally, but a MISSING Origin on a
    state-changing request is let through -- curl, an SDK, an agent never
    send one. A PRESENT, mismatched Origin is still refused either way."""
    app = FastAPI()

    @app.post("/write")
    def write() -> dict[str, bool]:
        return {"ok": True}

    install_rebinding_guard(app, port=PORT, require_origin=False)
    return app


def test_require_origin_false_a_missing_origin_passes() -> None:
    """The exact case design note 014 slice 8's own review caught: a
    valid bearer-key POST with no Origin header at all must not be
    refused under `onedoor ui`'s service child."""
    client = TestClient(_app_require_origin_false())
    r = client.post("/write", headers={"host": f"127.0.0.1:{PORT}"})
    assert r.status_code == 200


def test_require_origin_false_a_mismatched_origin_is_still_refused() -> None:
    """Looser on absence, never on a forged value -- a present Origin
    still has to match, exactly as it does when require_origin=True."""
    client = TestClient(_app_require_origin_false())
    r = client.post(
        "/write",
        headers={"host": f"127.0.0.1:{PORT}", "origin": "http://attacker.example"},
    )
    assert r.status_code == 400


def test_require_origin_false_a_matching_origin_still_passes() -> None:
    client = TestClient(_app_require_origin_false())
    r = client.post(
        "/write",
        headers={"host": f"127.0.0.1:{PORT}", "origin": f"http://127.0.0.1:{PORT}"},
    )
    assert r.status_code == 200


def test_require_origin_false_a_forged_host_is_still_refused() -> None:
    """require_origin changes only what an absent Origin means -- Host is
    unconditional, with or without it."""
    client = TestClient(_app_require_origin_false())
    r = client.post(
        "/write",
        headers={"host": "evil.example", "origin": f"http://127.0.0.1:{PORT}"},
    )
    assert r.status_code == 400


def test_require_origin_true_is_still_the_default() -> None:
    """A caller that never heard of this parameter (every pre-slice-8
    call site except `_service_entry`) keeps today's stricter behavior
    unchanged."""
    app = FastAPI()

    @app.post("/write")
    def write() -> dict[str, bool]:
        return {"ok": True}

    install_rebinding_guard(app, port=PORT)
    client = TestClient(app)
    r = client.post("/write", headers={"host": f"127.0.0.1:{PORT}"})
    assert r.status_code == 400
