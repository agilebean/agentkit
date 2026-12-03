#!/usr/bin/env python3
"""Find and rewrite text pointers to paths that a manifest says have moved.

    python3 scripts/path_pointers.py MANIFEST.tsv [--apply | --check] \\
        [--root DIR ...] [--repos-home DIR]

MANIFEST.tsv has two tab-separated columns, the old path and the new path, both written as
`<repo>/<path>` and relative to the repository root, for example:

    demo/docs/a.md<TAB>demo/notes/a.md

A line for a folder moves every path below it. Empty lines and lines starting with `#` are ignored.
When one old path is a prefix of another old path, the longer old path wins.

A pointer is the repo-relative path inside its own repository (`docs/x.md` in socrates), the
repository-qualified path (`socrates/docs/x.md`, including when a tilde or absolute prefix comes
before it), and the same with a space written as `%20`. A bare file name (`x.md`) is reported but
never rewritten.

Without a flag the script prints `file:line: old -> new` for every pointer and exits 0. `--apply`
rewrites the pointers in place, keeping each one's form, and prints how many files changed.
`--check` prints the pointers that remain and exits 1 when there is at least one, else 0.
A basename-only reference is printed in both modes and never changes the exit code.

Every direct subfolder of `--repos-home` (default `~/Software/Prototypes`) is a repository. `--root`
scans only the given repository directories instead. The scan skips `.git`, `.claude/worktrees`,
`node_modules`, `__pycache__`, `tmp`, files over 2 MB and binary files.

Each pointer form is one regex for the whole manifest, holding every old path of that form as an
alternative ordered longest first, so a file is scanned once per form rather than once per move.
A file whose text holds none of the manifest's file names is skipped before any regex runs.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", "__pycache__", "tmp"}
MAX_BYTES = 2 * 1024 * 1024

# A short form must start at a path boundary that is not itself inside a path (`/` excluded);
# a repository-qualified form may sit at the end of a tilde or absolute path, so `/` is allowed.
BEFORE_LONG = r"(?<![\w.\-~])"
BEFORE_SHORT = r"(?<![\w.\-/~])"
# Everything after a folder path, up to whitespace or a quote-like delimiter. Kept verbatim.
REST = r"(?P<rest>/[^ \t\r\n\"'`<>|]*)?"
AFTER = r"(?![\w.\-~/%])"


class Move:
    def __init__(self, old_repo: str, old_path: str, new_repo: str, new_path: str) -> None:
        self.old_repo = old_repo
        self.old_path = old_path
        self.new_repo = new_repo
        self.new_path = new_path

    @property
    def old_full(self) -> str:
        return f"{self.old_repo}/{self.old_path}"

    @property
    def new_full(self) -> str:
        return f"{self.new_repo}/{self.new_path}"

    @property
    def basename(self) -> str:
        return self.old_path.rsplit("/", 1)[-1]


class Pointer:
    def __init__(self, start: int, end: int, old_len: int, old_text: str, new_text: str) -> None:
        self.start = start
        self.end = end
        self.old_len = old_len
        self.old_text = old_text
        self.new_text = new_text


def split_manifest_path(raw: str) -> tuple[str, str]:
    """A manifest path `<repo>/<path>` as its repository name and its repo-relative path."""
    raw = raw.strip()
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip("/")
    if "/" not in raw:
        raise ValueError(f"manifest path has no repository and path: {raw!r}")
    repo, path = raw.split("/", 1)
    if not repo or not path:
        raise ValueError(f"manifest path has an empty part: {raw!r}")
    return repo, path


def read_manifest(path: Path) -> list[Move]:
    moves: list[Move] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"{path}:{number}: expected two tab-separated paths")
        try:
            old_repo, old_path = split_manifest_path(parts[0])
            new_repo, new_path = split_manifest_path(parts[1])
        except ValueError as error:
            raise ValueError(f"{path}:{number}: {error}") from error
        if (old_repo, old_path) != (new_repo, new_path):
            moves.append(Move(old_repo, old_path, new_repo, new_path))
    return moves


def form_pattern(path: str) -> str:
    """The literal path, with each space written either as a space or as `%20`."""
    return r"(?: |%20)".join(re.escape(part) for part in path.split(" "))


class FormPattern:
    """Every old path of one pointer form in one regex, its alternatives longest first.

    The alternatives run longest first, so the form that matches at a position is the longest old
    path that can match there, which is the rule the pointer selection applies.
    """

    def __init__(self, forms: list[tuple[str, Move]], short: bool) -> None:
        self.regex: re.Pattern[str] | None = None
        self.by_form: dict[str, tuple[Move, int]] = {}
        if not forms:
            return
        ordered = sorted(forms, key=lambda form_move: -len(form_move[0]))
        for form, move in ordered:
            self.by_form.setdefault(form, (move, len(form)))
        before = BEFORE_SHORT if short else BEFORE_LONG
        alternatives = "|".join(form_pattern(form) for form, _move in ordered)
        self.regex = re.compile(before + r"(?P<form>" + alternatives + r")" + REST + AFTER)

    def match(self, matched: str) -> tuple[Move, int]:
        """The move and the manifest-form length of a matched form, in either space encoding."""
        return self.by_form.get(matched.replace("%20", " ")) or self.by_form[matched]


class Matcher:
    """The manifest's moves as one regex per pointer form, built once and reused for every file."""

    def __init__(self, moves: list[Move]) -> None:
        self.moves = moves
        self.long = FormPattern([(move.old_full, move) for move in moves], short=False)
        self._short: dict[str, FormPattern] = {}
        self._basenames: dict[str, list[tuple[str, re.Pattern[str]]]] = {}
        names = {move.basename for move in moves}
        names.discard("")
        alternatives = "|".join(form_pattern(name) for name in sorted(names, key=len, reverse=True))
        self.gate = re.compile(alternatives) if alternatives else None

    def short(self, repo: str) -> FormPattern:
        """The repo-relative forms, which only a move inside that repository may rewrite."""
        if repo not in self._short:
            self._short[repo] = FormPattern(
                [(move.old_path, move) for move in self.moves if move.old_repo == repo],
                short=True,
            )
        return self._short[repo]

    def basenames(self, repo: str) -> list[tuple[str, re.Pattern[str]]]:
        """The bare file names of this repository's moves, each with its own boundary pattern."""
        if repo not in self._basenames:
            found: list[tuple[str, re.Pattern[str]]] = []
            for move in self.moves:
                if move.old_repo != repo or "/" not in move.old_path or not move.basename:
                    continue
                found.append((move.basename, re.compile(
                    r"(?<![\w.\-/~%])" + re.escape(move.basename) + r"(?![\w.\-~/%])"
                )))
            self._basenames[repo] = found
        return self._basenames[repo]

    def mentions_a_basename(self, text: str) -> bool:
        """Whether any pointer or bare name could match: every pointer holds its old file name."""
        return self.gate is None or self.gate.search(text) is not None


