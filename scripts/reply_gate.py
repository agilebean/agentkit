#!/usr/bin/env python3
"""The reply gate: core 4's wording check, run at the end of every chat reply.

The gate reads the reply a turn produced and checks it for the wording core 4
forbids: the marker list of `wording_lint.py`, its run-level checks (sentences
opening with "You", paragraphs of only instructions, colon frames, bold
lead-ins, thousand separators) and the Han script check.

The gate only logs. Every harness run appends one line to
~/.cache/agentkit/reply-gate/log.jsonl with the reply's wording hits (flags,
warns, words). No reply is sent back, so the reply Chaehan reads is the only
reply, and an appending length line is gone with it. Claude Code calls the gate
from a Stop hook in `~/.claude/settings.json`; opencode calls it from the
plugin `plugins/reply-gate`. Each passes the reply in, and the gate returns
nothing about it.

A run by hand on a draft (`reply_gate.py FILE` or `-`) is the same check with a
visible result: it prints the hits and exits 1 when a flag (or, with
`--strict`, a warn) is found. It is not logged and the text is not changed.

The two harness runs are also each harness's one turn-end trigger, so after the
log line each passes the same input to the commit check (`commit_check.py`,
RULES.md 3). Its message, when the session left files of its own uncommitted, is
the only thing a turn end ever sends back, and it never asks for the reply
again: Claude Code reads it as the Stop hook's decision, and opencode's plugin
sends it into the session as a prompt.

Which reply is read: the assistant's text after the turn's last tool call. A
subagent's reply goes to its parent agent, not to Chaehan, and is left alone.
Code fences, quoted lines and declared excerpts are not the writer's prose and
are not read.

opencode's event stream is server-wide and its server loads the plugin once per
open folder, so several instances see one turn end. The run that creates the
reply's claim file (exclusive create in
~/.cache/agentkit/reply-gate/claims/, pruned after 30 days) logs it, and every
other run passes.

The gate fails open: an error is logged and the reply goes through (an opencode
run exits 1).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

_LINT_PATH = Path(__file__).resolve().parent / "wording_lint.py"
_spec = importlib.util.spec_from_file_location("wording_lint", _LINT_PATH)
assert _spec and _spec.loader
wording = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wording)

LOG = Path(os.environ.get("REPLY_GATE_LOG") or Path.home() / ".cache/agentkit/reply-gate/log.jsonl")
MAX_LISTED = 12
CLAIM_DAYS = 30
BOOKKEEPING = {"idle", "system", "agent-switched", "model-switched", "agent-selected",
               "model-selected", "location-switched"}


def reply_from_transcript(path: str) -> str:
    """The text of the last reply in a Claude Code transcript: the assistant's
    text after the turn's last tool call, subagent entries left out."""
    entries = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    texts: list[str] = []
    for entry in reversed(entries):
        if entry.get("isSidechain"):
            continue
        kind = entry.get("type")
        if kind == "user":
            break
        if kind != "assistant":
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, str):
            texts.append(content)
            continue
        stop = False
        for block in reversed(content or []):
            if block.get("type") == "text":
                texts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                stop = True
                break
        if stop:
            break
    return "\n\n".join(reversed([t for t in texts if t.strip()]))


def reply_from_opencode(messages: list[dict]) -> tuple[str, str] | None:
    """The turn's reply in an opencode session: (the last assistant message's
    id, the text after the turn's last tool call)."""
    texts: list[str] = []
    mid = None
    i = len(messages) - 1
    while i >= 0:
        m = messages[i]
        if m.get("type") == "assistant":
            mid = mid or m.get("id")
            tool = False
            for block in reversed(m.get("content") or []):
                if block.get("type") == "tool":
                    tool = True
                    break
                if block.get("type") == "text" and (block.get("text") or "").strip():
                    texts.append(block["text"])
            if tool:
                break
            i -= 1
            continue
        if m.get("type") in BOOKKEEPING:
            i -= 1
            continue
        break
    if not mid:
        return None
    return mid, "\n\n".join(reversed(texts))


