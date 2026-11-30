"""The audit hook shared by the pytest plugin and a child Python.

A child cannot be watched from the parent's process, so `sitecustomize.py` in
`_child/` installs the same hook in every child Python the parent starts. This
module holds the check so both processes ask the same question: is this path,
or this program, something only the Mac has?
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

# Programs the ubuntu-latest image ships. A test may run them on either machine,
# so running one is not a host dependency even when Homebrew provides it here.
UBUNTU_PROGRAMS = {
    "git", "node", "npm", "npx", "curl", "jq", "zip", "unzip", "tar", "gzip",
    "make", "bash", "sh",
}

# Programs that exist only on macOS. A test that runs one is a macos test.
MACOS_ONLY = {
    "osascript", "sips", "textutil", "open", "pbcopy", "pbpaste", "say",
    "mdfind", "mdls", "security", "defaults", "plutil", "ditto", "afconvert",
    "qlmanage", "screencapture", "shortcuts", "xcrun", "caffeinate",
    "diskutil", "hdiutil", "launchctl", "sw_vers", "system_profiler", "scutil",
    "networksetup",
}

FORBIDDEN_PROGRAM_ROOTS = ("/Applications", "/System", "/Library",
                           "/opt/homebrew", "/usr/local")

IGNORED_PARTS = {"__pycache__", ".pytest_cache", ".venv", "node_modules",
                 "vendor"}

_HOME = os.path.realpath(os.path.expanduser("~"))

_LISTENERS: list = []
_HOOK_INSTALLED = False


def _under(path: str, root: str) -> bool:
    if not root:
        return False
    root = root.rstrip(os.sep)
    return path == root or path.startswith(root + os.sep)


def _real(path) -> str:
    try:
        return os.path.realpath(os.fspath(path))
    except (TypeError, ValueError, OSError):
        return ""


def _abspath(path) -> str:
    try:
        value = os.fspath(path)
    except (TypeError, ValueError):
        return ""
    if isinstance(value, bytes):
        value = os.fsdecode(value)
    if not value:
        return ""
    try:
        return os.path.abspath(value)
    except (OSError, ValueError):
        return ""


def _exists(path: str) -> bool:
    try:
        return os.path.exists(path)
    except (OSError, ValueError):
        return False


def _mtime(path: str) -> float:
    try:
        return os.stat(path).st_mtime
    except (OSError, ValueError):
        return 0.0


class Guard:
    """The allowed roots and the checks that decide whether a path is host."""

    def __init__(self, roots=(), host_paths=(), repo_root=None, tracked=None,
                 session_start: float | None = None):
        self.roots: list[str] = []
        self.host_paths: list[str] = []
        for root in roots:
            self.add_root(root)
        for path in host_paths:
            real = _real(path)
            if real:
                self.host_paths.append(real)
        self.repo_root = _real(repo_root) if repo_root else ""
        # None means the root is not a git work tree, so the untracked check
        # cannot say what is committed and must stay off.
        self.tracked = set(tracked) if tracked is not None else None
        self.session_start = session_start if session_start is not None else time.time()

    def add_root(self, path) -> None:
        for candidate in (_real(path), _abspath(path)):
            if candidate and candidate not in self.roots:
                self.roots.append(candidate)

    def _in_host_paths(self, real: str) -> bool:
        return any(_under(real, host) for host in self.host_paths)

    def _allowed(self, real: str) -> bool:
        return any(_under(real, root) for root in self.roots)

    def _untracked(self, absolute: str, real: str) -> str | None:
        if self.tracked is None or not self.repo_root:
            return None
        if not _under(real, self.repo_root):
            # A symlink inside the repository may point out of it; judge the
            # path the test actually opened instead.
            if not _under(absolute, self.repo_root):
                return None
        rel = os.path.relpath(absolute, self.repo_root).replace(os.sep, "/")
        parts = rel.split("/")
        if any(part in IGNORED_PARTS or part.endswith(".egg-info") for part in parts):
            return None
        if rel in self.tracked:
            return None
        if not _exists(absolute) or os.path.isdir(absolute):
            return None
        if _mtime(absolute) >= self.session_start:
            return None
        return absolute

    def _created(self, absolute: str) -> bool:
        """A file the run itself wrote exists on both machines."""
        if os.path.isdir(absolute) or not _exists(absolute):
            return False
        return _mtime(absolute) >= self.session_start

    def open_hit(self, path) -> str | None:
        absolute = _abspath(path)
        if not absolute:
            return None
        real = _real(absolute)
        if self._created(absolute):
            # A file this run created exists on both machines, wherever it is.
            return None
        if self._in_host_paths(real):
            return absolute if _exists(absolute) else None
        if self.repo_root and _under(real, self.repo_root):
            return self._untracked(absolute, real)
        if not _exists(absolute):
            return None
        if self._allowed(real):
            return None
        return absolute

    def program_hit(self, program) -> str | None:
        if program is None:
            return None
        try:
            raw = os.fspath(program)
        except (TypeError, ValueError):
            return None
        if isinstance(raw, bytes):
            raw = os.fsdecode(raw)
        raw = raw.strip()
        if not raw:
            return None
        if os.sep in raw or (os.altsep and os.altsep in raw):
            resolved = raw
        else:
            resolved = shutil.which(raw) or ""
        if not resolved:
            return None
        real = _real(resolved)
        if not real:
            return None
        name = os.path.basename(real)
        if name in UBUNTU_PROGRAMS:
            return None
        if name in MACOS_ONLY:
            return real
        if self._in_host_paths(real):
            return real
        if self._allowed(real):
            return None
        if _under(real, _HOME) or any(_under(real, root) for root in FORBIDDEN_PROGRAM_ROOTS):
            return real
        return None


def _program_of(args) -> object:
    """The program a Popen/posix_spawn/exec event runs."""
    if not args:
        return None
    program = args[0]
    if program is None and len(args) > 1:
        argv = args[1]
        if isinstance(argv, (list, tuple)) and argv:
            return argv[0]
    return program


def _listener(guard: Guard, sink, is_active) -> None:
    """Add one check to the process's single audit hook."""

    def check(event, args) -> None:
        if not is_active():
            return
        if event == "open":
            hit = guard.open_hit(args[0] if args else None)
        elif event in ("subprocess.Popen", "os.posix_spawn", "os.exec"):
            hit = guard.program_hit(_program_of(args))
        else:
            return
        if hit:
            sink(hit)

    global _HOOK_INSTALLED

    def dispatch(dispatch_event, dispatch_args) -> None:
        for item in tuple(_LISTENERS):
            try:
                item(dispatch_event, dispatch_args)
            except Exception:
                pass

    _LISTENERS.append(check)
    if not _HOOK_INSTALLED:
        sys.addaudithook(dispatch)
        _HOOK_INSTALLED = True


