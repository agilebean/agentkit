#!/usr/bin/env python3
"""The reply budget: one length line appended to the user's message before the reply.

The reply gate used to check length after the reply was written and send it
back, so Chaehan read the same answer twice and paid a turn (Chaehan,
2026-11-29: "the reprompt for a short answer is stupid. you must find a better
mechanism"). The budget goes in before the reply instead: the harness reads
the turn's message, counts what it asks, and appends one line that names the
length. A test on 2026-11-29 shortened DeepSeek's replies from 101 to 39 words
on the Google Ads question, from 517 to 115 on the gum question and from 266 to
66 on the follow-up that ended "give concise answer", and every reply still
answered each thing asked.

This file is the whole budget for both harnesses (RULES.md 257). Claude Code
calls it from a UserPromptSubmit hook with `--claude-prompt`; the opencode
plugin `plugins/reply-gate` calls it with `--text` and appends the line to the
last user message. The budget is a function of the message alone: one line per
message, cached by the plugin so a tool loop spawns Python once.

Three kinds. A message that asks for a short answer (CONCISE, from
`reply_gate.py`) gets "Answer each in one sentence", 25 words per ask clamped
to 40-120. A message that asks for a long form (FORM: explain, analyse,
compare, options, a list, a plan, a draft, a summary, a table, step by step,
in detail, thorough) gets "Open with the answer in one sentence; the rest is
the few facts that make it credible", 300 words. Research words (research,
find, search, investigate, check) do not lift the budget, because Chaehan
still wants the answer short. Everything else is normal: "Answer each in at
most two sentences", 40 words per ask clamped to 50-160.

The ask count is each "?" plus each clause that opens a sentence or follows
"and", "but", "or", "also" with a question word or auxiliary, plus each "tell
me", "find out" or "check". A clause already counted by "?" is not counted
again, and the count is clamped to 1-6.

A slash command and the gate's own prompt get no line. A message of
CONTINUATION_WORDS or fewer ("go on", "yes do it") is read with the message
before it through `turn_prompt`.

The budget fails open: an error prints nothing and exits 0, so a broken
budget never keeps a message from the model. Each harness call that produces a
line appends one record (harness, source "budget", asks, kind, words) to the
gate's log, ~/.cache/agentkit/reply-gate/log.jsonl.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reply_gate as gate  # noqa: E402  (the sibling script holds the shared regexes)

# FORM is a word that asks for a long form, never a word that only looks like
# one: "listen" holds "list" and "planing" holds "plan", and neither asks for
# a list or a plan.
FORM = re.compile(
    r"\b(?:explain|analy[sz]e|analysis|compar(?:e|ison)|options?|"
    r"list(?:s|ed|ing)?|plan(?:s|ned|ning|ner)?|draft|write up|summari[sz]e|"
    r"table|step by step|walk me through|in detail|thorough)\b", re.I)
QUESTION_START = re.compile(
    r"^(?:is|are|was|were|does|do|did|can|could|should|would|will|"
    r"how|what|why|which|where|when|who|whom|whose|whether|if)\b", re.I)
ASK_VERB = re.compile(r"\b(?:tell me|find out|check)\b", re.I)
BUDGET_LINE = re.compile(r"\[Reply budget,[^\]]*\]")
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
# A clause starts a sentence, follows a connector, or follows a comma, a
# semicolon or a colon: "i can mouth wash, is that the same" asks a second thing.
CLAUSE = re.compile(r"(?:^|[,;:]\s*|\s+(?:and|but|or|also)\s+)", re.I)
MAX_ASKS = 6


def asks_in(text: str) -> int:
    """How many things a message asks: each "?", each question clause and each
    "tell me", "find out" or "check", clamped to 1-6."""
    count = 0
    for sentence in SENTENCE.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        if "?" in sentence:
            count += 1
            continue
        for clause in CLAUSE.split(sentence):
            clause = re.sub(r"^(?:and|but|or|also)\s+", "", clause.strip(), flags=re.I)
            if not clause:
                continue
            if QUESTION_START.match(clause) or ASK_VERB.search(clause):
                count += 1
    return min(MAX_ASKS, max(1, count))


def _clamp(value: int, low: int, high: int) -> int:
    return min(high, max(low, value))


def plan(prompt: str, before: str | None = None) -> tuple[str, int, str, int] | None:
    """(the line, the asks, the kind, the words) for one user message, or None.
    A continuation is read with the message before it."""
    if not prompt or not prompt.strip():
        return None
    text = gate.turn_prompt([prompt, before] if before else [prompt])
    if not text:
        return None
    text = BUDGET_LINE.sub("", text).strip()
    if not text:
        return None
    stripped = text.lstrip()
    if stripped.startswith("/") or "<command-name>" in text:
        return None
    if stripped.startswith("The reply gate"):
        return None
    n = asks_in(text)
    plural = "thing" if n == 1 else "things"
    concise = bool(gate.CONCISE.search(text))
    if concise:
        kind, rule = "short", "Answer each in one sentence"
        words = _clamp(25 * n, 40, 120)
    elif FORM.search(text):
        kind, rule = "form", ("Open with the answer in one sentence; "
                             "the rest is the few facts that make it credible")
        words = 300
    else:
        kind, rule = "normal", "Answer each in at most two sentences"
        words = _clamp(40 * n, 50, 160)
    asked = f"it asks {n} {plural}"
    if concise:
        asked += ", and asks for a short answer"
    line = (f"[Reply budget, set by the harness from this message: {asked}. "
            f"{rule}, in the order asked, at most {words} words in all: the answer "
            "with its decisive number first, then the consequence the reader could "
            "not deduce. Leave out every fact the message does not ask about. "
            + ("No closing offer.]" if kind == "form"
               else "No headings, no lists, no closing offer.]"))
    return line, n, kind, words


def budget(prompt: str, before: str | None = None) -> str | None:
    """The budget line for one user message, or None."""
    p = plan(prompt, before)
    return p[0] if p else None


def budget_words(line: str | None) -> int | None:
    """The word count a budget line names, or None."""
    m = re.search(r"at most (\d+) words", line or "")
    return int(m.group(1)) if m else None


def _log(harness: str, p: tuple[str, int, str, int]) -> None:
    gate.log({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "harness": harness,
              "source": "budget", "asks": p[1], "kind": p[2], "words": p[3]})


def claude_prompt() -> int:
    """Claude Code's UserPromptSubmit hook: the hook's JSON on stdin, its
    additionalContext on stdout when there is a line."""
    try:
        data = json.load(sys.stdin)
        p = plan(data.get("prompt") or "")
        if not p:
            return 0
        _log("claude-code", p)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": p[0]}}))
    except Exception:  # the budget must never break a session
        pass
    return 0


def text_prompt(before: str | None = None) -> int:
    """The bare line on stdout, empty when the message gets none."""
    try:
        prompt = sys.stdin.read()
        p = plan(prompt, before)
        if not p:
            return 0
        _log(os.environ.get("REPLY_BUDGET_HARNESS") or "cli", p)
        print(p[0])
    except Exception:  # the budget must never break a session
        pass
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--claude-prompt", action="store_true",
                      help="read a Claude Code UserPromptSubmit hook's JSON on stdin")
    mode.add_argument("--text", action="store_true", help="read one prompt on stdin")
    ap.add_argument("--before", default=None,
                    help="the user message before a continuation")
    args = ap.parse_args(argv)
    if args.claude_prompt:
        return claude_prompt()
    if args.text:
        return text_prompt(args.before)
    ap.error("give --claude-prompt or --text")
    return 0


if __name__ == "__main__":
    sys.exit(main())
