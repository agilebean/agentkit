"""The reply length (scripts/reply_length.py): the length line that goes in
before the reply.

The contract: one line per user message, three kinds (short, normal, form),
the ask count clamped to 1-6, a continuation read with the message before it,
no line for a slash command or the gate's own prompt, and the length never
breaks a session. The gate records the same line against the reply; that side
is tested in test_reply_gate.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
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


def _asks(line: str) -> int:
    return int(re.search(r"it asks (\d+) things?", line).group(1))


def _words(line: str) -> int:
    return int(re.search(r"at most (\d+) words", line).group(1))


def test_the_google_ads_question_asks_one_thing_and_gets_fifty_words() -> None:
    line = reply_length.length(_question("q_ads.txt"))
    assert line.startswith("[reply_length,")
    assert _asks(line) == 1 and _words(line) == 50
    assert "Answer each in at most two sentences" in line
    assert "No headings, no lists, no closing offer." in line


def test_the_gum_question_asks_three_things_and_gets_a_hundred_twenty() -> None:
    line = reply_length.length(_question("q_gum1.txt"))
    assert _asks(line) == 3 and _words(line) == 120
    assert "Answer each in at most two sentences" in line


def test_the_concise_follow_up_is_short_with_four_or_five_asks() -> None:
    line = reply_length.length(_question("q_gum2.txt"))
    assert _asks(line) in (4, 5)
    assert "asks for a short answer" in line
    assert "Answer each in one sentence" in line


def test_a_request_to_explain_gets_the_form_length() -> None:
    line = reply_length.length("explain how the rules are read by deepseek now")
    assert _words(line) == 300
    assert "Open with the answer in one sentence" in line
    assert "No closing offer.]" in line and "No headings" not in line


def test_a_continuation_is_read_with_the_message_before_it() -> None:
    ads = _question("q_ads.txt")
    assert reply_length.length("go on", before=ads) == reply_length.length(ads)


def test_a_slash_command_and_the_gates_own_prompt_get_no_line() -> None:
    assert reply_length.length("/date") is None
    assert reply_length.length("The reply gate (agentkit scripts/reply_gate.py, core 4) found these in the reply you just sent:") is None
    assert reply_length.length("") is None


def test_planing_and_listen_do_not_ask_for_a_form() -> None:
    for text in ("root planing", "listen"):
        line = reply_length.length(text)
        assert line and "Answer each in at most two sentences" in line
        assert "Open with the answer" not in line


def _run(args: list[str], stdin: str, log: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, REPLY_GATE_LOG=str(log))
    return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, env=env,
                          capture_output=True, text=True, timeout=20)


def test_the_text_cli_prints_the_bare_line_and_logs_the_call(tmp_path) -> None:
    log = tmp_path / "log.jsonl"
    out = _run(["--text"], _question("q_ads.txt"), log)
    assert out.returncode == 0 and out.stdout.startswith("[reply_length,")
    record = json.loads(log.read_text().splitlines()[-1])
    assert record["source"] == "length" and record["asks"] == 1 and record["kind"] == "normal"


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
