"""The replay check (scripts/replay_check.py): a saved follow-up replayed, its names counted.

No test here calls opencode. The reply is replaced by `run_reply` of the test's
own making, and the one test that reads the JSON-lines output stands in for the
`subprocess.run` call, so the contract is the prompt, the parsing, the gloss
rule, the summary line, the saved files and the exit code.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "replay_check.py"
_spec = importlib.util.spec_from_file_location("replay_check", SCRIPT_PATH)
assert _spec and _spec.loader
replay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(replay)


def case(**overrides):
    base = {
        "id": "jongno",
        "agent": "socrates",
        "context": "The district office letter is about the parking permit.",
        "followup": "What did Jongno-gu say about it?",
        "names": [{"name": "Jongno-gu", "gloss_words": ["district office"]}],
    }
    base.update(overrides)
    return base


def write_cases(path: Path, *cases: dict) -> Path:
    path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in cases),
        encoding="utf-8",
    )
    return path


def replies_with(monkeypatch, *replies: str) -> list[str]:
    """Replace the model call; the last reply repeats when the runs outnumber it."""
    prompts: list[str] = []
    queue = list(replies)

    def fake(prompt: str, agent: str, model: str, cwd: str) -> str:
        prompts.append(prompt)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(replay, "run_reply", fake)
    return prompts


def run_cli(monkeypatch, tmp_path: Path, *cases: dict, extra: list[str] | None = None) -> int:
    path = write_cases(tmp_path / "cases.jsonl", *cases)
    return replay.main([str(path), *(extra or [])])


def test_the_prompt_holds_the_context_then_the_followup() -> None:
    prompt = replay.build_prompt(case())
    assert prompt == (
        "Chaehan wrote earlier today:\n"
        "The district office letter is about the parking permit.\n\n"
        "Chaehan now writes, hours later:\n"
        "What did Jongno-gu say about it?\n\n"
        "Reply to Chaehan's new message. Call no tools; answer from this context."
    )


def test_run_reply_joins_text_parts_and_skips_lines_that_are_not_json(monkeypatch) -> None:
    stdout = "\n".join([
        '{"type":"step-start","part":{"type":"step-start"}}',
        '{"type":"text","part":{"type":"text","text":"The "}}',
        "this line is not JSON",
        '{"type":"text","part":{"type":"text","text":"district office agreed."}}',
    ])
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(list(command))
        assert kwargs["cwd"] == "/tmp/socrates"
        assert kwargs["stdin"] == subprocess.DEVNULL
        return SimpleNamespace(stdout=stdout, stderr="", returncode=0)

    monkeypatch.setattr(replay.subprocess, "run", fake_run)

    reply = replay.run_reply("a prompt", "socrates", "some/model#max", "/tmp/socrates")

    assert reply == "The district office agreed."
    command = calls[0]
    assert command[:5] == ["opencode", "run", "--standalone", "--auto", "--agent"]
    assert command[5] == "socrates"
    assert command[6:8] == ["-m", "some/model#max"]
    assert command[8:10] == ["--format", "json"]
    assert command[10] == "a prompt"


def test_run_reply_gives_the_child_its_cwd_as_pwd(monkeypatch) -> None:
    seen: dict = {}

    def fake_run(command, **kwargs):
        seen["cwd"] = kwargs["cwd"]
        seen["env"] = kwargs["env"]
        return SimpleNamespace(
            stdout='{"type":"text","part":{"type":"text","text":"ok"}}',
            stderr="",
            returncode=0,
        )

    monkeypatch.setattr(replay.subprocess, "run", fake_run)

    replay.run_reply("a prompt", "socrates", "some/model#max", "/tmp/socrates")

    assert seen["env"]["PWD"] == seen["cwd"] == "/tmp/socrates"


def test_a_name_is_glossed_by_a_parenthesis_after_it() -> None:
    assert replay.is_glossed("Jongno-gu (the district office) wrote back.", "Jongno-gu", [])


def test_a_parenthesis_beyond_the_window_does_not_gloss() -> None:
    reply = "Jongno-gu wrote back " + "x" * 141 + " (the district office)."
    assert not replay.is_glossed(reply, "Jongno-gu", [])


def test_a_name_is_glossed_by_a_gloss_word_in_its_own_sentence() -> None:
    reply = "The Jongno-gu District Office wrote back today."
    assert replay.is_glossed(reply, "Jongno-gu", ["district office"])


def test_a_gloss_word_in_another_sentence_does_not_gloss() -> None:
    reply = "Jongno-gu wrote back. The district office was slow."
    assert not replay.is_glossed(reply, "Jongno-gu", ["district office"])


def test_a_bare_name_is_counted_as_an_appearance_and_not_glossed() -> None:
    states = replay.read_case(case(), "Jongno-gu wrote back today.")
    assert states == {"Jongno-gu": "bare"}


def test_an_absent_name_counts_on_neither_side() -> None:
    states = replay.read_case(case(), "The district office wrote back today.")
    assert states == {"Jongno-gu": "absent"}


def test_the_summary_line_counts_glossed_appearances(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setattr(replay, "run_reply", lambda *args: "Jongno-gu (the office) agreed.")
    two = case(
        names=[
            {"name": "Jongno-gu", "gloss_words": ["district office"]},
            {"name": "Hannam-dong", "gloss_words": ["neighbourhood"]},
        ]
    )

    exit_code = run_cli(monkeypatch, tmp_path, two, extra=["--runs", "2"])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "name" in out and "glossed" in out and "appeared" in out
    assert "Jongno-gu" in out
    assert "glossed 2 of 2 appearances" in out


def test_an_appearance_in_one_run_of_two_is_counted_once(monkeypatch, tmp_path, capsys) -> None:
    replies_with(monkeypatch, "Jongno-gu wrote back.", "Nothing to report.")

    run_cli(monkeypatch, tmp_path, case(), extra=["--runs", "2"])

    assert "glossed 0 of 1 appearances" in capsys.readouterr().out


def test_save_writes_one_file_per_case_and_run(monkeypatch, tmp_path) -> None:
    replies_with(monkeypatch, "Jongno-gu first.", "Jongno-gu second.")
    saved = tmp_path / "replies"

    exit_code = run_cli(
        monkeypatch, tmp_path, case(id="jongno"), extra=["--runs", "2", "--save", str(saved)]
    )

    assert exit_code == 0
    assert (saved / "jongno-1.md").read_text(encoding="utf-8") == "Jongno-gu first."
    assert (saved / "jongno-2.md").read_text(encoding="utf-8") == "Jongno-gu second."


def test_exit_2_when_every_run_of_every_case_fails(monkeypatch, tmp_path, capsys) -> None:
    def always_fails(*args) -> str:
        raise RuntimeError("opencode is not installed")

    monkeypatch.setattr(replay, "run_reply", always_fails)

    exit_code = run_cli(monkeypatch, tmp_path, case(), case(id="second"), extra=["--runs", "2"])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "opencode is not installed" in captured.err


def test_a_case_that_answers_keeps_the_exit_code_at_0_when_another_fails(
    monkeypatch, tmp_path
) -> None:
    calls = {"count": 0}

    def sometimes_fails(*args) -> str:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("one bad run")
        return "Jongno-gu (the office) agreed."

    monkeypatch.setattr(replay, "run_reply", sometimes_fails)

    assert run_cli(monkeypatch, tmp_path, case(), extra=["--runs", "2"]) == 0


def test_a_foreign_term_inside_parentheses_is_glossed() -> None:
    assert replay.foreign_terms("counseling (상담) comes first") == (0, 1)


def test_a_foreign_term_before_its_english_is_outside_parentheses() -> None:
    assert replay.foreign_terms("상담 (counseling) comes first") == (1, 0)


def test_a_space_keeps_one_foreign_term_together() -> None:
    assert replay.foreign_terms("결혼 중개업 and 피해구제") == (2, 0)


def test_a_line_the_reader_must_say_aloud_is_skipped() -> None:
    assert replay.foreign_terms("> 저는 선우입니다\nplain English") == (0, 0)


def test_fullwidth_parentheses_count_as_parentheses() -> None:
    assert replay.foreign_terms("（상담）") == (0, 1)


def test_a_numbered_list_marker_does_not_close_a_parenthesis() -> None:
    assert replay.foreign_terms("1) Counseling (상담) comes first.") == (0, 1)


def test_a_list_marker_does_not_push_a_later_term_outside() -> None:
    assert replay.foreign_terms("1) first\n2) 상담 (counseling)") == (1, 0)


def test_the_foreign_line_counts_outside_and_total_terms(capsys) -> None:
    replies = [
        "상담 and 결혼 중개업 and 피해구제",
        "counseling (상담)",
    ]

    replay.print_case(case(names=[]), replies)

    out = capsys.readouterr().out
    assert out.rstrip().endswith("foreign terms outside parentheses 3 of 4")


def test_no_foreign_line_when_the_replies_hold_no_foreign_script(capsys) -> None:
    replay.print_case(case(), ["Jongno-gu (the district office) wrote back."])

    assert "foreign terms" not in capsys.readouterr().out


def history_case(**overrides):
    base = {
        "id": "history",
        "agent": "socrates",
        "followup": "And now?",
        "history": [
            {"role": "user", "text": "First message."},
            {"role": "assistant", "text": "First answer."},
        ],
        "names": [],
    }
    base.update(overrides)
    return base


def test_parse_model_splits_provider_model_and_variant() -> None:
    assert replay.parse_model("deepseek/deepseek-flash#max") == (
        "deepseek", "deepseek-flash", "max"
    )
    assert replay.parse_model("anthropic/claude-x") == ("anthropic", "claude-x", "")


def test_session_export_carries_history_as_messages() -> None:
    exported = replay.session_export(
        history_case(history=[
            {"role": "user", "text": "The first question."},
            {"role": "assistant", "text": "The first answer."},
        ]),
        "/tmp/replay",
        "deepseek/deepseek-flash#max",
        1000,
    )

    messages = exported["messages"]
    assert len(messages) == 2
    assert [message["type"] for message in messages] == ["user", "assistant"]
    assert messages[1]["content"][0]["text"] == "The first answer."
    assert exported["info"]["location"]["directory"] == "/tmp/replay"
    assert messages[0]["time"]["created"] == 1000
    assert messages[1]["time"]["created"] - messages[0]["time"]["created"] == 1000
    assert exported["info"]["model"] == {
        "id": "deepseek-flash", "providerID": "deepseek", "variant": "max"
    }


def test_run_history_reply_imports_then_forks_with_the_followup(monkeypatch, tmp_path) -> None:
    data_dir = tmp_path / "data"
    calls: list[dict] = []
    imported: dict = {}

    def fake_run(command, **kwargs):
        calls.append({"command": list(command), "env": kwargs["env"], "cwd": kwargs["cwd"]})
        if command[1] == "session":
            imported.update(json.loads(Path(command[-1]).read_text(encoding="utf-8")))
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(
            stdout='{"type":"text","part":{"type":"text","text":"The answer."}}',
            stderr="",
            returncode=0,
        )

    monkeypatch.setattr(replay.subprocess, "run", fake_run)

    reply = replay.run_history_reply(
        history_case(), "deepseek/deepseek-flash#max", str(tmp_path), data_dir, None, False
    )

    assert reply == "The answer."
    assert len(calls) == 2
    assert calls[0]["command"][:5] == [
        "opencode", "session", "import", "--standalone", "--directory"
    ]
    second = calls[1]["command"]
    assert second[second.index("--session") + 1] == imported["info"]["id"]
    assert "--fork" in second
    assert second[-1] == "And now?"
    for call in calls:
        assert call["env"]["XDG_DATA_HOME"] == str(data_dir)
        assert call["env"]["XDG_STATE_HOME"] == str(data_dir / "state")


def test_run_history_reply_rollout_sends_user_turns_then_the_followup(monkeypatch, tmp_path) -> None:
    case_with_turns = history_case(history=[
        {"role": "user", "text": "first user turn"},
        {"role": "user", "text": "second user turn"},
        {"role": "assistant", "text": "an assistant turn that is never sent"},
    ])
    commands: list[list[str]] = []
    outputs = iter(["one", "two", "three"])

    def fake_run(command, **kwargs):
        commands.append(list(command))
        return SimpleNamespace(
            stdout=json.dumps({
                "type": "text", "part": {"type": "text", "text": next(outputs)}
            }),
            stderr="",
            returncode=0,
        )

    monkeypatch.setattr(replay.subprocess, "run", fake_run)

    reply = replay.run_history_reply(
        case_with_turns, "some/model", str(tmp_path), None, None, True
    )

    assert reply == "three"
    assert len(commands) == 3
    assert all("--fork" not in command for command in commands)
    assert [command[-1] for command in commands] == [
        "first user turn", "second user turn", "And now?"
    ]


def test_only_runs_the_named_case(monkeypatch, tmp_path, capsys) -> None:
    prompts = replies_with(monkeypatch, "Jongno-gu wrote back.")

    run_cli(
        monkeypatch,
        tmp_path,
        case(id="first"),
        case(id="second", followup="What about the other letter?"),
        extra=["--runs", "1", "--only", "second"],
    )

    out = capsys.readouterr().out
    assert len(prompts) == 1
    assert "case second" in out
    assert "case first" not in out




def test_a_model_billed_per_call_stops_the_batch_before_any_reply(monkeypatch, tmp_path) -> None:
    prompts = replies_with(monkeypatch, "never sent")
    with pytest.raises(SystemExit, match="bills per call"):
        run_cli(monkeypatch, tmp_path, case(), extra=["--model", "deepseek/deepseek-flash#max"])
    assert prompts == []


def test_a_batch_past_twenty_replies_stops_before_any_reply(monkeypatch, tmp_path) -> None:
    prompts = replies_with(monkeypatch, "never sent")
    with pytest.raises(SystemExit, match="cap is 20"):
        run_cli(monkeypatch, tmp_path, case(), extra=["--runs", "21"])
    assert prompts == []