def install(guard: Guard, sink, is_active=lambda: True) -> None:
    _listener(guard, sink, is_active)


def install_from_env() -> None:
    """What `sitecustomize.py` calls in a child Python.

    The parent passes `{"roots": [...], "host_paths": [...]}` in
    `AGENTKIT_HOSTGUARD_ROOTS` and the append-only log in
    `AGENTKIT_HOSTGUARD_LOG`. Each hit is written with the test id pytest put in
    `PYTEST_CURRENT_TEST`.
    """
    raw = os.environ.get("AGENTKIT_HOSTGUARD_ROOTS")
    log = os.environ.get("AGENTKIT_HOSTGUARD_LOG")
    if not raw or not log:
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return
    roots = data.get("roots", []) if isinstance(data, dict) else data
    host_paths = data.get("host_paths", []) if isinstance(data, dict) else []
    guard = Guard(roots=roots, host_paths=host_paths)
    busy = {"value": False}

    def sink(path: str) -> None:
        if busy["value"]:
            return
        test = os.environ.get("PYTEST_CURRENT_TEST", "")
        if not test:
            return
        for suffix in (" (setup)", " (call)", " (teardown)"):
            if test.endswith(suffix):
                test = test[: -len(suffix)]
                break
        busy["value"] = True
        try:
            with open(log, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"test": test, "path": path}) + "\n")
        except OSError:
            pass
        finally:
            busy["value"] = False

    install(guard, sink)
