"""A real onedoor for a growth client's own tests (interface 0.5), with the console stand-in
behind it. A test fixture, never a deployment.

    python -m tests.growth.serve_for_client --port N [--grow confirm|auto]

Run from a checkout of this repository, with onedoor's `[dev]` extra installed. It starts:

- the console stand-in (`tests/growth/console_standin.py`) on a free loopback port;
- onedoor's decision service, in-process, on `127.0.0.1:N`, on a new temporary store, with
  one growth workflow, `ingest`, whose installed nodes are written at start. `R-grow` and
  `R-promote` are at the tier `--grow` names (`confirm` by default); removals are
  automatic, so a spawn can be reversed before its key is read (`node_key_refused`).

It then prints, one per line, its base URL, the workflow and a decide key for that
workflow (the requester `ingest-govern`), and serves until stopped (Ctrl-C). Every value is
made fresh at each start, and the store is deleted on exit: the key, the console token and
the fingerprint secret are random, and none is ever a real key.

A person's answer to a waiting confirm-tier request is given on this process's standard
input, one per line: `yes <request_id>` or `no <request_id>`. The console's worker runs
every second, so an answer is taken within a few seconds.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import yaml

from onedoor.growth import admin
from onedoor.guardrail import policy_loader
from onedoor.service import keys as key_fingerprint
from onedoor.service.app import create_app
from onedoor.service.key_store import KeyStore
from onedoor.service.key_store import open_store as open_key_store
from onedoor.store.db import Database
from tests.growth.console_standin import StandIn

POLICIES = Path(__file__).resolve().parent / "policy_format" / "policies"
RULE = {"version": "1", "production": "p", "composition_check": "C0"}
WORKFLOW = "ingest"
TOKEN_ENV = "ONEDOOR_CLIENT_FIXTURE_CONSOLE_TOKEN"


def _deployment(folder: Path, standin: StandIn, grow: str, token: str) -> None:
    """The policy file, the store and the installed nodes; the same deployment the growth
    tests use (tests/growth/test_growth_confirm.py), with the grow tier chosen."""
    shutil.copy(POLICIES / "ingest-growth.yaml", folder / "ingest-growth.yaml")
    tiers = {
        "R-install": "confirm",
        "R-grow": grow,
        "R-promote": grow,
        "R-remove": "auto",
        "R-requalify": "auto",
    }
    doc = {
        "policies": [{"action_type": "doc.read", "tier": 0, "dry_run": False}],
        "growth": {
            WORKFLOW: {
                "oneloop_policy": "ingest-growth.yaml",
                "tools_are_privileges": False,
                "instruments": {
                    "parse_error_rate": ["ops-metrics"],
                    "exam_pass_rate": ["ops-metrics"],
                    "operator.install": ["operator"],
                },
                "rules": {r: {**RULE, "tier": t} for r, t in tiers.items()},
                "requesters": ["ingest-govern"],
                "capabilities": {"doc.read": "read"},
                "console": {"url": standin.url, "token_env": TOKEN_ENV},
            }
        },
    }
    (folder / "policies.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    db = Database(str(folder / "svc.db"))
    db.init()
    conn = db.connect()
    try:
        policy_loader.load_file(conn, folder / "policies.yaml")
        config = admin.load_workflow(conn, WORKFLOW)
        standin.register(WORKFLOW, token, config.replay_inputs)
        admin.install(
            conn,
            WORKFLOW,
            admin_username="fixture-admin",
            secret=secrets.token_bytes(32),
            policy_version=policy_loader.current_version(conn) or "v",
        )
    finally:
        conn.close()


def _answers(standin: StandIn) -> None:
    """`yes <request_id>` or `no <request_id>` on stdin, as a person at the console."""
    for line in sys.stdin:
        words = line.split()
        if len(words) != 2 or words[0] not in ("yes", "no"):
            if words:
                print("expected: yes <request_id> | no <request_id>", flush=True)
            continue
        try:
            if words[0] == "yes":
                standin.say_yes(WORKFLOW, words[1])
            else:
                standin.say_no(WORKFLOW, words[1])
            print(f"{words[0]}: {words[1]}", flush=True)
        except Exception as exc:  # noqa: BLE001 - a fixture reports, it doesn't stop
            print(f"not answered: {exc}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.growth.serve_for_client")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--grow", choices=("confirm", "auto"), default="confirm")
    args = parser.parse_args(argv)

    import uvicorn

    token = secrets.token_urlsafe(32)
    os.environ[TOKEN_ENV] = token
    os.environ["ONEDOOR_GROWTH_SYNC_SECONDS"] = "1"
    os.environ.pop("ONEDOOR_DECIDE_KEYS", None)
    os.environ.pop("ONEDOOR_ADMIN_KEYS", None)
    standin = StandIn()
    folder = Path(tempfile.mkdtemp(prefix="onedoor-client-fixture-"))
    try:
        _deployment(folder, standin, args.grow, token)
        keys_db = folder / "keys.db"
        app = create_app(
            db_path=str(folder / "svc.db"),
            policies=str(folder / "policies.yaml"),
            key_store_db=str(keys_db),
        )
        store = KeyStore(
            open_key_store(str(keys_db)), secret=key_fingerprint.load_secret(str(keys_db))
        )
        _stored, decide_key = store.insert_new_key(
            role="decide", label="client fixture", principal="ingest-govern"
        )
        print(f"base_url: http://127.0.0.1:{args.port}", flush=True)
        print(f"workflow: {WORKFLOW}", flush=True)
        print(f"decide_key: {decide_key}", flush=True)
        print(
            f"grow: {args.grow}; answers on stdin: yes <request_id> | no <request_id>", flush=True
        )
        threading.Thread(target=_answers, args=(standin,), daemon=True).start()
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
        return 0
    finally:
        standin.stop()
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
