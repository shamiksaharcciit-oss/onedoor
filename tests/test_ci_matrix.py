"""CI tests every Python minor onedoor supports, 3.14 included: a regression on
the newest minor must not reach main unnoticed."""

from __future__ import annotations

from pathlib import Path

import yaml

CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def test_the_ci_matrix_covers_3_12_through_3_14() -> None:
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["test"]["strategy"]["matrix"]["python-version"]
    assert matrix == ["3.12", "3.13", "3.14"]
