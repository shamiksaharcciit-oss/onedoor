"""The gate runner's companion. Three classes, held structurally.

Two layers, covering two of the three instances that landed while `0.5.0`
was being cut as **old classes wearing new clothes**. Both become tests here rather than
cautionary notes, which is the whole point of the ticket:

1. **`$?` after a pipe** — the trap itself. No committed shell may read an exit status
   that belongs to the last stage of a pipeline rather than to the gate.
2. **Proxy-for-contract, fifth instance** — a monitor filter matching `passed` fired on
   ruff's *"All checks passed!"* instead of a pytest summary. A proxy matches whatever
   else happens to say it, so the declared contracts must not be able to match each
   other.
3. **A path is data, and data pasted into a language is code until you make it not be** —
   a heredoc mangled `\\U` inside a Windows path. The runner must never build a command
   by string interpolation.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import gate

ROOT = Path(__file__).resolve().parent.parent
GATE_SOURCE = Path(gate.__file__)

SHELL_BEARING = (
    list(ROOT.glob(".github/workflows/*.yml"))
    + list(ROOT.glob("scripts/*.sh"))
    + list(ROOT.glob("*.md"))
)

PIPE_THEN_STATUS = re.compile(
    r"\|[^\n|]*\n?[^\n]*?\$\?"  # a pipe, then `$?` before the next blank line
)
FENCE = re.compile(r"```(?:bash|sh|shell|powershell|console)\n(.*?)```", re.S)

# The fence stage's scan lives in a private checkout named by this variable. CI has no
# such checkout, so there the stage must fail closed with exactly this line.
FENCE_CHANNEL_ENV = "ONEDOOR_FENCE_CHANNEL"
FENCE_FAIL_CLOSED = (
    "FENCE GATE FAIL: the scan's checkout is missing or not clean "
    "(ONEDOOR_FENCE_CHANNEL is not set)\n"
)


# --- 1. The trap itself -----------------------------------------------------------


def _shell_blocks(path: Path) -> list[str]:
    """Shell text in a file: whole file for scripts/workflows, fenced blocks for docs."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".md":
        return FENCE.findall(text)
    return [text]


def _reads_a_pipes_status(line: str) -> bool:
    """True iff `line` reads `$?` from the exit of an actual pipeline.

    `||` is shell logical-OR, not a pipe: `cmd || code=$?` reads `cmd`'s own
    status, exactly like a bare `cmd; code=$?` would, so it is not the trap.
    A `#`-led comment describes shell without running it, so it cannot read
    anything's status either. Both are excluded before the real check: a
    single `|` still present before the `$?` is a genuine pipeline.
    """
    if line.lstrip().startswith("#"):
        return False
    if "$?" not in line:
        return False
    if "PIPESTATUS" in line or "pipefail" in line:
        return False
    before = line.split("$?")[0]
    return "|" in before.replace("||", "")


def test_no_committed_shell_reads_a_status_that_belongs_to_a_pipe() -> None:
    """`cmd | tail` then `$?` reads *tail's* status. Third appearance, now a test.

    Scanned rather than remembered: every workflow, every `scripts/*.sh`, and every
    fenced shell block in the repo's markdown — which is where handovers live, and a
    handover is a script somebody pastes.
    """
    offenders: dict[str, list[str]] = {}
    for path in SHELL_BEARING:
        for block in _shell_blocks(path):
            for line in block.splitlines():
                if _reads_a_pipes_status(line):
                    offenders.setdefault(str(path.relative_to(ROOT)), []).append(line.strip())
    assert not offenders, (
        f"committed shell reads `$?` after a pipe: {offenders}. That is the last "
        "command's status, not the gate's. Use `python -m scripts.gate`, or take "
        "PIPESTATUS[0] deliberately."
    )


def test_a_double_pipe_before_status_is_not_flagged() -> None:
    """`||` is logical-OR, not a pipe -- `cmd || code=$?` reads `cmd`'s own status."""
    assert not _reads_a_pipes_status('wait "$pid" || code=$?')


def test_a_comment_describing_the_pattern_is_not_flagged() -> None:
    """A `#`-led line describes shell; it does not run it, so it reads nothing."""
    assert not _reads_a_pipes_status("#   || code=$?` instead, as elsewhere")


