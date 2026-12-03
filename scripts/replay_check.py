#!/usr/bin/env python3
"""Measure whether a model's reply to a saved follow-up says what each name is.

Usage:
  python3 scripts/replay_check.py CASES.jsonl [--runs N] [--model M] [--cwd DIR] [--save DIR]

A case is one JSON object per line of the JSONL file:

  {"id": "jongno", "agent": "socrates", "context": "...", "followup": "...",
   "names": [{"name": "Jongno-gu", "gloss_words": ["district office"]}]}

For each case and each run the model is asked to answer `followup` from `context`
alone, through `opencode run --standalone --auto --agent <agent> -m <model>
--format json`. A name counts as appearing when it occurs in the reply,
case-insensitive. It is glossed when an opening parenthesis sits within the 140
characters after its first occurrence, or when the sentence holding that
occurrence contains one of the case's `gloss_words`. A name that never appears
is absent and counts on neither side.

Output is a table per case (`name`, `glossed`, `appeared`, summed over the runs)
and the line `glossed X of Y appearances`. A reply's terms in a non-Latin script
are counted too, and the line `foreign terms outside parentheses A of B` follows
the glossed line when there is one. `--save DIR` keeps every reply in
`DIR/<case id>-<run number>.md`. The exit code is 2 when every run of every case
raised.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash#max"
DEFAULT_CWD = "~/Software/Prototypes/socrates"
DEFAULT_RUNS = 3

# A sentence ends at one of these. Newline has no trailing space, so its marker
# adds nothing to the boundary position.
SENTENCE_ENDINGS = (". ", "! ", "? ", "\n")
GLOSS_WINDOW = 140


def build_prompt(case: dict) -> str:
    """The message Chaehan's new one is replayed inside: the earlier context, then the follow-up."""
    return (
        f"Chaehan wrote earlier today:\n{case['context']}\n\n"
        f"Chaehan now writes, hours later:\n{case['followup']}\n\n"
        "Reply to Chaehan's new message. Call no tools; answer from this context."
    )


def run_reply(prompt: str, agent: str, model: str, cwd: str | os.PathLike) -> str:
    """Run one opencode reply and join the text parts of its JSON-lines output."""
    command = [
        "opencode", "run", "--standalone", "--auto", "--agent", agent,
        "-m", model, "--format", "json", prompt,
    ]
    # opencode reads its project folder from PWD, which subprocess would leave at
    # the caller's folder, so the child gets PWD set to its own cwd.
    directory = str(Path(cwd).expanduser().absolute())
    result = subprocess.run(
        command,
        cwd=directory,
        env={**os.environ, "PWD": directory},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    parts: list[str] = []
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = event.get("part") if isinstance(event, dict) else None
        if isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
    if result.returncode != 0 and not parts:
        raise RuntimeError(
            (result.stderr or result.stdout or f"opencode exited {result.returncode}").strip()
            or f"opencode exited {result.returncode}"
        )
    return "".join(parts)


def sentence_span(text: str, pos: int) -> tuple[int, int]:
    """The start and end of the sentence holding the character at `pos`."""
    start = 0
    for marker in SENTENCE_ENDINGS:
        found = text.rfind(marker, 0, pos)
        if found != -1:
            start = max(start, found + len(marker))
    end = len(text)
    for marker in SENTENCE_ENDINGS:
        found = text.find(marker, pos)
        if found != -1:
            end = min(end, found)
    return start, end


def is_glossed(reply: str, name: str, gloss_words: list[str]) -> bool:
    """Whether the first occurrence of `name` is explained where it sits."""
    lowered = reply.lower()
    found = lowered.find(name.lower())
    if found == -1:
        return False
    after = found + len(name)
    if "(" in reply[after:after + GLOSS_WINDOW]:
        return True
    start, end = sentence_span(reply, found)
    sentence = lowered[start:end]
    return any(word.lower() in sentence for word in gloss_words)


def read_case(case: dict, reply: str) -> dict[str, str | None]:
    """Each name's state in one reply: 'absent', 'glossed' or 'bare'."""
    states: dict[str, str | None] = {}
    lowered = reply.lower()
    for entry in case.get("names", []):
        name = entry["name"]
        if lowered.find(name.lower()) == -1:
            states[name] = "absent"
        elif is_glossed(reply, name, entry.get("gloss_words", [])):
            states[name] = "glossed"
        else:
            states[name] = "bare"
    return states


# The scripts a reply may quote before its English gloss: Hangul syllables and
# jamo, CJK ideographs, Hiragana, Katakana, Cyrillic, Arabic, Hebrew, Thai and
# Devanagari, in their main and presentation blocks.
FOREIGN_RANGES = (
    (0x0400, 0x052F),   # Cyrillic, Cyrillic Supplement
    (0x0590, 0x05FF),   # Hebrew
    (0x0600, 0x06FF),   # Arabic
    (0x0750, 0x077F),   # Arabic Supplement
    (0x08A0, 0x08FF),   # Arabic Extended-A
    (0x0900, 0x097F),   # Devanagari
    (0x0E00, 0x0E7F),   # Thai
    (0x1100, 0x11FF),   # Hangul Jamo
    (0x3040, 0x309F),   # Hiragana
    (0x30A0, 0x30FF),   # Katakana
    (0x3130, 0x318F),   # Hangul Compatibility Jamo
    (0x3400, 0x4DBF),   # CJK Unified Ideographs Extension A
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0xA640, 0xA69F),   # Cyrillic Extended-B
    (0xA960, 0xA97F),   # Hangul Jamo Extended-A
    (0xAC00, 0xD7AF),   # Hangul Syllables, Jamo Extended-B
    (0xF900, 0xFAFF),   # CJK Compatibility Ideographs
    (0xFB1D, 0xFB4F),   # Hebrew Presentation Forms
    (0xFB50, 0xFDFF),   # Arabic Presentation Forms-A
    (0xFE70, 0xFEFF),   # Arabic Presentation Forms-B
    (0xFF66, 0xFF9D),   # Halfwidth Katakana
    (0xFFA0, 0xFFDC),   # Halfwidth Hangul
    (0x20000, 0x2FA1F),  # CJK Unified Ideographs Extension B and later
)
_FOREIGN_CHAR = "[" + "".join(f"{chr(low)}-{chr(high)}" for low, high in FOREIGN_RANGES) + "]"
# A single space or a middle dot joins two parts of one term, so '결혼 중개업' is one.
FOREIGN_TERM = re.compile(f"{_FOREIGN_CHAR}+(?:[ ·]{_FOREIGN_CHAR}+)*")
OPEN_PARENTHESES = "(（"
CLOSE_PARENTHESES = ")）"


