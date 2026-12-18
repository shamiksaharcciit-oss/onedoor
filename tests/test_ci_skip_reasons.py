"""CI prints the reason for every skipped test, so a job's log says why each test
was skipped, not only how many were."""

from __future__ import annotations

from pathlib import Path

import yaml

CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def test_the_ci_tests_step_prints_each_skip_reason() -> None:
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["test"]["steps"]
    runs = [step["run"] for step in steps if step.get("name") == "Tests"]
    assert runs == ["pytest -q -rs"]