def test_a_real_pipe_before_status_is_still_flagged() -> None:
    """`cmd | tail` then `$?` still reads *tail's* status, not the piped command's."""
    assert _reads_a_pipes_status("cmd | tail -5; echo $?")


def test_a_pipe_after_the_double_pipe_is_still_flagged() -> None:
    """A real pipe can sit before a `||` fallback on the same line; still a trap."""
    assert _reads_a_pipes_status('cmd | tail -5 || true; echo "$?"')


def test_the_runner_never_pipes_a_gate_into_anything() -> None:
    """Structural: `shell=False`, and the command is a list, never a formatted string."""
    tree = ast.parse(GATE_SOURCE.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"run", "call", "check_output", "Popen"}
    ]
    assert calls, "the runner does not call subprocess at all"
    for call in calls:
        shell = [k for k in call.keywords if k.arg == "shell"]
        assert shell, "subprocess call without an explicit `shell=`"
        assert isinstance(shell[0].value, ast.Constant) and shell[0].value.value is False, (
            "the runner must pass shell=False — a shell is what re-parses a path"
        )
        first = call.args[0]
        assert not isinstance(first, ast.JoinedStr | ast.BinOp), (
            "the command is built by string interpolation; it must be a list"
        )


# --- 2. Proxy-for-contract, fifth instance ----------------------------------------


