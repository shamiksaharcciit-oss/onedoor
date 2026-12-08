"""The route-to-role table (design note 014, section 3, slice 4): fails
closed, and is checked for completeness against the app's own ACTUAL
registered routes -- not just the paths this file's author remembered to
list -- so a future route added with no table entry fails this test
rather than silently defaulting open.
"""

from __future__ import annotations

import pytest

from onedoor.accounts import AccountStore, SetupCode
from onedoor.service import keys as key_fingerprint
from onedoor.service.key_store import KeyStore
from onedoor.service.key_store import open_store as open_key_store
from onedoor.studio import server
from onedoor.ui.auth import install_auth_routes
from onedoor.ui.key_routes import install_key_routes
from onedoor.ui.killswitch_routes import install_killswitch_routes
from onedoor.ui.roles import PUBLIC, ROUTE_ROLES, NoRouteTableEntry, Role, role_for, satisfies


def test_role_for_an_unmapped_route_refuses_rather_than_defaulting_open() -> None:
    with pytest.raises(NoRouteTableEntry):
        role_for("GET", "/this/route/does/not/exist")


def test_role_for_is_case_insensitive_on_method() -> None:
    assert role_for("get", "/drafts") == role_for("GET", "/drafts")


@pytest.mark.parametrize(
    ("have", "required", "allowed"),
    [
        (Role.VIEWER, Role.VIEWER, True),
        (Role.VIEWER, Role.OPERATOR, False),
        (Role.VIEWER, Role.ADMIN, False),
        (Role.OPERATOR, Role.VIEWER, True),
        (Role.OPERATOR, Role.OPERATOR, True),
        (Role.OPERATOR, Role.ADMIN, False),
        (Role.ADMIN, Role.VIEWER, True),
        (Role.ADMIN, Role.OPERATOR, True),
        (Role.ADMIN, Role.ADMIN, True),
    ],
)
def test_satisfies_admin_includes_everything_no_other_nesting(
    have: Role, required: Role, allowed: bool
) -> None:
    assert satisfies(have.value, required) is allowed


def test_satisfies_an_unknown_role_string_is_refused() -> None:
    assert satisfies("not-a-real-role", Role.VIEWER) is False


def test_the_legacy_ratify_route_maps_the_same_as_its_replacement() -> None:
    assert role_for("POST", "/draft/{draft_id}/ratify") == role_for(
        "POST", "/drafts/{draft_id}/ratify"
    )


def test_the_legacy_repin_route_maps_the_same_as_its_replacement() -> None:
    assert role_for("POST", "/draft/{draft_id}/repin") == role_for(
        "POST", "/drafts/{draft_id}/repin"
    )


def test_ratify_is_operator_not_admin() -> None:
    """Operator's own distinguishing capability (design note 014, section
    3: "operator (also ratify)")."""
    assert role_for("POST", "/drafts/{draft_id}/ratify") == Role.OPERATOR


def test_authoring_a_draft_is_admin_not_operator() -> None:
    """An operator may approve (ratify) a draft someone else prepared,
    but may not author one -- the two-person separation this table
    encodes."""
    for method, path in [
        ("POST", "/drafts"),
        ("POST", "/drafts/upload"),
        ("POST", "/drafts/{draft_id}/validate"),
        ("POST", "/drafts/{draft_id}/repin"),
        ("POST", "/drafts/{draft_id}/edit/{action_type}"),
    ]:
        assert role_for(method, path) == Role.ADMIN


def test_reading_is_viewer() -> None:
    for method, path in [
        ("GET", "/drafts"),
        ("GET", "/drafts/{draft_id}"),
        ("GET", "/history"),
        ("GET", "/verify"),
        ("GET", "/state"),
    ]:
        assert role_for(method, path) == Role.VIEWER


# --- completeness against the app's own ACTUAL registered routes ---------------------


@pytest.fixture
def real_app_routes(tmp_path):
    """Every `(method, path)` pair FastAPI itself has registered on the
    real app -- Studio's existing routes plus this slice's own
    `/setup`/`/signin`/`/signout` -- read from `app.routes`, never a
    hand-maintained list that could drift from what the app actually
    serves.
    """
    state = server.open_state(str(tmp_path / "onedoor.db"), str(tmp_path / "studio.db"))
    key_store_conn = open_key_store(str(tmp_path / "keys.db"))
    try:
        accounts_store = AccountStore(state.studio)
        app = server.create_app(state)
        install_auth_routes(
            app, port=8787, accounts_store=accounts_store, setup_code=SetupCode.generate()
        )
        key_store = KeyStore(
            key_store_conn, secret=key_fingerprint.load_secret(str(tmp_path / "keys.db"))
        )
        install_key_routes(
            app, accounts_store=accounts_store, key_store=key_store, audit_conn=state.studio
        )
        install_killswitch_routes(
            app,
            accounts_store=accounts_store,
            service_base_url="http://127.0.0.1:8099",
            engage_key="irrelevant-for-this-fixture",
        )
        pairs: set[tuple[str, str]] = set()
        for route in app.routes:
            methods = getattr(route, "methods", None) or []
            path = getattr(route, "path", None)
            if path is None:
                continue
            for method in methods:
                pairs.add((method, path))
        yield pairs
    finally:
        key_store_conn.close()
        state.close()


def test_every_real_registered_route_has_a_table_entry(
    real_app_routes: set[tuple[str, str]],
) -> None:
    """The one test this slice exists for: a route FastAPI actually
    serves with no entry in ROUTE_ROLES fails HERE, not silently at
    request time in production."""
    missing = sorted(pair for pair in real_app_routes if pair not in ROUTE_ROLES)
    assert not missing, f"registered routes with no role-table entry: {missing}"


def test_the_table_has_no_stale_entries_for_routes_that_no_longer_exist(
    real_app_routes: set[tuple[str, str]],
) -> None:
    """The reverse check: a renamed or removed route whose old entry
    lingers is a different, harmless-at-request-time kind of drift from a
    missing entry (which is unsafe at request time) -- worth keeping the
    table honest about either way."""
    stale = sorted(pair for pair in ROUTE_ROLES if pair not in real_app_routes)
    assert not stale, f"table entries for routes the app no longer registers: {stale}"


def test_every_table_entry_is_either_a_role_or_public() -> None:
    for (method, path), value in ROUTE_ROLES.items():
        assert value == PUBLIC or isinstance(value, Role), (
            f"{method} {path} maps to {value!r}, neither a Role nor PUBLIC"
        )