def encode_spaces(text: str, percent: bool) -> str:
    return text.replace(" ", "%20") if percent else text


def find_moves(text: str, repo: str, matcher: Matcher) -> list[Pointer]:
    candidates: list[Pointer] = []
    for pattern, short in ((matcher.long, False), (matcher.short(repo), True)):
        if pattern.regex is None:
            continue
        for match in pattern.regex.finditer(text):
            move, old_len = pattern.match(match.group("form"))
            rest = match.group("rest") or ""
            if short and move.new_repo == move.old_repo:
                new_form = move.new_path
            else:
                new_form = move.new_full
            new_form = encode_spaces(new_form, "%20" in match.group("form"))
            candidates.append(Pointer(
                start=match.start(),
                end=match.end(),
                old_len=old_len,
                old_text=match.group(0),
                new_text=new_form + rest,
            ))
    # The longest old path wins where matches overlap, then the leftmost.
    chosen: list[Pointer] = []
    for candidate in sorted(candidates, key=lambda p: (-p.old_len, p.start)):
        if all(candidate.end <= other.start or candidate.start >= other.end for other in chosen):
            chosen.append(candidate)
    return sorted(chosen, key=lambda p: p.start)


def basename_pointers(text: str, patterns: list[tuple[str, re.Pattern[str]]],
                      pointers: list[Pointer]) -> list[tuple[int, str]]:
    """Bare file names in their own repository that no pointer match already covers."""
    found: set[tuple[int, str]] = set()
    for name, pattern in patterns:
        for match in pattern.finditer(text):
            if any(p.start <= match.start() and match.end() <= p.end for p in pointers):
                continue
            found.add((match.start(), name))
    return sorted(found)


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def rewrite(text: str, pointers: list[Pointer]) -> str:
    out: list[str] = []
    position = 0
    for pointer in pointers:
        out.append(text[position:pointer.start])
        out.append(pointer.new_text)
        position = pointer.end
    out.append(text[position:])
    return "".join(out)


