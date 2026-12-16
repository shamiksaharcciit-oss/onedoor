"""Run a gate and report it honestly. `python -m scripts.gate --all`.

Why this exists
-----------------
Three laws had accumulated about how a gate must be verified, and all three lived in
prose:

- **A verification claim about a gate must come from the gate's own commands, verbatim**.
  *Exit codes travel badly; the output contract is the only thing that travels.*
- **A gate is a command and the world it runs in**. *A green gate is a claim about
  an environment; state the environment or the claim is unbound.*
- And the trap that made both urgent: `cmd | tail` followed by `$?` reads **`tail`'s**
  status, not the gate's. Third appearance on this programme, documented throughout, and
  it landed anyway.

The ranking applies: *laws pushed into construction outrank laws kept in tests, which
outrank laws kept in memos.* All three were in the weakest tier while being cited as
though they were in the strongest. This module moves them into the first.

What it does that a hand-typed pipeline cannot
------------------------------------------------
The command runs through `subprocess` with **no shell and no pipe**, so there is no
second process whose exit status could be mistaken for the gate's. The gate passes only
when **both** halves hold: the process exited `0` **and** the declared output contract
appears. Either alone is not a pass — `python3` on Windows prints *"Python was not
found"* and exits `0`, and a passing exit code with no contract is exactly that failure
wearing a green hat.

Every run prints **what it ran, where, and with which versions**, so its output is
distinguishable from a hand-run transcript. *A control that is
indistinguishable from its own absence is not yet a control.*

The honest limit, ratified as the right standard: this helps only when it is
**called**. It does not eliminate what must be remembered; it reduces it to one atom —
*use the runner* — instead of per-command vigilance about pipes, `PIPESTATUS`, and which
process `$?` is carrying. *An irreducible remainder is not a failure of the tool; it is
the thing the tool exists to make small and conspicuous.*
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


@dataclass(frozen=True)
class Gate:
    """One gate: the exact command, and a pattern that only its own output satisfies."""

    name: str
    command: tuple[str, ...]
    expect: str
    distribution: str

    def satisfied_by(self, output: str) -> bool:
        return re.search(self.expect, output) is not None


# Every gate runs under the interpreter running this script -- never a bare
# `python`/`pytest`/`ruff`/`mypy` found by the OS. On Windows a venv's python.exe
# is a launcher for the base interpreter, and a bare name is searched for first
# in the RUNNING executable's directory: from inside a venv, `python` resolved to
# the base interpreter (no `build` installed there) and `pytest` to whichever
# venv came first on PATH -- so a gate run "on 3.14" ran its tests on 3.12, and
# the environment header, which describes this process, said otherwise.
_PY = sys.executable

GATES: tuple[Gate, ...] = (
    Gate("lint", (_PY, "-m", "ruff", "check", "."), r"All checks passed!", "ruff"),
    Gate(
        "format",
        (_PY, "-m", "ruff", "format", "--check", "."),
        r"[1-9]\d* files already formatted",
        "ruff",
    ),
    Gate(
        "types",
        (_PY, "-m", "mypy", "onedoor"),
        r"Success: no issues found in [1-9]\d* source files",
        "mypy",
    ),
    # `--tb=long`: every frame of a failing test's traceback in full, so the log of a red
    # run says why each test failed. Captured output is printed per failing test already.
    # `--durations=25`: the 25 slowest tests, kept in the log on a pass too (`run`), so a
    # slow run can be compared test by test with the one before it.
    Gate(
        "tests",
        (_PY, "-m", "pytest", "-q", "--tb=long", "--durations=25"),
        r"[1-9]\d* passed",
        "pytest",
    ),
    Gate(
        "shipped_text",
        (_PY, "-m", "scripts.check_shipped_text", "--skip-build"),
        r"(?s)scanned: [1-9]\d* tracked file\(s\).*CHECK OK",
        "onedoor",
    ),
    Gate(
        "packaging_parity",
        (_PY, "-m", "scripts.packaging_parity_gate"),
        r"PACKAGING PARITY OK",
        "build",
    ),
    # The fence scan over the staged tree, with the private checkout named by
    # ONEDOOR_FENCE_CHANNEL; it fails closed, never skips, when that checkout is
    # missing or not clean (scripts/fence_gate.py).
    Gate(
        "fence",
        (_PY, "-m", "scripts.fence_gate"),
        r"FENCE GATE OK: [1-9]\d* text files scanned, 0 uncovered, 0 stale",
        "onedoor",
    ),
)
r"""The seven gates, declared once.

