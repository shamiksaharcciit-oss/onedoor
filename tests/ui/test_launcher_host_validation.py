"""`onedoor ui` refuses a non-loopback `--host`/`--service-host` before
spawning either child (review ask: 0.14 is loopback-only, and a
non-browser client reaching a non-loopback bind can simply send whatever
`Host` header the rebinding guard wants to see). Found on review:
`onedoor/ui/_ux_entry.py` already calls `require_loopback` on its own
`--host`, once already running as a subprocess, but this launcher never
checked either argument itself before `run_ui` ever spawned anything,
and `onedoor/ui/_service_entry.py` has never checked its own `--host` at
all.
"""

from __future__ import annotations

import pytest

from onedoor.ui import launcher


@pytest.fixture(autouse=True)
def _never_spawn(monkeypatch: pytest.MonkeyPatch):
    """Every test here expects `run_ui` to refuse before spawning
    anything -- a real spawn reaching `_spawn` at all is itself a test
    failure, not just an unwanted side effect to suppress."""
    calls: list[tuple[str, list[str]]] = []

    def _fail_if_called(module: str, args: list[str], env: dict[str, str]):
        calls.append((module, args))
        raise AssertionError(f"_spawn was called for {module!r}; refusal should happen first")

    monkeypatch.setattr(launcher, "_spawn", _fail_if_called)
    monkeypatch.setattr(launcher, "_ensure_enforcer_migrated", lambda db_path: [])
    return calls


@pytest.mark.parametrize("bad_host", ["0.0.0.0", "10.0.0.5", "example.com"])
def test_a_non_loopback_host_is_refused_before_anything_spawns(
    bad_host: str, tmp_path, capsys
) -> None:
    rc = launcher.run_ui(["--db", str(tmp_path / "onedoor.db"), "--host", bad_host])
    assert rc == 2
    assert "onedoor ui:" in capsys.readouterr().err


@pytest.mark.parametrize("bad_host", ["0.0.0.0", "10.0.0.5", "example.com"])
def test_a_non_loopback_service_host_is_refused_before_anything_spawns(
    bad_host: str, tmp_path, capsys
) -> None:
    rc = launcher.run_ui(["--db", str(tmp_path / "onedoor.db"), "--service-host", bad_host])
    assert rc == 2
    assert "onedoor ui:" in capsys.readouterr().err


@pytest.mark.parametrize("good_host", ["127.0.0.1", "localhost", "::1"])
def test_a_loopback_host_passes_the_check(good_host: str, tmp_path, monkeypatch) -> None:
    """Passes the VALIDATION, specifically -- stubs `_spawn` to still
    raise (the autouse fixture), but a `KeyboardInterrupt`-style early
    stop is not what this proves; instead it checks the refusal path
    was never taken by asserting the AssertionError from `_spawn` DOES
    propagate (meaning validation let the call through to the point of
    spawning)."""
    with pytest.raises(AssertionError, match="_spawn was called"):
        launcher.run_ui(
            [
                "--db",
                str(tmp_path / "onedoor.db"),
                "--host",
                good_host,
                "--service-host",
                good_host,
            ]
        )
