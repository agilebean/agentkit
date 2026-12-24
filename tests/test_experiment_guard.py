"""Tests for scripts/experiment_guard.py: subscription only, capped batches, a daily cap."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "experiment_guard.py"
_spec = importlib.util.spec_from_file_location("experiment_guard", SCRIPT_PATH)
guard = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(guard)

NOON = dt.datetime(2030, 1, 2, 12, 0, 0)


@pytest.fixture(autouse=True)
def _fallback_switch_restored(monkeypatch):
    """check() may remove an AGENTKIT_LLM_FALLBACK=deepseek approval for the batch it passes; monkeypatch restores it after each test."""
    monkeypatch.delenv("AGENTKIT_LLM_FALLBACK", raising=False)


@pytest.mark.parametrize("value", ["deepseek", " DeepSeek "])
def test_a_passing_batch_drops_the_deepseek_approval(monkeypatch, value) -> None:
    monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", value)
    guard.check("claude/claude-haiku", 5, 1, "test", now=NOON)
    assert "AGENTKIT_LLM_FALLBACK" not in os.environ


@pytest.mark.parametrize("value", ["0", "1", "haiku", ""])
def test_a_passing_batch_leaves_other_values_alone(monkeypatch, value) -> None:
    monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", value)
    guard.check("claude/claude-haiku", 5, 1, "test", now=NOON)
    assert os.environ["AGENTKIT_LLM_FALLBACK"] == value


def test_a_passing_batch_without_the_variable_sets_none() -> None:
    guard.check("claude/claude-haiku", 5, 1, "test", now=NOON)
    assert "AGENTKIT_LLM_FALLBACK" not in os.environ


def test_a_refused_batch_keeps_the_deepseek_approval(monkeypatch) -> None:
    monkeypatch.setenv("AGENTKIT_LLM_FALLBACK", "deepseek")
    with pytest.raises(guard.ExperimentRefused):
        guard.check("deepseek/deepseek-flash", 1, 1, "test", now=NOON)
    assert os.environ["AGENTKIT_LLM_FALLBACK"] == "deepseek"


@pytest.mark.parametrize("model", [
    "deepseek/deepseek-flash#max",
    "deepseek/deepseek-v4-pro#high",
    "opencode/some-model",
    "anthropic/claude-haiku",
])
def test_a_provider_billed_per_call_is_refused(model) -> None:
    with pytest.raises(guard.ExperimentRefused, match="bills per call"):
        guard.check(model, 1, 1, "test", now=NOON)


@pytest.mark.parametrize("model", ["opencode-go/deepseek-v4.1-flash#high", "claude/claude-haiku"])
def test_a_subscription_batch_within_the_caps_runs_and_is_logged(model) -> None:
    guard.check(model, 5, 1, "test", now=NOON)
    line = guard.ledger_path().read_text(encoding="utf-8").strip()
    assert line.split("\t")[1:] == ["test", model, "5"]


def test_a_batch_past_the_batch_cap_is_refused() -> None:
    with pytest.raises(guard.ExperimentRefused, match="cap is 20"):
        guard.check("claude/claude-haiku", guard.MAX_CALLS_PER_BATCH + 1, 1, "test", now=NOON)


def test_more_calls_at_once_than_the_parallel_cap_are_refused() -> None:
    with pytest.raises(guard.ExperimentRefused, match="at once"):
        guard.check("claude/claude-haiku", 2, guard.MAX_PARALLEL + 1, "test", now=NOON)


def test_a_chain_of_batches_stops_at_the_daily_cap() -> None:
    for _ in range(3):
        guard.check("claude/claude-haiku", 20, 1, "test", now=NOON)
    with pytest.raises(guard.ExperimentRefused, match="daily cap"):
        guard.check("claude/claude-haiku", 1, 1, "test", now=NOON)


def test_the_next_day_starts_a_new_count() -> None:
    for _ in range(3):
        guard.check("claude/claude-haiku", 20, 1, "test", now=NOON)
    guard.check("claude/claude-haiku", 20, 1, "test", now=NOON + dt.timedelta(days=1))


def test_a_refused_batch_is_not_logged() -> None:
    with pytest.raises(guard.ExperimentRefused):
        guard.check("deepseek/deepseek-flash", 1, 1, "test", now=NOON)
    assert not guard.ledger_path().exists()


def test_the_subscription_env_drops_the_keys_that_bill_per_call() -> None:
    env = {"ANTHROPIC_API_KEY": "x", "ANTHROPIC_AUTH_TOKEN": "y", "HOME": "/h"}
    assert guard.subscription_env(env) == {"HOME": "/h"}


def test_the_read_only_args_give_the_reply_read_tools_and_no_bypass() -> None:
    args = guard.CLAUDE_READ_ONLY_ARGS
    assert "--restricted" in args and "--strict-mcp-config" in args
    assert args[args.index("--tools") + 1] == "Read,Grep,Glob"
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert "bypassPermissions" not in args


def test_a_captured_request_with_a_connector_tool_is_caught() -> None:
    assert guard.tools_beyond_read(["Read", "Grep", "Glob", "DeferredToolPlaceholder"]) == []
    assert guard.tools_beyond_read(["Read", "ToolSearch", "mcp__gmail__send"]) == ["ToolSearch", "mcp__gmail__send"]


def _prices(tmp_path, monkeypatch) -> None:
    listing = {"opencode": {"models": {
        "deepseek-v4-flash-free": {"cost": {"input": 0, "output": 0}},
        "deepseek-v4-flash": {"cost": {"input": 0.14, "output": 0.28}},
    }}}
    path = tmp_path / "models.json"
    path.write_text(json.dumps(listing))
    monkeypatch.setenv("AGENT_EXPERIMENT_MODELS", str(path))


def test_a_model_priced_at_zero_runs(tmp_path, monkeypatch) -> None:
    _prices(tmp_path, monkeypatch)
    guard.check("opencode/deepseek-v4-flash-free", 3, 1, "test", now=NOON)


def test_a_paid_model_of_the_same_provider_is_refused(tmp_path, monkeypatch) -> None:
    _prices(tmp_path, monkeypatch)
    with pytest.raises(guard.ExperimentRefused, match="bills per call"):
        guard.check("opencode/deepseek-v4-flash", 3, 1, "test", now=NOON)


def test_a_model_missing_from_the_price_list_is_refused() -> None:
    with pytest.raises(guard.ExperimentRefused, match="bills per call"):
        guard.check("opencode/deepseek-v4-flash-free", 3, 1, "test", now=NOON)


def test_a_grant_lifts_the_day_cap_by_its_count_only() -> None:
    for _ in range(3):
        guard.check("claude/claude-haiku", 20, 1, "test", now=NOON)
    guard.grant(9, "you must run the whole batch now", now=NOON)
    guard.check("claude/claude-haiku", 9, 1, "test", now=NOON)
    with pytest.raises(guard.ExperimentRefused, match="daily cap"):
        guard.check("claude/claude-haiku", 1, 1, "test", now=NOON)
    assert "you must run the whole batch now" in guard.ledger_path().read_text()


def test_a_grant_needs_his_words() -> None:
    with pytest.raises(guard.ExperimentRefused, match="words"):
        guard.grant(9, "  ", now=NOON)
