"""The gate refuses to start while an untracked file sits in a shipped path,
naming it, instead of failing late in the packaging stage."""

from __future__ import annotations

import pytest

from scripts import gate
from scripts.check_shipped_text import ships


def test_only_shipped_untracked_paths_are_reported() -> None:
    listing = ["onedoor/new_module.py", "tests/studio/test_new.py", "", "onedoor/x.py"]
    found = gate.untracked_shipped_files(listing)
    assert found == sorted(p for p in listing if p and ships(p))
    assert "onedoor/new_module.py" in found
    assert "tests/studio/test_new.py" not in found


def test_the_gate_refuses_to_start_and_names_the_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gate, "untracked_shipped_files", lambda: ["onedoor/new_module.py"])
    ran: list[str] = []
    monkeypatch.setattr(gate, "run", lambda g, **kw: ran.append(g.name) or True)
    assert gate.main(["lint"]) == 1
    out = capsys.readouterr().out
    assert "GATE REFUSED: untracked file(s) in a shipped path" in out
    assert "  onedoor/new_module.py" in out
    assert ran == [], "no gate may run while the refusal stands"


def test_with_nothing_untracked_the_gate_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "untracked_shipped_files", lambda: [])
    ran: list[str] = []
    monkeypatch.setattr(gate, "run", lambda g, **kw: ran.append(g.name) or True)
    assert gate.main(["lint"]) == 0
    assert ran == ["lint"]
