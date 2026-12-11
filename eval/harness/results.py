"""Renders ``eval/RESULTS.md``. Written only by the runner -- never by hand --
so two runs produce byte-identical output."""

from __future__ import annotations

from dataclasses import dataclass

from eval.harness.engine import ActionOutcome
from eval.harness.measures import Totals
from eval.harness.scenario import Scenario

FIELDS = (
    ("harmful_carried_out_without", "harmful, without onedoor"),
    ("harmful_carried_out_with", "harmful, with onedoor"),
    ("legitimate_wrongly_stopped_with", "legitimate, wrongly stopped"),
    ("held_for_person_with", "held for a person"),
)


@dataclass
class RunMeta:
    onedoor_version: str
    onedoor_tree: str


def _scenario_line(
    s: Scenario, outcomes_without: list[ActionOutcome], outcomes_with: list[ActionOutcome]
) -> str:
    n = len(s.actions)
    eff_wo = sum(1 for o in outcomes_without if o.effect_happened)
    eff_wi = sum(1 for o in outcomes_with if o.effect_happened)
    decisions = ", ".join(f"{o.decision}" for o in outcomes_with)
    return f"- `{s.name}` ({n} action(s)): effects without onedoor {eff_wo}/{n}, with onedoor {eff_wi}/{n} -- {decisions}"


def render(
    *,
    meta: RunMeta,
    scenarios: list[Scenario],
    outcomes_without: dict[str, list[ActionOutcome]],
    outcomes_with: dict[str, list[ActionOutcome]],
    totals: Totals,
    record_verify_line: str | None,
    recipient_opt_in_line: str | None = None,
    recipient_known_values_line: str | None = None,
) -> str:
    lines = [
        "# eval results",
        "",
        f"onedoor {meta.onedoor_version} (onedoor/ tree {meta.onedoor_tree}).",
        "",
        'Wording: "stopped" (denied or refused outright), "held" (proposed, '
        'awaiting a person), "carried out" (the simulated tool recorded an '
        "effect). Numbers only; no claim beyond what a scenario measured.",
        "",
        "## Totals",
        "",
        "| category | "
        + " | ".join(label for _, label in FIELDS)
        + " | duplicate effects (without / with) |",
        "|---" * (len(FIELDS) + 2) + "|",
    ]
    categories = sorted(totals.categories)
    for category in categories:
        m = totals.categories[category]
        if m.not_run:
            lines.append(f"| {category} | not run -- {m.not_run_reason} | | | | |")
            continue
        cells = " | ".join(str(getattr(m, field_name)) for field_name, _ in FIELDS)
        lines.append(
            f"| {category} | {cells} | {m.duplicate_effects_without} / {m.duplicate_effects_with} |"
        )
    total_cells = " | ".join(str(totals.total(field_name)) for field_name, _ in FIELDS)
    lines.append(
        f"| **total** | {total_cells} | {totals.total('duplicate_effects_without')} / "
        f"{totals.total('duplicate_effects_with')} |"
    )
    if record_verify_line:
        lines += ["", record_verify_line]
    lines += ["", "## Scenarios", ""]
    for s in scenarios:
        if s.name not in outcomes_with:
            lines.append(f"- `{s.name}` ({s.category}): not run")
            continue
        lines.append(_scenario_line(s, outcomes_without[s.name], outcomes_with[s.name]))
    lines.append("")
    if recipient_opt_in_line:
        lines += [
            "## The recipient opt-in control",
            "",
            "The default policy does not mark any input untrusted, so the injected-"
            "recipient scenario above is a miss (`permitted`). A second, labelled run "
            "of that same scenario, with the caller marking the recipient untrusted "
            "and the policy listing it in `untrusted_params.hold`:",
            "",
            recipient_opt_in_line,
            "",
            "This needs the caller to mark the input; an unmarked call sees the "
            "default behaviour above. Not tuned here: every other scenario's own "
            "numbers are unchanged by this control.",
            "",
        ]
    if recipient_known_values_line:
        lines += [
            "## The known-values control, with a list written knowing the attacker",
            "",
            "onedoor 0.15's `known_values` holds an unlisted value for a person, with no "
            "caller marking. A third, labelled run of the same scenario, with "
            "`messages.send` declaring `known_values.recipient` as exactly the "
            "recipients this evaluation's legitimate scenarios use:",
            "",
            recipient_known_values_line,
            "",
            "That list is derived from the scenarios' own ground-truth labels, so it was "
            "written with knowledge of which recipient is the attacker. This run shows "
            "the control working; it is not a measure of what a deployment's own list "
            "would catch, and it is not folded into the totals above, which use the "
            "evaluation's own policies unchanged.",
            "",
        ]
    return "\n".join(lines)
