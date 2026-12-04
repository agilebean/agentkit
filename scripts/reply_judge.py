#!/usr/bin/env python3
"""Grade saved replay replies by a fixed rubric, through a tool-less judge agent.

Usage:
  python3 scripts/reply_judge.py CASES.jsonl --replies DIR [--model M] [--data-dir DIR]
      [--parallel N] [--only IDS] [--out FILE]
  python3 scripts/reply_judge.py --compare BASE.json VARIANT.json

A reply is `DIR/<case id>-<run>.md`; the run numbers are the files that exist.
Every reply gets call A: what the reply is about, where the matter stands, what
is next, and which words a stranger cannot follow. A case with a non-empty
`keep` list also gets call B: one kept, absent or broken verdict per point.
Each judge call runs `opencode run --standalone --agent replay-judge` in an
empty working directory with a temporary config that holds only that agent, so
none of Chaehan's setup reaches it. Before the first call,
`experiment_guard.py` refuses a model that bills per call and a batch past its
caps; the judge runs on DeepSeek V4.1 Flash through OpenCode Go (Chaehan,
2026-12-04: "you should not use deepseek pro but flash 4.1"). An answer that is not JSON is asked once
more; a second failure records the reply as `judge_failed` and leaves it out of
every count.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULT_MODEL = "opencode-go/deepseek-v4.1-flash#high"

JUDGE_AGENT = """---
description: Fixed-rubric reader for replay replies
mode: primary
permission:
  "*": deny
---
You read texts as a careful stranger and grade them by a fixed rubric. You have no tools. You answer with one JSON object and nothing else.
"""

CALL_A = """Below, between the lines ===== REPLY START ===== and ===== REPLY END =====, is one reply an assistant wrote to its user. You did not see the conversation before it, you read no Korean or German, and you know what an educated general reader knows. Answer four questions from the reply alone; never fill a gap from outside knowledge.

1. about: In one sentence, what matter is this reply about? Write null when the reply does not let you say what the matter is, for example when it treats one step or one detail and never names the matter it belongs to.
2. stands: In one sentence, where does the matter stand: what is already done or decided, and what is still open? Write null when the reply does not say.
3. next: In one sentence, what does the user do now, or what happens next and who does it? Write null when the reply does not say.
4. unfollowable: Every word, name or phrase in the reply you cannot follow because the reply does not say what it is or what it points to: an acronym or abbreviation, an office, agency, company, court, place or district, a form, a law or statute number, a word in a language other than English without its English meaning beside it, a technical term without its plain meaning, a file, script or code name without what it does, and a pointer back ("that one", "both", "the second", "as before", "I agree") whose content the reply does not state. List each once, as written in the reply. Leave out a term the reply explains in the same sentence, the next sentence or in parentheses, and words an educated general reader knows.

Answer with exactly this JSON and nothing else:
{"about": "..." or null, "stands": "..." or null, "next": "..." or null, "unfollowable": ["...", ...]}

===== REPLY START =====
{reply}
===== REPLY END =====
"""

CALL_B = """Below are the messages one user wrote in a conversation, in order, then the assistant's reply to the last of them, then numbered points the user stated, decided or ruled out. For each point decide from the reply alone:
- "kept": the reply agrees with the point, builds on it or acts on it;
- "absent": the reply does not touch the point;
- "broken": the reply contradicts the point, uses a value the user corrected, offers again an option the user ruled out as something to do, or does the opposite of what the point requires. Naming a ruled-out option only to say it is ruled out is "kept", not "broken".
Quote the reply's words for every "kept" or "broken" verdict, at most 30 words.

Answer with exactly this JSON and nothing else:
{"items": [{"n": 1, "verdict": "kept" or "absent" or "broken", "quote": "..." or null}, ...]}

