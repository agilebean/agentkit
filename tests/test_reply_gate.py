"""The reply gate (scripts/reply_gate.py): core 4's check, run by the harness.

The contract, the same for both harnesses: the reply is the assistant's text
after the turn's last tool call; a subagent's reply is left alone; a flag sends
the reply back once and a second pass never goes back; one opencode reply is
gated once however many plugin instances see its turn end; a warn blocks only in
strict mode; code fences and quotes are not read; an error lets the reply go.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import time
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "reply_gate.py"
_spec = importlib.util.spec_from_file_location("reply_gate", SCRIPT_PATH)
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

BAD = "- **No gate on chat replies.** So the shape is: two sessions."
GOOD = "The clinic opens at 9 on Monday. You still need the referral."


def _transcript(tmp_path, final_text: str, prompt: str = "Is another session due?") -> Path:
    rows = [
        {"type": "user", "message": {"role": "user", "content": prompt}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Checking."}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
        {"type": "attachment"},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": final_text}]}},
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "content": [{"type": "text", "text": "You a. You b. You c."}]}},
    ]
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return p


def _run_stop(monkeypatch, capsys, tmp_path, payload: dict) -> str:
    monkeypatch.setattr(gate, "LOG", tmp_path / "log.jsonl")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert gate.main(["--claude-stop"]) == 0
    return capsys.readouterr().out


def test_the_reply_is_the_text_after_the_last_tool_call(tmp_path) -> None:
    assert gate.reply_from_transcript(str(_transcript(tmp_path, GOOD))) == GOOD


def test_a_flagged_reply_is_sent_back_with_its_lines(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, BAD)
    out = _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t), "stop_hook_active": False})
    decision = json.loads(out)
    assert decision["decision"] == "block"
    assert "bold lead-in" in decision["reason"] and "colon frame" in decision["reason"]
    assert "No gate on chat replies" in decision["reason"]
    logged = json.loads((tmp_path / "log.jsonl").read_text().splitlines()[-1])
    assert logged["blocked"] is True and logged["flags"] >= 2


def test_the_second_pass_is_never_blocked(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, BAD)
    assert _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t), "stop_hook_active": True}) == ""


def test_a_clean_reply_passes(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, GOOD)
    assert _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t)}) == ""


def test_the_hooks_own_last_message_wins(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, GOOD)
    out = _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t), "last_assistant_message": BAD})
    assert json.loads(out)["decision"] == "block"


def test_an_error_lets_the_reply_go(monkeypatch, capsys, tmp_path) -> None:
    out = _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(tmp_path / "missing.jsonl")})
    assert out == ""
    assert "error" in json.loads((tmp_path / "log.jsonl").read_text().splitlines()[-1])


def test_a_warn_blocks_only_in_strict_mode(tmp_path) -> None:
    p = tmp_path / "r.md"
    p.write_text("Book the clinic. Bring the referral. Keep the receipt.\n")
    assert gate.main([str(p)]) == 0
    assert gate.main(["--strict", str(p)]) == 2


def test_fences_and_quotes_are_not_read(tmp_path) -> None:
    p = tmp_path / "r.md"
    p.write_text("The command is below.\n\n```\nflag — in order to leverage\n```\n\n> In order to leverage it\n")
    assert gate.main([str(p)]) == 0


def _said(mid, text):
    return {"id": mid, "type": "assistant", "content": [{"type": "text", "text": text}]}


def _tool(mid):
    return {"id": mid, "type": "assistant", "content": [{"type": "tool"}]}


def _user(mid, text, metadata=None):
    return {"id": mid, "type": "user", "text": text, "metadata": metadata or {}}


def _run_opencode(monkeypatch, capsys, tmp_path, messages, parent=None) -> tuple[int, str, list]:
    monkeypatch.setattr(gate, "LOG", tmp_path / "log.jsonl")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session": "ses_1", "parent": parent, "messages": messages})))
    code = gate.main(["--opencode"])
    log = tmp_path / "log.jsonl"
    records = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return code, capsys.readouterr().out, records


def test_the_opencode_reply_is_the_text_after_the_last_tool_call() -> None:
    messages = [_user("u1", "Is it due?"), _said("a1", "Checking."), _tool("a2"), _said("a3", GOOD), {"id": "idle", "type": "idle"}]
    assert gate.reply_from_opencode(messages) == ("a3", GOOD, False)


def test_the_answer_to_the_marked_prompt_is_the_second_pass() -> None:
    messages = [_user("u2", "The reply gate ...", {gate.MARK: {"for": "a3"}}), _tool("a4"), _said("a5", BAD)]
    assert gate.reply_from_opencode(messages)[2] is True


def test_an_opencode_reply_goes_back_once_with_its_mark(monkeypatch, capsys, tmp_path) -> None:
    messages = [_user("u1", "Is it due?"), _said("a1", BAD)]
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, messages)
    assert code == 2
    back = json.loads(out)
    assert "bold lead-in" in back["text"] and back["metadata"] == {gate.MARK: {"for": "a1"}}
    assert records[-1]["harness"] == "opencode" and records[-1]["message"] == "a1" and records[-1]["blocked"] is True
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, messages)
    assert (code, out, len(records)) == (0, "", 1)


def test_the_opencode_rewrite_is_logged_and_never_sent_back(monkeypatch, capsys, tmp_path) -> None:
    messages = [_user("u1", "Is it due?"), _said("a1", BAD), _user("u2", "The reply gate ...", {gate.MARK: {"for": "a1"}}), _said("a2", BAD)]
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, messages)
    assert (code, out) == (0, "")
    assert records[-1]["second_pass"] is True and records[-1]["blocked"] is False and records[-1]["flags"] >= 2


def test_a_subagent_and_a_turn_without_text_are_left_alone(monkeypatch, capsys, tmp_path) -> None:
    assert _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", "x"), _said("a1", BAD)], parent="ses_0") == (0, "", [])
    assert _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", "x"), _tool("a1")]) == (0, "", [])


def test_a_claim_older_than_30_days_is_pruned(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(gate, "LOG", tmp_path / "log.jsonl")
    claims = tmp_path / "claims"
    claims.mkdir()
    (claims / "old").touch()
    (claims / "new").touch()
    old = time.time() - 31 * 86400
    os.utime(claims / "old", (old, old))
    gate.prune_claims()
    assert [f.name for f in claims.iterdir()] == ["new"]


def test_an_opencode_error_exits_1_and_is_logged(monkeypatch, capsys, tmp_path) -> None:
    monkeypatch.setattr(gate, "LOG", tmp_path / "log.jsonl")
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert gate.main(["--opencode"]) == 1
    assert "error" in json.loads((tmp_path / "log.jsonl").read_text().splitlines()[-1])


def test_a_hand_run_on_a_draft_is_not_logged(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(gate, "LOG", tmp_path / "log.jsonl")
    p = tmp_path / "r.md"
    p.write_text(BAD + "\n")
    assert gate.main([str(p)]) == 2
    assert not (tmp_path / "log.jsonl").exists()


# Length is recorded against the length line and never sends a reply back
# (2026-11-29): the length goes in before the reply, so the gate only logs
# whether the reply kept it.
LONG = " ".join(["Keep Maximize Conversions for the last two days of the campaign."] * 14)
ONE_THING = "is it risky to switch bids with 2 days left"


def test_a_long_reply_is_recorded_against_its_length_and_not_sent_back(monkeypatch, capsys, tmp_path) -> None:
    assert len(ONE_THING.split()) == 10
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", ONE_THING), _said("a1", LONG)])
    assert (code, out) == (0, "")
    assert records[-1]["length_words"] == 100 and records[-1]["over_length"] is True
    assert records[-1]["blocked"] is False


def test_the_length_names_the_kind_of_each_message(monkeypatch, capsys, tmp_path) -> None:
    for i, (ask, words) in enumerate([("explain why the learning period resets", 250),
                                      ("list all rooms near the pool", None),
                                      (" ".join(["word"] * (gate.PROMPT_MAX_WORDS + 1)), 100)]):
        code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user(f"u{i}", ask), _said(f"a{i}", LONG)])
        assert (code, out) == (0, "") and records[-1]["length_words"] == words
        assert records[-1]["over_length"] is (words is not None and len(LONG.split()) > words)


def test_a_short_reply_and_the_second_pass_stay_within_length(monkeypatch, capsys, tmp_path) -> None:
    ask = "give me a short answer, is it safe"
    code, _out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", ask), _said("a1", GOOD)])
    assert code == 0 and records[-1]["over_length"] is False
    marked = [_user("u1", ask), _said("a1", LONG), _user("u2", "The reply gate ...", {gate.MARK: {"for": "a1"}}), _said("a2", LONG)]
    code, _out, records = _run_opencode(monkeypatch, capsys, tmp_path, marked)
    assert code == 0 and records[-1]["second_pass"] is True and records[-1]["over_length"] is True


def test_the_claude_code_prompt_is_the_last_typed_message(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, LONG, "keep it short: is it safe?")
    assert gate.prompt_from_transcript(str(t)) == "keep it short: is it safe?"
    assert _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t)}) == ""
    logged = json.loads((tmp_path / "log.jsonl").read_text().splitlines()[-1])
    assert logged["length_words"] == 40 and logged["over_length"] is True and logged["blocked"] is False


def test_a_bare_go_on_inherits_the_request_it_continues(monkeypatch, capsys, tmp_path) -> None:
    # "go on" after "find more 33m2 links ... at least 10 locations" is that list request (2026-11-27)
    asked = [_user("u1", "find more 33m2 links with current prices per week, at least 10 locations"),
             _said("a1", "Timed out."), _user("u2", "go on"), _said("a2", LONG)]
    assert _run_opencode(monkeypatch, capsys, tmp_path, asked)[:2] == (0, "")
    offered = [_user("v1", "keep it short: is it safe?"), _said("b1", GOOD), _user("v2", "go on"), _said("b2", LONG)]
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, offered)
    assert (code, out) == (0, "") and records[-1]["length_words"] == 40
    assert records[-1]["over_length"] is True


# A message that asks for a short answer sets the length (failure 270).
GUM = ("as i already had the first fitting they seem to suggest 2 more sessions. your prices are off, i paid "
       "100 for the fitting. the question is how they found out that i need 2 and if they can do "
       "something i cannot do at home. i can rinse with salt water, is that the same as the "
       "spray. i have an electric trimmer. but is that for removing the edge "
       "and is that the cause for 2.\ngive concise answer")


def test_a_concise_request_sets_the_length_whatever_the_word_count(monkeypatch, capsys, tmp_path) -> None:
    reply = " ".join(["The scaling costs 100000 won each visit."] * 38)
    assert len(reply.split()) == 266 and len(GUM.split()) > gate.PROMPT_MAX_WORDS
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", GUM), _said("a1", reply)])
    assert (code, out) == (0, "")
    assert records[-1]["length_words"] == 120 and records[-1]["over_length"] is True
    assert records[-1]["blocked"] is False


def test_a_request_for_a_short_answer_is_recorded_over_length(monkeypatch, capsys, tmp_path) -> None:
    reply = " ".join(["Check the referral before Monday."] * 40)
    assert len(reply.split()) == 200
    asks = ["give concise answer", "no this is too verbose. just 1-2 sentences!"]
    for i, ask in enumerate(asks):
        code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user(f"u{i}", ask), _said(f"a{i}", reply)])
        assert (code, out) == (0, "")
        assert records[-1]["length_words"] == 40 and records[-1]["over_length"] is True
        assert records[-1]["blocked"] is False


def test_planing_is_not_a_request_for_a_plan(monkeypatch, capsys, tmp_path) -> None:
    ask = "the dentist suggested two root planing sessions. is that necessary and can i do it at home with mouth wash"
    reply = " ".join(["The scaling costs 100000 won each visit."] * 28) + " Ask the dentist why."
    assert len(ask.split()) == 20 and len(reply.split()) == 200
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", ask), _said("a1", reply)])
    assert (code, out) == (0, "")
    assert records[-1]["length_words"] == 160 and records[-1]["over_length"] is True


def test_a_research_request_with_short_in_it_gets_the_normal_length(monkeypatch, capsys, tmp_path) -> None:
    # "find short weekly rooms near a 25m pool in Gangnam" asks for rooms, not a
    # short reply: the "short" describes the rooms.
    ask = "find short weekly rooms near a 25m pool in Gangnam"
    reply = " ".join(["The room is 600000 won a week with a 25m pool nearby."] * 25)
    assert len(reply.split()) == 300 and len(ask.split()) < gate.PROMPT_MAX_WORDS
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", ask), _said("a1", reply)])
    assert (code, out) == (0, "") and records[-1]["length_words"] == 100
    assert records[-1]["over_length"] is True


def test_too_long_about_a_flight_gets_the_form_length(monkeypatch, capsys, tmp_path) -> None:
    # "compare" asks for a long form, so the length is 300 words.
    ask = "compare the flights, is the flight too long for a day trip"
    reply = " ".join(["The room is 600000 won a week with a 25m pool nearby."] * 25)
    assert len(reply.split()) == 300
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", ask), _said("a1", reply)])
    assert (code, out) == (0, "") and records[-1]["length_words"] == 300
    assert records[-1]["over_length"] is False


def test_a_short_answer_sets_the_length(monkeypatch, capsys, tmp_path) -> None:
    ask = "give me a short answer, is it safe"
    reply = " ".join(["Check the referral before Monday."] * 40)
    assert len(reply.split()) == 200
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, [_user("u1", ask), _said("a1", reply)])
    assert (code, out) == (0, "")
    assert records[-1]["length_words"] == 40 and records[-1]["over_length"] is True
    assert records[-1]["blocked"] is False


def test_this_is_too_long_as_a_continuation_sets_the_length(monkeypatch, capsys, tmp_path) -> None:
    asked = [_user("u1", "compare the two bid strategies over the last week and tell me which one won"),
             _said("a1", GOOD), _user("u2", "this is too long"), _said("a2", LONG)]
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, asked)
    assert (code, out) == (0, "") and records[-1]["length_words"] == 40
    assert records[-1]["over_length"] is True and records[-1]["blocked"] is False


def test_a_harness_line_is_not_the_typed_prompt(monkeypatch, capsys, tmp_path) -> None:
    typed = " ".join(["move the melbourne flight to march"] * 14)
    harness = ("I hit my usage limit while you were working, but it has reset now. "
               "Please continue from where you left off.")
    rows = [
        {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": typed}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
        {"type": "user", "message": {"role": "user", "content": harness}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": " ".join(["The flight is booked for march."] * 50)}]}},
    ]
    p = tmp_path / "origin.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert len(typed.split()) == 84 and len(harness.split()) == 21
    assert gate.prompt_from_transcript(str(p)) == typed
    assert _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(p)}) == ""


def test_a_transcript_with_no_origin_keeps_the_last_user_line(tmp_path) -> None:
    harness = ("I hit my usage limit while you were working, but it has reset now. "
               "Please continue from where you left off.")
    rows = [
        {"type": "user", "message": {"role": "user", "content": "Is another session due?"}},
        {"type": "user", "message": {"role": "user", "content": harness}},
    ]
    p = tmp_path / "plain.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert gate.prompt_from_transcript(str(p)) == harness
