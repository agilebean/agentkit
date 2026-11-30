"""Fail a test on the Mac that reaches something the Ubuntu runner lacks.

The Mac has every font, app, cache and key file; the runner has only the files
in the commit and what the workflow installs. A test that opens the first and
not the second passes here and fails there, and each one that failed so far
reached CI alone: a Helvetica font, the Hanji app and the timezone, the
AppleGothic font of the letter PDF. This plugin watches the test's own process
and every child Python it starts and fails the test at once, with the path it
reached.

A repository loads the plugin from its top-level `tests/conftest.py`:

    pytest_plugins = ["agentkit.testing.hostguard"]

`AGENTKIT_RULES.md` 204 is the rule. A test that needs the host carries
`macos`, `private` or `runner_installs("<package>")`; the workflow deselects
the first two, and names the third's package in an install step. No switch
turns the guard off.

A child Python started with its own `env=` is not covered unless that env
carries `AGENTKIT_HOSTGUARD_ROOTS` and `AGENTKIT_HOSTGUARD_LOG`, because a new
process gets its guard from those variables.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

import pytest

import agentkit

from ._hook import Guard, install

MARKERS = ("macos", "private", "runner_installs")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini(
        "hostguard_host_paths",
        "directories that are always host, checked before the allowed roots; "
        "used by the plugin's own tests",
        type="pathlist",
        default=[],
    )


class _State:
    def __init__(self, config: pytest.Config, guard: Guard, log: Path) -> None:
        self.config = config
        self.guard = guard
        self.log = log
        self.offset = 0
        self.buffer: list[str] = []
        self.recording = False
        self.collecting = False
        self.collect_buffer: list[str] = []
        self.collect_path: str | None = None
        self.collect_nodeid: str | None = None
        self.collection_hits: dict[str, list[str]] = {}

    def sink(self, path: str) -> None:
        if self.collecting:
            self.collect_buffer.append(path)
        elif self.recording:
            self.buffer.append(path)

    def begin_test(self) -> None:
        self.buffer = []
        self.recording = True

    def end_test(self) -> None:
        self.recording = False

    def begin_collect(self, collector: pytest.Collector) -> None:
        self.collect_path = str(Path(str(collector.path)).resolve())
        self.collect_nodeid = collector.nodeid
        self.collect_buffer = []

    def end_collect(self, nodeid: str) -> None:
        if self.collect_path is None:
            return
        hits = list(dict.fromkeys(self.collect_buffer))
        if hits:
            self.collection_hits[self.collect_path] = hits
        self.collect_path = None
        self.collect_nodeid = None
        self.collect_buffer = []

    def child_hits(self, nodeid: str) -> list[str]:
        if not self.log.is_file():
            return []
        found: list[str] = []
        try:
            with self.log.open(encoding="utf-8") as handle:
                handle.seek(self.offset)
                for line in handle:
                    self.offset += len(line.encode("utf-8"))
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if entry.get("test") == nodeid:
                        path = entry.get("path")
                        if isinstance(path, str):
                            found.append(path)
        except OSError:
            return []
        return found


_STATE: _State | None = None


def _roots(config: pytest.Config) -> list[str]:
    roots: list[str] = [str(config.rootpath)]

    def add(value) -> None:
        if value:
            roots.append(str(value))
            roots.append(os.path.realpath(str(value)))

    add(tempfile.gettempdir())
    basetemp = config.option.basetemp
    if basetemp:
        add(basetemp)
    for prefix in (sys.prefix, sys.base_prefix, sys.exec_prefix):
        add(prefix)
    for value in sysconfig.get_paths().values():
        add(value)
    for entry in sys.path:
        if entry and "site-packages" in entry:
            add(entry)
    add(Path(agentkit.__file__).resolve().parents[2])
    for fixed in ("/dev", "/proc", "/etc", "/private/etc", "/usr/share/zoneinfo"):
        add(fixed)
    # A cache a library fills by itself on first use exists on both machines as
    # soon as the run needs it, so it is not host whether or not it is here yet.
    home = Path.home()
    for cache in (home / ".cache" / "huggingface", home / ".cache" / "torch",
                  home / ".cache" / "matplotlib", home / ".matplotlib",
                  home / ".config" / "matplotlib"):
        add(cache)
    return roots


def _tracked(root: Path) -> set[str] | None:
    try:
        run = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                             capture_output=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return {name for name in run.stdout.decode("utf-8", "surrogateescape").split("\0") if name}


def pytest_configure(config: pytest.Config) -> None:
    global _STATE
    # The Mac is KST and the runner is UTC. Pin the suite to the runner's zone
    # so a formatted timestamp is the same on both.
    os.environ["TZ"] = "UTC"
    if hasattr(time, "tzset"):
        time.tzset()

    config.addinivalue_line(
        "markers",
        "macos: the test needs a macOS-only file, app or program; the CI deselects it with -m 'not macos'",
    )
    config.addinivalue_line(
        "markers",
        "private: the test needs Chaehan's private checkout or data; the CI deselects it with -m 'not private'",
    )
    config.addinivalue_line(
        "markers",
        "runner_installs(name): the test reaches a host file or program the CI workflow installs with a step naming name",
    )
    if hasattr(config, "workerinput"):
        # An xdist worker shares the controller's guard state and log.
        return

    root = Path(str(config.rootpath)).resolve()
    host_paths = [str(Path(p).resolve()) for p in config.getini("hostguard_host_paths")]
    tracked = _tracked(root)
    guard = Guard(roots=_roots(config), host_paths=host_paths, repo_root=root,
                  tracked=tracked, session_start=time.time())
    log = Path(tempfile.gettempdir()) / f"agentkit-hostguard-{os.getpid()}.log"
    try:
        log.write_text("", encoding="utf-8")
    except OSError:
        pass
    state = _State(config, guard, log)
    _STATE = state
    install(guard, state.sink, lambda: state.recording or state.collecting)

    child = Path(__file__).resolve().parent / "_child"
    current = os.environ.get("PYTHONPATH", "")
    parts = [str(child)] + [part for part in current.split(os.pathsep) if part]
    os.environ["PYTHONPATH"] = os.pathsep.join(parts)
    os.environ["AGENTKIT_HOSTGUARD_ROOTS"] = json.dumps(
        {"roots": guard.roots, "host_paths": guard.host_paths}
    )
    os.environ["AGENTKIT_HOSTGUARD_LOG"] = str(log)


def pytest_sessionstart(session: pytest.Session) -> None:
    if _STATE is None:
        return
    try:
        _STATE.guard.add_root(session.config._tmp_path_factory.get_basetemp())
    except Exception:
        pass


@pytest.hookimpl(hookwrapper=True)
def pytest_collection(session: pytest.Session):
    if _STATE is not None:
        _STATE.collecting = True
    yield
    if _STATE is not None:
        _STATE.collecting = False


def pytest_collectstart(collector: pytest.Collector) -> None:
    if _STATE is None or not isinstance(collector, pytest.Module):
        return
    _STATE.begin_collect(collector)


def pytest_collectreport(report: pytest.CollectReport) -> None:
    if _STATE is None or _STATE.collect_nodeid is None:
        return
    if report.nodeid == _STATE.collect_nodeid:
        _STATE.end_collect(report.nodeid)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    if _STATE is None:
        yield
        return
    _STATE.begin_test()
    yield
    _STATE.end_test()


def _marked(item: pytest.Item) -> bool:
    return any(item.get_closest_marker(name) for name in MARKERS)


def _message(nodeid: str, path: str) -> str:
    return (
        f"{nodeid} reached {path}, which this Mac has and the Ubuntu runner does not: "
        "the runner has the commit's files and what the workflow installs. "
        "Commit the file to the repository, install it in the workflow and mark the test "
        'runner_installs("<package>"), or mark the test macos or private so CI deselects it '
        "(agentkit RULES.md 204)."
    )


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    outcome = yield
    report = outcome.get_result()
    if _STATE is None or report.when != "call":
        return
    if _marked(item):
        return
    hits = list(_STATE.buffer)
    hits.extend(_STATE.child_hits(item.nodeid))
    try:
        module_path = str(Path(str(item.path)).resolve())
    except Exception:
        module_path = ""
    hits.extend(_STATE.collection_hits.get(module_path, []))
    hits = list(dict.fromkeys(hits))
    if not hits:
        return
    message = "\n".join(_message(item.nodeid, path) for path in hits)
    if report.outcome == "failed":
        report.sections.append(("Hostguard", message))
    else:
        report.outcome = "failed"
        report.longrepr = message