def _run(g: gate.Gate, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """What this gate actually prints, run for real.

    The tests gate runs `pytest -q` over a generated one-test file rather than the whole
    suite: running the suite from inside the suite recurses, and a recorded sample would
    be a fixture that drifts from the tool it claims to describe. A tiny real run is
    genuine pytest output.
    """
    if g.name == "tests":
        probe = tmp_path / "test_probe.py"
        probe.write_text("def test_ok() -> None:\n    assert True\n", encoding="utf-8")
        command = [sys.executable, "-m", "pytest", "-q", str(probe), "-p", "no:cacheprovider"]
        cwd = tmp_path
    else:
        command, cwd = list(g.command), ROOT
    return subprocess.run(  # noqa: S603 - fixed argv from the declared table
        command, capture_output=True, text=True, shell=False, check=False, cwd=cwd
    )


def _real_output(g: gate.Gate, tmp_path: Path) -> str:
    return (lambda c: c.stdout + c.stderr)(_run(g, tmp_path))


def test_each_pattern_matches_its_own_gates_real_output(tmp_path: Path) -> None:
    """A contract nothing emits would fail every run forever.

    **Three outcomes, not two.** If the gate itself is currently red, this test cannot
    tell a badly-written contract from a repository that simply does not pass — that is
    *unverifiable*, and an unverifiable result is surfaced, never collapsed
    into the failure next to it. An earlier version reported "the gate can never pass"
    whenever `mypy` had an error, which sent the reader hunting for a contract bug that
    was not there.

    **The fence stage where no checkout is named.** Its scan lives in a private checkout
    that CI does not have. With ONEDOOR_FENCE_CHANNEL unset the stage cannot pass by
    design, so there this test checks that it fails closed: exit 1 and exactly the one
    fixed line, which its own contract does not match. Where the variable names a
    checkout, the fence stage is checked like every other stage, for real.
    """
    for g in gate.GATES:
        completed = _run(g, tmp_path)
        output = completed.stdout + completed.stderr
        if g.name == "fence" and not os.environ.get(FENCE_CHANNEL_ENV):
            assert completed.returncode == 1, (
                f"with {FENCE_CHANNEL_ENV} unset the fence stage must exit 1, "
                f"it exited {completed.returncode}: {output!r}"
            )
            assert output == FENCE_FAIL_CLOSED, (
                f"with {FENCE_CHANNEL_ENV} unset the fence stage must print exactly "
                f"{FENCE_FAIL_CLOSED!r}, it printed {output!r}"
            )
            assert not g.satisfied_by(output), "the fence contract matches its fail line"
            continue
        if completed.returncode != 0:
            raise AssertionError(
                f"the {g.name} gate is currently RED, so its contract could not be "
                f"checked here. This is not a contract defect — fix the gate first. "
                f"Tail: {output.strip().splitlines()[-1] if output.strip() else '(no output)'}"
            )
        assert g.satisfied_by(output), (
            f"{g.name}'s contract {g.expect!r} does not appear in its own PASSING "
            "output — the gate can never report success"
        )


def test_no_pattern_matches_another_gates_real_output(tmp_path: Path) -> None:
    """The fifth proxy-for-contract instance, encoded as the confusion that occurred.

    Not substring containment between the declared strings — **the real thing**: one
    gate's output must not satisfy another gate's contract. The first draft of the table
    declared the tests gate as the literal `" passed"`, which ruff's *"All checks
    passed!"* satisfies, so a lint run would have counted as a passing test run. This
    test caught it on its first execution, inside the tool built to prevent exactly that
    confusion.
    """
    outputs = {g.name: _real_output(g, tmp_path) for g in gate.GATES}
    for g in gate.GATES:
        for other_name, other_output in outputs.items():
            if other_name == g.name:
                continue
            assert not g.satisfied_by(other_output), (
                f"{g.name}'s contract {g.expect!r} is satisfied by {other_name}'s "
                f"output — one gate can be marked green by another gate's words"
            )


def test_no_contract_is_a_bare_common_word() -> None:
    """`passed` alone is a proxy; a pattern requiring a **count** is a contract."""
    for g in gate.GATES:
        assert g.expect.strip() != "passed"
        assert len(g.expect) >= 7, f"{g.name}'s contract {g.expect!r} is too generic"


# --- 3. A path is data ------------------------------------------------------------


def test_a_path_with_a_backslash_escape_survives_the_runner(tmp_path: Path) -> None:
    r"""`C:\Users\...` contains `\U`, which is an escape in several languages.

    The heredoc that mangled it was building a command by pasting a path into source.
    The runner passes argv as a list, so nothing ever parses the path — asserted by
    round-tripping a directory whose name carries the exact hazard.
    """
    hostile = tmp_path / "Users" / "unicode-\\U-and space"
    hostile.mkdir(parents=True)
    marker = hostile / "marker.txt"
    marker.write_text("contract-token", encoding="utf-8")

    completed = subprocess.run(  # noqa: S603 - a fixed interpreter with a list argv
        [sys.executable, "-c", "import sys; print(open(sys.argv[1]).read())", str(marker)],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "contract-token" in completed.stdout


# --- The runner's own behaviour ---------------------------------------------------


def test_a_green_exit_with_no_contract_is_a_failure(capsys: pytest.CaptureFixture[str]) -> None:
    """The `python3`-on-Windows shape: exits 0, checked nothing, must not pass.

    This is the failure the whole tool exists for, so it is asserted rather than
    described.
    """
    liar = gate.Gate(
        name="liar",
        command=(sys.executable, "-c", "print('Python was not found')"),
        expect="Success: no issues found in",
        distribution="mypy",
    )
    assert gate.run(liar) is False
    out = capsys.readouterr().out
    assert "exit code    0" in out
    assert "NOT FOUND" in out
    assert "exited 0 but did not say so" in out


def test_a_nonzero_exit_with_the_contract_present_is_also_a_failure() -> None:
    """Both halves, not either. A contract in the output of a failing process is noise."""
    contradictory = gate.Gate(
        name="contradictory",
        command=(sys.executable, "-c", "print('All checks passed!'); raise SystemExit(3)"),
        expect="All checks passed!",
        distribution="ruff",
    )
    assert gate.run(contradictory, echo=False) is False


def test_the_runner_prints_what_it_ran_and_where(capsys: pytest.CaptureFixture[str]) -> None:
    """A control indistinguishable from its own absence is not yet a control."""
    ok = gate.Gate(
        name="ok",
        command=(sys.executable, "-c", "print('All checks passed!')"),
        expect="All checks passed!",
        distribution="ruff",
    )
    assert gate.run(ok) is True
    out = capsys.readouterr().out
    assert "gate: ok" in out
    assert "cwd" in out and "python" in out and "platform" in out
    assert "GATE PASS" in out


def test_a_missing_tool_is_reported_as_having_checked_nothing() -> None:
    """An absent distribution is not a version string, and must not read as one."""
    absent = gate.Gate(
        name="absent",
        command=(sys.executable, "-c", "print('x')"),
        expect="x",
        distribution="a-distribution-that-does-not-exist",
    )
    labels = dict(gate._environment(absent))
    assert "NOT INSTALLED" in labels["a-distribution-that-does-not-exist"]
    assert "cannot have checked anything" in labels["a-distribution-that-does-not-exist"]


# --- a missing tool is GATE FAIL, never a traceback ---------------------------------


def test_a_missing_tool_fails_the_gate_without_raising(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`subprocess.run` on a nonexistent executable raises `FileNotFoundError`.

    Uncaught, that is a traceback wearing the gate's name -- indistinguishable from the
    runner itself being broken. It must instead print `GATE FAIL <gate> (tool not
    installed: <name>)` and return False, with nothing raised past `run()`.
    """
    ghost = gate.Gate(
        name="ghost",
        command=("onedoor-tool-that-does-not-exist-xyz", "--version"),
        expect="anything",
        distribution="ruff",
    )
    result = gate.run(ghost)  # must not raise
    assert result is False
    out = capsys.readouterr().out
    assert "GATE FAIL  ghost (tool not installed: onedoor-tool-that-does-not-exist-xyz)" in out


# --- a contract that captures a count must reject zero ------------------------------


def test_the_format_gates_contract_rejects_zero_files_formatted() -> None:
    fmt = next(g for g in gate.GATES if g.name == "format")
    assert not fmt.satisfied_by("0 files already formatted"), (
        "zero files formatted examined nothing; it must not satisfy the contract"
    )
    assert fmt.satisfied_by("3 files already formatted"), "a real positive count must still pass"


def test_the_types_gates_contract_rejects_zero_source_files() -> None:
    types_gate = next(g for g in gate.GATES if g.name == "types")
    assert not types_gate.satisfied_by("Success: no issues found in 0 source files"), (
        "zero source files examined nothing; it must not satisfy the contract"
    )
    assert types_gate.satisfied_by("Success: no issues found in 12 source files")


def test_the_tests_gates_contract_rejects_zero_passed() -> None:
    tests_gate = next(g for g in gate.GATES if g.name == "tests")
    assert not tests_gate.satisfied_by("0 passed"), (
        "zero tests passed examined nothing; it must not satisfy the contract"
    )
    assert tests_gate.satisfied_by("5 passed")


def test_the_lint_gates_contract_carries_no_count_and_is_unaffected() -> None:
    """`ruff check`'s success message is a sentence, not a count -- nothing for the
    zero-examined rule to bind to. Documented as a deliberate non-case, not a gap."""
    lint = next(g for g in gate.GATES if g.name == "lint")
    assert lint.satisfied_by("All checks passed!")


def test_every_gate_runs_under_the_gates_own_interpreter() -> None:
    """Never a bare `python`/`pytest`/`ruff`/`mypy` for the OS to find: from inside a
    Windows venv a bare `python` resolved to the BASE interpreter (no `build` there),
    and `pytest` to whichever venv came first on PATH, so a gate run "on 3.14" ran its
    tests on 3.12. Every command starts with this interpreter, tools through `-m`."""
    for g in gate.GATES:
        assert g.command[0] == sys.executable, f"{g.name} runs {g.command[0]!r}"
        assert g.command[1] == "-m", f"{g.name} must run its tool as a module"


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (
            "....\n= 3019 passed, 4 skipped, 5 warnings in 2511.48s (0:41:51) =\n"
            "C:\\x\\plugin.py:306: PytestDeprecationWarning: late warning\n  warnings.warn(x)\n",
            "3019 passed, 4 skipped, 5 warnings in 2511.48s (0:41:51)",
        ),
        ("2 failed, 7 passed in 0.31s\n", "2 failed, 7 passed in 0.31s"),
        ("All checks passed!\n", None),
    ],
)
def test_the_pytest_count_is_read_from_the_whole_output(output: str, expected: str | None) -> None:
    """The exact count, even when a later warning pushes it out of the tail the gate
    echoes -- which is how a 3.14 run's count went unreported."""
    assert gate.pytest_count(output) == expected


def test_the_summary_prints_each_tests_stage_count(capsys: pytest.CaptureFixture[str]) -> None:
    probe = gate.Gate(
        name="probe",
        command=(sys.executable, "-c", "print('= 12 passed, 1 skipped in 0.50s ='); print('w')"),
        expect=r"[1-9]\d* passed",
        distribution="pytest",
    )
    assert gate.run(probe) is True
    assert "  count        12 passed, 1 skipped in 0.50s" in capsys.readouterr().out
    assert gate.COUNTS["probe"] == "12 passed, 1 skipped in 0.50s"


# --- A red run says why -------------------------------------------------------------


def test_a_failing_stage_prints_its_whole_output_not_only_the_tail(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A red tests stage once logged only `1 failed, 3395 passed`: the name of a failing
    test with no traceback, for a failure that did not come back on a rerun. Every line a
    failing stage printed is kept in the log, the reason far above the summary included."""
    script = (
        "print('E   AssertionError: the reason, far above the tail')\n"
        "for i in range(40): print(f'filler line {i}')\n"
        "print('= 1 failed, 2 passed in 0.10s =')\n"
        "raise SystemExit(1)\n"
    )
    red = gate.Gate(
        name="red",
        command=(sys.executable, "-c", script),
        expect=r"[1-9]\d* passed",
        distribution="pytest",
    )
    assert gate.run(red) is False
    out = capsys.readouterr().out
    assert "  | E   AssertionError: the reason, far above the tail" in out
    assert all(f"  | filler line {i}" in out for i in range(40))


def test_the_tests_stage_prints_every_frame_of_a_failing_tests_traceback(tmp_path: Path) -> None:
    """Run with the tests stage's own options, a failure in a helper two calls deep shows
    that helper's whole source, not pytest's one-line short form for middle frames."""
    probe = tmp_path / "test_probe_deep.py"
    probe.write_text(
        "def _inner() -> None:\n"
        "    assert False, 'innermost'\n"
        "\n"
        "def _middle() -> None:\n"
        "    marker_in_the_middle_frame = 1\n"
        "    _inner()\n"
        "\n"
        "def test_deep() -> None:\n"
        "    _middle()\n",
        encoding="utf-8",
    )
    tests_stage = next(g for g in gate.GATES if g.name == "tests")
    completed = subprocess.run(  # noqa: S603 - the declared argv plus a probe path
        [*tests_stage.command, str(probe), "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        cwd=tmp_path,
    )
    output = completed.stdout + completed.stderr
    assert "1 failed" in output, output
    assert "marker_in_the_middle_frame = 1" in output


# --- a slow run can be compared test by test ------------------------------------------------


def test_a_passing_stage_keeps_its_slowest_tests_in_the_log(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A passing stage logs only its tail, but its slowest tests are kept: a tests stage
    that ran 49 and then 57 minutes could not be compared with the 30-minute ones before."""
    script = (
        "print('...')\n"
        "print('============================= slowest 25 durations =============================')\n"
        "print('12.50s call     tests/test_a.py::test_slow_one')\n"
        "print('3.25s setup    tests/test_b.py::test_slow_two')\n"
        "print('(23 durations < 0.005s hidden.  Use -vv to show these durations.)')\n"
        "for i in range(10): print(f'filler {i}')\n"
        "print('= 2 passed in 15.80s =')\n"
    )
    green = gate.Gate(
        name="green",
        command=(sys.executable, "-c", script),
        expect=r"[1-9]\d* passed",
        distribution="pytest",
    )
    assert gate.run(green) is True
    out = capsys.readouterr().out
    assert "  | 12.50s call     tests/test_a.py::test_slow_one" in out
    assert "  | 3.25s setup    tests/test_b.py::test_slow_two" in out
    assert "  | filler 0" not in out, "only the durations block, not the whole output"


def test_the_tests_stage_asks_pytest_for_its_twenty_five_slowest(tmp_path: Path) -> None:
    probe = tmp_path / "test_probe_fast.py"
    probe.write_text("def test_ok() -> None:\n    assert True\n", encoding="utf-8")
    tests_stage = next(g for g in gate.GATES if g.name == "tests")
    completed = subprocess.run(  # noqa: S603 - the declared argv plus a probe path
        [*tests_stage.command, str(probe), "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        cwd=tmp_path,
    )
    output = completed.stdout + completed.stderr
    assert "1 passed" in output, output
    assert "slowest 25 durations" in output, output
