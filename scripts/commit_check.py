#!/usr/bin/env python3
"""The commit check: at the end of a turn, the session's own files that are still uncommitted.

RULES.md 3 says when a change is committed. Sessions knew the rule and still
left accepted edits open, because nothing looked at them once the reply was
written. This check looks, in Claude Code and in opencode, and hands the
session one message: commit these files, or say which correction you are
waiting for. It runs only git commands that read. It never stages, commits or
pushes.

When it speaks. Chaehan wants a commit withheld during a run of corrections, so
the turn that makes an edit is never commented on, and neither is a repository
in which this turn changed a file that is still open. The check speaks when
Chaehan has written again and the turn that answered left the file alone. It
speaks at most LIMIT (2) times about the same edit, once per message: when
Chaehan first writes about something else or asks a question, and once more when
the next message leaves the file alone too, which RULES.md 3 counts as moving
on. A new edit of the file starts the count again. The answer to the check is
never checked itself, so it cannot loop.

Whose edits. A file is the session's own when one of its edit tools wrote it,
or when a shell command of the session names the file and the file changed
while that command ran. A file that another session changed, and one this
session only read, is not named. An edit older than the file's last commit is
in that commit, and a file that was clean at the end of a turn starts anew.
A change that a script makes to a file its command does not name is missed.
A subagent's edits count for the session that started it.

The caller is the harness's one turn-end trigger, `reply_gate.py`: Claude
Code's Stop hook (`--claude-stop`) and opencode's reply-gate plugin
(`--opencode`) run it, and it passes the same input on to `claude_stop` or
`opencode_turn` here. The message goes back to the session, and never touches
the reply Chaehan has already read (socrates failure 290).

The check fails open: an error is logged and the turn ends. State and log are
in ~/.cache/agentkit/commit-check/, a session's state for STATE_DAYS (30) days.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import repo_sweep  # noqa: E402

MARK = "agentkit.commit-check"
OPENING = "Commit check"
LIMIT = 2
STATE_DAYS = 30
MAX_LISTED = 12
SLACK = 0.2  # seconds between a tool's clock and the file system's
GIT_TIMEOUT = 5

EDIT_TOOLS = {"edit", "write", "multiedit", "notebookedit"}
SHELL_TOOLS = {"bash", "shell", "patch", "apply_patch"}
PATH_KEYS = ("file_path", "filePath", "notebook_path", "path")
REMOVES = re.compile(r"(^|[\s;&|(])(rm|mv|unlink|git\s+(rm|mv))\s")
# Entries Claude Code writes as the user's, and nobody typed.
NOT_TYPED = ("<task-notification>", "<local-command", "[Request interrupted", "Stop hook feedback")


def store() -> Path:
    return Path(os.environ.get("COMMIT_CHECK_HOME") or Path.home() / ".cache/agentkit/commit-check")


def projects() -> Path:
    """The folder that holds agentkit, and Chaehan's other repositories beside it."""
    return Path(os.environ.get("COMMIT_CHECK_PROJECTS") or Path(__file__).resolve().parents[2])


class Call(NamedTuple):
    """One tool call that may have changed a file: a path it wrote, or a command's text."""
    start: float
    end: float
    path: str | None
    text: str


class Turn(NamedTuple):
    session: str
    asked: float        # when Chaehan's last message came
    calls: list[Call]
    folders: set[str]


def nfc(text: str) -> str:
    """One spelling for a Korean or accented name: macOS may hand out two."""
    return unicodedata.normalize("NFC", text)


# --- reading a session ------------------------------------------------------

def _call(name: str, args: dict, start: float, end: float, folder: str) -> Call | None:
    kind = (name or "").lower()
    if kind in EDIT_TOOLS:
        path = next((args[k] for k in PATH_KEYS if isinstance(args.get(k), str)), None)
        return Call(start, end, nfc(os.path.realpath(os.path.join(folder, path))), "") if path else None
    if kind in SHELL_TOOLS:
        return Call(start, end, None, nfc("\n".join(str(v) for v in args.values())))
    return None


