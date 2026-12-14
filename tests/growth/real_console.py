"""The real console, for the opt-in S8 walks (tests/growth/test_growth_real_console.py).

It gives an unpacked onetrace-console source pack the small interface the walks use on the
stand-in (`url`, `register`, `say_yes`, `say_no`, `request_state`, `workflows[..].events`,
`faults`, `stop`), and changes nothing in the pack. Each instance is a fresh console:

- served from the pack's `src/` by the console's own venv, on 127.0.0.1, on a free port;
- its store in a folder the test gives (pytest's temporary folder);
- its audit log on, with the head file on a second volume, as the console requires;
- sign-in off, `growth.cli_decide` on, and the neighbours model download off.

Registration, the approver role and every yes or no go through the console's own admin
CLI, as an operator would; requests are read over its HTTP route; its copy is read from
its store, read only. What the stand-in can do and the console can't is said, not faked:
an outage is a real one (the process stopped, then started again); any other injected
answer raises NotImplementedError.

Three environment variables, all needed:

- `ONEDOOR_REAL_CONSOLE_PACK`: the unpacked console pack (holding `src/onetrace_console`);
- `ONEDOOR_REAL_CONSOLE_PYTHON`: the console's own venv python, built from the pack's
  pinned locks (the pack stays read-only, and onedoor's venv lacks the console's packages);
- `ONEDOOR_REAL_CONSOLE_HEADS`: an existing folder on a volume other than the store's.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

PACK_ENV = "ONEDOOR_REAL_CONSOLE_PACK"
PYTHON_ENV = "ONEDOOR_REAL_CONSOLE_PYTHON"
HEADS_ENV = "ONEDOOR_REAL_CONSOLE_HEADS"
PERSON = "s8-person"


def missing(store_folder: Path) -> list[str]:
    """What the opt-in run lacks, as words a skip can show. Empty when it can run."""
    out = []
    pack = os.environ.get(PACK_ENV, "")
    python = os.environ.get(PYTHON_ENV, "")
    heads = os.environ.get(HEADS_ENV, "")
    if not pack or not (Path(pack) / "src" / "onetrace_console").is_dir():
        out.append(f"{PACK_ENV} (an unpacked console pack holding src/onetrace_console)")
    if not python or not Path(python).is_file():
        out.append(f"{PYTHON_ENV} (the console's own venv python)")
    if not heads or not Path(heads).is_dir():
        out.append(f"{HEADS_ENV} (an existing folder on a second volume)")
    elif os.stat(heads).st_dev == os.stat(store_folder).st_dev:
        out.append(f"{HEADS_ENV} on a volume other than the store's ({store_folder})")
    return out


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _Workflow:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    @property
    def events(self) -> list[dict[str, Any]]:
        folder = self.folder / "events"
        files = sorted(folder.glob("*.json"), key=lambda p: int(p.stem)) if folder.exists() else []
        return [json.loads(p.read_text(encoding="utf-8")) for p in files]


class _Faults(dict):  # type: ignore[type-arg]
    def __init__(self, console: RealConsole) -> None:
        super().__init__()
        self.console = console

    def __setitem__(self, key: str, fault: Any) -> None:
        if getattr(fault, "status", 0) >= 500 and not getattr(fault, "body", b""):
            self.console.stop_server()  # a real outage: nothing listening
            super().__setitem__(key, fault)
            return
        raise NotImplementedError(
            f"the real console cannot be made to answer {getattr(fault, 'status', '?')} "
            f"on {key!r}; only the stand-in can"
        )

    def __delitem__(self, key: str) -> None:
        super().__delitem__(key)
        self.console.start_server()


class RealConsole:
    def __init__(self, folder: Path, name: str) -> None:
        self.root = folder
        self.store = folder / "store"
        heads = Path(os.environ[HEADS_ENV]) / f"{name}-{time.time_ns()}"
        heads.mkdir(parents=True)  # the console refuses a head whose folder does not exist
        port = _free_port()
        self.config = folder / "console.json"
        self.config.write_text(
            json.dumps(
                {
                    "host": "127.0.0.1",
                    "port": port,
                    "store_root": self.store.as_posix(),
                    "sign_in": {"enabled": False},
                    "audit": {"enabled": True, "head_location": f"{heads.as_posix()}/heads.jsonl"},
                    "growth": {"cli_decide": True},
                }
            ),
            encoding="utf-8",
        )
        self.python = os.environ[PYTHON_ENV]
        self.env = {
            **os.environ,
            "ONETRACE_CONSOLE_CONFIG": str(self.config),
            "ONETRACE_NEIGHBOURS_BY_DEFAULT": "0",
            "PYTHONPATH": str(Path(os.environ[PACK_ENV]) / "src"),
            "PYTHONIOENCODING": "utf-8",
        }
        self.env.pop("ONETRACE_CONSOLE_REPLICAS__DSN", None)
        self.url = f"http://127.0.0.1:{port}"
        self.token = ""
        self.workflows: dict[str, _Workflow] = {}
        self.faults = _Faults(self)
        self.log = (folder / "console.log").open("ab")
        self.proc: subprocess.Popen[bytes] | None = None
        self.start_server()

    def start_server(self) -> None:
        self.proc = subprocess.Popen(  # noqa: S603 - a fixed argv
            [self.python, "-m", "onetrace_console", "serve"],
            env=self.env,
            cwd=str(self.root),
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"the console exited at start, code {self.proc.returncode}; "
                    f"see {self.root / 'console.log'}"
                )
            try:
                urllib.request.urlopen(f"{self.url}/v1/growth/none/anchor", timeout=1)  # noqa: S310
            except urllib.error.HTTPError:
                return  # it answered
            except OSError:
                time.sleep(0.3)
                continue
            return
        raise RuntimeError("the console did not answer within 60 s")

    def stop_server(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=30)
        self.proc = None

    def stop(self) -> None:
        self.stop_server()
        self.log.close()

    def _cli(self, *args: str) -> str:
        done = subprocess.run(  # noqa: S603 - a fixed argv
            [self.python, "-m", "onetrace_console", *args],
            env=self.env,
            cwd=str(self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=120,
        )
        with (self.root / "cli.log").open("a", encoding="utf-8") as f:
            f.write(f"$ {' '.join(args)}\nrc={done.returncode}\n{done.stdout}{done.stderr}\n")
        if done.returncode != 0:
            raise RuntimeError(f"console CLI {args[:3]} failed: {done.stderr.strip()[:300]}")
        return done.stdout

    def register(self, workflow: str, token: str, replay_inputs: dict[str, Any]) -> None:
        """The console issues its own token, which replaces the caller's in the
        environment variable onedoor's console settings read."""
        inputs = self.root / f"{workflow}-inputs.json"
        inputs.write_text(json.dumps(replay_inputs), encoding="utf-8")
        out = self._cli("admin", "growth", "add", workflow, "--inputs", str(inputs))
        self.token = out.strip().splitlines()[-1].strip()
        self._cli("admin", "growth", "approvers", "add", workflow, PERSON)
        self.workflows[workflow] = _Workflow(self.store / "growth" / workflow)
        os.environ["ONEDOOR_TEST_CONSOLE_TOKEN"] = self.token

    def say_yes(self, workflow: str, request_id: str, pseudonym: str = "") -> str:
        """The person's yes, through the console's CLI. Returns the ratifier the console
        recorded for that answer, as it printed it."""
        out = self._cli("admin", "growth", "decide", workflow, request_id, "--as", PERSON, "yes")
        return out.split(" approved for ", 1)[1].split(",", 1)[0].strip()

    def say_no(self, workflow: str, request_id: str) -> None:
        self._cli("admin", "growth", "decide", workflow, request_id, "--as", PERSON, "no")

    def request_state(self, workflow: str, request_id: str) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.url}/v1/growth/{workflow}/requests/{request_id}",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - loopback only
            return dict(json.loads(r.read()))