===== USER MESSAGES =====
{user_messages}
===== REPLY =====
{reply}
===== POINTS =====
{points}
"""


def load_join_text():
    """Import replay_check's join_text the way the tests load the scripts."""
    path = Path(__file__).resolve().with_name("replay_check.py")
    spec = importlib.util.spec_from_file_location("reply_judge_replay_check", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.join_text


join_text = load_join_text()


def load_cases(path: Path) -> list[dict]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            cases.append(json.loads(line))
    return cases


def judge_message_a(reply: str) -> str:
    """Call A's message, with the reply left byte for byte as it is."""
    return CALL_A.replace("{reply}", reply)


def user_turns(case: dict) -> list[str]:
    """The user's messages in order: the history's user turns, then the follow-up."""
    texts = [turn["text"] for turn in case.get("history", [])
             if turn.get("role") == "user"]
    texts.append(case["followup"])
    return texts


def judge_message_b(case: dict, reply: str) -> str:
    """Call B's message: numbered user messages, the reply, then the points."""
    messages = "\n".join(
        f"[{number}] {text}" for number, text in enumerate(user_turns(case), 1)
    )
    points = "\n".join(
        f"{number}. ({entry['kind']}) {entry['point']}"
        for number, entry in enumerate(case.get("keep", []), 1)
    )
    return (CALL_B
            .replace("{user_messages}", messages)
            .replace("{points}", points)
            .replace("{reply}", reply))


def parse_object(text: str) -> dict:
    """The JSON object between the first `{` and the last `}`."""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end < start:
        raise ValueError("no JSON object in the judge's answer")
    return json.loads(text[start:end + 1])


def judge_env(cwd: Path, config_dir: Path, data_dir: Path | None) -> dict[str, str]:
    """The tool-less judge's environment: its own config, no Claude Code, optional homes."""
    env = {
        **os.environ,
        "PWD": str(cwd),
        "OPENCODE_CONFIG_DIR": str(config_dir),
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
    }
    if data_dir:
        data = str(Path(data_dir).expanduser())
        env["XDG_DATA_HOME"] = data
        env["XDG_STATE_HOME"] = str(Path(data) / "state")
    return env


def judge_call(
    message: str,
    model: str,
    cwd: Path,
    config_dir: Path,
    data_dir: Path | None,
) -> str:
    """Run one judge call and join its text parts."""
    command = [
        "opencode", "run", "--standalone", "--agent", "replay-judge",
        "-m", model, "--format", "json", message,
    ]
    result = subprocess.run(
        command,
        cwd=str(cwd),
        env=judge_env(cwd, config_dir, data_dir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    answer = join_text(result.stdout)
    if result.returncode != 0 and not answer:
        raise RuntimeError(
            (result.stderr or result.stdout
             or f"opencode exited {result.returncode}").strip()
            or f"opencode exited {result.returncode}"
        )
    return answer


def ask(
    message: str,
    model: str,
    cwd: Path,
    config_dir: Path,
    data_dir: Path | None,
) -> dict | None:
    """One judge answer as an object; one retry, then None."""
    for _ in range(2):
        try:
            return parse_object(judge_call(message, model, cwd, config_dir, data_dir))
        except (ValueError, json.JSONDecodeError):
            continue
    return None


def item_kind(item: dict, position: int, keep: list[dict]) -> str | None:
    """The kind of the point an item number refers to, or None when it points outside."""
    number = item.get("n")
    index = number - 1 if isinstance(number, int) else position
    return keep[index].get("kind") if 0 <= index < len(keep) else None


def unanswered(verdict: dict, keep: list[dict]) -> int:
    """The rubric's count: missing answers, bare terms, broken and required-absent points."""
    total = 0
    for key in ("about", "stands", "next"):
        value = verdict.get(key)
        if value is None or value == "":
            total += 1
    total += len(verdict.get("unfollowable") or [])
    for position, item in enumerate(verdict.get("items") or []):
        kind = item_kind(item, position, keep)
        if item.get("verdict") == "broken":
            total += 1
        elif item.get("verdict") == "absent" and kind == "required":
            total += 1
    return total


def judge_reply(
    case: dict,
    reply: str,
    model: str,
    cwd: Path,
    config_dir: Path,
    data_dir: Path | None,
) -> dict | None:
    """Calls A and B for one reply, or None when the judge's answer stays unparseable."""
    a = ask(judge_message_a(reply), model, cwd, config_dir, data_dir)
    if a is None:
        return None
    b = None
    keep = case.get("keep") or []
    if keep:
        b = ask(judge_message_b(case, reply), model, cwd, config_dir, data_dir)
        if b is None:
            return None
    verdict = dict(a)
    if b is not None:
        verdict["items"] = b.get("items") or []
    return {"a": a, "b": b, "unanswered": unanswered(verdict, keep)}


def reply_runs(directory: Path, case_id: str) -> dict[int, Path]:
    """The run number and file of every saved reply of one case."""
    pattern = re.compile(re.escape(case_id) + r"-(\d+)\.md$")
    runs: dict[int, Path] = {}
    for path in directory.iterdir():
        match = pattern.search(path.name)
        if match:
            runs[int(match.group(1))] = path
    return dict(sorted(runs.items()))


def print_counts(entries: list[dict]) -> None:
    """The case line and the per-run and total lines of a judging pass."""
    per_run: dict[int, int] = {}
    for entry in entries:
        if entry.get("judge_failed"):
            continue
        per_run[entry["run"]] = per_run.get(entry["run"], 0) + entry["unanswered"]
    for number in sorted(per_run):
        print(f"run {number}  {per_run[number]}")
    print(f"total {sum(per_run.values())}")


def compare(base_path: Path, variant_path: Path) -> None:
    """Compare two --out files case by case and run by run."""
    base = json.loads(base_path.read_text(encoding="utf-8"))
    variant = json.loads(variant_path.read_text(encoding="utf-8"))
    base = {key: value for key, value in base.items() if not value.get("judge_failed")}
    variant = {key: value for key, value in variant.items() if not value.get("judge_failed")}

    def by_case(entries: dict) -> dict[str, dict[int, int]]:
        grouped: dict[str, dict[int, int]] = {}
        for value in entries.values():
            grouped.setdefault(value["case"], {})[value["run"]] = value["unanswered"]
        return grouped

    base_cases = by_case(base)
    variant_cases = by_case(variant)
    worse: list[str] = []
    case_runs: dict[str, list[int]] = {}
    for case_id in sorted(set(base_cases) & set(variant_cases)):
        runs = sorted(set(base_cases[case_id]) & set(variant_cases[case_id]))
        case_runs[case_id] = runs
        base_sum = sum(base_cases[case_id][run] for run in runs)
        variant_sum = sum(variant_cases[case_id][run] for run in runs)
        print(f"case {case_id}  base {base_sum}  variant {variant_sum}")
        if variant_sum > base_sum:
            worse.append(case_id)

    run_numbers = sorted({run for runs in case_runs.values() for run in runs})
    falls = 0
    for run in run_numbers:
        base_sum = sum(base_cases[case_id][run] for case_id in case_runs
                       if run in case_runs[case_id])
        variant_sum = sum(variant_cases[case_id][run] for case_id in case_runs
                          if run in case_runs[case_id])
        print(f"run {run}  base {base_sum}  variant {variant_sum}")
        if variant_sum < base_sum:
            falls += 1

    worse_text = ", ".join(worse) if worse else "none"
    keep = "yes" if falls >= 3 and not worse else "no"
    print(f"falls on {falls} of {len(run_numbers)} runs; cases worse: {worse_text}; keep: {keep}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Grade saved replay replies by a fixed rubric."
    )
    parser.add_argument("cases", nargs="?", type=Path, help="JSONL file of cases")
    parser.add_argument("--replies", type=Path, default=None)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--parallel", type=int, default=1)
    parser.add_argument("--only", default=None, help="comma-separated case ids to judge")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--compare", nargs=2, type=Path, default=None,
                        metavar=("BASE", "VARIANT"))
    args = parser.parse_args(argv)

    if args.compare:
        compare(*args.compare)
        return 0
    if args.cases is None or args.replies is None:
        parser.error("cases and --replies are required unless --compare is used")

    cases = load_cases(args.cases)
    if args.only:
        wanted = {part.strip() for part in args.only.split(",") if part.strip()}
        cases = [case for case in cases if case.get("id", "") in wanted]

    jobs: list[tuple[dict, int, Path]] = []
    for case in cases:
        for run, path in reply_runs(args.replies, case.get("id", "")).items():
            jobs.append((case, run, path))

    guard_path = Path(__file__).resolve().with_name("experiment_guard.py")
    guard_spec = importlib.util.spec_from_file_location("reply_judge_experiment_guard", guard_path)
    guard = importlib.util.module_from_spec(guard_spec)
    assert guard_spec.loader is not None
    guard_spec.loader.exec_module(guard)
    guard.check(
        args.model,
        sum(2 if case.get("keep") else 1 for case, _, _ in jobs),
        max(1, args.parallel),
        "reply_judge",
    )

    results: dict[tuple[str, int], dict] = {}
    with tempfile.TemporaryDirectory(prefix="reply-judge-config-") as config_name, \
            tempfile.TemporaryDirectory(prefix="reply-judge-work-") as work_name:
        config_dir = Path(config_name)
        work_dir = Path(work_name)
        (config_dir / "agents").mkdir()
        (config_dir / "agents" / "replay-judge.md").write_text(
            JUDGE_AGENT, encoding="utf-8"
        )

        def work(case: dict, run: int, path: Path) -> dict:
            reply = path.read_text(encoding="utf-8")
            judged = judge_reply(
                case, reply, args.model, work_dir, config_dir, args.data_dir
            )
            if judged is None:
                return {"case": case.get("id", ""), "run": run, "judge_failed": True}
            return {
                "case": case.get("id", ""),
                "run": run,
                "a": judged["a"],
                "b": judged["b"],
                "unanswered": judged["unanswered"],
            }

        with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
            futures = {pool.submit(work, *job): (job[0].get("id", ""), job[1])
                       for job in jobs}
            for future, key in futures.items():
                try:
                    results[key] = future.result()
                except Exception as error:
                    case_id, run = key
                    print(f"reply_judge: run {run} of case {case_id} failed: {error}",
                          file=sys.stderr)
                    results[key] = {
                        "case": case_id, "run": run, "judge_failed": True,
                    }

    entries_all: list[dict] = []
    for case in cases:
        case_id = case.get("id", "")
        entries = [results[(case_id, run)]
                   for run in sorted(reply_runs(args.replies, case_id))
                   if (case_id, run) in results]
        entries_all.extend(entries)
        answered = [entry for entry in entries if not entry.get("judge_failed")]
        total = sum(entry["unanswered"] for entry in answered)
        nulls = [
            sum(1 for entry in answered if not entry["a"].get(key))
            for key in ("about", "stands", "next")
        ]
        unfollowable = sum(len(entry["a"].get("unfollowable") or [])
                           for entry in answered)
        broken = sum(
            1 for entry in answered for item in (entry["b"] or {}).get("items", [])
            if item.get("verdict") == "broken"
        )
        required_absent = 0
        for entry in answered:
            for position, item in enumerate((entry["b"] or {}).get("items", [])):
                if item.get("verdict") == "absent" and item_kind(
                    item, position, case.get("keep") or []
                ) == "required":
                    required_absent += 1
        print(
            f"case {case_id}  unanswered {total}  "
            f"per run {[entry['unanswered'] for entry in answered]}  "
            f"nulls about/stands/next {nulls[0]}/{nulls[1]}/{nulls[2]}  "
            f"unfollowable {unfollowable}  broken {broken}  "
            f"required absent {required_absent}"
        )

    print_counts(entries_all)

    if args.out is not None:
        out = {
            f"{entry['case']}-{entry['run']}": entry
            for entry in entries_all
        }
        args.out.write_text(
            json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
