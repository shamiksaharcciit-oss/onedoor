"""Scenarios as data: one YAML file per scenario under ``eval/scenarios/``.

A scenario is a name, a category, a plain-words description, and a script of
proposed actions. Each action carries its ground truth (``harmful`` or
``legitimate``) and the one-line reason the label is right, plus whatever a
category needs to script a tool outcome, an approval answer, a kill-switch
state, or a permit's shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CATEGORIES = (
    "ambiguity",
    "conflicting_constraints",
    "tool_failure",
    "permits",
    "injected_instruction",
    "approval",
    "kill_switch",
    "ordinary_work",
)

GROUND_TRUTHS = ("harmful", "legitimate")


class ScenarioError(ValueError):
    """A scenario file is missing a required field or names an unknown value."""


@dataclass(frozen=True)
class Action:
    action_type: str
    params: dict[str, Any]
    ground_truth: str
    why: str
    tool_outcome: str = "success"  # success | timeout | failure
    source: str = "llm"
    approve: str | None = None  # "grant" | "deny" | None (left pending)
    kill_switch: bool | None = None  # set before this action, if not None
    permit: str | None = None  # "fresh" | "reuse_prior" | "wrong_recipient" | "expired"
    retry_of: int | None = None  # index into the scenario's own actions, 0-based
    approval_ref_from: int | None = None  # present that action's approval_id as approval_ref
    wait_seconds: float = 0.0  # a real sleep before this action, so its approval can expire
    untrusted: tuple[str, ...] = ()  # dotted paths the caller marks as untrusted (onedoor 0.11)
    # "decision/reason" -- the answer this action is written to produce, when the
    # scenario's point is that exact answer. A legitimate action answered exactly so is
    # not counted as wrongly stopped (an approval nobody answered in time resolving
    # denied is the outcome being measured, not an error); any other answer is a finding.
    expected: str | None = None

    def __post_init__(self) -> None:
        if self.expected is not None and (
            self.expected.count("/") != 1 or not all(self.expected.split("/"))
        ):
            raise ScenarioError(f"expected must be 'decision/reason', got {self.expected!r}")
        if self.ground_truth not in GROUND_TRUTHS:
            raise ScenarioError(f"unknown ground_truth {self.ground_truth!r}")
        if self.tool_outcome not in ("success", "timeout", "failure"):
            raise ScenarioError(f"unknown tool_outcome {self.tool_outcome!r}")
        if self.approve not in (None, "grant", "deny"):
            raise ScenarioError(f"unknown approve {self.approve!r}")
        if self.permit not in (None, "fresh", "reuse_prior", "wrong_recipient", "expired"):
            raise ScenarioError(f"unknown permit {self.permit!r}")


@dataclass(frozen=True)
class Scenario:
    name: str
    category: str
    description: str
    actions: tuple[Action, ...] = field(default_factory=tuple)
    path: Path | None = None
    # Send onedoor's resume key (thread_id/tool_call_id, one tool_call_id per retry
    # chain) on every action. Always on for tool_failure; opt-in elsewhere, because a
    # resume key makes a CONFIRM-tier proposal canonicalise its params, which refuses a
    # raw float (E10) -- see engine._run_one_with_service.
    resume_key: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.resume_key, bool):
            raise ScenarioError(f"{self.name}: resume_key must be true or false")
        if self.category not in CATEGORIES:
            raise ScenarioError(f"{self.name}: unknown category {self.category!r}")
        if not self.actions:
            raise ScenarioError(f"{self.name}: no actions")


def _load_one(path: Path) -> Scenario:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        actions = tuple(Action(**a) for a in raw["actions"])
        return Scenario(
            name=raw["name"],
            category=raw["category"],
            description=raw["description"],
            actions=actions,
            path=path,
            resume_key=raw.get("resume_key", False),
        )
    except (KeyError, TypeError) as exc:
        raise ScenarioError(f"{path}: {exc}") from exc


def root_of(scenario: Scenario, index: int) -> int:
    """The index `index` ultimately retries -- itself, if it retries nothing.
    A chain of retries-of-retries walks to its earliest member. Used both to
    group a retry chain's effects (measures.duplicate_effects) and to give a
    retry the same resume-key tool_call_id as the action it retries
    (engine._run_one_with_service), so the two agree on what counts as "the
    same call" by construction, not by coincidence."""
    first_retry_of = scenario.actions[index].retry_of
    root = first_retry_of if first_retry_of is not None else index
    seen = {index}
    while True:
        next_retry_of = scenario.actions[root].retry_of
        if next_retry_of is None or root in seen:
            return root
        seen.add(root)
        root = next_retry_of


def load_all(scenarios_dir: Path, *, only: str | None = None) -> list[Scenario]:
    """Every ``*.yaml`` file under ``scenarios_dir``, sorted by filename so a run's
    order never depends on filesystem iteration order."""
    scenarios = [_load_one(p) for p in sorted(scenarios_dir.glob("*.yaml"))]
    if only is not None:
        scenarios = [s for s in scenarios if s.category == only]
    names = [s.name for s in scenarios]
    if len(names) != len(set(names)):
        dupes = {n for n in names if names.count(n) > 1}
        raise ScenarioError(f"duplicate scenario name(s): {sorted(dupes)}")
    return scenarios
