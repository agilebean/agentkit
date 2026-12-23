#!/usr/bin/env python3
"""Smoke-test agentkit LLM auth + connectivity."""
from __future__ import annotations

import sys

from agentkit.llm import (
    complete,
    get_go_api_key,
    resolve_model,
)


def main() -> int:
    go = get_go_api_key()
    if go:
        print(f"key source: opencode-go (...{go[-4:]})")
    else:
        print("key source: none, Claude Haiku answers")

    alias = sys.argv[1] if len(sys.argv) > 1 else "fast"
    print(f"alias: {alias} -> model: {resolve_model(alias)}")

    rec: dict = {}
    text = complete(
        [{"role": "user", "content": "Reply with the single word: pong"}],
        alias=alias,
        max_tokens=200,
        log_fn=rec.update,
    )
    print(f"response: {text!r}")
    print(f"model: {rec.get('model')}")
    print(f"cost_usd: {rec.get('cost_usd')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
