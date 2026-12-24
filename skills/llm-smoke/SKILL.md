---
name: llm-smoke
description: Verify agentkit LLM auth + connectivity end to end. Use when an LLM call fails with an auth error, after changing API keys or ~/.local/share/opencode/auth.json, or when setting up a new machine. Reports which key source resolved, the model that answered, the response, and the cost.
---

# agentkit LLM smoke test

Run the helper to confirm that a completion succeeds and which model gave it:
OpenCode Go while its subscription runs, else Claude Haiku through the `claude`
command on Chaehan's Claude plan. At Claude's usage limit the call waits until the
limit lifts. The DeepSeek API bills per call and answers only on Chaehan's approval
(`AGENTKIT_LLM_FALLBACK=deepseek` in front of that one command, RULES.md 262).

## Steps
1. `python skills/llm-smoke/scripts/llm_smoke.py [alias]` (default alias: `fast`).
2. Read the output:
   - `key source:` tells you whether an OpenCode Go key was found. With none, or
     with one that Go refuses, Haiku answers.
   - `model:` is the model that answered.
   - `response:` should be a short non-empty string.
   - `cost_usd:` is the estimated cost (from the pricing table in `_litellm.py`).
3. If it fails, the printed exception names the error of each. `AGENTKIT_LLM_FALLBACK=0`
   in the environment turns the fallback off (the test suites set it).
4. "Claude's sign-in has expired" inside Claude Code's sandbox: the sign-in lasts
   ~9 hours and a sandboxed command cannot renew it. One `claude -p` call
   outside the sandbox renews it. When that fails too, the terminal's sign-in has
   ended, and Chaehan runs `claude auth login`.