**The contracts are patterns, not substrings, and that is the fifth proxy-for-contract
instance being paid for.** The first draft of this table declared the tests gate as the
literal `" passed"` — which is a substring of ruff's *"All checks passed!"*, so the lint
gate's output would have satisfied the test gate's contract. Exactly the confusion that
made a monitor filter fire on the wrong line, reproduced inside the tool built to prevent
it, and caught by `test_no_pattern_matches_another_gates_real_output` on its first run.

`\d+ passed` cannot match *"All checks passed!"* because a pytest summary **counts**, and
a sentence merely asserts. Requiring the count is what turns a proxy into a contract.

**`[1-9]\d*`, not `\d+` (the zero-examined rule).** `\d+` matches `0` as readily
as `40`, so `0 passed` / `0 files already formatted` / `no issues found in 0 source
files` all satisfied the old contracts — a suite pointed at an empty directory, or a
formatter run over zero files, would GATE PASS having examined nothing. The standing
rule is that zero examined is a failure of the check, not a pass; `[1-9]\d*` is that
rule written into the pattern itself rather than left for a human to notice the count
was zero. `lint`'s contract carries no count (`ruff check` prints a sentence on success,
never a number), so it is unaffected — there is nothing here for the rule to bind to.
"""


HEAVY_RUN_LOCK_ENV = "ONEDOOR_HEAVY_RUN_LOCK"
"""A path that overrides where the heavy-run lock lives. Set, it locks any
run, a single stage included -- the original opt-in behaviour, unchanged."""

NO_LOCK_FLAG = "--no-heavy-run-lock"

DEFAULT_HEAVY_RUN_LOCK = Path(__file__).resolve().parent.parent.parent / "HEAVY_RUN.lock"
"""Where a full (`--all`) run takes its lock by default: one file in the
directory that holds the checkout, so every onedoor worktree side by side in
that directory shares it, and a second full run refuses at the start instead
of silently contending with the first for CPU/IO -- the way two overlapping
`pytest` invocations against the same temp directory once did. A single-stage
run is not a heavy run and takes no lock unless the environment variable asks
for one. `--no-heavy-run-lock` skips the lock, and says so in the output."""


def heavy_run_lock_path(*, full_run: bool, skip: bool) -> Path | None:
    """The lock this run takes, or None. The skip flag wins; then the
    environment variable; then the default, for a full run only."""
    if skip:
        return None
    configured = os.environ.get(HEAVY_RUN_LOCK_ENV)
    if configured:
        return Path(configured)
    return DEFAULT_HEAVY_RUN_LOCK if full_run else None


class _HeldElsewhere(Exception):
    """Raised, never printed directly: `main` turns this into the refusal
    message and a non-zero exit, never a traceback wearing the gate's name."""

    def __init__(self, owner_line: str) -> None:
        super().__init__(owner_line)
        self.owner_line = owner_line


class _HeavyRunLock:
    """An atomic, named lock file: created exclusively (`"x"` mode, the same
    guarantee as Windows `CreateNew` -- fails if the file already exists,
    never check-then-write), carrying one line naming who holds it (host, pid,
    start time, command), and removed only by the run that created it. A lock
    this run did not create is never removed, overwritten or taken over --
    not even one that looks stale; clearing that is a person's decision."""

    def __init__(self, path: Path, *, run: str) -> None:
        self.path = path
        self._line = (
            f"gate.py host={socket.gethostname()} pid={os.getpid()} "
            f"started={datetime.now(UTC).isoformat()} run={run}\n"
        )

    def acquire(self) -> None:
        try:
            with open(self.path, "x", encoding="utf-8") as f:
                f.write(self._line)
        except FileExistsError as exc:
            try:
                owner_line = self.path.read_text(encoding="utf-8").strip()
            except OSError:
                owner_line = "(lock file exists but could not be read)"
            raise _HeldElsewhere(owner_line) from exc

    def release(self) -> None:
        """Only if this run is the one that acquired it: the file must still
        hold exactly the line this run wrote."""
        try:
            held = self.path.read_text(encoding="utf-8")
        except OSError:
            return
        if held == self._line:
            try:
                self.path.unlink()
            except OSError:
                pass


_OWNER_FIELD = re.compile(r"\b(host|pid)=(\S+)")


def held_lock_message(path: Path, owner_line: str) -> list[str]:
    """What a refused run prints: who holds the lock, and how a person clears
    it if that run is gone. The gate itself never clears it."""
    fields = dict(_OWNER_FIELD.findall(owner_line))
    who = (
        f"process {fields['pid']} on host {fields['host']}"
        if "pid" in fields and "host" in fields
        else f"process {fields['pid']}"
        if "pid" in fields
        else "the run named above"
    )
    return [
        "GATE REFUSED: the heavy-run lock is held:",
        f"  {owner_line}",
        f"  lock file: {path}",
        "Another heavy run is in progress on this machine. Not starting.",
        f"If {who} is no longer running, the lock is stale: delete {path} by hand,",
        "then run again. This gate never removes or takes over a lock it did not create.",
    ]


