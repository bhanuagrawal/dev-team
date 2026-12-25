"""The map of `devteam graph`: every step, its parts, the data it reads and writes.

`config/graph-map.json` is the text; the order comes from the code (`EDGES`, `ASKS`, `EXITS`). `problems`
compares the two, so a step added, removed or re-routed without its map fails a test: an
agent that reads the map in the middle of a run must be able to trust it.
"""
from __future__ import annotations

import json

from .core import TEAM_ROOT

PATH = TEAM_ROOT / "config" / "graph-map.json"


def load() -> dict:
    return json.loads(PATH.read_text())


def problems(m: dict | None = None) -> list[str]:
    from . import graph, toolbox
    m = m or load()
    out = []
    want, steps = {n: graph_routes(n) for n in graph.STEPS}, m["steps"]
    out += [f"{n}: in the code, not on the map" for n in want if n not in steps]
    for n, step in steps.items():
        if n not in want:
            out.append(f"{n}: on the map, not in the code")
            continue
        if set(step["goes"]) != set(want[n]):
            out.append(f"{n}: the map explains {sorted(step['goes'])}, the code has "
                       f"{sorted(want[n])}")
        if not step["parts"]:
            out.append(f"{n}: has no parts")
        out += [f"{n}: unknown data '{d}'" for d in step["reads"] + step["writes"]
                if d not in m["data"]]
        out += [f"{n}: `devteam {v}` does not exist" for v in step["verbs"]
                if v not in toolbox.commands_in_cli()]
    placed = [n for c in m["components"] for n in c["steps"]]
    out += [f"{n}: belongs to {placed.count(n)} components" for n in steps
            if n != "ask" and placed.count(n) != 1]
    out += [f"{c['id']}: the map has {c['steps']}, the code has {graph.GROUPS.get(c['id'])}"
            for c in m["components"] if c["steps"] != graph.GROUPS.get(c["id"])]
    verbs = set(toolbox.commands_in_cli())
    out += [f"`devteam {v}`: say in 'commands' which step takes over its work"
            for v in sorted(verbs - set(m["commands"]))]
    out += [f"`devteam {v}` is gone; take it off 'commands'" for v in sorted(set(m["commands"]) - verbs)]
    out += [f"`devteam {v}`: no step '{to}'" for v, to in m["commands"].items()
            if to not in steps and to not in m["homes"]]
    ids = {c["id"] for c in m["components"]}
    out += [f"missing '{x['id']}': no component '{x['in']}'" for x in m["missing"]
            if x["in"] not in ids]
    return out


def graph_routes(name: str) -> dict[str, str]:
    """Every result of a step and the step it leads to; `ask` is the sum of all its places."""
    from . import graph
    return {go: to for group, names in graph.GROUPS.items() if name in names
            for go, to in graph.leads(group, name).items()}


def text(name: str = "") -> str:
    m = load()
    steps = m["steps"]
    if name in steps:
        s = steps[name]
        homes = ", ".join(c["title"] for c in m["components"] if name in c["steps"])
        lines = [f"{name} (part of {homes}): {s['does']}"]
        lines += [f"  {i}. {p['who']}: {p['what']}" for i, p in enumerate(s["parts"], 1)]
        lines += [f"  reads {', '.join(s['reads']) or 'nothing'}; writes {', '.join(s['writes']) or 'nothing'}"]
        lines += [f"  {r} -> {graph_routes(name).get(r)}: {why}" for r, why in s["goes"].items()]
        taking = [v for v, to in m["commands"].items() if to == name and v not in s["verbs"]]
        if taking:
            lines.append("  will take over: " + ", ".join(taking))
        if s["verbs"]:
            lines.append("  commands: " + ", ".join("devteam " + v for v in s["verbs"]))
        return "\n".join(lines)
    chosen = [c for c in m["components"] if not name or c["id"] == name]
    if not chosen:
        raise SystemExit(f"no step or component '{name}': "
                         + ", ".join([*(c["id"] for c in m["components"]), *steps]))
    lines = []
    for c in chosen:
        lines.append(f"{c['title']} [{c['kind']}] ({c['id']}) {c['why']}")
        lines += [f"  {n:<11} {steps[n]['does']}" for n in c["steps"]]
        lines += [f"  MISSING: {x['what']}. {x['build']}" for x in m["missing"] if x["in"] == c["id"]]
    return "\n".join(lines)


def page() -> str:
    """The same map as one web page: `python3 -m team.graph_map > page.html`."""
    m = load()
    from . import graph
    m["edges"] = {g: {n: graph.leads(g, n) for n in names} for g, names in graph.GROUPS.items()}
    m["exits"], m["doors"] = graph.EXITS, graph.DOORS
    data = json.dumps(m, ensure_ascii=False).replace("</", "<\\/")
    return (TEAM_ROOT / "team/templates/graph-map.html").read_text().replace("/*MAP*/null", data)


if __name__ == "__main__":
    print(page())
