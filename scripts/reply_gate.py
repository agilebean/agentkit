#!/usr/bin/env python3
"""The reply gate: core 4's wording check, run on every chat reply by the harness.

Core 4 asks the agent to lint each finished text, a chat reply included, and an
agent under a long task skips that step first (the 2026-11-28 architecture
review in socrates `agent/`, finding 1). The gate runs the same check without
being asked: the marker list of `wording_lint.py`, its run-level checks
(sentences opening with "You", paragraphs of only instructions, colon frames,
bold lead-ins, thousand separators) and the Han script check.

This file is the whole gate for both harnesses: which reply is read, which
replies are left alone, the check, the one rewrite, the claim that gates a
reply once, and the log. Each harness only calls it when a turn ends, because
neither loads the other's hooks: Claude Code runs it from a Stop hook in
`~/.claude/settings.json`, and opencode from the plugin `plugins/reply-gate`,
which passes the session's messages in and sends back what the gate returns.

Usage:
  reply_gate.py --claude-stop       Claude Code Stop hook: the hook's JSON on stdin
  reply_gate.py --opencode          opencode plugin: {"session", "parent", "messages"} on stdin
  reply_gate.py [--strict] FILE | - a draft by hand: the text in a file or on stdin

The gate also checks length against the turn's message (core 1, RULES.md 21):
only a message that asks for a short answer (CONCISE) sends a reply past
REPLY_MAX_WORDS back, with the instruction to send the answer in one or two
sentences. A message of PROMPT_MAX_WORDS or fewer with no word that asks for
depth (DEPTH: explain, why, research, options, list, all, a plan, a draft)
looks like it asks one thing, and a long reply to it is only logged as
`one_thing_long` so its rate can be measured, never sent back. A message of
CONTINUATION_WORDS or fewer ("go on", "yes do it") is read with the request
before it. On 2026-11-29, 3 of 13 DeepSeek replies went back and none of their
messages asked for a short answer (Chaehan, 2026-11-29).

A reply with a flag is sent back once, and the agent posts it again, rewritten.
Claude Code gets {"decision": "block"} with the hits as the reason. The
opencode run exits 2 and prints {"text", "metadata"}, the prompt the plugin
sends into the session; the metadata marks it, so the reply that answers it is
the second pass. A warn is listed only when a flag blocks; `--strict` (or
REPLY_GATE_STRICT=1) blocks on a warn too. The second pass is never blocked
again (`stop_hook_active`, or the marked prompt), so a reply costs at most one
rewrite. A subagent's reply goes to its parent agent, not to Chaehan, and is
left alone. Code fences, quoted lines and declared excerpts are not the
writer's prose and are not read.

opencode's event stream is server-wide and its server loads the plugin once per
open folder, so several instances see one turn end (on 2026-11-28 one reply was
sent back twice). The run that creates the reply's claim file (exclusive create
in ~/.cache/agentkit/reply-gate/claims/, pruned after 30 days) gates it, and
every other run passes it.

Every harness run appends one line to ~/.cache/agentkit/reply-gate/log.jsonl
(words, flags, warns, length, one_thing_long, blocked), the record that shows
whether the standard is active; a run by hand on a draft is not logged. The
gate fails open: an error is logged and the reply goes through (an opencode
run exits 1).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

_LINT_PATH = Path(__file__).resolve().parent / "wording_lint.py"
_spec = importlib.util.spec_from_file_location("wording_lint", _LINT_PATH)
assert _spec and _spec.loader
wording = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wording)

LOG = Path(os.environ.get("REPLY_GATE_LOG") or Path.home() / ".cache/agentkit/reply-gate/log.jsonl")
MAX_LISTED = 12
# The metadata key of the prompt that sends an opencode reply back.
MARK = "agentkit.reply-gate"
CLAIM_DAYS = 30
# opencode messages that sit inside or after a turn without being a turn's input.
# The length check: a message this short that asks for no depth asks one thing.
PROMPT_MAX_WORDS = 60
REPLY_MAX_WORDS = 120
# "go on", "yes do it": a message this short continues the request before it.
CONTINUATION_WORDS = 4
DEPTH = re.compile(
    r"\b(?:research\w*|explain\w*|why|how (?:does|do|did|can|could|should|would|to|is|are)|analy[sz]\w*|"
    r"compar\w*|options?|list(?:s|ed|ing)?|plan(?:s|ned|ning|ner)?|all|every\w*|detail\w*|thorough\w*|extensive\w*|"
    r"investigat\w*|prompt\w*|write|draft\w*|summar\w*|find|search\w*|show|links?|table|"
    r"step by step|walk me)\b", re.I)
# A message that asks for a short answer sets the length whatever its word count.
# "Short", "brief" and "too long" count only when they are about the reply: a
# research request such as "find short weekly rooms" asks for depth, not brevity.
CONCISE = re.compile(
    r"\b(?:concise(?:ly)?|briefly|less verbose|tl;?dr|"
    r"keep it short|be short|be brief|make it short(?:er)?|in short|"
    r"(?:short|shorter|brief)\s+(?:answer|reply|version|response)|"
    r"(?:this|that|it|your answer)(?:\s+(?:is|was|'s))?\s+too (?:long|verbose)|"
    r"(?:just\s+)?a sentence or two|"
    r"(?:just\s+)?(?:a\s+)?(?:one|two|1|2|1-2|1 to 2|one or two)\s+sentences?)\b", re.I)
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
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


def reply_from_opencode(messages: list[dict]) -> tuple[str, str, bool] | None:
    """The turn's reply in an opencode session: (the last assistant message's
    id, the text after the turn's last tool call, whether it answers the
    gate's own prompt). It is a second pass when the turn's user message is
    marked, which holds when the rewrite ran a tool first."""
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
    second = False
    for m in reversed(messages[:i + 1]):
        if m.get("type") == "user":
            second = bool((m.get("metadata") or {}).get(MARK))
            break
    return mid, "\n\n".join(reversed(texts)), second


def turn_prompt(texts: list[str]) -> str | None:
    """The request a turn answers, from the user's messages newest first: the
    last one, with the one before it when the last only continues it."""
    if not texts:
        return None
    if len(texts[0].split()) <= CONTINUATION_WORDS and len(texts) > 1:
        return texts[1] + "\n" + texts[0]
    return texts[0]


def prompt_from_transcript(path: str) -> str | None:
    """The message Chaehan typed for the turn in a Claude Code transcript: the
    last user entry with text, tool results and meta entries left out. A user
    entry that carries an origin is Chaehan's only when its kind is "human";
    the harness's own user lines (the usage-limit notice) carry none or
    another kind, and a transcript with no origin at all keeps them all."""
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return None
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    has_origin = any(e.get("type") == "user" and "origin" in e for e in entries)
    texts: list[str] = []
    for entry in reversed(entries):
        if entry.get("type") != "user" or entry.get("isSidechain") or entry.get("isMeta"):
            continue
        if has_origin and (entry.get("origin") or {}).get("kind") != "human":
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, list):
            content = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
        text = REMINDER.sub("", content or "").strip()
        if text:
            texts.append(text)
            if len(texts) == 2:
                break
    return turn_prompt(texts)


def prompt_from_opencode(messages: list[dict]) -> str | None:
    """The request of the turn in an opencode session; the gate's own prompts
    are not Chaehan's messages."""
    texts = [m.get("text") or "" for m in reversed(messages)
             if m.get("type") == "user" and not (m.get("metadata") or {}).get(MARK)]
    return turn_prompt([t for t in texts if t.strip()][:2])