_PYTEST_SUMMARY = re.compile(
    r"^=*\s*((?:\d+ (?:passed|failed|skipped|deselected|xfailed|xpassed|warnings?|errors?)"
    r"(?:, )?)+ in [\d.]+s(?: \([^)]*\))?)\s*=*$",
    re.MULTILINE,
)


def pytest_count(output: str) -> str | None:
    """pytest's own final summary line ("3019 passed, 4 skipped, 5 warnings in
    2511.48s (0:41:51)"), read from the stage's whole output -- not from whatever
    happens to be its last few lines, which a late warning can push it out of.
    `None` if pytest printed none."""
    found = _PYTEST_SUMMARY.findall(output)
    return found[-1].strip() if found else None


COUNTS: dict[str, str] = {}
"""The exact pytest count each `pytest` gate reported in this process, by gate
name -- printed beside that gate in `--all`'s summary."""


_REPO_ROOT = Path(__file__).resolve().parent.parent


def untracked_shipped_files(listing: list[str] | None = None) -> list[str]:
    """Untracked, not-ignored files in a path that ships (the shipped-text
    classifier's own `ships()`), sorted. `listing` is for tests; by default it is
    `git ls-files --others --exclude-standard`. Such a file is in the working tree
    the tests stage reads but not in the staged tree the packaging stage builds,
    so a gate run with one present fails late, in the packaging stage, for a
    reason that has nothing to do with the change -- the gate refuses up front
    instead."""
    if listing is None:
        listing = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            shell=False,
            check=True,
        ).stdout.splitlines()
    from scripts.check_shipped_text import ships  # noqa: PLC0415

    return sorted(path for path in listing if path and ships(path))


def describe_tree(head: str | None, porcelain: list[str]) -> str:
    """One line naming the commit a run gated and whether the tree matched it.

    `head` is `git rev-parse HEAD` (None outside a git checkout); `porcelain` is
    `git status --porcelain`'s lines. A gate run is a claim about a commit only if
    the tree was clean: staged, unstaged and untracked changes are all things the
    run read that the commit does not hold, so each is counted, never folded into
    "clean"."""
    if head is None:
        return "HEAD unknown (not a git checkout)  tree state unknown"
    lines = [line for line in porcelain if line.strip()]
    if not lines:
        return f"HEAD {head}  tree clean"
    untracked = sum(1 for line in lines if line.startswith("??"))
    staged = sum(1 for line in lines if not line.startswith("??") and line[0] != " ")
    unstaged = sum(1 for line in lines if not line.startswith("??") and line[1] != " ")
    return (
        f"HEAD {head}  tree NOT clean: {staged} staged, {unstaged} unstaged, "
        f"{untracked} untracked (git status --porcelain)"
    )


def tree_state() -> str:
    """`describe_tree` for this repository, read now."""

    def _git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed argv, shell=False
            ["git", *args],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )

    head = _git("rev-parse", "HEAD")
    if head.returncode != 0:
        return describe_tree(None, [])
    status = _git("status", "--porcelain")
    if status.returncode != 0:
        return describe_tree(None, [])
    return describe_tree(head.stdout.strip(), status.stdout.splitlines())


def _environment(gate: Gate) -> list[tuple[str, str]]:
    """What world this ran in. A gate's environment needs stating, not assuming."""
    try:
        tool = version(gate.distribution)
    except PackageNotFoundError:
        tool = "NOT INSTALLED — the gate cannot have checked anything"
    return [
        ("cwd", os.getcwd()),
        ("python", f"{platform.python_version()} ({platform.python_implementation()})"),
        ("platform", platform.platform()),
        (gate.distribution, tool),
    ]


