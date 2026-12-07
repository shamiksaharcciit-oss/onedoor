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


def test_expected_hosts_names_both_loopback_forms() -> None:
    assert expected_hosts(PORT) == {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def test_expected_origins_is_http_only_for_each_expected_host() -> None:
    assert expected_origins(PORT) == {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}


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