def _moment(entry: dict) -> float:
    return datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()


def _typed(entry: dict) -> bool:
    """True for a message Chaehan sent, and for no tool result, note or hook text."""
    if entry.get("isMeta") or entry.get("isSidechain") or entry.get("isCompactSummary"):
        return False
    content = (entry.get("message") or {}).get("content")
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
    if any(b.get("type") == "tool_result" for b in blocks):
        return False
    text = next((b.get("text") or "" for b in blocks if b.get("type") == "text"), "")
    return bool(blocks) and not text.lstrip().startswith(NOT_TYPED)


def read_claude(transcript: str, session: str, cwd: str) -> Turn | None:
    """A Claude Code session, its subagents' transcripts included."""
    main = Path(transcript)
    files = [main, *sorted((main.with_suffix("") / "subagents").glob("*.jsonl"))]
    asked, calls, folders = 0.0, [], {cwd} if cwd else set()
    for file in files:
        waiting: dict[str, tuple[str, dict, float, str]] = {}
        with file.open(encoding="utf-8") as lines:
            for line in lines:
                if '"tool_use' not in line and '"user"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not entry.get("timestamp"):
                    continue
                folder = entry.get("cwd") or cwd
                content = (entry.get("message") or {}).get("content")
                blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
                if entry.get("type") == "assistant":
                    for b in blocks:
                        if b.get("type") == "tool_use":
                            waiting[b["id"]] = (b.get("name"), b.get("input") or {}, _moment(entry), folder)
                elif entry.get("type") == "user":
                    for b in blocks:
                        used = waiting.pop(b.get("tool_use_id"), None) if b.get("type") == "tool_result" else None
                        if not used:
                            continue
                        name, args, start, where = used
                        # A failed edit wrote nothing; a failed command may have.
                        if b.get("is_error") and name.lower() in EDIT_TOOLS:
                            continue
                        call = _call(name, args, start, _moment(entry), where)
                        if call:
                            calls.append(call)
                            folders.add(where)
                    if file is main and _typed(entry):
                        asked = max(asked, _moment(entry))
    return Turn(session, asked, calls, folders) if asked else None


def read_opencode(data: dict) -> Turn | None:
    """An opencode session's messages. None when the turn answered this check."""
    folder = data.get("directory") or os.getcwd()
    asked, calls = 0.0, []
    for m in data.get("messages") or []:
        if m.get("type") == "user":
            asked = ((m.get("time") or {}).get("created") or 0) / 1000
            if MARK in (m.get("metadata") or {}) or (m.get("text") or "").startswith(OPENING):
                asked = 0.0
        for b in m.get("content") or [] if m.get("type") == "assistant" else []:
            state, when = b.get("state") or {}, b.get("time") or {}
            if b.get("type") != "tool" or not when.get("completed"):
                continue
            if state.get("status") == "error" and (b.get("name") or "").lower() in EDIT_TOOLS:
                continue
            start = (when.get("ran") or when.get("created") or when["completed"]) / 1000
            call = _call(b.get("name"), state.get("input") or {}, start, when["completed"] / 1000, folder)
            if call:
                calls.append(call)
    return Turn(data.get("session") or "", asked, calls, {folder}) if asked else None


# --- reading the repositories -----------------------------------------------

def git(folder: str, *args: str) -> str | None:
    """The output of a git command that only reads, or None when it fails."""
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", folder, *args], capture_output=True,
                              encoding="utf-8", errors="surrogateescape", timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def repositories(turn: Turn, known: dict[str, float]) -> set[str]:
    """The checkouts the session worked in: where it ran, where its edit tools
    wrote, where a file it left open lies, and each of Chaehan's repositories
    and worktrees that a command names."""
    written = {c.path for c in turn.calls if c.path} | set(known)
    folders = turn.folders | {os.path.dirname(p) for p in written}
    commands = "\n".join(c.text for c in turn.calls)
    if commands and projects().is_dir():
        for repo in projects().iterdir():
            if repo.name in commands and (repo / ".git").exists():
                folders |= {str(t["path"]) for t in repo_sweep.worktrees(repo) if t["path"].name in commands}
    tops = (git(f, "rev-parse", "--show-toplevel") for f in folders if os.path.isdir(f))
    return {os.path.realpath(t.strip()) for t in tops if t}


