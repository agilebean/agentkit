"""The commit check (scripts/commit_check.py, RULES.md 3), run at the end of a turn.

The contract: it names the files this session changed before Chaehan's last
message, that the turn left alone and that are still uncommitted. It says
nothing during a run of corrections, nothing about another session's edits,
nothing when no file of the session's own is open, and at most twice about one
edit. Its own prompt never starts another check, an error lets the turn end,
and it changes nothing in the repository. The callers are the two harness runs
of scripts/reply_gate.py, tested here through their real input.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("reply_gate", ROOT / "scripts" / "reply_gate.py")
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)
import commit_check  # noqa: E402  (reply_gate puts scripts/ on the path)

T0 = 1_700_000_000  # the first commit, in the past; every other time counts from here


def git(repo: Path, *args: str, at: int = 0) -> str:
    stamp = f"{T0 + at} +0000"
    env = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env).stdout


@pytest.fixture
def repo(tmp_path) -> Path:
    """One of Chaehan's repositories, with RULES.md and a file whose name holds a space."""
    path = tmp_path / "projects" / "agentkit"
    path.mkdir(parents=True)
    git(path, "init", "-q", "--initial-branch=main")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "Test")
    for name in ("RULES.md", "wording cases.md", "robot.tsv"):
        (path / name).write_text("one\n")
    git(path, "add", "RULES.md", "wording cases.md", "robot.tsv")
    git(path, "commit", "-q", "-m", "first")
    return path


class Session:
    """A session as its harness records it. `chaehan` starts a turn, `edit` and `shell`
    are tool calls, and `end` hands the turn end to the real script."""

    def __init__(self, harness: str, repo: Path, tmp_path: Path, monkeypatch, capsys, name: str = "s1"):
        self.harness, self.repo, self.name = harness, repo, name
        self.monkeypatch, self.capsys = monkeypatch, capsys
        self.file = tmp_path / f"{name}.jsonl"
        self.rows: list[dict] = []
        self.count = 0
        monkeypatch.setenv("COMMIT_CHECK_PROJECTS", str(repo.parent))
        monkeypatch.setattr(gate, "LOG", tmp_path / "gate" / "log.jsonl")

    def _claude(self, kind: str, at: float, content, **more) -> None:
        when = datetime.fromtimestamp(T0 + at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        self.rows.append({"type": kind, "timestamp": when, "cwd": str(self.repo.parent),
                          "message": {"role": kind, "content": content}, **more})

    def chaehan(self, at: float, text: str = "Next thing.", **more) -> None:
        self.count += 1
        if self.harness == "claude":
            self._claude("user", at, text, **more)
        else:
            self.rows.append({"id": f"u{self.count}", "type": "user", "text": text, "time": {"created": (T0 + at) * 1000}, **more})

    def _tool(self, name: str, args: dict, start: float, end: float, failed: bool) -> None:
        self.count += 1
        if self.harness == "claude":
            self._claude("assistant", start, [{"type": "tool_use", "id": f"t{self.count}", "name": name, "input": args}])
            self._claude("user", end, [{"type": "tool_result", "tool_use_id": f"t{self.count}", "content": "ok", "is_error": failed}])
        else:
            block = {"type": "tool", "name": {"Bash": "shell"}.get(name, name.lower()),
                     "state": {"status": "error" if failed else "completed", "input": args},
                     "time": {"ran": (T0 + start) * 1000, "completed": (T0 + end) * 1000}}
            self.rows.append({"id": f"a{self.count}", "type": "assistant", "content": [block]})

    def edit(self, at: float, name: str = "RULES.md", failed: bool = False) -> None:
        """An edit tool's call; the file on disk changes with it."""
        key = "file_path" if self.harness == "claude" else "path"
        self._tool("Edit", {key: str(self.repo / name)}, at, at + 1, failed)
        if not failed:
            write(self.repo / name, at + 0.5)

    def shell(self, at: float, command: str, writes: str | None = None, seconds: float = 1) -> None:
        self._tool("Bash", {"command": command}, at, at + seconds, False)
        if writes:
            write(self.repo / writes, at + seconds / 2)

    def end(self, **more) -> str:
        """What the harness sends back into the session after this turn, "" for nothing."""
        self.count += 1
        if self.harness == "claude":
            self._claude("assistant", 0, [{"type": "text", "text": "The clinic opens at 9."}])
            self.file.write_text("".join(json.dumps(r) + "\n" for r in self.rows))
            data = {"session_id": self.name, "transcript_path": str(self.file), "cwd": str(self.repo.parent), **more}
        else:
            self.rows.append({"id": f"a{self.count}", "type": "assistant", "content": [{"type": "text", "text": "The clinic opens at 9."}]})
            data = {"session": self.name, "directory": str(self.repo.parent), "messages": self.rows, **more}
        self.monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(data)))
        self.capsys.readouterr()
        assert gate.main(["--claude-stop" if self.harness == "claude" else "--opencode"]) == 0
        out = self.capsys.readouterr().out
        if not out:
            return ""
        back = json.loads(out)
        if self.harness == "claude":
            assert back["decision"] == "block"
            return back["reason"]
        assert back["metadata"] == {commit_check.MARK: True}
        return back["text"]


