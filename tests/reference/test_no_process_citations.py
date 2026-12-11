"""The rederivable-manifest files cite specifications, not the correspondence they came from.

Five files: both byte-identical copies of `canonical.py` (the vendored one and the
reference artifact's), the artifact's README, its schema and its validator. Their
comments, docstrings, schema descriptions and self-test labels once named the
exchange that shaped them -- response and escalation numbers, finding ids, who
verified what. That is history, not a property of the code, and it stays in git.

Every file is checked whole, with no exemptions. A second test keeps the patterns
honest: each one must still find the old wording in these files' own git history,
so the list cannot quietly go blind.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FILES = (
    "onedoor/_vendor/canonical.py",
    "reference/rederivable-manifest/canonical.py",
    "reference/rederivable-manifest/README.md",
    "reference/rederivable-manifest/manifest.schema.json",
    "reference/rederivable-manifest/validate.py",
)
PATTERNS = {
    "correspondence route": re.compile(
        r"(?:->|→)\s*Delivery\b|\bDelivery\s+Response\b", re.IGNORECASE
    ),
    "response number": re.compile(r"\bResponse\s+\d"),
    "escalation number": re.compile(r"\bEscalations?\s+\d", re.IGNORECASE),
    "finding id": re.compile(r"\bE\d{1,3}\b"),
    "who verified": re.compile(
        r"\bverified\s+(?:independently\s+)?by\b|\bindependently\s+verified\b", re.IGNORECASE
    ),
    "delivery": re.compile(r"\bdelivery\b", re.IGNORECASE),
}


def _hits(text: str) -> list[str]:
    return [
        f"{name}: {m.group(0)!r} (line {text.count(chr(10), 0, m.start()) + 1})"
        for name, pattern in PATTERNS.items()
        for m in pattern.finditer(text)
    ]


@pytest.mark.parametrize("rel", FILES)
def test_no_process_citation_remains(rel: str) -> None:
    text = (ROOT / rel).read_text(encoding="utf-8")
    assert not _hits(text), f"{rel}: {_hits(text)}"


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False
    )


def test_every_pattern_finds_the_old_wording_in_history() -> None:
    """Each pattern must match some earlier revision of these files: a pattern that
    never matched anything proves nothing about the files it passes.

    Skips, naming why, where there is no full history: an sdist (not a git checkout)
    or a shallow clone such as CI's depth-1 checkout, whose only revision of these
    files is the current one."""
    shallow = _git("rev-parse", "--is-shallow-repository")
    if shallow.returncode != 0:
        pytest.skip(f"no git history here (not a git checkout): {shallow.stderr.strip()}")
    if shallow.stdout.strip() == "true":
        pytest.skip("a shallow clone: its history does not reach the old wording")
    old_texts: list[str] = []
    for rel in FILES:
        revs = _git("log", "--format=%H", "--", rel)
        if revs.returncode != 0:
            pytest.skip(f"no git history here: {revs.stderr.strip()}")
        for rev in revs.stdout.split():
            shown = _git("show", f"{rev}:{rel}")
            if shown.returncode == 0:
                old_texts.append(shown.stdout)
    if not old_texts:
        pytest.skip("no git history for these files (a shallow clone or an export)")
    blind = [name for name, p in PATTERNS.items() if not any(p.search(t) for t in old_texts)]
    assert not blind, f"patterns that match no earlier revision: {blind}"
