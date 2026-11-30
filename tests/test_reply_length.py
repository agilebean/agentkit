"""The reply length (scripts/reply_length.py): the length line that goes in
before the reply.

The contract: one line per user message, six kinds (show, explain, short, form,
task, answer) chosen by what the message asks for, a plain answer's count
clamped to 1-6, a continuation read with the message before it, no line for a
slash command or the gate's own prompt, and the length never breaks a session.
The gate records the same line against the reply; that side is tested in
test_reply_gate.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reply_length.py"
_spec = importlib.util.spec_from_file_location("reply_length", SCRIPT)
assert _spec and _spec.loader
reply_length = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reply_length)

ABTEST = Path(__file__).resolve().parent / "fixtures" / "abtest"


def _question(name: str) -> str:
    return (ABTEST / name).read_text()


def _kind_and_words(text: str, before: str | None = None) -> tuple[str, int]:
    p = reply_length.plan(text, before)
    assert p, text
    return p[2], p[3]


def test_the_where_turn_shows_every_place() -> None:
    kind, words = _kind_and_words("wait where in the memory did you replace the words?")
    assert (kind, words) == ("show", 0)
    assert "No word limit" in reply_length.length("wait where in the memory did you replace the words?")


def test_a_table_before_and_after_is_shown() -> None:
    kind, _ = _kind_and_words("i need this more exact, in a table before and after. and what remains unchanged")
    assert kind == "show"


def test_show_the_whole_text_is_shown() -> None:
    kind, _ = _kind_and_words("the heading is too revealing so remove that word. "
                              "show the whole text to review, any other sections which could give away too much.")
    assert kind == "show"


def test_show_the_whole_text_after_a_complaint_is_shown() -> None:
    kind, _ = _kind_and_words("why do you ignore my instruction: show the whole text to review???")
    assert kind == "show"


def test_not_getting_the_treatment_gets_the_explanation() -> None:
    kind, words = _kind_and_words("forget the price, it's unimportant. i still don't get what they "
                                  "can do in the repair nor if it is necessary although the roof does not leak.")
    assert (kind, words) == ("explain", 250)


def test_didnt_show_any_is_a_question_not_a_request_to_show() -> None:
    kind, _ = _kind_and_words(_question("q_gum1.txt"))
    assert kind == "answer"


def test_the_gum_follow_up_that_ends_give_concise_answer_is_short() -> None:
    kind, words = _kind_and_words(_question("q_gum2.txt"))
    assert kind == "short"
    assert 40 <= words <= 150


def test_the_google_ads_question_is_a_plain_answer_of_one_hundred_words() -> None:
    kind, words = _kind_and_words(_question("q_ads.txt"))
    assert (kind, words) == ("answer", 100)
    line = reply_length.length(_question("q_ads.txt"))
    assert "~100 words as a guide" in line


def test_a_mention_of_a_stupid_short_answer_is_not_a_request_for_one() -> None:
    kind, _ = _kind_and_words("i said it before, now again: the reprompt for a short answer is stupid. you must "
                              "find a better mechanism to make deepseek or claude respond more concisely.")
    assert kind == "answer"


def test_a_request_to_explain_gets_the_explanation() -> None:
    kind, words = _kind_and_words("explain how the rules are read by deepseek now")
    assert (kind, words) == ("explain", 250)


def test_a_summary_gets_the_form_length() -> None:
    kind, words = _kind_and_words("summarize what you did")
    assert (kind, words) == ("form", 300)


def test_each_kind_line_asks_for_the_context_a_reader_needs() -> None:
    messages = {"answer": "is the locker available on tuesday",
                "explain": "explain how the pump keeps pressure",
                "short": "give me a short answer: is the pool open",
                "form": "compare the two routes"}
    for kind, message in messages.items():
        p = reply_length.plan(message)
        assert p and p[2] == kind
        assert "what it does" in p[0], kind
    answer = reply_length.plan(messages["answer"])[0]
    assert "deduction" in answer and "next" in answer


def test_a_record_gets_the_task_report() -> None:
    kind, words = _kind_and_words("record that the session was 28 min")
    assert (kind, words) == ("task", 60)


def test_each_ordinary_way_of_asking_to_see_gets_the_show_sentence() -> None:
    messages = [
        "let me review the sections of docs/packing_list.md that could give away too much",
        "paste the changed sections of the packing list here",
        "i want to read the whole packing list before you commit",
        "give me the full wording of the paragraph about the rain shell",
        "what exactly did you write in the packing list file?",
        "can i see it?",
        "print the new packing rule",
    ]
    for message in messages:
        line = reply_length.length(message)
        assert line and line.endswith(reply_length.SEE + "]"), message
        assert line.startswith("[reply_length,")


def test_the_show_line_has_no_show_sentence() -> None:
    line = reply_length.length("show the whole text to review, any other sections which could give away too much.")
    assert line and "No word limit" in line
    assert reply_length.SEE not in line


def test_length_words_still_reads_a_line_that_ends_with_the_show_sentence() -> None:
    line = reply_length.length("is the locker available on tuesday")
    assert line and reply_length.SEE in line
    assert reply_length.length_words(line) == 100


def test_a_continuation_is_read_with_the_message_before_it() -> None:
    ads = _question("q_ads.txt")
    assert reply_length.length("go on", before=ads) == reply_length.length(ads)


def test_a_slash_command_and_the_gates_own_prompt_get_no_line() -> None:
    assert reply_length.length("/date") is None
    assert reply_length.length("The reply gate (agentkit scripts/reply_gate.py, core 4) found these in the reply you just sent:") is None
    assert reply_length.length("") is None


def test_planing_and_listen_do_not_ask_for_a_form() -> None:
    for text in ("root planing", "listen"):
        p = reply_length.plan(text)
        assert p and p[2] == "answer" and p[3] == 100
        assert "it asks for a form" not in p[0]


def test_length_words_is_none_without_a_limit() -> None:
    assert reply_length.length_words(reply_length.length("wait where in the memory did you replace the words?")) is None
    assert reply_length.length_words("[reply_length, set by the harness from this message: At most 250 words.]") == 250
    assert reply_length.length_words(None) is None


def _run(args: list[str], stdin: str, log: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, REPLY_GATE_LOG=str(log))
    return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, env=env,
                          capture_output=True, text=True, timeout=20)


def test_the_text_cli_prints_the_bare_line_and_logs_the_call(tmp_path) -> None:
    log = tmp_path / "log.jsonl"
    out = _run(["--text"], _question("q_ads.txt"), log)
    assert out.returncode == 0 and out.stdout.startswith("[reply_length,")
    record = json.loads(log.read_text().splitlines()[-1])
    assert record["source"] == "length" and record["asks"] == 1 and record["kind"] == "answer"


def test_the_claude_hook_prints_additional_context(tmp_path) -> None:
    out = _run(["--claude-prompt"], json.dumps({"prompt": _question("q_ads.txt")}), tmp_path / "log.jsonl")
    assert out.returncode == 0
    payload = json.loads(out.stdout)["hookSpecificOutput"]
    assert payload["hookEventName"] == "UserPromptSubmit"
    assert payload["additionalContext"].startswith("[reply_length,")


def test_a_bad_hook_payload_fails_open(tmp_path) -> None:
    out = _run(["--claude-prompt"], "not json", tmp_path / "log.jsonl")
    assert (out.returncode, out.stdout) == (0, "")
    assert not (tmp_path / "log.jsonl").exists()