def write(path: Path, at: float) -> None:
    """Anyone's change to a file, with its time on disk."""
    with path.open("a") as fh:
        fh.write(f"changed at {at}\n")
    os.utime(path, (T0 + at, T0 + at))


@pytest.fixture(params=["claude", "opencode"])
def session(request, repo, tmp_path, monkeypatch, capsys) -> Session:
    return Session(request.param, repo, tmp_path, monkeypatch, capsys)


# --- when it speaks ---------------------------------------------------------

def test_an_edit_left_open_after_chaehan_moved_on_is_named(session) -> None:
    session.chaehan(10, "This email reads robotic.")
    session.edit(12)
    assert session.end() == ""  # Chaehan has not seen the edit yet
    session.chaehan(20, "Not now")
    text = session.end()
    assert "agentkit: RULES.md\n" in text and "RULES.md 3" in text


def test_a_run_of_corrections_is_left_alone(session) -> None:
    for turn in range(4):
        session.chaehan(10 + 10 * turn, "again too robotic!")
        session.edit(12 + 10 * turn)
        assert session.end() == ""


def test_a_correction_of_one_file_keeps_its_repository_quiet(session) -> None:
    session.chaehan(10)
    session.edit(12)
    session.edit(14, "robot.tsv")
    session.end()
    session.chaehan(20, "The marker is wrong.")
    session.edit(22, "robot.tsv")
    assert session.end() == ""


def test_it_speaks_twice_about_one_edit_and_again_after_a_new_one(session) -> None:
    session.chaehan(10)
    session.edit(12)
    session.end()
    said = []
    for at in (20, 30, 40, 50):
        session.chaehan(at)
        said.append(bool(session.end()))
    assert said == [True, True, False, False]
    session.chaehan(60, "Change the second line.")
    session.edit(62)
    assert session.end() == ""
    session.chaehan(70)
    assert "RULES.md" in session.end()


def test_a_second_turn_end_on_one_message_says_nothing_new(session) -> None:
    session.chaehan(10)
    session.edit(12)
    session.end()
    session.chaehan(20)
    assert session.end()
    assert session.end() == ""  # a background job woke the session, Chaehan wrote nothing


def test_a_committed_edit_is_quiet(session, repo) -> None:
    session.chaehan(10)
    session.edit(12)
    session.end()
    git(repo, "commit", "-q", "-m", "mine", "--", "RULES.md", at=15)
    session.chaehan(20)
    assert session.end() == ""


