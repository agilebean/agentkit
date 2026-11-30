#!/usr/bin/env python3
"""The reply length: one length line appended to the user's message before the reply.

The reply gate used to check length after the reply was written and send it
back, so Chaehan read the same answer twice and paid a turn (Chaehan,
2026-11-29: "the reprompt for a short answer is stupid. you must find a better
mechanism"). The length goes in before the reply instead: the harness reads
what the turn's message asks for and appends one line that names the length. A
test on 2026-11-29 shortened DeepSeek's replies from 101 to 39 words
on the Google Ads question, from 517 to 115 on the gum question and from 266 to
66 on the follow-up that ended "give concise answer", and every reply still
answered each thing asked.

This file is the whole length for both harnesses (RULES.md 257). Claude Code
calls it from a UserPromptSubmit hook with `--claude-prompt`; the opencode
plugin `plugins/reply-gate` calls it with `--text` and appends the line to the
last user message. The length is a function of the message alone: one line per
message, cached by the plugin so a tool loop spawns Python once.

Six kinds, checked in this order, the first match deciding. A message that asks
to see content (show, a table, the places, the whole text) gets no word limit,
because "wait where in the memory did you replace the words?" was answered with
two file counts and "show the whole text to review" twice came back in 36 and
39 words without the text, and Chaehan said "now it just gives a short answer
for any request without any concern for my need to know more" (Chaehan,
2026-11-30). A message that says he still does not get it, or asks how or why
something works, gets an explanation of ~250 words, because "i still
don't get what they can do in the treatment" needed the procedure itself. A
message that asks for a short answer gets one or two sentences per thing asked,
30 words per ask clamped to 40-150; the SHORT regex replaces the gate's CONCISE
here, and `reply_gate.py` keeps CONCISE for its own record. A message that asks
for a long form (a comparison, options, a list, a plan, a draft, a summary, a
table, step by step, in detail, thorough) gets ~300 words. A message
whose first word of a line is a task verb and that holds no "?" gets the report
length, 60 words: what is now true, where it changed, and what waits on him.
Everything else is a plain answer, min(300, 100 + 60 * (asks - 1)) words, more
only when a step he needs would otherwise be missing.

Each line except show and task also asks for the context a smart reader outside
the field needs: where the answer belongs in the whole, each term he has not
used said by what it does, the one deduction that settles a point and no list
of evidence, and the question he would ask next answered in a sentence or two.
The word counts are guides, never a ceiling that drops a step he needs.

The ask count is each "?" plus each clause that opens a sentence or follows
"and", "but", "or", "also" with a question word or auxiliary, plus each "tell
me", "find out" or "check". A clause already counted by "?" is not counted
again, and the count is clamped to 1-6. It sets the plain answer's length and
the short answer's; it never lifts a message that asks to see content, and it
is not a measure of how much a reply must show.

A slash command and the gate's own prompt get no line. A message of
CONTINUATION_WORDS or fewer ("go on", "yes do it") is read with the message
before it through `turn_prompt`.

The length fails open: an error prints nothing and exits 0, so a broken
length never keeps a message from the model. Each harness call that produces a
line appends one record (harness, source "length", asks, kind, words) to the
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

# SHOW, EXPLAIN, SHORT and TASK are copied exactly from the abtest prototype,
# ~/.cache/abtest/v2/reply_length.py, which was run on DeepSeek with Chaehan's
# real turns: "where" got every place with before and after, "show the whole
# text" got the text, and "i still don't get" got the procedure in plain words.
# SHOW is a guess from keywords and fires only on a few phrasings, so it decides
# only the no-limit case; every other line hands the call back through SEE, and
# a phrasing the list misses still gets the text.
SHOW = re.compile(r"(?:(?:^|[.!?,;:]\s*|\b(?:please|pls|and|then|now|just|can you|could you)\s+)show\b|"
                  r"\blist (?:each|every|all|them)\b|\b(?:in|as) a table\b|\ba table of\b|\bbefore and after\b|"
                  r"\b(?:whole|full|entire) text\b|\bverbatim\b|\bmore exact\b|"
                  r"\bwhere (?:in|did you|have you|exactly)\b|\bwhich (?:files?|lines?|sections?|places?)\b)", re.I | re.M)
EXPLAIN = re.compile(r"\b(?:(?:i )?(?:still )?(?:don'?t|do not|didn'?t) (?:get|understand)|not clear|unclear to me|"
                     r"what (?:do|does|can|will|would) (?:they|it|he|she|the \w+) do|explain|how (?:does|do|did|can|could|would) |"
                     r"why (?:is|are|does|do|did|would|should|can)|what (?:is|are) (?:the )?(?:difference|mechanism|reason))\b", re.I)
SHORT = re.compile(r"\b(?:(?:give|write|send)(?: me)? (?:a |it )?(?:concise|short|brief|shorter)(?: answer| reply| version)?|"
                   r"(?:be|keep it|make it) (?:short|brief|concise)|(?:answer|reply|respond|explain|summari[sz]e) (?:concisely|briefly|in short)|"
                   r"tl;?dr|(?:in|as) (?:one|two|1|2|1-2|one or two) sentences?|"
                   r"(?:this|that|it|your answer) (?:is|was|'s) too (?:long|verbose)|less verbose)\b", re.I)
TASK = re.compile(r"^(?:record|remember|note|fix|change|replace|remove|delete|add|commit|push|update|write|move|rename|"
                  r"set|put|merge|undo|revert|correct(?:ion)?)\b", re.I | re.M)

# FORM is a word that asks for a long form, never a word that only looks like
# one: "listen" holds "list" and "planing" holds "plan", and neither asks for
# a list or a plan.
FORM = re.compile(
    r"\b(?:explain|analy[sz]e|analysis|compar(?:e|ison)|options?|"
    r"list(?:s|ed|ing)?|plan(?:s|ned|ning|ner)?|draft|write up|summari[sz]e|"
    r"table|step by step|walk me through|in detail|thorough)\b", re.I)
READER = ("Write for a smart reader outside this field: say first where the answer sits in the whole "
          "(what the step is for, what it decides), say each term he has not used by what it does, and when "
          "one deduction settles the point, give that step in place of a list of evidence. Stop at what changes "
          "his decision, and when the question he would ask next takes a sentence or two, answer it here. "
          "Spell out every abbreviation, leave out what his own field already knows, and use no bold labels.")

SEE = ("If his message asks to see something, in any words (a text, a section, a file, the exact wording, "
       "a list, a table or the places), show all of it in full; this length covers only the words around it.")

QUESTION_START = re.compile(
    r"^(?:is|are|was|were|does|do|did|can|could|should|would|will|"
    r"how|what|why|which|where|when|who|whom|whose|whether|if)\b", re.I)
ASK_VERB = re.compile(r"\b(?:tell me|find out|check)\b", re.I)
LENGTH_LINE = re.compile(r"\[reply_length,[^\]]*\]")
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
    A continuation is read with the message before it. The kind follows what
    the message asks for; the first match among show, explain, short, form,
    task decides, and a plain answer is the fallback."""
    if not prompt or not prompt.strip():
        return None
    text = gate.turn_prompt([prompt, before] if before else [prompt])
    if not text:
        return None
    text = LENGTH_LINE.sub("", text).strip()
    stripped = text.lstrip()
    if not stripped:
        return None
    if stripped.startswith("/") or "<command-name>" in text:
        return None
    if stripped.startswith("The reply gate"):
        return None
    n = asks_in(text)
    plural = "thing" if n == 1 else "things"
    head = "[reply_length, set by the harness from this message: "
    if SHOW.search(text):
        return (head + "it asks to see content (the text, a list, a table or the places). Show all of it, "
                "in the form asked, after one line that says what it is. No word limit. "
                "Leave out commentary on what you did.]", n, "show", 0)
    if EXPLAIN.search(text):
        return (head + "it asks for an explanation it does not have yet. " + READER + " Lay it out as a short "
                "numbered chain from the cause to what he sees; ~250 words as a guide, never at the cost of a "
                "step he needs. No studies, sources or research path. " + SEE + "]", n, "explain", 250)
    if SHORT.search(text):
        words = _clamp(30 * n, 40, 150)
        return (head + f"it asks for a short answer: one or two sentences per thing asked, ~{words} words. A term he "
                "has not used still gets what it does in a clause, and the one deduction that settles a point "
                "beats a list of facts. " + SEE + "]", n, "short", words)
    if FORM.search(text):
        return (head + "it asks for a form (a summary, options, a plan, a comparison or a draft). Open with the "
                "answer in one sentence. " + READER + " ~300 words as a guide; a table or list only for a real "
                "comparison or sequence. " + SEE + "]", n, "form", 300)
    if TASK.search(text) and "?" not in text:
        return (head + "it gives a task or a record. Report in one or two sentences what is now true and where "
                "it changed (file, section, commit), and what waits on him. " + SEE + "]", n, "task", 60)
    words = min(300, 100 + 60 * (n - 1))
    return (head + f"it asks {n} {plural}. Answer each first, with its decisive number. "
            + READER + " A short numbered chain when the answer has steps; "
            f"~{words} words as a guide, never at the cost of a step he needs. No research path, no headings. " + SEE + "]",
            n, "answer", words)


def length(prompt: str, before: str | None = None) -> str | None:
    """The length line for one user message, or None."""
    p = plan(prompt, before)
    return p[0] if p else None


def length_words(line: str | None) -> int | None:
    """The word count a length line names, or None: no line, or a line that
    sets no limit ("No word limit"), so an unlimited reply is never over."""
    if not line or "No word limit" in line:
        return None
    m = re.search(r"(?:~|at most )(\d+) words", line, re.I)
    return int(m.group(1)) if m else None


def _log(harness: str, p: tuple[str, int, str, int]) -> None:
    gate.log({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "harness": harness,
              "source": "length", "asks": p[1], "kind": p[2], "words": p[3]})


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
    except Exception:  # the length must never break a session
        pass
    return 0


def text_prompt(before: str | None = None) -> int:
    """The bare line on stdout, empty when the message gets none."""
    try:
        prompt = sys.stdin.read()
        p = plan(prompt, before)
        if not p:
            return 0
        _log(os.environ.get("REPLY_LENGTH_HARNESS") or "cli", p)
        print(p[0])
    except Exception:  # the length must never break a session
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