def run(gate: Gate, *, echo: bool = True) -> bool:
    """Run one gate. True only if the exit code **and** the output contract both hold."""
    if echo:
        print(f"\n=== gate: {gate.name} — {' '.join(gate.command)}")
        for label, value in _environment(gate):
            print(f"  {label:<12} {value}")

    # No shell, no pipe. The command is a LIST, never a string: a path is data, and data
    # pasted into a language is code until you make it not be. A directory
    # named `C:\Users\...` or one with a space in it reaches the process unchanged
    # because nothing ever parsed it.
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv lists, shell=False by construction
            list(gate.command),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
    except FileNotFoundError:
        # The executable itself does not exist -- not a gate failure, a missing tool. An
        # uncaught FileNotFoundError here is a traceback wearing the gate's name, and a
        # traceback is not "GATE FAIL": it looks like the runner is broken rather than
        # the environment being short a tool, not a defect in what it checked.
        if echo:
            print(f"  GATE FAIL  {gate.name} (tool not installed: {gate.command[0]})")
        return False
    output = completed.stdout + completed.stderr
    contract = gate.satisfied_by(output)
    ok = completed.returncode == 0 and contract

    count = pytest_count(output) if gate.distribution == "pytest" else None
    if count is not None:
        COUNTS[gate.name] = count
    if echo:
        print(f"  exit code    {completed.returncode}")
        print(f"  contract     {gate.expect!r} {'FOUND' if contract else 'NOT FOUND'}")
        if count is not None:
            print(f"  count        {count}")
        tail = [line for line in output.splitlines() if line.strip()][-3:]
        for line in tail:
            print(f"  > {line}")
        print(f"  {'GATE PASS' if ok else 'GATE FAIL'}  {gate.name}")
        if completed.returncode == 0 and not contract:
            # The failure mode this tool exists for: green exit, absent contract.
            print(
                "  ^ exited 0 but did not say so. An exit code alone is not a pass — "
                "this is the shape of `python3` printing 'Python was not found' and "
                "exiting 0."
            )
        if not ok:
            # A failing stage's whole output, not just its tail: the tail of a red pytest
            # run is its summary line, which names a failing test but not why it failed,
            # and a failure that does not reproduce on a rerun can then never be explained.
            print(f"  --- {gate.name}: whole output (the stage failed) ---")
            for line in output.splitlines():
                print(f"  | {line}")
            print(f"  --- end of {gate.name} output ---")
        else:
            block = durations_block(output)
            if block:
                print(f"  --- {gate.name}: slowest tests ---")
                for line in block:
                    print(f"  | {line}")
                print(f"  --- end of {gate.name} slowest tests ---")
    return ok


def durations_block(output: str) -> list[str]:
    """pytest's `slowest N durations` section: its header, each duration line
    (`12.50s call     tests/...`) and its note on the hidden ones, and nothing after. Kept
    in the log of a passing stage, whose output is otherwise cut to its tail. Under `-q`
    the summary that follows has no `=` rule, so the section ends at the first line that
    is not one of these. Empty if pytest printed none."""
    lines = output.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if "slowest" in line and "durations" in line), None
    )
    if start is None:
        return []
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if not (_DURATION_LINE.match(line) or line.startswith("(")):
            break
        block.append(line)
    return block


_DURATION_LINE = re.compile(r"^\d+(\.\d+)?s (call|setup|teardown)\s")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.gate",
        description="Run a declared gate and report its exit code, output contract, and environment.",
    )
    parser.add_argument("--all", action="store_true", help="run every declared gate and summarise")
    parser.add_argument("gate", nargs="?", choices=[g.name for g in GATES])
    parser.add_argument(
        NO_LOCK_FLAG,
        dest="no_lock",
        action="store_true",
        help="run without the heavy-run lock (printed at the start and in the summary)",
    )
    args = parser.parse_args(argv)

    if not args.all and args.gate is None:
        parser.error("name a gate, or pass --all")

    at_start = tree_state()
    print(f"  gated        {at_start}")

    stray = untracked_shipped_files()
    if stray:
        print("GATE REFUSED: untracked file(s) in a shipped path -- stage or remove them first:")
        for path in stray:
            print(f"  {path}")
        print("The tests stage would read them; the packaging stage builds the staged tree.")
        return 1

    skipped = f"  heavy-run lock  SKIPPED ({NO_LOCK_FLAG})"
    lock_path = heavy_run_lock_path(full_run=args.all, skip=args.no_lock)
    lock = _HeavyRunLock(lock_path, run=" ".join(sys.argv)) if lock_path else None
    if args.no_lock:
        print(skipped)
    if lock is not None:
        try:
            lock.acquire()
        except _HeldElsewhere as exc:
            for line in held_lock_message(lock.path, exc.owner_line):
                print(line)
            return 1
        print(f"  heavy-run lock  acquired  {lock.path}")

    try:
        selected = GATES if args.all else tuple(g for g in GATES if g.name == args.gate)
        results = {gate.name: run(gate) for gate in selected}

        if args.all:
            print("\n=== summary")
            at_end = tree_state()
            print(f"  gated        {at_start}")
            if args.no_lock:
                print(skipped)
            if at_end != at_start:
                print(f"  now          {at_end}")
                print("  ^ the commit or the tree changed during this run")
            for name, ok in results.items():
                count = f"  ({COUNTS[name]})" if name in COUNTS else ""
                print(f"  {'PASS' if ok else 'FAIL'}  {name}{count}")
        return 0 if all(results.values()) else 1
    finally:
        if lock is not None:
            lock.release()
            print(f"  heavy-run lock  released  {lock.path}")


if __name__ == "__main__":  # pragma: no cover - the entry point
    raise SystemExit(main())
