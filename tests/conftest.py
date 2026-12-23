"""Shared test settings.

note_build.py asks a model, at each PASS, what literally happens in every line
of the note (step 4 of the 2026-11-17 wording build). No test may call a
model, so the check is off here; a test that covers it turns it on and stands
in for the model.

Two host conditions keep a test out of the Linux run: Hanji.app is a macOS app,
and the ENML converter and the wording data live in Chaehan's private socrates
checkout. Such a test carries the marker `macos` or `private`, and the workflow
deselects both (`-m "not macos and not private"`), so a skip line in a CI log
always means a skip nobody declared. On a machine that lacks the dependency the
marker skips its tests here, with its reason. `tests/test_ci_selection.py`
holds the rule.
"""
import os
import shutil
from pathlib import Path

import pytest

# hostguard pins the suite to UTC and fails a test that reaches a file or a
# program the Ubuntu runner does not have. pytester runs the plugin's own tests
# in an isolated pytest.
pytest_plugins = ["pytester", "agentkit.testing.hostguard"]

# No test may reach the real Claude Haiku fallback through an unmocked call.
os.environ["AGENTKIT_LLM_FALLBACK"] = "0"

HANJI = "/Applications/Hanji.app/Contents/MacOS/hanji"
SOCRATES = Path(os.environ.get("NOTE_BUILD_SOCRATES") or Path.home() / "Software" / "Prototypes" / "socrates")
DATA = Path(os.environ.get("HUMAN_QUALITY_DATA") or SOCRATES / "agent" / "quality" / "data")
DATA_TESTS = {"test_wording_eval", "test_say"}


def _host_missing(item) -> str | None:
    """The reason this machine cannot run the test; None when it can."""
    if item.get_closest_marker("macos"):
        binary = os.environ.get("HANJI_BIN") or shutil.which("hanji") or HANJI
        if not Path(binary).is_file():
            return "Hanji.app is not installed"
    if item.get_closest_marker("private"):
        if item.module.__name__ in DATA_TESTS:
            if not (DATA / "wording_cases.tsv").is_file() or not (DATA / "wording_pairs.tsv").is_file():
                return "the wording data is Chaehan's private data, kept in socrates"
        elif not (SOCRATES / "projects/evernote/src/enml.py").is_file():
            return "socrates's ENML converter is not checked out"
    return None


def pytest_runtest_setup(item):
    reason = _host_missing(item)
    if reason:
        pytest.skip(reason)


@pytest.fixture(autouse=True)
def _no_literal_check(monkeypatch):
    monkeypatch.setenv("NOTE_BUILD_LITERAL", "0")


@pytest.fixture(autouse=True)
def _experiment_ledger_in_tmp(monkeypatch, tmp_path_factory):
    """No test writes the real experiment ledger of experiment_guard.py or reads the Mac's model prices."""
    folder = tmp_path_factory.mktemp("experiment-ledger")
    monkeypatch.setenv("AGENT_EXPERIMENT_LEDGER", str(folder / "ledger.tsv"))
    monkeypatch.setenv("AGENT_EXPERIMENT_MODELS", str(folder / "models.json"))


@pytest.fixture(autouse=True)
def _commit_check_in_tmp(monkeypatch, tmp_path_factory):
    """No test writes the real state of commit_check.py or reads the repositories beside agentkit."""
    folder = tmp_path_factory.mktemp("commit-check")
    monkeypatch.setenv("COMMIT_CHECK_HOME", str(folder / "store"))
    monkeypatch.setenv("COMMIT_CHECK_PROJECTS", str(folder / "projects"))
