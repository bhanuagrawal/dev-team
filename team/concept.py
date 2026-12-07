"""The concept card: one page that says why this app should exist, before it is built.

WHY THIS EXISTS (owner rule 2026-12-01)
---------------------------------------
One app was built for a month — five trades, "official certificates", no
account, no analytics — and nobody had written down who uses it, who pays, why
they would switch from the ten apps already on Play, or what result would mean
"stop". When the owner asked "does the concept make sense?", the honest answer
was no, and the team had never asked.

`docs/CONCEPT.md` answers five questions, one heading each. An app started
after this rule has its build blocked (`doctor concept: BLOCKED`) until all five
are answered; an existing app is warned, and its card is written once during
its check-up — it is what the owner reads when the usage check asks continue /
rebuild / drop.
"""
from __future__ import annotations

import re
from pathlib import Path

REL = "docs/CONCEPT.md"
RULE_DATE = "2026-12-01"
QUESTIONS = (
    ("who", "Who uses it", "the person, in one sentence, and the moment they reach for it"),
    ("job", "The job", "the one job, done on a phone — this is the core journey"),
    ("pays", "Who pays", "who pays, how, and roughly how much; or why it is free"),
    ("switch", "Why switch", "what they use today and why they would switch"),
    ("stop", "When we stop", "the result, by a date, that means we stop or rebuild"),
)

# THE PLATFORMS (owner approval 2026-12-07): where the users are, and what
# launches first. Required for an app started on or after this date; a card
# written before it is read as "one Android app", which is what every such app
# is. Each line is `- <name>: <state>`, an optional `(dir)`, then the reason:
#
#     ## Platforms
#     - android: shipping — readers find books on their phone
#     - web (web/): later — a desktop catalogue once the phone has users
#
# `later` is written into the profile as `dormant`; `devteam onboard` declares
# the rest. Adding a client afterwards is the owner's `devteam platform --set`.
PLATFORMS_RULE_DATE = "2026-12-07"
PLATFORMS = ("platforms", "Platforms",
             "one line per client: `- android: shipping — why` (`later` = not yet); "
             "Play is the only store the team publishes to, so android ships first")

TEMPLATE = "# Concept — {name}\n\n" + "\n".join(
    f"## {title}\n\n_{hint}_\n" for _key, title, hint in (*QUESTIONS, PLATFORMS))

_PLATFORM_LINE = re.compile(
    r"^\s*[-*]\s*([a-z][a-z0-9-]*)\s*(?:\(([^)]*)\))?\s*:\s*"
    r"(shipping|building|dormant|tool|later)\b", re.I | re.M)


def platforms(project: Path) -> dict[str, dict]:
    """`{name: {state, dir}}` from the card's Platforms section ({} = none)."""
    path = Path(project) / REL
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"^##\s+Platforms\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S | re.I)
    if not m:
        return {}
    out: dict[str, dict] = {}
    for name, directory, state in _PLATFORM_LINE.findall(m.group(1)):
        state = state.lower()
        out[name.lower()] = {"state": "dormant" if state == "later" else state,
                             "dir": (directory or "").strip().strip("/")}
    return out


def missing_for(project: Path, state: dict) -> list[str]:
    """`missing` plus the Platforms section for an app started after its rule."""
    out = missing(project)
    created = str(state.get("created") or "")[:10]
    if created and created >= PLATFORMS_RULE_DATE and not platforms(project):
        out.append(PLATFORMS[1])
    return out


def missing(project: Path) -> list[str]:
    """The questions the card does not answer (all of them when there is no card)."""
    path = Path(project) / REL
    if not path.is_file():
        return [title for _k, title, _h in QUESTIONS]
    text = path.read_text(encoding="utf-8", errors="ignore")
    out = []
    for _key, title, _hint in QUESTIONS:
        m = re.search(rf"^##\s+{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", text,
                      re.M | re.S | re.I)
        body = re.sub(r"_[^_]*_", "", m.group(1)).strip() if m else ""
        if len(body) < 20:
            out.append(title)
    return out


def required(state: dict) -> bool:
    """Blocking for apps created on or after the rule; advisory before it."""
    created = str(state.get("created") or "")[:10]
    return bool(created) and created >= RULE_DATE