def length_hit(prompt: str | None, text: str) -> tuple[int, int, bool, bool] | None:
    """(the message's words, the reply's words, whether the message asked for a
    short answer, whether it only looked like it asked one thing) when a reply
    runs past REPLY_MAX_WORDS. Only the short-answer case sends the reply back;
    the one-thing case is returned so the record can count it. A slash command
    is a task, not a question, and sets no length."""
    if not prompt or prompt.lstrip().startswith("/") or "<command-name>" in prompt:
        return None
    asked, said = len(prompt.split()), len(text.split())
    posed = bool(CONCISE.search(prompt))
    if said <= REPLY_MAX_WORDS:
        return None
    one_thing = not posed and asked <= PROMPT_MAX_WORDS and not DEPTH.search(prompt)
    if not posed and not one_thing:
        return None
    return asked, said, posed, one_thing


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


def reason(hits, text: str, long: tuple[int, int, bool, bool] | None = None) -> str:
    lines = text.splitlines()
    rows = []
    for lineno, level, match, fix in hits[:MAX_LISTED]:
        where = lines[lineno - 1].strip()[:90] if 0 < lineno <= len(lines) else ""
        rows.append(f"- line {lineno}, {level} '{match}': {fix}. The line: \"{where}\"")
    more = f"\n- and {len(hits) - MAX_LISTED} more" if len(hits) > MAX_LISTED else ""
    if long:
        asked, said, concise = long[0], long[1], long[2]
        posed = ("a message that asks for a short answer" if concise
                 else f"a message of {asked} words that asks one thing")
        listed = ("\nRewrite any of these lines that survive the cut:\n" + "\n".join(rows) + more) if rows else ""
        return ("The reply gate (agentkit scripts/reply_gate.py, core 1) found that the reply runs "
                f"{said} words for {posed}. "
                "Send it again as one or two sentences: the answer with its decisive number, then the "
                "consequence Chaehan could not deduce. The research, the branches and anything already "
                "written to a file stay out; name a file or a commit inside the sentence. "
                "Open with the answer itself and say nothing about the rewrite." + listed)
    return ("The reply gate (agentkit scripts/reply_gate.py, core 4) found these in the reply you just sent:\n"
            + "\n".join(rows) + more +
            "\nSend the reply again, whole, with each of these lines rewritten and every fact kept. "
            "Open with the answer itself and say nothing about the rewrite.")