def claim(message_id: str) -> bool:
    """True for the one run, in any plugin instance, that claims this reply."""
    folder = LOG.parent / "claims"
    folder.mkdir(parents=True, exist_ok=True)
    name = "".join(c if c.isalnum() or c in "_-" else "_" for c in message_id)
    try:
        os.close(os.open(folder / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


def prune_claims(now: float | None = None) -> None:
    """Claims older than CLAIM_DAYS go: a reply that old never ends a turn again."""
    now = time.time() if now is None else now
    try:
        for f in (LOG.parent / "claims").iterdir():
            if now - f.stat().st_mtime > CLAIM_DAYS * 86400:
                f.unlink()
    except OSError:
        pass


def prose_only(text: str) -> str:
    """The text with code fences and quoted lines blanked, line numbers kept."""
    out, in_fence = [], False
    for line in text.splitlines():
        if wording.FENCE.match(line):
            in_fence = not in_fence
            out.append("")
        elif in_fence or line.lstrip().startswith(">"):
            out.append("")
        else:
            out.append(line)
    return "\n".join(out)


def check(text: str) -> list[tuple[int, str, str, str]]:
    """Every hit in a reply: (line, level, the words, the fix)."""
    prose = prose_only(text)
    hits = wording.lint_text(prose, wording.load_robot_markers()) + wording.rhythm_hits(text)
    for lineno, char, _line in wording.script_hits(prose):
        hits.append((lineno, "flag", char, "Han characters: write it in the thread's language (RULES.md 217)"))
    return sorted(set(hits))


def blocks(hits, strict: bool) -> bool:
    return any(level == "flag" or strict for _l, level, _m, _f in hits)


def reason(hits, text: str) -> str:
    lines = text.splitlines()
    rows = []
    for lineno, level, match, fix in hits[:MAX_LISTED]:
        where = lines[lineno - 1].strip()[:90] if 0 < lineno <= len(lines) else ""
        rows.append(f"- line {lineno}, {level} '{match}': {fix}. The line: \"{where}\"")
    more = f"\n- and {len(hits) - MAX_LISTED} more" if len(hits) > MAX_LISTED else ""
    return ("The reply gate (agentkit scripts/reply_gate.py, core 4) found these in the text:\n"
            + "\n".join(rows) + more)


def log(record: dict) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def gate(text: str, record: dict) -> None:
    """One harness run on one reply: the wording hits are logged, and nothing
    is returned or sent back."""
    hits = check(text)
    record.update(words=len(text.split()),
                  flags=sum(h[1] == "flag" for h in hits),
                  warns=sum(h[1] == "warn" for h in hits))
    log(record)


def _record(harness: str) -> dict:
    return {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "harness": harness}


def commit_answer(caller: str, data: dict):
    """The commit check's message for this turn end, or None. It loads here, so
    a fault in it can never take the gate down."""
    try:
        import commit_check
        return getattr(commit_check, caller)(data)
    except Exception as error:
        log({"commit_check": caller, "error": repr(error)[:300]})
        return None


def claude_stop() -> int:
    record = _record("claude-code")
    try:
        data = json.load(sys.stdin)
        record.update(session=data.get("session_id"), cwd=data.get("cwd"))
    except Exception as error:  # the gate must never break a session
        record["error"] = repr(error)[:300]
        log(record)
        return 0
    try:
        text = data.get("last_assistant_message")
        if not isinstance(text, str) or not text.strip():
            text = reply_from_transcript(data.get("transcript_path", ""))
        gate(text, record)
    except Exception as error:
        record["error"] = repr(error)[:300]
        log(record)
    back = commit_answer("claude_stop", data)
    if back:
        print(json.dumps({"decision": "block", "reason": back}, ensure_ascii=False))
    return 0


def _gate_opencode(data: dict, record: dict) -> None:
    record["session"] = data.get("session")
    if data.get("parent"):
        return
    reply = reply_from_opencode(data.get("messages") or [])
    if not reply or not reply[1].strip():
        return
    mid, text = reply
    record["message"] = mid
    prune_claims()
    if claim(mid):
        gate(text, record)


def _commit_check_opencode(data: dict) -> dict | None:
    """The commit check's prompt, asked for by the one run that claims this turn end."""
    last = next((m.get("id") for m in reversed(data.get("messages") or []) if m.get("type") == "assistant"), None)
    return commit_answer("opencode_turn", data) if last and claim(f"commit-check_{last}") else None


def opencode_turn() -> int:
    record = _record("opencode")
    record["cwd"] = os.getcwd()
    try:
        data = json.load(sys.stdin)
        _gate_opencode(data, record)
        back = _commit_check_opencode(data)
    except Exception as error:  # the gate must never break a session
        record["error"] = repr(error)[:300]
        log(record)
        return 1
    if back:
        print(json.dumps(back, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--claude-stop", action="store_true", help="read a Claude Code Stop hook's JSON on stdin")
    ap.add_argument("--opencode", action="store_true", help="read an opencode session's messages on stdin")
    ap.add_argument("--strict", action="store_true", help="a warn counts as a hit too")
    ap.add_argument("file", nargs="?", help="a draft's text, or - for stdin")
    args = ap.parse_args(argv)
    if args.claude_stop:
        return claude_stop()
    if args.opencode:
        return opencode_turn()
    if not args.file:
        ap.error("give FILE, -, --claude-stop or --opencode")
    text = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    hits = check(text)
    if blocks(hits, args.strict):
        print(reason(hits, text))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
