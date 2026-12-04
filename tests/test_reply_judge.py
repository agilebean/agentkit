"""The reply judge (scripts/reply_judge.py): saved replies graded by a fixed rubric.

No test here calls opencode. Every `subprocess.run` is replaced, so the contract
is the two messages, the tool-less config, the retry and judge_failed rule, the
count and the comparison.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "reply_judge.py"
_spec = importlib.util.spec_from_file_location("reply_judge", SCRIPT_PATH)
assert _spec and _spec.loader
judge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(judge)

VALID_A = '{"about": "x", "stands": "y", "next": "z", "unfollowable": []}'


def judge_case(**overrides):
    base = {
        "id": "jongno",
        "agent": "socrates",
        "history": [
            {"role": "user", "text": "First user message."},
            {"role": "assistant", "text": "An assistant turn."},
            {"role": "user", "text": "Second user message."},
            {"role": "assistant", "text": "Another assistant turn."},
        ],
        "followup": "What now?",
        "keep": [],
        "names": [],
    }
    base.update(overrides)
    return base


def write_reply(directory: Path, case_id: str, run: int, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{case_id}-{run}.md"
    path.write_text(text, encoding="utf-8")
    return path


def write_cases(path: Path, *cases: dict) -> Path:
    path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in cases),
        encoding="utf-8",
    )
    return path


def fake_output(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        stdout=json.dumps({"type": "text", "part": {"type": "text", "text": text}}),
        stderr="",
        returncode=0,
    )


def test_unanswered_counts_missing_answers_bare_terms_and_items() -> None:
    verdict = {
        "about": "x",
        "stands": None,
        "next": "",
        "unfollowable": ["KCA", "Jongno-gu"],
        "items": [
            {"n": 1, "verdict": "broken"},
            {"n": 2, "verdict": "absent"},
            {"n": 3, "verdict": "absent"},
        ],
    }
    keep = [
        {"kind": "dropped", "point": "one"},
        {"kind": "required", "point": "two"},
        {"kind": "fact", "point": "three"},
    ]

    assert judge.unanswered(verdict, keep) == 6


def test_call_a_holds_the_reply_between_markers_and_keeps_braces(monkeypatch, tmp_path) -> None:
    captured: list[list[str]] = []
    reply = 'A reply with {braces} and a {"json": "shape"} inside.'

    def fake_run(command, **kwargs):
        captured.append(list(command))
        return fake_output(VALID_A)

    monkeypatch.setattr(judge.subprocess, "run", fake_run)
    replies = tmp_path / "replies"
    write_reply(replies, "one", 1, reply)
    cases = write_cases(
        tmp_path / "cases.jsonl",
        {"id": "one", "agent": "socrates", "followup": "Q?", "keep": []},
    )

    judge.main([str(cases), "--replies", str(replies)])

    message = captured[0][-1]
    assert f"===== REPLY START =====\n{reply}\n===== REPLY END =====" in message


def test_call_b_numbers_user_messages_and_never_shows_an_assistant_turn() -> None:
    case = judge_case(keep=[{"kind": "dropped", "point": "no night trains"}])

    message = judge.judge_message_b(case, "The reply.")

    assert "[1] First user message." in message
    assert "[2] Second user message." in message
    assert "[3] What now?" in message
    assert "An assistant turn." not in message
    assert "Another assistant turn." not in message
    assert "1. (dropped) no night trains" in message


def test_an_answer_that_stays_unparseable_is_judge_failed_and_uncounted(
    monkeypatch, tmp_path, capsys
) -> None:
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(list(command))
        return fake_output("this is not JSON")

    monkeypatch.setattr(judge.subprocess, "run", fake_run)
    replies = tmp_path / "replies"
    write_reply(replies, "one", 1, "A reply.")
    cases = write_cases(
        tmp_path / "cases.jsonl",
        {"id": "one", "agent": "socrates", "followup": "Q?", "keep": []},
    )
    out_path = tmp_path / "out.json"

    judge.main([str(cases), "--replies", str(replies), "--out", str(out_path)])

    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved["one-1"] == {"case": "one", "run": 1, "judge_failed": True}
    assert len(calls) == 2
    assert "unanswered 0" in capsys.readouterr().out


def test_an_answer_that_parses_on_the_second_call_is_counted(monkeypatch, tmp_path) -> None:
    answers = iter(["not JSON", '{"about":"x","stands":"y","next":"z",'
                               '"unfollowable":["KCA"]}'])

    def fake_run(command, **kwargs):
        return fake_output(next(answers))

    monkeypatch.setattr(judge.subprocess, "run", fake_run)
    replies = tmp_path / "replies"
    write_reply(replies, "one", 1, "A reply.")
    cases = write_cases(
        tmp_path / "cases.jsonl",
        {"id": "one", "agent": "socrates", "followup": "Q?", "keep": []},
    )
    out_path = tmp_path / "out.json"

    judge.main([str(cases), "--replies", str(replies), "--out", str(out_path)])

    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved["one-1"]["unanswered"] == 1
    assert "judge_failed" not in saved["one-1"]


def test_the_judge_call_gets_a_temporary_config_with_the_agent(monkeypatch, tmp_path) -> None:
    seen: dict = {}

    def fake_run(command, **kwargs):
        config = Path(kwargs["env"]["OPENCODE_CONFIG_DIR"])
        seen["cwd"] = kwargs["cwd"]
        seen["env"] = kwargs["env"]
        seen["agent"] = (config / "agents" / "replay-judge.md").read_text(encoding="utf-8")
        return fake_output(VALID_A)

    monkeypatch.setattr(judge.subprocess, "run", fake_run)
    replies = tmp_path / "replies"
    write_reply(replies, "one", 1, "A reply.")
    cases = write_cases(
        tmp_path / "cases.jsonl",
        {"id": "one", "agent": "socrates", "followup": "Q?", "keep": []},
    )

    judge.main([str(cases), "--replies", str(replies)])

    assert seen["env"]["PWD"] == seen["cwd"]
    assert seen["cwd"] != seen["env"]["OPENCODE_CONFIG_DIR"]
    assert seen["agent"].startswith("---")
    assert '"*": deny' in seen["agent"]
    assert seen["env"]["OPENCODE_DISABLE_CLAUDE_CODE"] == "1"


def comparison_files(tmp_path: Path, base_runs: dict, variant_runs: dict) -> tuple[Path, Path]:
    def write(path: Path, runs: dict) -> Path:
        data = {}
        for case_id, values in runs.items():
            for run, unanswered in values.items():
                data[f"{case_id}-{run}"] = {
                    "case": case_id,
                    "run": run,
                    "a": {},
                    "b": None,
                    "unanswered": unanswered,
                }
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    return write(tmp_path / "base.json", base_runs), write(tmp_path / "variant.json", variant_runs)


def test_compare_keeps_a_variant_that_falls_on_three_runs_and_worsens_no_case(
    tmp_path, capsys
) -> None:
    base_runs = {
        "a": {1: 5, 2: 5, 3: 5, 4: 5, 5: 5},
        "b": {1: 5, 2: 5, 3: 5, 4: 5, 5: 5},
    }
    variant_runs = {
        "a": {1: 3, 2: 3, 3: 3, 4: 5, 5: 5},
        "b": {1: 3, 2: 3, 3: 3, 4: 5, 5: 5},
    }
    base, variant = comparison_files(tmp_path, base_runs, variant_runs)

    judge.main(["--compare", str(base), str(variant)])

    out = capsys.readouterr().out
    assert "falls on 3 of 5 runs; cases worse: none; keep: yes" in out


def test_compare_rejects_a_variant_that_worsens_one_case(tmp_path, capsys) -> None:
    base_runs = {
        "a": {1: 5, 2: 5, 3: 5, 4: 5, 5: 5},
        "b": {1: 5, 2: 5, 3: 5, 4: 5, 5: 5},
    }
    variant_runs = {
        "a": {1: 3, 2: 3, 3: 3, 4: 5, 5: 5},
        "b": {1: 3, 2: 3, 3: 3, 4: 12, 5: 5},
    }
    base, variant = comparison_files(tmp_path, base_runs, variant_runs)

    judge.main(["--compare", str(base), str(variant)])

    out = capsys.readouterr().out
    assert "falls on 3 of 5 runs; cases worse: b; keep: no" in out


def test_the_judge_defaults_to_flash_on_the_opencode_go_subscription() -> None:
    assert judge.DEFAULT_MODEL == "opencode-go/deepseek-v4.1-flash#high"


def test_a_judge_model_billed_per_call_stops_before_any_call(monkeypatch, tmp_path) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(judge.subprocess, "run", lambda command, **kw: calls.append(command))
    replies = tmp_path / "replies"
    write_reply(replies, "one", 1, "A reply.")
    cases = write_cases(
        tmp_path / "cases.jsonl",
        {"id": "one", "agent": "socrates", "followup": "Q?", "keep": []},
    )
    with pytest.raises(SystemExit, match="bills per call"):
        judge.main([str(cases), "--replies", str(replies), "--model", "deepseek/deepseek-v4-pro#high"])
    assert calls == []