def log(record: dict) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def gate(text: str, record: dict, strict: bool, second_pass: bool, prompt: str | None = None) -> str | None:
    """One harness run on one reply: logged, and the reason when it goes back."""
    if second_pass:
        record["second_pass"] = True
    hits = check(text)
    long = length_hit(prompt, text)
    concise = bool(long and long[2])
    record.update(words=len(text.split()), flags=sum(h[1] == "flag" for h in hits),
                  warns=sum(h[1] == "warn" for h in hits),
                  length=concise, one_thing_long=bool(long and long[3]))
    record["blocked"] = bool(text.strip()) and (blocks(hits, strict) or concise) and not second_pass
    log(record)
    return reason(hits, text, long if concise else None) if record["blocked"] else None


def _record(harness: str) -> dict:
    return {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "harness": harness}


def claude_stop(strict: bool) -> int:
    record = _record("claude-code")
    try:
        data = json.load(sys.stdin)
        record.update(session=data.get("session_id"), cwd=data.get("cwd"))
        text = data.get("last_assistant_message")
        if not isinstance(text, str) or not text.strip():
            text = reply_from_transcript(data.get("transcript_path", ""))
        prompt = prompt_from_transcript(data.get("transcript_path", ""))
        back = gate(text, record, strict, bool(data.get("stop_hook_active")), prompt)
        if back:
            print(json.dumps({"decision": "block", "reason": back}))
        return 0
    except Exception as error:  # the gate must never break a session
        record["error"] = repr(error)[:300]
        log(record)
        return 0


def opencode_turn(strict: bool) -> int:
    record = _record("opencode")
    record["cwd"] = os.getcwd()
    try:
        data = json.load(sys.stdin)
        record["session"] = data.get("session")
        if data.get("parent"):
            return 0
        reply = reply_from_opencode(data.get("messages") or [])
        if not reply or not reply[1].strip():
            return 0
        mid, text, second = reply
        record["message"] = mid
        prune_claims()
        if not claim(mid):
            return 0
        back = gate(text, record, strict, second, prompt_from_opencode(data.get("messages") or []))
        if back:
            print(json.dumps({"text": back, "metadata": {MARK: {"for": mid}}}, ensure_ascii=False))
            return 2
        return 0
    except Exception as error:  # the gate must never break a session
        record["error"] = repr(error)[:300]
        log(record)
        print(record["error"], file=sys.stderr)
        return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--claude-stop", action="store_true", help="read a Claude Code Stop hook's JSON on stdin")
    ap.add_argument("--opencode", action="store_true", help="read an opencode session's messages on stdin")
    ap.add_argument("--strict", action="store_true", help="a warn blocks as a flag does")
    ap.add_argument("file", nargs="?", help="a draft's text, or - for stdin")
    args = ap.parse_args(argv)
    strict = args.strict or os.environ.get("REPLY_GATE_STRICT") == "1"
    if args.claude_stop:
        return claude_stop(strict)
    if args.opencode:
        return opencode_turn(strict)
    if not args.file:
        ap.error("give FILE, -, --claude-stop or --opencode")
    text = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    hits = check(text)
    if blocks(hits, strict):
        print(reason(hits, text))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
