#!/usr/bin/env python3
"""Refuse a RULES.md in which one rule number heads two rules: a cited number must name one rule.

An agent finds a rule with `grep -n '^### ' RULES.md` and reads one with
`sed -n '/^### 21\\./,/^### 22\\./p' RULES.md`. The generated rules.index.md held
the same headings with line ranges, and was removed on 2026-11-29: it cost a
regeneration and a few hundred changed lines on every RULES.md commit and saved
no read a grep does not save (Chaehan: "i don't want to have overhead unless it
really helps").
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent  # agentkit/
RULES = ROOT / "RULES.md"


def duplicate_numbers(text: str) -> list[int]:
    """Rule numbers that head more than one ### section."""
    seen: dict[int, int] = {}
    for m in re.finditer(r"^###\s+(\d+)\.", text, re.M):
        n = int(m.group(1))
        seen[n] = seen.get(n, 0) + 1
    return sorted(n for n, count in seen.items() if count > 1)


def main() -> None:
    dupes = duplicate_numbers(RULES.read_text(encoding="utf-8"))
    if dupes:
        print(f"RULES.md: rule numbers used twice: {', '.join(map(str, dupes))}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
