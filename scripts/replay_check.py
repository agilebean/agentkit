#!/usr/bin/env python3
"""Measure whether a model's reply to a saved follow-up says what each name is.

Usage:
  python3 scripts/replay_check.py CASES.jsonl [--runs N] [--model M] [--cwd DIR] [--save DIR]

A case is one JSON object per line of the JSONL file:

  {"id": "jongno", "agent": "socrates", "context": "...", "followup": "...",
   "names": [{"name": "Jongno-gu", "gloss_words": ["district office"]}]}

A case may carry `history` instead of `context`: a list of
{"role": "user" | "assistant", "text": "..."} turns, oldest first, starting with
a user turn and ending with an assistant turn. It is imported as a real session
and the follow-up is sent with `--fork`; `--rollout` sends the history's user
turns and the follow-up one by one through one session instead. `--data-dir`
and `--config-dir` give every child its own database and config, `--parallel`
runs up to N replies at once, and `--only` limits the run to the named ids.
Before the first model call, `experiment_guard.py` refuses a model that bills
per call and a batch past its caps (Chaehan, 2026-12-05: experiments run only
on a subscription and never continuously).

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
import importlib.util
import json
import os
import random
import re
import string
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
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


def join_text(stdout: str) -> str:
    """Join the text parts of opencode's JSON-lines output."""
    parts: list[str] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = event.get("part") if isinstance(event, dict) else None
        if isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def child_env(
    cwd: str | os.PathLike,
    data_dir: str | os.PathLike | None = None,
    config_dir: str | os.PathLike | None = None,
) -> dict[str, str]:
    """The environment for one opencode child, with PWD at its cwd and any replay homes."""
    directory = str(Path(cwd).expanduser().absolute())
    env = {**os.environ, "PWD": directory}
    if data_dir:
        data = str(Path(data_dir).expanduser())
        env["XDG_DATA_HOME"] = data
        env["XDG_STATE_HOME"] = str(Path(data) / "state")
    if config_dir:
        env["OPENCODE_CONFIG_DIR"] = str(Path(config_dir).expanduser())
    return env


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
        env=child_env(directory),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    reply = join_text(result.stdout)
    if result.returncode != 0 and not reply:
        raise RuntimeError(
            (result.stderr or result.stdout or f"opencode exited {result.returncode}").strip()
            or f"opencode exited {result.returncode}"
        )
    return reply


