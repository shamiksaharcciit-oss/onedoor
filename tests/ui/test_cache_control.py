"""`install_no_store_headers` (review ask: `Cache-Control: no-store` on
every response from the management UX -- found missing entirely before
this fix, on a screen that renders a key's raw value and every form's
own CSRF token)."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from onedoor.ui.cache_control import install_no_store_headers


def test_every_response_carries_no_store() -> None:
    app = FastAPI()

    @app.get("/ok")
    def _ok() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/refused")
    def _refused() -> dict[str, bool]:
        # A real route-level refusal, the shape every UX route here actually
        # uses (an explicit error Response), never a bare unhandled
        # exception -- which Starlette's OWN error middleware answers
        # OUTSIDE every user middleware, this one included, and is not
        # what the review ask (or any real route in this app) is about.
        raise HTTPException(status_code=403, detail="refused")

    install_no_store_headers(app)
    client = TestClient(app)

    ok_resp = client.get("/ok")
    assert ok_resp.status_code == 200
    assert ok_resp.headers["cache-control"] == "no-store"

    refused_resp = client.get("/refused")
    assert refused_resp.status_code == 403
    assert refused_resp.headers["cache-control"] == "no-store"


def test_a_404_still_carries_no_store() -> None:
    app = FastAPI()
    install_no_store_headers(app)
    client = TestClient(app)
    resp = client.get("/nothing-here")
    assert resp.status_code == 404
    assert resp.headers["cache-control"] == "no-store"
