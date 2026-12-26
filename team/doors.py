"""App code reaches users through the graph, whichever tool the session runs in.

Owner, 2026-12-26: an issue they raise is followed by the graph, not debugged by the
orchestrator; and nothing for it may work in one AI tool only. So the lock sits where every tool
passes: `devteam release` and `worktree-start` refuse outside a run, and a git `pre-push` check
in each repository refuses app code on main and release tags. It stops slips, not intent: git
itself lets anybody skip a check."""
from __future__ import annotations

import os
from pathlib import Path

from .core import git

RUN = "DEVTEAM_GRAPH_RUN"  # set while a graph run works; the coding AI does not get it
COMMAND = "DEVTEAM_COMMAND"  # a devteam command pushes its own records and pages
BY_HAND = "DEVTEAM_BY_HAND"  # the owner's own words for doing it without the graph
MARK = "# dev-team: app code goes through the graph"

HOOK = f"""#!/bin/sh
{MARK} (written by team/doors.py)
[ -n "${RUN}${COMMAND}${BY_HAND}" ] && exit 0
while read -r _ new to old; do
  case "$new" in *[!0]*) ;; *) continue ;; esac
  case "$to" in
    refs/tags/v*) what="a release tag" ;;
    refs/heads/main|refs/heads/master)
      case "$old" in *[!0]*) ;; *) continue ;; esac
      git cat-file -e "$old" 2>/dev/null || continue
      what="$(git diff --name-only "$old...$new" | grep -v -E '^(docs|distribution|\\.pipeline)/|\\.(md|txt)$' | head -3 | paste -sd ' ' -)"
      [ -n "$what" ] || continue ;;
    *) continue ;;
  esac
  echo "REFUSED: $what may not go to $to outside a graph run." >&2
  echo "  An issue or a wish:  devteam graph <app> --request \\"<the owner's words>\\"" >&2
  echo "  Only when the owner said to do it by hand:  {BY_HAND}=\\"<their words>\\" git push ..." >&2
  exit 1
done
exit 0
"""


def refusal(what: str, project: str, by_hand: str = "") -> str:
    """Why this may not run now; "" when it may."""
    from . import scheduler
    if os.environ.get(RUN) or os.environ.get(BY_HAND) or by_hand or scheduler.runner(project) == "session":
        return ""
    return (f"REFUSED: `{what}` is a step of the graph, not a command to run by hand.\n"
            f"  devteam graph {project} --request \"<the owner's words>\"   an issue or a wish\n"
            f"  devteam graph {project}                                  the next task of the plan\n"
            f"  Only when the owner said to do it by hand: --by-hand \"<their words>\"")


def guard(repo: Path) -> str:
    """Put the check into a repository (its worktrees share it). Returns "" or what is in the way."""
    got = git(["rev-parse", "--git-path", "hooks"], cwd=repo)
    if got.returncode:
        return f"{repo.name}: not a git repository"
    folder = Path(got.stdout.strip())
    hook = (folder if folder.is_absolute() else repo / folder) / "pre-push"
    if hook.exists() and MARK not in hook.read_text(errors="replace"):
        return f"{repo.name}: has its own pre-push check, left alone"
    if not hook.exists() or hook.read_text() != HOOK:
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(HOOK)
    hook.chmod(0o755)
    return ""
