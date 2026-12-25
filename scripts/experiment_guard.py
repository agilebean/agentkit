#!/usr/bin/env python3
"""Refuse an experiment batch that would bill per call, run on, or run unattended.

Every script that runs a model many times to measure it (replay_check.py,
reply_judge.py, a runner a session writes for one study) calls `check()` once
before its first model call, with the model and the number of calls the batch
will make. `check()` stops the batch when:

- the provider is not a subscription. Only OpenCode Go (`opencode-go/...`) and
  Claude Code on the claude.ai sign-in (`claude/...`) qualify, and a model that
  opencode's model list prices at 0 for input and output, such as
  `opencode/deepseek-v4-flash-free` (Chaehan, 2026-12-05: "for testing deepseek
  use the free deepseek model available in opencode"). The direct DeepSeek API,
  the paid OpenCode Zen models and any API key bill per call and are refused;
- the batch holds more than MAX_CALLS_PER_BATCH calls, or runs more than
  MAX_PARALLEL at once;
- the calls already logged today plus this batch exceed MAX_CALLS_PER_DAY.

A batch that passes is logged to the ledger before it runs, so a chain of
batches started one after another meets the daily cap too, and it
removes an AGENTKIT_LLM_FALLBACK=deepseek approval, so that no call of the run
reaches the DeepSeek API, which bills per call. Without that approval a usage
limit of Claude makes the run wait; it never bills. The caps change
only on Chaehan's word, in a commit that quotes it. `grant()` lifts one day's
cap by a number of calls on his word for that day, and logs the words with
it. Chaehan, 2026-12-05:
"if you do any experiments they should not be continuous and not use a direct
api but only a subscription". The night of 2026-12-04 spent US$23.15 on the
direct DeepSeek API in 581 replies and 806 judge calls (socrates failure 297).

The ledger is `~/.cache/agent-experiments/ledger.tsv`, or the path in the
environment variable AGENT_EXPERIMENT_LEDGER.

A runner that calls `claude -p` passes CLAUDE_READ_ONLY_ARGS, so the reply
under test has read tools only (RULES.md 90), and before its first call it
captures one request at a local stand-in server that calls no model and
stops unless `tools_beyond_read()` finds none. Without the flags a run
inherited the bypassPermissions default of that time and reached the Gmail connector
through ToolSearch (socrates failure 296, 2026-12-05).
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
from pathlib import Path

SUBSCRIPTION_PROVIDERS = frozenset({"opencode-go", "claude"})
MAX_CALLS_PER_BATCH = 20
MAX_CALLS_PER_DAY = 60
MAX_PARALLEL = 2
PER_CALL_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
# No shell, edit, MCP server, claude.ai connector or skill, and no permission
# beyond the three read tools; --restricted also keeps the file tools inside
# the working folder and the folders given with --add-dir.
CLAUDE_READ_ONLY_ARGS = (
    "--restricted", "--tools", "Read,Grep,Glob", "--strict-mcp-config",
    "--permission-mode", "dontAsk", "--disable-slash-commands",
)
# DeferredToolPlaceholder is an inert entry Claude Code adds to keep deferred
# loading on; it has no handler, and without ToolSearch nothing loads behind it.
READ_ONLY_TOOLS = frozenset({"Read", "Grep", "Glob", "DeferredToolPlaceholder"})


class ExperimentRefused(SystemExit):
    """Raised with the reason when a batch may not run."""


def ledger_path() -> Path:
    override = os.environ.get("AGENT_EXPERIMENT_LEDGER")
    if override:
        return Path(override)
    return Path.home() / ".cache" / "agent-experiments" / "ledger.tsv"


def provider_of(model: str) -> str:
    """The part of `provider/model#variant` before the first slash."""
    return model.partition("#")[0].partition("/")[0]


def calls_today(path: Path, today: _dt.date) -> int:
    if not path.exists():
        return 0
    total = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) < 4 or not parts[0].startswith(today.isoformat()):
            continue
        try:
            total += int(parts[3])
        except ValueError:
            continue
    return total


def models_path() -> Path:
    override = os.environ.get("AGENT_EXPERIMENT_MODELS")
    if override:
        return Path(override)
    return Path.home() / ".cache" / "opencode" / "models.json"


def is_free(model: str) -> bool:
    """True when opencode's model list prices the model at 0 for input and output."""
    provider, _, name = model.partition("#")[0].partition("/")
    try:
        listing = json.loads(models_path().read_text(encoding="utf-8"))
        cost = listing[provider]["models"][name]["cost"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return cost.get("input") == 0 and cost.get("output") == 0


def grant(calls: int, words: str, now: _dt.datetime | None = None) -> None:
    """Lift today's cap by `calls` on Chaehan's quoted words, logged in the ledger."""
    if calls <= 0 or not words.strip():
        raise ExperimentRefused("experiment_guard: a grant needs a positive count and Chaehan's words")
    now = now or _dt.datetime.now()
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    quoted = " ".join(words.split())
    with path.open("a", encoding="utf-8") as ledger:
        ledger.write(f"{now.isoformat(timespec='seconds')}\tgrant\t{quoted}\t{-calls}\n")


def check(model: str, calls: int, parallel: int, script: str,
          now: _dt.datetime | None = None) -> None:
    """Stop the batch with the reason, or log it and return."""
    provider = provider_of(model)
    if provider not in SUBSCRIPTION_PROVIDERS and not is_free(model):
        raise ExperimentRefused(
            f"experiment_guard: {model} bills per call; experiments run only on a "
            f"subscription ({', '.join(sorted(SUBSCRIPTION_PROVIDERS))})"
        )
    if calls > MAX_CALLS_PER_BATCH:
        raise ExperimentRefused(
            f"experiment_guard: {calls} calls in one batch; the cap is "
            f"{MAX_CALLS_PER_BATCH}. Split it, report each batch, and start the next "
            "only after the report"
        )
    if parallel > MAX_PARALLEL:
        raise ExperimentRefused(
            f"experiment_guard: {parallel} calls at once; the cap is {MAX_PARALLEL}"
        )
    now = now or _dt.datetime.now()
    path = ledger_path()
    done = calls_today(path, now.date())
    if done + calls > MAX_CALLS_PER_DAY:
        raise ExperimentRefused(
            f"experiment_guard: {done} calls logged today and {calls} more would pass "
            f"the daily cap of {MAX_CALLS_PER_DAY}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as ledger:
        ledger.write(f"{now.isoformat(timespec='seconds')}\t{script}\t{model}\t{calls}\n")
    if os.environ.get("AGENTKIT_LLM_FALLBACK", "").strip().lower() == "deepseek":
        os.environ.pop("AGENTKIT_LLM_FALLBACK")


def subscription_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """A copy of the environment without the keys that make Claude Code bill per call."""
    clean = dict(os.environ if env is None else env)
    for key in PER_CALL_KEYS:
        clean.pop(key, None)
    return clean


def tools_beyond_read(tool_names) -> list[str]:
    """The tools in a captured request that are not read tools; empty for a read-only run."""
    return sorted(set(tool_names) - READ_ONLY_TOOLS)


def claude_on_subscription(env: dict[str, str] | None = None) -> bool:
    """True when `claude auth status` reports the claude.ai sign-in."""
    result = subprocess.run(
        ["claude", "auth", "status"], capture_output=True, text=True,
        env=subscription_env(env), stdin=subprocess.DEVNULL, timeout=60,
    )
    try:
        status = json.loads(result.stdout)
    except ValueError:
        return False
    return bool(status.get("loggedIn")) and status.get("authMethod") == "claude.ai"