def test_a_session_that_changed_nothing_is_quiet(session, repo) -> None:
    write(repo / "RULES.md", 5)
    session.chaehan(10)
    session.shell(12, "cat RULES.md; git -C agentkit status")
    session.end()
    session.chaehan(20)
    assert session.end() == ""
    assert not commit_check._state_file("s1").exists() or not commit_check.load("s1")["open"]


# --- whose edit it is -------------------------------------------------------

def test_a_shell_command_that_wrote_the_file_counts(session) -> None:
    session.chaehan(10)
    session.shell(12, "cd agentkit && python3 - <<'E'\np='wording cases.md'\nopen(p,'a').write('row')\nE", writes="wording cases.md")
    session.end()
    session.chaehan(20)
    assert "agentkit: wording cases.md\n" in session.end()


def test_a_new_and_a_deleted_file_count(session, repo) -> None:
    session.chaehan(10)
    session.shell(12, "cat > agentkit/new.py <<'E'\nE", writes="new.py")
    session.shell(14, "rm agentkit/robot.tsv")
    (repo / "robot.tsv").unlink()
    session.end()
    session.chaehan(20)
    assert "agentkit: new.py, robot.tsv\n" in session.end()


def test_another_sessions_edit_is_not_named(session, repo) -> None:
    session.chaehan(10)
    session.edit(12)
    session.shell(14, "wc -l agentkit/robot.tsv", seconds=1)
    write(repo / "robot.tsv", 17)  # another session, after the command that read it
    write(repo / "wording cases.md", 14.5)  # another session, while a command of ours ran
    session.end()
    session.chaehan(20)
    assert "agentkit: RULES.md\n" in session.end()


def test_another_sessions_edit_after_ours_was_committed_is_not_named(session, repo) -> None:
    session.chaehan(10)
    session.edit(12)
    git(repo, "commit", "-q", "-m", "both sets", "--", "RULES.md", at=15)
    write(repo / "RULES.md", 17)
    session.end()
    session.chaehan(20)
    assert session.end() == ""


def test_another_sessions_edit_after_ours_was_undone_is_not_named(session, repo) -> None:
    session.chaehan(10)
    session.edit(12)
    git(repo, "checkout", "-q", "--", "RULES.md")
    session.end()
    write(repo / "RULES.md", 17)
    session.chaehan(20)
    assert session.end() == ""


def test_our_edit_in_a_file_another_session_also_changed_is_named(session, repo) -> None:
    session.chaehan(10)
    session.shell(12, "sed -i '' 's/a/b/' agentkit/RULES.md", writes="RULES.md")
    session.end()
    write(repo / "RULES.md", 17)
    session.chaehan(20)
    text = session.end()
    assert "agentkit: RULES.md\n" in text and "another session's open edits" in text


def test_a_failed_edit_and_an_ignored_file_do_not_count(session, repo) -> None:
    (repo / ".git" / "info" / "exclude").write_text("*.log\n")
    write(repo / "robot.tsv", 5)
    session.chaehan(10)
    session.edit(12, "robot.tsv", failed=True)
    session.edit(14, "run.log")
    session.end()
    session.chaehan(20)
    assert session.end() == ""


def test_an_edit_in_a_worktree_is_named_there(session, repo, tmp_path) -> None:
    tree = repo / ".claude" / "worktrees" / "calm-hill"
    git(repo, "worktree", "add", "-q", "-b", "side", str(tree))
    (repo / ".git" / "info" / "exclude").write_text(".claude/\n")
    session.chaehan(10)
    session.edit(12, ".claude/worktrees/calm-hill/RULES.md")
    session.end()
    session.chaehan(20)
    assert "worktrees/calm-hill: RULES.md\n" in session.end()