def uncommitted(root: str) -> list[str] | None:
    """The absolute path of every changed, new or deleted file, ignored ones
    left out; None when git could not say."""
    out = git(root, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    return None if out is None else [nfc(os.path.join(root, p[3:])) for p in out.split("\0") if len(p) > 3]


def last_change(turn: Turn, path: str) -> float:
    """The last time this session changed the file, 0.0 when it never did."""
    name = os.path.basename(path)
    try:
        changed = os.stat(path).st_mtime
    except OSError:
        changed = None
    stamps = [0.0]
    for c in turn.calls:
        if c.path:
            if c.path == path:
                stamps.append(c.end)
        elif name in c.text:
            if changed is None:
                if REMOVES.search(c.text):
                    stamps.append(c.end)
            elif c.start - SLACK <= changed <= c.end + SLACK:
                stamps.append(changed)
    return max(stamps)


def own_changes(turn: Turn, state: dict) -> tuple[dict[str, dict[str, float]], list[str]]:
    """The uncommitted files this session changed, per repository, each with the
    time of its last own change; and the files of its own that git calls clean
    or committed."""
    known, clean = state.get("open") or {}, state.get("clean") or {}
    found: dict[str, dict[str, float]] = {}
    settled = []
    roots = repositories(turn, known)
    mine: dict[str, list[str]] = {}
    for path in {c.path for c in turn.calls if c.path} | set(known):
        # A worktree lies inside its repository, so the deepest checkout holds the file.
        holders = [root for root in roots if path.startswith(root + os.sep)]
        if holders:
            mine.setdefault(max(holders, key=len), []).append(path)
    for root in roots:
        paths = uncommitted(root)
        if paths is None:  # no answer from git: what was open stays open
            if kept := {p: known[p] for p in mine.get(root, []) if p in known}:
                found[root] = kept
            continue
        for path in paths:
            last = max(last_change(turn, path), known.get(path, 0.0))
            if last <= clean.get(path, 0.0):
                continue
            commit = (git(root, "log", "-1", "--format=%ct", "--", path) or "").strip()
            if commit and last < int(commit) + 1:
                continue
            found.setdefault(root, {})[path] = last
        settled += [p for p in mine.get(root, []) if p not in found.get(root, {})]
    return found, settled


# --- deciding ---------------------------------------------------------------

def due(own: dict[str, dict[str, float]], asked: float, said: dict) -> dict[str, list[str]]:
    """The files to speak about: changed before Chaehan's last message, in a
    repository where this turn left no change of its own open, and mentioned
    fewer than LIMIT times since the edit."""
    out: dict[str, list[str]] = {}
    for root, files in own.items():
        if any(stamp >= asked for stamp in files.values()):
            continue
        left = [p for p, stamp in files.items() if said.get(p) != [stamp, LIMIT]]
        if left:
            out[root] = sorted(left)
    return out


def message(files: dict[str, list[str]]) -> str:
    home = str(Path.home())
    rows, listed = [], 0
    for root, paths in sorted(files.items()):
        shown = paths[:max(0, MAX_LISTED - listed)]
        listed += len(shown)
        names = ", ".join(os.path.relpath(p, root) for p in shown)
        more = f" and {len(paths) - len(shown)} more" if len(paths) > len(shown) else ""
        where = "~" + root[len(home):] if root.startswith(home + os.sep) else root
        rows.append(f"- {where}: {names}{more}")
    return (
        OPENING + " (agentkit scripts/commit_check.py, RULES.md 3). You changed these files before "
        "Chaehan's last message, this turn left them alone, and they are still uncommitted:\n"
        + "\n".join(rows)
        + "\n\nRead RULES.md 3 and do one of these:\n"
        "1. Chaehan accepted the change, moved on to something else, or made only minor corrections: stage "
        "these files by name, commit, push, and say so in one sentence with the commit.\n"
        "2. A correction is still open, or rule 3 keeps the file for Chaehan's word (a record that grades "
        "people, a fix not yet confirmed): say in one sentence what you are waiting for.\n\n"
        "A \"Not now\" to another question is no reason to wait, and neither are another session's open edits: "
        "a file that holds both sessions' edits is committed whole, and the message names both sets. "
        "Chaehan has already read your reply, so do not repeat it."
    )


# --- state and log ----------------------------------------------------------

def _state_file(session: str) -> Path:
    return store() / "sessions" / ("".join(c if c.isalnum() or c in "_-" else "_" for c in session) + ".json")


def load(session: str) -> dict:
    try:
        return json.loads(_state_file(session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(session: str, state: dict) -> None:
    file = _state_file(session)
    file.parent.mkdir(parents=True, exist_ok=True)
    part = file.with_suffix(f".{os.getpid()}.part")
    part.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    part.replace(file)


def prune(now: float) -> None:
    for file in (store() / "sessions").glob("*"):
        try:
            if now - file.stat().st_mtime > STATE_DAYS * 86400:
                file.unlink()
        except OSError:
            pass


def log(record: dict) -> None:
    try:
        store().mkdir(parents=True, exist_ok=True)
        with (store() / "log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}, ensure_ascii=False) + "\n")
    except OSError:
        pass


# --- one turn end -----------------------------------------------------------

def check(turn: Turn, parent: str | None = None) -> str | None:
    """The message for the session, or None when it has nothing open to answer for."""
    state = load(turn.session)
    if not turn.calls and not state:
        return None
    now = time.time()
    own, settled = own_changes(turn, state)
    still = {p: s for files in own.values() for p, s in files.items()}
    said = {p: v for p, v in (state.get("said") or {}).items() if p in still}
    spoke = state.get("spoke", 0.0)
    files = {} if parent or turn.asked <= spoke else due(own, turn.asked, said)
    for p in (p for paths in files.values() for p in paths):
        stamp, times = said.get(p, [0.0, 0])
        said[p] = [still[p], times + 1 if stamp == still[p] else 1]
    save(turn.session, {"open": still, "clean": {**(state.get("clean") or {}), **dict.fromkeys(settled, now)},
                        "said": said, "spoke": turn.asked if files else spoke})
    if parent and still:
        # The session that started this subagent answers for its edits.
        above = load(parent)
        save(parent, {**above, "open": {**(above.get("open") or {}), **still}})
    prune(now)
    return message(files) if files else None


def claude_stop(data: dict) -> str | None:
    """The text a Claude Code Stop hook sends back, or None."""
    try:
        if data.get("stop_hook_active"):
            return None
        turn = read_claude(data.get("transcript_path") or "", data.get("session_id") or "", data.get("cwd") or "")
        text = check(turn) if turn else None
    except Exception as error:  # the check must never break a session
        log({"harness": "claude-code", "session": data.get("session_id"), "error": repr(error)[:300]})
        return None
    if text:
        log({"harness": "claude-code", "session": data.get("session_id"), "text": text})
    return text


def opencode_turn(data: dict) -> dict | None:
    """The prompt opencode's plugin sends into the session, or None."""
    try:
        turn = read_opencode(data)
        text = check(turn, data.get("parent")) if turn else None
    except Exception as error:  # the check must never break a session
        log({"harness": "opencode", "session": data.get("session"), "error": repr(error)[:300]})
        return None
    if not text:
        return None
    log({"harness": "opencode", "session": data.get("session"), "text": text})
    return {"text": text, "metadata": {MARK: True}}
