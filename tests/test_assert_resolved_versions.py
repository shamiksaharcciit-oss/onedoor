"""`scripts/assert_resolved_versions.py` takes the onedoor version it expects
as a required argument, with no default. A version written into the script
goes stale at the next release and turns the site-quickstart run red for a
reason that has nothing to do with the install line it exists to check."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import assert_resolved_versions as arv

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "site-quickstart.yml"


@pytest.fixture
def resolved(monkeypatch: pytest.MonkeyPatch):
    versions = {"onedoor": "0.14.0", "opentelemetry-api": "1.45.0"}
    monkeypatch.setattr(arv.m, "version", lambda name: versions[name])
    return versions


def test_no_expected_version_is_a_usage_error_not_a_default(resolved: dict[str, str]) -> None:
    with pytest.raises(SystemExit) as exc:
        arv.main([])
    assert exc.value.code == 2


def test_an_empty_expected_version_is_refused(resolved: dict[str, str]) -> None:
    with pytest.raises(SystemExit) as exc:
        arv.main(["--expected-onedoor", "  "])
    assert exc.value.code == 2


def test_the_version_passed_in_is_the_one_compared(resolved: dict[str, str]) -> None:
    assert arv.main(["--expected-onedoor", "0.14.0"]) == 0
    assert arv.main(["--expected-onedoor", "0.13.1"]) == 1


def test_the_otel_bound_still_fails_on_its_own(resolved: dict[str, str]) -> None:
    resolved["opentelemetry-api"] = "1.46.0"
    assert arv.main(["--expected-onedoor", "0.14.0"]) == 1


def test_the_script_names_no_onedoor_version_of_its_own() -> None:
    source = (ROOT / "scripts" / "assert_resolved_versions.py").read_text(encoding="utf-8")
    assert not re.search(r"EXPECTED_ONEDOOR\s*=", source)
    assert not re.search(r"default\s*=", source)


def test_every_workflow_call_passes_the_expected_version() -> None:
    lines = [
        line
        for line in WORKFLOW.read_text(encoding="utf-8").splitlines()
        if "assert_resolved_versions.py" in line and not line.lstrip().startswith("#")
    ]
    assert len(lines) == 2, lines  # the unix job and the windows job
    for line in lines:
        assert "--expected-onedoor" in line, line
