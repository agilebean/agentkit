"""The host guard's own tests.

Each case runs an invented pytest tree in a subprocess, so the guard under test
is the installed plugin and not this suite's active one. The tree's host
directory is declared with `hostguard_host_paths`, which is how a temp path can
stand in for /System or /Applications.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import agentkit

SRC = Path(agentkit.__file__).resolve().parents[1]


def _run(pytester, monkeypatch, *args: str, env: dict[str, str] | None = None):
    """Run a nested pytest with this suite's hostguard environment removed."""
    for name in ("AGENTKIT_HOSTGUARD_ROOTS", "AGENTKIT_HOSTGUARD_LOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PYTHONPATH", str(SRC))
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    return pytester.runpytest_subprocess("-p", "agentkit.testing.hostguard", *args, timeout=180)


def _ini(pytester, host: Path) -> None:
    pytester.makeini(
        "[pytest]\n"
        f"hostguard_host_paths = {host}\n"
    )


def test_an_unmarked_test_that_opens_a_host_file_fails(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    host_file = host / "invented-font.ttf"
    host_file.write_text("invented font bytes", encoding="utf-8")
    _ini(pytester, host)
    pytester.makepyfile(
        test_open=f"""
from pathlib import Path

def test_reads_host():
    assert Path({str(host_file)!r}).read_text() == "invented font bytes"
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(failed=1)
    text = result.stdout.str()
    assert "reached" in text
    assert str(host_file) in text
    assert "RULES.md 204" in text


def test_a_marked_test_that_opens_a_host_file_passes(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    host_file = host / "invented-font.ttf"
    host_file.write_text("invented font bytes", encoding="utf-8")
    _ini(pytester, host)
    pytester.makepyfile(
        test_marked=f"""
from pathlib import Path
import pytest

@pytest.mark.macos
def test_macos():
    assert Path({str(host_file)!r}).read_text()

@pytest.mark.private
def test_private():
    assert Path({str(host_file)!r}).read_text()

@pytest.mark.runner_installs("fonts-x")
def test_runner_installs():
    assert Path({str(host_file)!r}).read_text()
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(passed=3)


def test_a_child_python_that_opens_a_host_file_fails_the_test(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    host_file = host / "invented-data.txt"
    host_file.write_text("invented data", encoding="utf-8")
    _ini(pytester, host)
    pytester.makepyfile(
        test_child=f"""
import subprocess
import sys

def test_child_opens_host():
    code = "open({str(host_file)!r}).close()"
    subprocess.run([sys.executable, "-c", code], check=True)
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(failed=1)
    assert str(host_file) in result.stdout.str()


def test_a_test_that_runs_a_program_from_the_host_directory_fails(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    program = host / "invented-tool"
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    program.chmod(0o755)
    _ini(pytester, host)
    pytester.makepyfile(
        test_program=f"""
import subprocess

def test_runs_host_program():
    subprocess.run([{str(program)!r}], check=True)
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(failed=1)
    assert str(program) in result.stdout.str()


def test_a_module_that_reads_at_import_fails_its_unmarked_tests(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    host_file = host / "invented-words.txt"
    host_file.write_text("invented words", encoding="utf-8")
    _ini(pytester, host)
    pytester.makepyfile(
        test_at_import=f"""
from pathlib import Path

DATA = Path({str(host_file)!r}).read_text()

def test_one():
    assert DATA

def test_two():
    assert DATA
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(failed=2)
    assert str(host_file) in result.stdout.str()


def test_an_untracked_old_file_in_git_is_a_hit_and_a_tracked_one_is_not(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    _ini(pytester, host)
    tree = pytester.path
    tracked = tree / "tracked-data.txt"
    tracked.write_text("tracked", encoding="utf-8")
    old = tree / "untracked-data.txt"
    old.write_text("untracked", encoding="utf-8")
    past = old.stat().st_mtime - 3600
    os.utime(old, (past, past))
    test_file = pytester.makepyfile(
        test_git=f"""
from pathlib import Path

def test_reads_both():
    assert Path({str(tracked)!r}).read_text() == "tracked"
    assert Path({str(old)!r}).read_text() == "untracked"
"""
    )
    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    subprocess.run(["git", "add", tracked.name, Path(test_file).name], cwd=tree, check=True)
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(failed=1)
    text = result.stdout.str()
    assert str(old) in text
    assert f"reached {tracked}" not in text


def test_a_missing_host_path_is_no_hit(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    missing = host / "not-there.txt"
    _ini(pytester, host)
    pytester.makepyfile(
        test_missing=f"""
from pathlib import Path

def test_missing_is_absent():
    assert not Path({str(missing)!r}).exists()
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(passed=1)


def test_a_file_the_run_creates_in_a_host_directory_is_no_hit(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    made = host / "made-by-the-run.txt"
    _ini(pytester, host)
    pytester.makepyfile(
        test_created=f"""
from pathlib import Path

def test_creates_then_reads():
    path = Path({str(made)!r})
    path.write_text("made", encoding="utf-8")
    assert path.read_text() == "made"
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(passed=1)


def test_a_library_cache_filled_by_the_run_is_no_hit(pytester, monkeypatch) -> None:
    home = pytester.mkdir("home")
    (home / ".cache").mkdir()
    model = home / ".cache" / "huggingface" / "models--invented" / "model.bin"
    _ini(pytester, pytester.mkdir("host"))
    pytester.makepyfile(
        test_cache=f"""
from pathlib import Path

def test_fills_the_cache():
    path = Path({str(model)!r})
    path.parent.mkdir(parents=True)
    path.write_text("weights", encoding="utf-8")
    assert path.read_text() == "weights"
"""
    )
    result = _run(pytester, monkeypatch, env={"HOME": str(home)})
    result.assert_outcomes(passed=1)


def test_an_old_file_in_a_host_directory_is_still_a_hit(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    old = host / "already-there.ttf"
    old.write_text("invented font bytes", encoding="utf-8")
    past = old.stat().st_mtime - 3600
    os.utime(old, (past, past))
    _ini(pytester, host)
    pytester.makepyfile(
        test_old=f"""
from pathlib import Path

def test_reads_old():
    assert Path({str(old)!r}).read_text() == "invented font bytes"
"""
    )
    result = _run(pytester, monkeypatch)
    result.assert_outcomes(failed=1)
    assert str(old) in result.stdout.str()


def test_the_plugin_pins_the_suite_to_utc(pytester, monkeypatch) -> None:
    host = pytester.mkdir("host")
    _ini(pytester, host)
    pytester.makepyfile(
        test_zone="""
import time

def test_zone():
    assert time.strftime("%z") == "+0000"
"""
    )
    result = _run(pytester, monkeypatch, env={"TZ": "Asia/Seoul"})
    result.assert_outcomes(passed=1)
