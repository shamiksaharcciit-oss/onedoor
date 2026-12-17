"""The growth record in the store (S3): the loader wiring, the record, the start-up check,
the install command and the export.

Real stores with every migration applied, a real policy file carrying a `growth:` section,
and the real loader, as a deployment boots.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from onedoor.accounts import AccountStore
from onedoor.growth import __main__ as growth_cli
from onedoor.growth import admin, checker, record
from onedoor.guardrail import policy_loader
from onedoor.store.db import Database
from onedoor.studio.store import open_store

POLICIES = Path(__file__).resolve().parent / "policy_format" / "policies"
RULE = {"version": "1", "production": "install-or-grow", "composition_check": "C0"}
SECRET = b"a-test-fingerprint-secret"
ADMIN = "alice"
PASSWORD = "a long enough test password 1"


def _growth_section() -> dict[str, Any]:
    return {
        "ingest": {
            "oneloop_policy": "ingest-growth.yaml",
            "tools_are_privileges": False,
            "instruments": {
                "parse_error_rate": ["ops-metrics"],
                "exam_pass_rate": ["ops-metrics"],
                "operator.install": ["operator"],
            },
            "rules": {
                rule: {
                    **RULE,
                    "tier": "confirm" if rule in ("R-install", "R-grow", "R-promote") else "auto",
                }
                for rule in ("R-install", "R-grow", "R-promote", "R-remove", "R-requalify")
            },
            "requesters": ["ingest-govern"],
            "capabilities": {"chunk.write": "write:chunks", "doc.read": "read"},
            "console": {"url": "http://127.0.0.1:9", "token_env": "ONEDOOR_TEST_CONSOLE_TOKEN"},
        }
    }


def _write_policy(folder: Path, *, growth: bool = True) -> Path:
    doc: dict[str, Any] = {"policies": []}
    if growth:
        doc["growth"] = _growth_section()
    path = folder / "policies.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return path


@pytest.fixture
def deployment(tmp_path: Path) -> Path:
    shutil.copy(POLICIES / "ingest-growth.yaml", tmp_path / "ingest-growth.yaml")
    _write_policy(tmp_path)
    return tmp_path


def _boot(folder: Path) -> sqlite3.Connection:
    """What a deployment does at start: migrate, load the policy file, record its version."""
    db = Database(str(folder / "service.db"))
    db.init()
    conn = db.connect()
    policy_loader.load_file(conn, folder / "policies.yaml")
    return conn


def _install(conn: sqlite3.Connection) -> list[str]:
    version = policy_loader.current_version(conn)
    assert version is not None
    return admin.install(
        conn, "ingest", admin_username=ADMIN, secret=SECRET, policy_version=version
    )


def _inputs(conn: sqlite3.Connection) -> record.Inputs:
    return record.Inputs.from_replay_inputs(admin.load_workflow(conn, "ingest").replay_inputs)


# --- the loader and the snapshot -------------------------------------------------------------


def test_the_loader_stores_the_workflow_with_its_derived_inputs(deployment: Path) -> None:
    conn = _boot(deployment)
    workflow = admin.load_workflow(conn, "ingest")
    assert workflow.replay_inputs["catalogue"]["chunker.grown"] == ["read", "write:chunks"]
    file_sha = (
        __import__("hashlib").sha256((deployment / "ingest-growth.yaml").read_bytes()).hexdigest()
    )
    assert workflow.oneloop_sha256 == file_sha


def test_a_policy_set_without_growth_keeps_its_hash_shape(tmp_path: Path) -> None:
    """No growth workflow, no `growth` member: the snapshot, and so the hash, of a policy set
    without one is exactly what it was before the growth gate existed."""
    _write_policy(tmp_path, growth=False)
    conn = _boot(tmp_path)
    assert set(json.loads(policy_loader._normalized_snapshot(conn))) == {"policies", "effects"}


def test_a_boot_records_a_version_naming_the_growth_configuration(deployment: Path) -> None:
    """The loader takes the snapshot itself after writing the growth rows: a boot alone,
    with no later policy edit, puts the growth configuration in the version in force."""
    conn = _boot(deployment)
    version = policy_loader.current_version(conn)
    assert version is not None
    snapshot = json.loads(policy_loader.snapshot_for(conn, version) or "{}")
    assert [w["workflow"] for w in snapshot["growth"]] == ["ingest"]


def test_the_growth_section_and_the_oneloop_file_are_in_the_policy_version(
    deployment: Path,
) -> None:
    conn = _boot(deployment)
    first = policy_loader.current_version(conn)
    snapshot = json.loads(policy_loader.snapshot_for(conn, first or "") or "{}")
    assert [w["workflow"] for w in snapshot["growth"]] == ["ingest"]
    conn.close()
    text = (deployment / "ingest-growth.yaml").read_text(encoding="utf-8")
    (deployment / "ingest-growth.yaml").write_text(
        text.replace("budget: 2", "budget: 3"), encoding="utf-8"
    )
    second = policy_loader.current_version(_boot(deployment))
    assert second != first, "a change to the upstream policy file is a policy change"


# --- install -------------------------------------------------------------------------------


def test_install_writes_spawn_promote_route_for_each_installed_node(deployment: Path) -> None:
    conn = _boot(deployment)
    written = _install(conn)
    events = record.events(conn, "ingest")
    assert [e["event_id"] for e in events] == written
    assert [(e["kind"], e["rule"]["id"]) for e in events] == [
        ("spawn", "R-install"),
        ("promote", "R-promote"),
        ("route", "R-install"),
    ] * 2
    assert [e["payload"]["installed"] for e in events if e["kind"] == "spawn"] == [
        "chunker-generic",
        "embedder",
    ]
    for event in events:
        assert event["approval"]["tier"] == "confirm"
        assert event["approval"]["verdict"] == "permit"
        assert event["condition"]["instrument"] == "operator.install"
        assert event["condition"]["writable_by"] == ["operator"]
        assert event["approval"]["ratifier"].startswith("principal:onedoor-admin:")
        assert ADMIN not in json.dumps(event), "the pseudonym never carries the username"
    state = record.verify(conn, "ingest", _inputs(conn))
    result = state.result()
    assert (result["nodes"], result["edges"], result["quarantine"]) == (2, 4, 0)


def test_install_runs_once_and_every_run_is_logged(deployment: Path) -> None:
    conn = _boot(deployment)
    _install(conn)
    with pytest.raises(admin.GrowthAdminError):
        _install(conn)
    log = [
        (r["command"], r["outcome"])
        for r in conn.execute("SELECT * FROM growth_admin_log ORDER BY id")
    ]
    assert log == [("install", "written"), ("install", "refused")]
    assert len(record.events(conn, "ingest")) == 6


def test_install_refuses_after_an_upload(deployment: Path) -> None:
    conn = _boot(deployment)
    conn.execute(
        "INSERT INTO growth_workflow_state (workflow, state, anchor_events, updated_at) "
        "VALUES ('ingest', 'normal', 3, 'now')"
    )
    with pytest.raises(admin.GrowthAdminError):
        _install(conn)
    assert record.events(conn, "ingest") == []


def test_the_admin_pseudonym_is_keyed_and_stable() -> None:
    one = admin.admin_principal(ADMIN, SECRET)
    assert one == admin.admin_principal(ADMIN, SECRET)
    assert one != admin.admin_principal(ADMIN, b"another secret")
    assert one != admin.admin_principal("bob", SECRET)
    assert len(one.removeprefix("principal:onedoor-admin:")) == 16


# --- the record and its two views ----------------------------------------------------------


def test_an_event_that_would_not_replay_is_not_written(deployment: Path) -> None:
    conn = _boot(deployment)
    _install(conn)
    bad = dict(record.events(conn, "ingest")[0])
    bad["event_id"] = "something-new"
    with pytest.raises(record.GrowthRecordError):
        record.append(conn, "ingest", bad, _inputs(conn))
    assert len(record.events(conn, "ingest")) == 6


def test_the_record_is_append_only(deployment: Path) -> None:
    conn = _boot(deployment)
    _install(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM growth_events WHERE workflow='ingest'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE growth_events SET verdict='deny'")


@pytest.mark.parametrize(
    "tamper",
    [
        "UPDATE growth_nodes SET status='reversed' WHERE rowid = (SELECT min(rowid) FROM growth_nodes)",
        "DELETE FROM growth_edges WHERE rowid = (SELECT min(rowid) FROM growth_edges)",
        "INSERT INTO growth_spend (workflow, rule_id, spent) VALUES ('ingest', 'R-grow', 1)",
    ],
)
def test_a_boot_refuses_a_graph_or_spend_that_differs_from_the_replay(
    deployment: Path, tamper: str
) -> None:
    conn = _boot(deployment)
    _install(conn)
    conn.execute(tamper)
    conn.commit()
    conn.close()
    with pytest.raises(record.GrowthRecordError):
        _boot(deployment)


def test_a_policy_the_existing_record_cannot_satisfy_refuses_the_load(deployment: Path) -> None:
    conn = _boot(deployment)
    _install(conn)
    conn.close()
    text = (deployment / "ingest-growth.yaml").read_text(encoding="utf-8")
    narrower = text.replace('"write:vectors"]', "]").replace(
        'embedder: [read, "write:vectors"]', "embedder: [read]"
    )
    assert narrower != text
    (deployment / "ingest-growth.yaml").write_text(narrower, encoding="utf-8")
    with pytest.raises(ValueError, match="does not replay under this policy"):
        _boot(deployment)


# --- export --------------------------------------------------------------------------------


def test_the_export_replays_ok_with_the_stored_graph(deployment: Path) -> None:
    conn = _boot(deployment)
    _install(conn)
    fixture, catalogue = admin.export(conn, "ingest")
    result = checker.replay(fixture, catalogue)
    assert result["outcome"] == "ok"
    assert result["graph_digest"] == record.graph_digest(conn, "ingest", fixture["root_privilege"])


# --- the command line ------------------------------------------------------------------------


def _studio_with_admin(folder: Path) -> Path:
    path = folder / "studio.db"
    studio = open_store(path)
    AccountStore(studio).create(ADMIN, PASSWORD.encode("utf-8"), role="admin", actor="test")
    studio.commit()
    studio.close()
    return path


def test_the_cli_installs_with_the_admins_password_then_exports(
    deployment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEDOOR_KEY_FINGERPRINT_SECRET", SECRET.decode())
    _boot(deployment).close()
    studio = _studio_with_admin(deployment)
    db = str(deployment / "service.db")
    args = [
        "install",
        "--workflow",
        "ingest",
        "--db",
        db,
        "--studio-db",
        str(studio),
        "--admin",
        ADMIN,
    ]
    assert growth_cli.main(args, read_password=lambda _prompt: PASSWORD) == 0
    out = deployment / "record.json"
    cat = deployment / "catalogue.json"
    assert (
        growth_cli.main(
            [
                "export",
                "--workflow",
                "ingest",
                "--db",
                db,
                "--out",
                str(out),
                "--catalogue-out",
                str(cat),
            ]
        )
        == 0
    )
    fixture = json.loads(out.read_text(encoding="utf-8"))
    assert checker.replay(fixture, json.loads(cat.read_text(encoding="utf-8")))["outcome"] == "ok"
    assert fixture["events"][0]["approval"]["ratifier"] == admin.admin_principal(ADMIN, SECRET)


def test_the_cli_refuses_a_wrong_password_and_writes_nothing(
    deployment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEDOOR_KEY_FINGERPRINT_SECRET", SECRET.decode())
    _boot(deployment).close()
    studio = _studio_with_admin(deployment)
    db = str(deployment / "service.db")
    args = [
        "install",
        "--workflow",
        "ingest",
        "--db",
        db,
        "--studio-db",
        str(studio),
        "--admin",
        ADMIN,
    ]
    assert growth_cli.main(args, read_password=lambda _prompt: "wrong") == 1
    conn = Database(db).connect()
    assert record.events(conn, "ingest") == []


# --- all or nothing --------------------------------------------------------------------------


def test_an_append_that_fails_part_way_keeps_nothing(
    deployment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store's connections run in autocommit; the event, the graph and the spend must
    still land together or not at all."""
    conn = _boot(deployment)
    _install(conn)
    before_nodes = conn.execute("SELECT count(*) FROM growth_nodes").fetchone()[0]
    fixture, _catalogue = admin.export(conn, "ingest")
    workflow = admin.load_workflow(conn, "ingest")
    inputs = record.Inputs.from_replay_inputs(workflow.replay_inputs)
    state = record.replay(fixture["events"], inputs)
    assert isinstance(state, checker.Replay)
    position, chain = record.tip(conn, "ingest")
    event = admin._event(
        state=state,
        chain=chain,
        event_id=admin.event_id_for("ingest", position),
        kind="quarantine",
        rule_id="R-requalify",
        rule=workflow.rules["R-requalify"],
        ratifier="policy:onedoor:v",
        policy_version="v",
        payload={"node_id": fixture["events"][0]["payload"]["node_id"], "prior_status": "live"},
    )

    def broken(*_args: object, **_kw: object) -> None:
        raise RuntimeError("the disk went away half way")

    monkeypatch.setattr(record, "_write_state", broken)
    with pytest.raises(RuntimeError):
        record.append(conn, "ingest", event, inputs)
    assert len(record.events(conn, "ingest")) == 6
    assert conn.execute("SELECT count(*) FROM growth_nodes").fetchone()[0] == before_nodes


def test_an_install_that_fails_part_way_writes_no_event(
    deployment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _boot(deployment)
    real_append = record.append
    calls = {"n": 0}

    def fails_fourth(*args: Any, **kw: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 4:
            raise record.GrowthRecordError("an install event would not replay")
        return real_append(*args, **kw)

    monkeypatch.setattr(record, "append", fails_fourth)
    with pytest.raises(record.GrowthRecordError):
        _install(conn)
    assert record.events(conn, "ingest") == []
    assert conn.execute("SELECT count(*) FROM growth_nodes").fetchone()[0] == 0
    log = [r["outcome"] for r in conn.execute("SELECT outcome FROM growth_admin_log")]
    assert log == ["refused"]
