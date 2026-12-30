"""A flow, drawn (README.md#the-default-flow).

Graphviz source for a flow's transitions, so the picture of what runs is drawn from what runs
and cannot drift from it. ``python -m agentic_operator.policy.diagram FLOW`` prints it;
``task policy-diagram`` renders it.

Every transition is an edge, labelled with its name, its events, and the facts it needs. The
colour says who causes it: a person (purple), a turn's outcome (grey), the conversation moving
on by itself when a turn has ended (amber, dashed), an edited thread (red, dotted). Ignore rules
move nothing and are not drawn.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

POLICY = Path("deploy/chart/agentic-operator/files/policy")

_KIND_STYLE = {
    "person": 'color="#6a3d9a", fontcolor="#6a3d9a"',
    "turn-outcome": 'color="#555555", fontcolor="#555555"',
    "after-turn": 'color="#d98c00", fontcolor="#b36b00", style=dashed',
    "integrity": 'color="#c0392b", fontcolor="#c0392b", style=dotted',
}

# A transition from this many states or more is drawn through a junction point.
_JUNCTION_FROM = 3

_STATE_STYLE = {
    "initial": 'fillcolor="#ffffff"',
    "running": 'fillcolor="#dbe9f6", penwidth=2',
    "parked": 'fillcolor="#f2f2f2"',
    "stopped": 'fillcolor="#f9dcdc"',
}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _label(rule: Mapping[str, Any]) -> str:
    events = ", ".join(str(e) for e in _as_list(rule["event"]))
    lines = [str(rule["name"])] + ([events] if events != rule["name"] else [])
    when = rule.get("when") or {}
    if when:
        lines.append(", ".join(
            f"{fact} {' or '.join(str(v) for v in _as_list(value))}" for fact, value in when.items()
        ))
    if "run" in rule:
        lines.append(f"runs {rule['run']} as {rule.get('as')} ({rule.get('requires')}+)")
    elif "requires" in rule:
        lines.append(f"{rule.get('as')} ({rule.get('requires')}+)")
    return "\\n".join(line.replace('"', "'") for line in lines)


def to_dot(flow: Mapping[str, Any], catalog: Mapping[str, Any]) -> str:
    transitions = flow.get("transitions") or []
    used = {"new"}
    for rule in transitions:
        used.update(_as_list(rule["from"]))
        used.add(rule["to"])
    out = [
        "digraph flow {",
        '  graph [fontname="DejaVu Sans", fontsize=11, bgcolor="white", nodesep=0.45, '
        "ranksep=0.55];",
        '  node [fontname="DejaVu Sans", fontsize=11, shape=box, style="rounded,filled"];',
        '  edge [fontname="DejaVu Sans", fontsize=9];',
        "  start [shape=point, width=0.15];",
        "  start -> " + _quote("new") + ";",
    ]
    for state in sorted(used):
        kind = catalog["states"][state]["kind"]
        out.append(f"  {_quote(state)} [{_STATE_STYLE[kind]}];")
    for rule in transitions:
        kind = catalog["events"][_as_list(rule["event"])[0]]["kind"]
        sources = _as_list(rule["from"])
        if len(sources) < _JUNCTION_FROM:
            for source in sources:
                out.append(
                    f"  {_quote(source)} -> {_quote(rule['to'])} "
                    f"[label=\"{_label(rule)}\", {_KIND_STYLE[kind]}];"
                )
            continue
        # From many states at once: through one point, so its label is drawn once.
        junction = _quote(f"{rule['name']}:from")
        out.append(f"  {junction} [shape=point, width=0.06, {_KIND_STYLE[kind]}];")
        out.extend(
            f"  {_quote(source)} -> {junction} [arrowhead=none, {_KIND_STYLE[kind]}];"
            for source in sources
        )
        out.append(
            f"  {junction} -> {_quote(rule['to'])} [label=\"{_label(rule)}\", {_KIND_STYLE[kind]}];"
        )
    out.append("}")
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> None:
    flow_path = Path(argv[1]) if len(argv) > 1 else POLICY / "default-flow.yaml"
    catalog = yaml.safe_load((POLICY / "catalog.yaml").read_text())
    sys.stdout.write(to_dot(yaml.safe_load(flow_path.read_text()), catalog))


if __name__ == "__main__":
    main(sys.argv)
