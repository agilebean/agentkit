#!/usr/bin/env python3
"""Refuse the push of a repository whose tests read an agentkit GitHub does not have yet.

    python3 agentkit_online_check.py        run by the pre-push hook of a consumer
    exit 0 when the local agentkit equals GitHub's main, exit 1 with the files that differ

The CI of socrates, email-digest and invoice-admin fetches agentkit's `main` from GitHub, and
the same tests on the Mac read the local folder (`AGENTKIT_ROOT`, else
`~/Software/Prototypes/agentkit`). When the two differ, a pass here says nothing about the run
there (RULES.md 204). The working tree is compared with GitHub's main, so an unpushed commit,
an open edit, a new file and a folder that is behind are all found. Only the paths the
consumers read count: an open RULES.md or skill stops nobody.

It is skipped, with one line and exit 0, where no agentkit folder exists (a cloud session) and
when GitHub is not reached. It changes no file.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

READ_BY_CONSUMERS = ("src", "scripts", "tools", "robot_markers.tsv", "pyproject.toml",
                     ":(glob)wording_*_prompt.md")
# A hook runs inside the push of another repository, and git hands it that repository's paths.
HOOK_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in HOOK_VARIABLES}
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          env=env, timeout=20)


def lines(root: Path, *args: str) -> list[str]:
    done = git(root, *args)
    if done.returncode:
        raise RuntimeError(done.stderr.strip())
    return done.stdout.splitlines()


def differing(root: Path) -> list[str]:
    changed = lines(root, "diff", "--name-only", "FETCH_HEAD", "--", *READ_BY_CONSUMERS)
    new = lines(root, "ls-files", "--others", "--exclude-standard", "--", *READ_BY_CONSUMERS)
    return sorted({*changed, *new})


def main() -> int:
    root = Path(os.environ.get("AGENTKIT_ROOT") or Path.home() / "Software" / "Prototypes" / "agentkit")
    if not (root / ".git").exists():
        print("agentkit_online_check: no local agentkit, check skipped")
        return 0
    try:
        reached = git(root, "fetch", "-q", "origin", "main").returncode == 0
    except subprocess.TimeoutExpired:
        reached = False
    if not reached:
        print("agentkit_online_check: GitHub not reached, check skipped")
        return 0
    files = differing(root)
    if not files:
        return 0
    behind = lines(root, "rev-list", "HEAD..FETCH_HEAD")
    print("push refused: the tests here read an agentkit that GitHub's main does not have (RULES.md 204)",
          *(f"  {name}" for name in files), sep="\n", file=sys.stderr)
    print("the local agentkit is behind: pull it, run the tests again, then push" if behind
          else "push agentkit first, then push this repository", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
