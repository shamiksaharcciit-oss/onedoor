"""Upstream policy files load with PyYAML's `safe_load`, as the upstream tool's own loader does: YAML
1.1, where an unquoted yes/no/on/off is a boolean. A privilege, tool or writer written that
way is not a string, and the load refuses it; quoted, it is an ordinary string."""

from __future__ import annotations

from pathlib import Path

import pytest

from onedoor.growth import upstream_policy

BASE = """\
oneloop: "0.1"
root_privilege: [read, {root}]
catalogue:
  worker: [read]
installed: []
may_add:
  worker:
    tools: [{tool}]
grow_when: {{instrument: error_rate, writable_by: [{writer}], above: 0.1, min_inputs: 1}}
exam: {{pass: 1.0}}
drafts_per_gap: 1
shadow: {{min_inputs: 1}}
budget: 1
approval: {{grow: person, promote: person}}
remove_when: {{above: 0.5}}
"""


def _load(tmp_path: Path, *, root: str = "write", tool: str = "t", writer: str = "w") -> object:
    path = tmp_path / "growth.yaml"
    path.write_text(BASE.format(root=root, tool=tool, writer=writer), encoding="utf-8")
    return upstream_policy.load(path)


def test_the_base_policy_loads(tmp_path: Path) -> None:
    _load(tmp_path)


@pytest.mark.parametrize(
    ("field", "value", "key"),
    [
        ("root", "no", "root_privilege"),
        ("tool", "on", "may_add.worker.tools"),
        ("writer", "yes", "grow_when.writable_by"),
        ("writer", "off", "grow_when.writable_by"),
    ],
)
def test_an_unquoted_yaml_boolean_is_refused(
    tmp_path: Path, field: str, value: str, key: str
) -> None:
    with pytest.raises(upstream_policy.PolicyFormatError) as refused:
        _load(tmp_path, **{field: value})
    assert refused.value.key == key


def test_the_same_words_quoted_load_as_strings(tmp_path: Path) -> None:
    policy = _load(tmp_path, root='"no"', tool='"on"', writer='"yes"')
    assert isinstance(policy, upstream_policy.UpstreamPolicy)
    assert policy.root_privilege == ("read", "no")
    assert policy.tools == ("on",)
    assert policy.writable_by == ("yes",)