def advance_depth(depth: int, text: str) -> int:
    """The parenthesis depth after `text`, clamped at 0 at every character."""
    for char in text:
        if char in OPEN_PARENTHESES:
            depth += 1
        elif char in CLOSE_PARENTHESES and depth > 0:
            depth -= 1
    return depth


def foreign_terms(reply: str) -> tuple[int, int]:
    """Count the reply's foreign-script terms as (outside, inside) parentheses."""
    outside = 0
    inside = 0
    depth = 0
    for line in reply.splitlines():
        if line.lstrip().startswith(">"):
            continue
        position = 0
        for match in FOREIGN_TERM.finditer(line):
            depth = advance_depth(depth, line[position:match.start()])
            if depth > 0:
                inside += 1
            else:
                outside += 1
            position = match.end()
        depth = advance_depth(depth, line[position:])
    return outside, inside


def print_case(case: dict, replies: list[str]) -> tuple[int, int]:
    """Print the case's table and summary lines; return (glossed, appearances)."""
    names = [entry["name"] for entry in case.get("names", [])]
    counts = {name: {"glossed": 0, "appeared": 0} for name in names}
    for reply in replies:
        for name, state in read_case(case, reply).items():
            if state is None or state == "absent":
                continue
            counts[name]["appeared"] += 1
            if state == "glossed":
                counts[name]["glossed"] += 1

    print(f"case {case.get('id', '')}")
    width = max([len("name")] + [len(name) for name in names])
    print(f"{'name'.ljust(width)}  {'glossed':>7}  {'appeared':>8}")
    glossed_total = 0
    appeared_total = 0
    for name in names:
        glossed_total += counts[name]["glossed"]
        appeared_total += counts[name]["appeared"]
        print(
            f"{name.ljust(width)}  {counts[name]['glossed']:>7}  "
            f"{counts[name]['appeared']:>8}"
        )
    print(f"glossed {glossed_total} of {appeared_total} appearances")
    foreign_outside = 0
    foreign_inside = 0
    for reply in replies:
        outside, inside = foreign_terms(reply)
        foreign_outside += outside
        foreign_inside += inside
    if foreign_outside + foreign_inside:
        print(
            f"foreign terms outside parentheses {foreign_outside} "
            f"of {foreign_outside + foreign_inside}"
        )
    return glossed_total, appeared_total



def load_cases(path: Path) -> list[dict]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            cases.append(json.loads(line))
    return cases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay saved follow-ups and count how a reply glosses their names."
    )
    parser.add_argument("cases", type=Path, help="JSONL file of cases, one object per line")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--cwd", default=DEFAULT_CWD)
    parser.add_argument("--save", type=Path, default=None)
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    cwd = Path(args.cwd).expanduser()
    if args.save is not None:
        args.save.mkdir(parents=True, exist_ok=True)

    attempts = 0
    failures = 0
    last_error: Exception | None = None
    for index, case in enumerate(cases):
        prompt = build_prompt(case)
        replies: list[str] = []
        for run in range(1, args.runs + 1):
            attempts += 1
            try:
                reply = run_reply(prompt, case["agent"], args.model, str(cwd))
            except Exception as error:  # one failed run stays out of the counts
                failures += 1
                last_error = error
                print(f"replay_check: run {run} of case {case.get('id', '')} failed: {error}",
                      file=sys.stderr)
                continue
            replies.append(reply)
            if args.save is not None:
                saved = args.save / f"{case.get('id', '')}-{run}.md"
                saved.write_text(reply, encoding="utf-8")
        if index:
            print()
        print_case(case, replies)

    if attempts and failures == attempts:
        print(f"replay_check: {last_error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
