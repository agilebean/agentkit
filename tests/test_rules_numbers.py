"""tools/rules_numbers.py: every rule number in RULES.md heads exactly one rule.

A cited number ("RULES.md 221") must name one rule. On 2026-11-21 the numbers
205 and 221 each headed two rules, so a citation could not be resolved; the
second 205 became 260 and the first 221 became 261.
"""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("rules_numbers", ROOT / "tools" / "rules_numbers.py")
assert _spec and _spec.loader
rules_numbers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules_numbers)


def test_a_reused_number_is_found() -> None:
    text = "### 5. One\n\nbody\n\n### 6. Two\n\n### 5. Three\n"
    assert rules_numbers.duplicate_numbers(text) == [5]


def test_every_rule_number_in_rules_md_is_unique() -> None:
    text = (ROOT / "RULES.md").read_text(encoding="utf-8")
    assert rules_numbers.duplicate_numbers(text) == []


def test_the_pre_commit_hook_refuses_a_reused_rule_number(tmp_path) -> None:
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "tools" / "rules_numbers.py").write_text((ROOT / "tools" / "rules_numbers.py").read_text(encoding="utf-8"))
    hook = repo / ".githooks" / "pre-commit"
    hook.parent.mkdir()
    hook.write_text((ROOT / ".githooks" / "pre-commit").read_text(encoding="utf-8"))
    hook.chmod(0o755)
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q"], check=True)
    for key, value in (("core.hooksPath", ".githooks"), ("user.email", "t@example.com"), ("user.name", "t")):
        subprocess.run(git + ["config", key, value], check=True)
    (repo / "RULES.md").write_text("# RULES\n\n### 1. One\n\nbody\n")
    subprocess.run(git + ["add", "RULES.md"], check=True)
    assert subprocess.run(git + ["commit", "-q", "-m", "one"], capture_output=True).returncode == 0
    (repo / "RULES.md").write_text("# RULES\n\n### 1. One\n\n### 1. Again\n")
    subprocess.run(git + ["add", "RULES.md"], check=True)
    refused = subprocess.run(git + ["commit", "-q", "-m", "two"], capture_output=True, text=True)
    assert refused.returncode != 0 and "used twice: 1" in refused.stderr
    assert not (repo / "rules.index.md").exists()