def test_a_subagents_edit_counts_for_its_session(repo, tmp_path, monkeypatch, capsys) -> None:
    child = Session("opencode", repo, tmp_path, monkeypatch, capsys, name="child")
    child.chaehan(11, "The brief.")
    child.edit(12)
    parent = Session("opencode", repo, tmp_path, monkeypatch, capsys, name="parent")
    parent.chaehan(10)
    assert child.end(parent="parent") == ""
    assert parent.end() == ""
    parent.chaehan(20)
    assert "agentkit: RULES.md\n" in parent.end()

    # Claude Code keeps a subagent's transcript in a folder named for the session.
    main = Session("claude", repo, tmp_path, monkeypatch, capsys, name="s2")
    helper = Session("claude", repo, tmp_path, monkeypatch, capsys, name="agent-1")
    main.chaehan(30)
    helper.chaehan(31, "The brief.", isSidechain=True)
    helper.edit(32, "robot.tsv")
    folder = tmp_path / "s2" / "subagents"
    folder.mkdir(parents=True)
    (folder / "agent-1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in helper.rows))
    assert main.end() == ""
    main.chaehan(40)
    assert "agentkit: robot.tsv\n" in main.end()


# --- no loop, no harm -------------------------------------------------------

def test_the_answer_to_the_check_is_not_checked(session) -> None:
    session.chaehan(10)
    session.edit(12)
    session.end()
    session.chaehan(20)
    text = session.end()
    if session.harness == "claude":
        session.chaehan(21, "Stop hook feedback:\n" + text, isMeta=True)
        assert session.end(stop_hook_active=True) == ""
    else:
        session.chaehan(21, text, metadata={commit_check.MARK: True})
        assert session.end() == ""


@pytest.mark.parametrize("text, more", [
    ("<task-notification>done</task-notification>", {}),
    ("A summary of the conversation so far.", {"isCompactSummary": True}),
    ("[Image: original 2670x4130]", {"isMeta": True}),
])
def test_a_note_nobody_typed_is_no_message_of_chaehans(repo, tmp_path, monkeypatch, capsys, text, more) -> None:
    session = Session("claude", repo, tmp_path, monkeypatch, capsys)
    session.chaehan(10)
    session.edit(12)
    session.end()
    session.chaehan(20, text, **more)
    assert session.end() == ""


def test_the_check_changes_nothing_in_the_repository(session, repo) -> None:
    session.chaehan(10)
    session.edit(12)
    session.end()
    before = (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"), (repo / "RULES.md").read_text())
    session.chaehan(20)
    assert session.end()
    assert before == (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"), (repo / "RULES.md").read_text())


def test_an_error_lets_the_turn_end_and_is_logged(session, monkeypatch) -> None:
    def broken(*_args):
        raise OSError("disk full")
    monkeypatch.setattr(commit_check, "save", broken)
    session.chaehan(10)
    session.edit(12)
    assert session.end() == ""
    assert "disk full" in (commit_check.store() / "log.jsonl").read_text()


def test_no_answer_from_git_keeps_what_was_open(session, monkeypatch) -> None:
    session.chaehan(10)
    session.edit(12)
    session.end()
    monkeypatch.setattr(commit_check, "uncommitted", lambda root: None)
    session.chaehan(20)
    assert "RULES.md" in session.end()


def test_a_fault_in_the_check_never_stops_the_gate(session, tmp_path, monkeypatch) -> None:
    monkeypatch.setitem(__import__("sys").modules, "commit_check", None)  # its import now fails
    session.chaehan(10)
    assert session.end() == ""
    rows = [json.loads(line) for line in (tmp_path / "gate" / "log.jsonl").read_text().splitlines()]
    assert any("flags" in r for r in rows) and any("commit_check" in r for r in rows)


def test_state_older_than_30_days_is_pruned() -> None:
    commit_check.save("old", {"open": {}})
    commit_check.save("new", {"open": {}})
    old = commit_check._state_file("old")
    os.utime(old, (T0, T0))
    commit_check.prune(T0 + 31 * 86400)
    assert not old.exists()


def test_a_long_list_is_cut() -> None:
    text = commit_check.message({"/r/agentkit": [f"/r/agentkit/f{i:02}.md" for i in range(15)]})
    assert "f11.md and 3 more\n" in text and "f12.md" not in text
