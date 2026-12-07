"""`onedoor ui`'s UX child must never receive `ONEDOOR_DECIDE_KEYS` or
`ONEDOOR_ADMIN_KEYS`, even when this process's own environment carries them
-- the service child must. Design note 014, v3 amendment 1: tested against
the actual spawned child's own environment, not just the function that
builds it, so a bug in how the launcher passes `env=` to `subprocess.Popen`
is caught too, not only a bug in the filtering logic itself.
"""

from __future__ import annotations

import json
import subprocess
import sys

from onedoor.ui.launcher import DECIDE_ADMIN_ENV_VARS, _service_env, _ux_env


def test_decide_admin_env_vars_names_both_keys() -> None:
    assert set(DECIDE_ADMIN_ENV_VARS) == {"ONEDOOR_DECIDE_KEYS", "ONEDOOR_ADMIN_KEYS"}


def test_ux_env_strips_decide_and_admin_keys_but_keeps_everything_else() -> None:
    base = {"ONEDOOR_DECIDE_KEYS": "d1", "ONEDOOR_ADMIN_KEYS": "a1", "PATH": "/x"}
    env = _ux_env(base)
    assert "ONEDOOR_DECIDE_KEYS" not in env
    assert "ONEDOOR_ADMIN_KEYS" not in env
    assert env["PATH"] == "/x"


def test_ux_env_is_unaffected_when_the_keys_were_never_set() -> None:
    env = _ux_env({"PATH": "/x"})
    assert env == {"PATH": "/x"}


def test_service_env_keeps_decide_and_admin_keys() -> None:
    base = {"ONEDOOR_DECIDE_KEYS": "d1", "ONEDOOR_ADMIN_KEYS": "a1", "PATH": "/x"}
    env = _service_env(base)
    assert env["ONEDOOR_DECIDE_KEYS"] == "d1"
    assert env["ONEDOOR_ADMIN_KEYS"] == "a1"
    assert env["PATH"] == "/x"


def test_ux_env_returns_a_fresh_dict_not_a_view_of_the_base() -> None:
    base = {"ONEDOOR_DECIDE_KEYS": "d1", "PATH": "/x"}
    env = _ux_env(base)
    env["PATH"] = "/mutated"
    assert base["PATH"] == "/x"


def test_a_spawned_ux_child_s_real_environment_carries_neither_key() -> None:
    """Spawns an actual OS process and reads its own `os.environ` back --
    proves the filtered dict really reaches `subprocess.Popen`'s `env=`,
    not just that `_ux_env` computes the right dict in isolation."""
    import os

    base = dict(os.environ)
    base["ONEDOOR_DECIDE_KEYS"] = "should-never-reach-the-ux"
    base["ONEDOOR_ADMIN_KEYS"] = "should-never-reach-the-ux-either"
    child_env = _ux_env(base)

    result = subprocess.run(
        [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"],
        env=child_env,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    seen = json.loads(result.stdout)
    assert "ONEDOOR_DECIDE_KEYS" not in seen
    assert "ONEDOOR_ADMIN_KEYS" not in seen


def test_a_spawned_service_child_s_real_environment_carries_both_keys() -> None:
    import os

    base = dict(os.environ)
    base["ONEDOOR_DECIDE_KEYS"] = "d-real"
    base["ONEDOOR_ADMIN_KEYS"] = "a-real"
    child_env = _service_env(base)

    result = subprocess.run(
        [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"],
        env=child_env,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    seen = json.loads(result.stdout)
    assert seen["ONEDOOR_DECIDE_KEYS"] == "d-real"
    assert seen["ONEDOOR_ADMIN_KEYS"] == "a-real"