def load_guard():
    """Import experiment_guard.py from this script's folder."""
    path = Path(__file__).resolve().with_name("experiment_guard.py")
    spec = importlib.util.spec_from_file_location("replay_check_experiment_guard", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def model_calls(case: dict, rollout: bool) -> int:
    """Model runs one replay of the case starts: one, or one per user turn in a rollout."""
    if rollout and case.get("history"):
        return sum(1 for turn in case["history"] if turn.get("role") == "user") + 1
    return 1


def parse_model(model: str) -> tuple[str, str, str]:
    """Split `provider/model#variant` into its three parts; no variant is ''."""
    name, _, variant = model.partition("#")
    provider, _, model_id = name.partition("/")
    return provider, model_id, variant


def new_id(prefix: str) -> str:
    """An id of the prefix and 26 random ASCII letters and digits."""
    alphabet = string.ascii_letters + string.digits
    return prefix + "".join(random.choices(alphabet, k=26))


def zero_tokens() -> dict:
    return {
        "input": 0,
        "output": 0,
        "reasoning": 0,
        "cache": {"read": 0, "write": 0},
    }


def session_export(
    case: dict,
    directory: str,
    model: str,
    now_ms: int,
) -> dict:
    """The session file that carries the case's history into opencode."""
    provider_id, model_id, variant = parse_model(model)
    model_info = {"id": model_id, "providerID": provider_id, "variant": variant}
    agent = case["agent"]
    messages = []
    for index, turn in enumerate(case["history"]):
        created = now_ms + 1000 * index
        if turn["role"] == "user":
            messages.append({
                "id": new_id("msg_"),
                "type": "user",
                "text": turn["text"],
                "time": {"created": created},
            })
        else:
            messages.append({
                "id": new_id("msg_"),
                "type": "assistant",
                "agent": agent,
                "model": dict(model_info),
                "content": [{"type": "text", "text": turn["text"]}],
                "finish": "stop",
                "rawFinish": "stop",
                "time": {"created": created, "streamed": created + 1, "completed": created + 2},
                "cost": 0,
                "tokens": zero_tokens(),
            })
    return {
        "info": {
            "id": new_id("ses_"),
            "projectID": "3133fdab18104576500783d1a284af6facf0524e",
            "agent": agent,
            "model": model_info,
            "cost": 0,
            "tokens": zero_tokens(),
            "outcome": "succeeded",
            "time": {"created": now_ms, "updated": now_ms},
            "title": f"replay {case.get('id', '')}",
            "location": {"directory": directory},
        },
        "messages": messages,
    }


def run_child(command: list[str], cwd: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Run one opencode child with the replay environment."""
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )


def run_history_reply(
    case: dict,
    model: str,
    cwd: str | os.PathLike,
    data_dir: str | os.PathLike | None,
    config_dir: str | os.PathLike | None,
    rollout: bool,
) -> str:
    """Replay a case's history as real turns, then the follow-up."""
    directory = str(Path(cwd).expanduser().absolute())
    env = child_env(directory, data_dir, config_dir)
    agent = case["agent"]
    followup = case["followup"]

    if not rollout:
        export = session_export(case, directory, model, int(time.time() * 1000) - 10_000_000)
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".json", delete=False
        )
        try:
            with handle:
                json.dump(export, handle, ensure_ascii=False)
            imported = run_child(
                [
                    "opencode", "session", "import", "--standalone",
                    "--directory", directory, handle.name,
                ],
                directory,
                env,
            )
        finally:
            try:
                os.unlink(handle.name)
            except OSError:
                pass
        if imported.returncode != 0:
            raise RuntimeError(
                (imported.stderr or imported.stdout
                 or f"opencode exited {imported.returncode}").strip()
                or f"opencode exited {imported.returncode}"
            )
        result = run_child(
            [
                "opencode", "run", "--standalone", "--auto",
                "--session", export["info"]["id"], "--fork",
                "--agent", agent, "-m", model, "--format", "json", followup,
            ],
            directory,
            env,
        )
        reply = join_text(result.stdout)
        if result.returncode != 0 and not reply:
            raise RuntimeError(
                (result.stderr or result.stdout
                 or f"opencode exited {result.returncode}").strip()
                or f"opencode exited {result.returncode}"
            )
        return reply

    session_id = new_id("ses_")
    texts = [turn["text"] for turn in case["history"] if turn["role"] == "user"]
    texts.append(followup)
    reply = ""
    for text in texts:
        result = run_child(
            [
                "opencode", "run", "--standalone", "--auto",
                "--session", session_id, "--agent", agent,
                "-m", model, "--format", "json", text,
            ],
            directory,
            env,
        )
        reply = join_text(result.stdout)
        if result.returncode != 0 and not reply:
            raise RuntimeError(
                (result.stderr or result.stdout
                 or f"opencode exited {result.returncode}").strip()
                or f"opencode exited {result.returncode}"
            )
    return reply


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
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--config-dir", type=Path, default=None)
    parser.add_argument("--parallel", type=int, default=1)
    parser.add_argument("--only", default=None, help="comma-separated case ids to run")
    parser.add_argument("--rollout", action="store_true")
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    if args.only:
        wanted = {part.strip() for part in args.only.split(",") if part.strip()}
        cases = [case for case in cases if case.get("id", "") in wanted]
    cwd = Path(args.cwd).expanduser()
    if args.save is not None:
        args.save.mkdir(parents=True, exist_ok=True)

    def work(case: dict) -> str:
        if case.get("history"):
            return run_history_reply(
                case, args.model, str(cwd), args.data_dir, args.config_dir, args.rollout
            )
        return run_reply(build_prompt(case), case["agent"], args.model, str(cwd))

    jobs = [(case_index, run) for case_index, case in enumerate(cases)
            for run in range(1, args.runs + 1)]
    load_guard().check(
        args.model,
        sum(model_calls(cases[case_index], args.rollout) for case_index, _ in jobs),
        max(1, args.parallel),
        "replay_check",
    )
    outcomes: dict[tuple[int, int], str | Exception] = {}
    with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
        futures = {
            pool.submit(work, cases[case_index]): (case_index, run)
            for case_index, run in jobs
        }
        for future, key in futures.items():
            try:
                outcomes[key] = future.result()
            except Exception as error:  # one failed run stays out of the counts
                outcomes[key] = error

    attempts = 0
    failures = 0
    last_error: Exception | None = None
    for index, case in enumerate(cases):
        replies: list[str] = []
        for run in range(1, args.runs + 1):
            attempts += 1
            outcome = outcomes.get((index, run))
            if isinstance(outcome, Exception):
                failures += 1
                last_error = outcome
                print(f"replay_check: run {run} of case {case.get('id', '')} failed: {outcome}",
                      file=sys.stderr)
                continue
            reply = outcome or ""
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
