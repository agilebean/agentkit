#!/usr/bin/env python3
"""Build and check the index of a documents folder.

    python3 scripts/docs_index.py FOLDER [--write | --check] [--recursive]

Without a mode flag the index text goes to stdout. `--write` writes
`FOLDER/index.md`; `--check` compares the existing index with the folder and
exits 1 when the index is missing, lists a file that is gone, or misses a file
that exists. `--recursive` does the same for every subfolder, all depths.

The index is Markdown: a heading, one row per file directly inside the folder,
and, when subfolders exist, the number of files below each of them.

    # Index of trip

    | Document | Kind | Date | First sentence |
    |---|---|---|---|
    | [2026-01-02 plan.md](<2026-01-02 plan.md>) | plan | 2026-01-02 | Book the train. |

    | Folder | Files |
    |---|---|
    | [receipts](<receipts/index.md>) | 12 |

Hidden names, `__pycache__` and the index itself stay out of the listing, and
every row sorts by name as bytes, so the order does not depend on the locale.
"""
from __future__ import annotations

import os
import re
import sys
from argparse import ArgumentParser
from pathlib import Path

KINDS = frozenset(
    {
        "plan",
        "spec",
        "runbook",
        "reference",
        "brief",
        "analysis",
        "report",
        "decision",
        "letter",
        "record",
        "prompt",
        "count",
    }
)
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
WORD_SPLIT = re.compile(r"[^A-Za-z0-9]+")
ROW_LINK = re.compile(r"^\|\s*\[[^\]]*\]\(<([^>]*)>\)")
SKIP_DIRS = frozenset({"__pycache__"})
TEXT_SUFFIXES = frozenset({".md", ".txt"})
MAX_SENTENCE = 120


def sort_key(path: Path) -> bytes:
    return os.fsencode(path.name)


def visible_dirs(folder: Path) -> list[Path]:
    return sorted(
        (
            p
            for p in folder.iterdir()
            if p.is_dir() and not p.name.startswith(".") and p.name not in SKIP_DIRS
        ),
        key=sort_key,
    )


def visible_files(folder: Path) -> list[Path]:
    return sorted(
        (
            p
            for p in folder.iterdir()
            if p.is_file()
            and not p.name.startswith(".")
            and p.name != "index.md"
        ),
        key=sort_key,
    )


def kind_of(name: str) -> str:
    words = [w for w in WORD_SPLIT.split(Path(name).stem) if w]
    if words and words[-1].lower() in KINDS:
        return words[-1].lower()
    return "-"


def date_of(name: str) -> str:
    leading = DATE.match(name)
    if leading:
        return leading.group(0)
    anywhere = DATE.search(name)
    return anywhere.group(0) if anywhere else "-"


def first_sentence(path: Path) -> str:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return "-"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "-"
    in_comment = False
    for raw in text.splitlines():
        line = raw.strip()
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if not line or line.startswith("#"):
            continue
        if line.startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        if line.startswith("|"):
            continue
        line = line.replace("|", "/")
        stop = line.find(". ")
        if stop != -1:
            line = line[: stop + 1]
        return line[:MAX_SENTENCE].strip()
    return "-"


def count_files(folder: Path) -> int:
    total = 0
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
        total += sum(1 for f in filenames if not f.startswith(".") and f != "index.md")
    return total


def document_table(folder: Path) -> list[str]:
    rows = ["| Document | Kind | Date | First sentence |", "|---|---|---|---|"]
    for path in visible_files(folder):
        name = path.name
        rows.append(
            f"| [{name}](<{name}>) | {kind_of(name)} | {date_of(name)} | {first_sentence(path)} |"
        )
    return rows


def folder_table(folder: Path) -> list[str]:
    rows = ["| Folder | Files |", "|---|---|"]
    for sub in visible_dirs(folder):
        label = f"[{sub.name}](<{sub.name}/index.md>)" if (sub / "index.md").is_file() else sub.name
        rows.append(f"| {label} | {count_files(sub)} |")
    return rows


def build_index(folder: Path) -> str:
    lines = [f"# Index of {folder.name or folder}", ""]
    lines.extend(document_table(folder))
    subfolders = visible_dirs(folder)
    if subfolders:
        lines.append("")
        lines.extend(folder_table(folder))
    return "\n".join(lines) + "\n"


def listed_files(index: Path) -> list[str]:
    names: list[str] = []
    text = index.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        match = ROW_LINK.match(line)
        if not match:
            continue
        target = match.group(1)
        if "/" not in target:
            names.append(target)
    return names


def check(folder: Path) -> list[str]:
    index = folder / "index.md"
    if not index.is_file():
        return [f"missing index: {index}"]
    present = {p.name for p in visible_files(folder)}
    listed = listed_files(index)
    problems = [f"no longer present: {name}" for name in listed if name not in present]
    problems.extend(f"missing from index: {name}" for name in sorted(present - set(listed)))
    return problems


def targets(folder: Path, recursive: bool) -> list[Path]:
    # Children first, so a parent index links the child index written beside it.
    found: list[Path] = []
    if recursive:
        for sub in visible_dirs(folder):
            found.extend(targets(sub, True))
    found.append(folder)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(
        description="Build or check the index of a documents folder."
    )
    parser.add_argument("folder", type=Path, help="the folder to index")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="write FOLDER/index.md")
    mode.add_argument("--check", action="store_true", help="report differences, exit 1 on any")
    parser.add_argument(
        "--recursive", action="store_true", help="also index every subfolder, all depths"
    )
    args = parser.parse_args(argv)
    folder: Path = args.folder
    if not folder.is_dir():
        print(f"not a folder: {folder}", file=sys.stderr)
        return 2

    if args.write:
        for target in targets(folder, args.recursive):
            (target / "index.md").write_text(build_index(target), encoding="utf-8")
        return 0

    if args.check:
        problems: list[str] = []
        for target in targets(folder, args.recursive):
            problems.extend(check(target))
        for problem in problems:
            print(problem)
        return 1 if problems else 0

    sys.stdout.write(build_index(folder))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