def repository_dirs(repos_home: Path, roots: list[str] | None) -> list[Path]:
    if roots:
        found = []
        for root in roots:
            where = Path(root).expanduser()
            if not where.is_absolute():
                where = repos_home / where
            found.append(where.resolve())
        return found
    return sorted(child for child in repos_home.iterdir() if child.is_dir())


def text_files(repo: Path):
    for directory, folders, names in os.walk(repo):
        here = Path(directory)
        kept = []
        for name in folders:
            child = here / name
            relative = child.relative_to(repo).as_posix()
            if name in SKIP_DIRS or relative == ".claude/worktrees" or relative.endswith("/.claude/worktrees"):
                continue
            kept.append(name)
        folders[:] = kept
        for name in sorted(names):
            path = here / name
            try:
                if not path.is_file() or path.stat().st_size > MAX_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if b"\x00" in data:
                continue
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            yield path, data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("manifest", type=Path, help="the move manifest, old<TAB>new")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="rewrite every pointer in place")
    mode.add_argument("--check", action="store_true", help="exit 1 when a pointer remains")
    parser.add_argument("--root", action="append", default=None, metavar="DIR",
                        help="a repository directory to scan (repeatable); default: every direct subfolder of --repos-home")
    parser.add_argument("--repos-home", type=Path,
                        help="the folder whose direct subfolders are repositories (default: ~/Software/Prototypes)")
    args = parser.parse_args(argv)

    try:
        moves = read_manifest(args.manifest)
    except (OSError, UnicodeDecodeError, ValueError) as error:
        print(f"path_pointers: {error}", file=sys.stderr)
        return 2

    repos_home = (args.repos_home or Path("~/Software/Prototypes")).expanduser().resolve()
    if not repos_home.is_dir():
        print(f"path_pointers: not a directory: {repos_home}", file=sys.stderr)
        return 2

    matcher = Matcher(moves)
    changed = 0
    remaining = 0
    for repo in repository_dirs(repos_home, args.root):
        repo_name = repo.name
        for path, data in text_files(repo):
            text = data.decode("utf-8")
            if not matcher.mentions_a_basename(text):
                continue
            pointers = find_moves(text, repo_name, matcher)
            bare = basename_pointers(text, matcher.basenames(repo_name), pointers)
            if not pointers and not bare:
                continue
            if args.apply:
                if pointers:
                    path.write_bytes(rewrite(text, pointers).encode("utf-8"))
                    changed += 1
                continue
            remaining += len(pointers)
            events: list[tuple[int, str]] = []
            for pointer in pointers:
                events.append((pointer.start,
                               f"{path}:{line_number(text, pointer.start)}: "
                               f"{pointer.old_text} -> {pointer.new_text}"))
            for start, name in bare:
                events.append((start, f"{path}:{line_number(text, start)}: basename only: {name}"))
            for _start, message in sorted(events):
                print(message)

    if args.apply:
        print(f"{changed} files changed")
        return 0
    return 1 if args.check and remaining else 0


if __name__ == "__main__":
    sys.exit(main())
