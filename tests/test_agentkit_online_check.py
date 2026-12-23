"""scripts/agentkit_online_check.py: a consumer is pushed only when GitHub has the agentkit its tests read.

On 2026-12-23 a consumer was pushed before the agentkit commit with the marker row it needed. Its
suite passed on the Mac and failed on the runner. The first refused case below is that one.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "agentkit_online_check.py"
PLAIN = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args], cwd=cwd,
                          env=PLAIN, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", name)


def check(root: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT)], env={**PLAIN, "AGENTKIT_ROOT": str(root), **env},
                          capture_output=True, text=True)


@pytest.fixture
def kit(tmp_path: Path) -> Path:
    """A local agentkit that equals its origin."""
    origin, repo = tmp_path / "origin.git", tmp_path / "agentkit"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "remote", "add", "origin", str(origin))
    for name in ("robot_markers.tsv", "RULES.md", "scripts/lint.py", "src/kit.py", "wording_fill_prompt.md"):
        commit(repo, name, "one\n")
    git(repo, "push", "-q", "origin", "main")
    return repo


def test_equal_folders_pass_in_silence(kit: Path) -> None:
    done = check(kit)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_an_unpushed_marker_row_is_refused_until_it_is_pushed(kit: Path) -> None:
    commit(kit, "robot_markers.tsv", "one\ntwo\n")
    done = check(kit)
    assert done.returncode == 1
    assert "robot_markers.tsv" in done.stderr and "push agentkit first" in done.stderr
    git(kit, "push", "-q", "origin", "main")
    assert check(kit).returncode == 0


@pytest.mark.parametrize("name", ["scripts/lint.py", "wording_fill_prompt.md", "src/new.py"])
def test_an_open_edit_and_a_new_file_are_refused(kit: Path, name: str) -> None:
    (kit / name).write_text("open\n", encoding="utf-8")
    done = check(kit)
    assert done.returncode == 1 and name in done.stderr


def test_a_folder_behind_github_is_refused_with_its_own_advice(kit: Path) -> None:
    commit(kit, "src/kit.py", "two\n")
    git(kit, "push", "-q", "origin", "main")
    git(kit, "reset", "-q", "--hard", "HEAD~1")
    done = check(kit)
    assert done.returncode == 1 and "src/kit.py" in done.stderr and "pull it" in done.stderr


def test_files_no_consumer_reads_stop_nobody(kit: Path) -> None:
    commit(kit, "skills/a/SKILL.md", "unpushed\n")
    (kit / "RULES.md").write_text("open\n", encoding="utf-8")
    assert check(kit).returncode == 0


def test_without_a_folder_or_github_the_check_is_skipped(kit: Path, tmp_path: Path) -> None:
    done = check(tmp_path / "none")
    assert done.returncode == 0 and "skipped" in done.stdout
    commit(kit, "src/kit.py", "two\n")
    git(kit, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    done = check(kit)
    assert done.returncode == 0 and "skipped" in done.stdout


def test_the_pushing_repository_does_not_change_the_answer(kit: Path, tmp_path: Path) -> None:
    other = tmp_path / "consumer"
    git(tmp_path, "init", "-q", "-b", "main", str(other))
    commit(other, "a.txt", "one\n")
    commit(kit, "robot_markers.tsv", "one\ntwo\n")
    inside_a_push = {"GIT_DIR": str(other / ".git"), "GIT_PREFIX": ""}
    assert check(kit, **inside_a_push).returncode == 1
    git(kit, "push", "-q", "origin", "main")
    assert check(kit, **inside_a_push).returncode == 0
