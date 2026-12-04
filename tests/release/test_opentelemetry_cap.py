"""fastapi>=0.162 added opentelemetry-api>=1.44 as its OWN hard, unbounded
dependency (its "native telemetry" feature). opentelemetry-api 1.46.0
renamed `opentelemetry._logs` to `opentelemetry.logs`, which fastapi
0.162.7's own feature-detection does not know about: `enabled()` then
returns True even though nothing was ever configured, and the broken
code path 500s on every single request, `/v1/health` included.

`[otel]` already caps `opentelemetry-api<1.46`. Every onedoor extra that
also pulls fastapi -- `[service]`, `[studio]`, `[dev]` -- needs the same
cap, declared directly, not left to whatever fastapi happens to require
that week. Reproduced directly, twice, independently: a fresh install
with opentelemetry-api pinned to 1.46.0 500s on every request; the same
install with opentelemetry-api<1.46 (1.45.3) answers 200 and `permitted`.

Both tests here read or exercise the BUILT WHEEL, not pyproject.toml's
source text -- the thing that matters is what `pip install onedoor[service]`
actually resolves, the same discipline
`test_build_release_is_byte_identical_across_two_runs` (test_packaging.py)
already holds the build to.
"""

from __future__ import annotations

import email
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _wheel_metadata(wheel: Path) -> email.message.Message:
    with zipfile.ZipFile(wheel) as zf:
        meta_name = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        raw = zf.read(meta_name).decode("utf-8")
    return email.message_from_string(raw)


def _requires_by_extra(msg: email.message.Message) -> dict[str, dict[str, str]]:
    by_extra: dict[str, dict[str, str]] = {}
    for req in msg.get_all("Requires-Dist") or []:
        req_part, _, marker = req.partition(";")
        match = re.search(r'extra\s*==\s*"([^"]+)"', marker)
        if not match:
            continue
        extra = match.group(1)
        name = req_part.strip()
        for sep in (">=", "==", "<=", "~=", "!=", "<", ">", " ", "["):
            name = name.split(sep)[0]
        name = name.strip().lower().replace("_", "-")
        by_extra.setdefault(extra, {})[name] = req_part.strip()
    return by_extra


def test_every_extra_that_pulls_fastapi_bounds_opentelemetry_api(tmp_path: Path) -> None:
    """Reads the built wheel's own METADATA. An extra that declares `fastapi`
    but not a directly-declared, upper-bounded `opentelemetry-api` is exactly
    how onedoor 0.13.0 shipped the fault this file reproduces directly below
    -- fastapi supplies opentelemetry-api on its own, unbounded, the moment
    nothing here says otherwise.
    """
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    from build_release import build as build_release  # noqa: PLC0415

    wheel, _sdist = build_release(tmp_path / "dist")
    by_extra = _requires_by_extra(_wheel_metadata(wheel))

    bad: dict[str, str] = {}
    for extra, deps in by_extra.items():
        if "fastapi" not in deps:
            continue
        otel_req = deps.get("opentelemetry-api")
        if otel_req is None:
            bad[extra] = "opentelemetry-api not declared at all"
        elif "<" not in otel_req:
            bad[extra] = f"opentelemetry-api declared with no upper bound: {otel_req!r}"
    assert not bad, (
        "an extra that pulls fastapi leaves opentelemetry-api unbounded: "
        f"{bad}. Add the same bound [otel] already uses."
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _venv_python(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _wait_for_any_response(url: str, timeout: float = 30.0) -> tuple[int, bytes]:
    """Waits for the server to answer ANYTHING -- a 200 or a 500 both count,
    only "connection refused the whole time" does not. Deliberately does not
    require 200 here: this helper's job is to find out what the server
    says, including the broken answer this test exists to catch, not to
    retry until it gets the answer it wants."""
    import time

    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
        time.sleep(0.5)
    raise AssertionError(f"{url} never answered at all within {timeout:.0f}s ({last_error})")


def test_a_fresh_install_from_the_built_wheel_answers_health_and_decide(tmp_path: Path) -> None:
    """Builds the wheel, installs it into a brand-new venv from a LOCAL
    index (`pip install --find-links`, never this repo's own editable
    install) that holds only the candidate wheel -- everything else still
    resolves from the real index -- starts the real service from that
    venv, and asserts a real HTTP round trip: the same fresh-install shape
    a new user's `pip install "onedoor[service]"` actually goes through,
    which is exactly where the 500 was first reproduced.
    """
    sys.path.insert(0, str(REPO_ROOT / "tools"))
    from build_release import build as build_release  # noqa: PLC0415

    dist_dir = tmp_path / "dist"
    build_release(dist_dir)

    venv_dir = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
    python = _venv_python(venv_dir)

    # --find-links, deliberately without --no-index: the local "index" holds
    # only the candidate onedoor wheel just built, so pip prefers that one
    # over anything of the same name elsewhere -- everything else (fastapi,
    # uvicorn, opentelemetry-api, ...) still resolves from the real index,
    # which is the whole point: this must hold against whatever opentelemetry-api
    # PyPI is actually serving today, the same resolution a new user's
    # `pip install "onedoor[service]"` goes through.
    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--find-links",
            str(dist_dir),
            "onedoor[service]",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    subprocess.run(
        [
            str(python),
            "-c",
            "from onedoor import templates; import shutil; "
            "shutil.copy(templates.PAYMENTS.policies_path, 'policies.yaml')",
        ],
        cwd=work_dir,
        check=True,
        capture_output=True,
        text=True,
    )

    port = _free_port()
    env = {
        "ONEDOOR_DECIDE_KEYS": "test-decide",
        "ONEDOOR_ADMIN_KEYS": "test-admin",
        "ONEDOOR_DB": str(work_dir / "onedoor.db"),
        "ONEDOOR_POLICIES": str(work_dir / "policies.yaml"),
        "PATH": __import__("os").environ.get("PATH", ""),
        "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
    }
    # A real log FILE, never subprocess.PIPE: a live pipe that nobody is
    # draining fills up and blocks the child mid-write, and reading a live
    # pipe with no size bound blocks the reader until the child closes it --
    # which, if the child never exits, is forever. A file can be read at any
    # time, process still running or not.
    log_path = work_dir / "service.log"
    with open(log_path, "wb") as log_f:
        proc = subprocess.Popen(
            [
                str(python),
                "-m",
                "uvicorn",
                "onedoor.service.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                f"--port={port}",
            ],
            cwd=work_dir,
            env=env,
            stdout=log_f,
            stderr=subprocess.STDOUT,
        )
    try:
        base = f"http://127.0.0.1:{port}"
        status, body = _wait_for_any_response(f"{base}/v1/health")
        if status != 200:
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            raise AssertionError(
                f"GET /v1/health answered {status}, not 200: {body!r}\nservice log:\n{log_text}"
            )

        req = urllib.request.Request(
            f"{base}/v1/decide",
            data=b'{"action_type":"payments.transfer",'
            b'"params":{"amount_eur":50.00,"destination_account":"acct-1"},'
            b'"source":"llm"}',
            headers={
                "Authorization": "Bearer test-decide",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                import json

                decide_body = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            raise AssertionError(
                f"POST /v1/decide answered {exc.code}: {exc.read()!r}\nservice log:\n{log_text}"
            ) from None
        assert decide_body["decision"] == "permitted", decide_body
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
