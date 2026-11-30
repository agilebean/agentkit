"""The reply gate (scripts/reply_gate.py): core 4's check, run by the harness.

The contract, the same for both harnesses: the reply is the assistant's text
after the turn's last tool call; a subagent's reply is left alone; a reply with
wording hits is logged and never sent back; one opencode reply is logged once
however many plugin instances see its turn end; code fences and quotes are not
read; an error lets the reply go. A hand run on a draft prints the hits and
exits 1.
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


def _run_stop(monkeypatch, capsys, tmp_path, payload: dict) -> tuple[str, dict | None]:
    monkeypatch.setattr(gate, "LOG", tmp_path / "log.jsonl")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert gate.main(["--claude-stop"]) == 0
    log = tmp_path / "log.jsonl"
    logged = json.loads(log.read_text().splitlines()[-1]) if log.exists() else None
    return capsys.readouterr().out, logged


def test_the_reply_is_the_text_after_the_last_tool_call(tmp_path) -> None:
    assert gate.reply_from_transcript(str(_transcript(tmp_path, GOOD))) == GOOD


def test_a_flagged_claude_reply_is_logged_and_not_sent_back(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, BAD)
    out, logged = _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t), "stop_hook_active": False})
    assert out == ""
    assert logged["flags"] >= 2 and logged["warns"] >= 0
    assert "blocked" not in logged


def test_the_hooks_own_last_message_is_checked(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, GOOD)
    out, logged = _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t), "last_assistant_message": BAD})
    assert out == ""
    assert logged["flags"] >= 2


def test_a_clean_reply_is_logged_with_no_hits(monkeypatch, capsys, tmp_path) -> None:
    t = _transcript(tmp_path, GOOD)
    out, logged = _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(t)})
    assert out == ""
    assert logged["flags"] == 0 and logged["warns"] == 0


def test_an_error_lets_the_reply_go(monkeypatch, capsys, tmp_path) -> None:
    out, logged = _run_stop(monkeypatch, capsys, tmp_path, {"transcript_path": str(tmp_path / "missing.jsonl")})
    assert out == ""
    assert "error" in logged


def test_a_warn_is_a_hit_only_in_strict_mode(tmp_path) -> None:
    p = tmp_path / "r.md"
    p.write_text("Book the clinic. Bring the referral. Keep the receipt.\n")
    assert gate.main([str(p)]) == 0
    assert gate.main(["--strict", str(p)]) == 1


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
    assert gate.reply_from_opencode(messages) == ("a3", GOOD)


def test_a_flagged_opencode_reply_is_logged_and_not_sent_back(monkeypatch, capsys, tmp_path) -> None:
    messages = [_user("u1", "Is it due?"), _said("a1", BAD)]
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, messages)
    assert (code, out) == (0, "")
    assert records[-1]["harness"] == "opencode" and records[-1]["message"] == "a1"
    assert records[-1]["flags"] >= 2 and "blocked" not in records[-1]
    # A second turn end on the same reply logs nothing more.
    code, out, records = _run_opencode(monkeypatch, capsys, tmp_path, messages)
    assert (code, out, len(records)) == (0, "", 1)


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
    assert gate.main([str(p)]) == 1
    assert not (tmp_path / "log.jsonl").exists()
