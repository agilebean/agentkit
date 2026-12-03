"""The pointer tool for moved files: every form of a path, folders, exclusions and basenames."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "path_pointers", Path(__file__).parents[1] / "scripts" / "path_pointers.py"
)
pp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pp)


def build(tmp_path: Path, rows: list[str], repos: dict[str, dict[str, str]]) -> tuple[Path, Path]:
    """A fake repos home with the listed files, and a manifest beside it."""
    home = tmp_path / "repos"
    for repo, files in repos.items():
        for relative, text in files.items():
            path = home / repo / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    home.mkdir(exist_ok=True)
    manifest = tmp_path / "moves.tsv"
    manifest.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return home, manifest


def lines(capsys) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if line]


def test_every_pointer_form_is_found_and_rewritten_in_its_own_form(tmp_path: Path, capsys) -> None:
    note = (
        "short: docs/x.md\n"
        "long: socrates/docs/x.md\n"
        "slashed: prefix/socrates/docs/x.md\n"
        "tilde: ~/Software/Prototypes/socrates/docs/x.md\n"
        "absolute: /Users/anyone/Software/Prototypes/socrates/docs/x.md\n"
    )
    home, manifest = build(
        tmp_path,
        ["socrates/docs/x.md\tsocrates/notes/x.md"],
        {"socrates": {"docs/note.md": note}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--repos-home", str(home)]) == 0
    found = lines(capsys)
    assert len(found) == 5
    assert all(f"{path}:" in line for line in found)
    assert "docs/x.md -> notes/x.md" in found[0]
    assert "socrates/docs/x.md -> socrates/notes/x.md" in found[1]
    assert "socrates/docs/x.md -> socrates/notes/x.md" in found[2]
    assert "socrates/docs/x.md -> socrates/notes/x.md" in found[3]
    assert "socrates/docs/x.md -> socrates/notes/x.md" in found[4]

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "1 files changed" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == (
        "short: notes/x.md\n"
        "long: socrates/notes/x.md\n"
        "slashed: prefix/socrates/notes/x.md\n"
        "tilde: ~/Software/Prototypes/socrates/notes/x.md\n"
        "absolute: /Users/anyone/Software/Prototypes/socrates/notes/x.md\n"
    )


def test_percent20_and_literal_spaces_keep_the_form_they_were_written_in(tmp_path: Path, capsys) -> None:
    home, manifest = build(
        tmp_path,
        ["socrates/docs/with space.md\tsocrates/notes/with space.md"],
        {"socrates": {"docs/note.md": "docs/with%20space.md\ndocs/with space.md\n"}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "1 files changed" in capsys.readouterr().out
    # The %20 form becomes %20; the literal-space form stays literal.
    assert path.read_text(encoding="utf-8") == "notes/with%20space.md\nnotes/with space.md\n"


def test_a_folder_line_rewrites_every_path_below_it(tmp_path: Path, capsys) -> None:
    text = (
        "docs/old folder/a.md\n"
        "docs/old%20folder/b.md\n"
        "socrates/docs/old folder/c.md\n"
        "docs/old folder\n"
    )
    home, manifest = build(
        tmp_path,
        ["socrates/docs/old folder\tsocrates/docs/new folder"],
        {"socrates": {"docs/note.md": text}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "1 files changed" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == (
        "docs/new folder/a.md\n"
        "docs/new%20folder/b.md\n"
        "socrates/docs/new folder/c.md\n"
        "docs/new folder\n"
    )


def test_the_short_form_is_rewritten_only_inside_its_own_repository(tmp_path: Path, capsys) -> None:
    home, manifest = build(
        tmp_path,
        ["socrates/docs/x.md\tsocrates/notes/x.md"],
        {
            "socrates": {"docs/note.md": "docs/x.md\n"},
            "agentkit": {"docs/note.md": "docs/x.md\nsocrates/docs/x.md\n"},
        },
    )

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "2 files changed" in capsys.readouterr().out
    assert (home / "socrates" / "docs" / "note.md").read_text(encoding="utf-8") == "notes/x.md\n"
    # agentkit's own docs/x.md is untouched; its socrates/ pointer is cross-repo and rewritten.
    assert (home / "agentkit" / "docs" / "note.md").read_text(encoding="utf-8") == (
        "docs/x.md\nsocrates/notes/x.md\n"
    )


def test_the_longer_old_path_wins(tmp_path: Path, capsys) -> None:
    home, manifest = build(
        tmp_path,
        [
            "socrates/docs\tsocrates/whole",
            "socrates/docs/x.md\tsocrates/single/x.md",
        ],
        {"socrates": {"docs/note.md": "docs/x.md\ndocs/y.md\n"}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "1 files changed" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == "single/x.md\nwhole/y.md\n"


def test_check_reports_what_remains_and_its_exit_codes(tmp_path: Path, capsys) -> None:
    home, manifest = build(
        tmp_path,
        ["socrates/docs/x.md\tsocrates/notes/x.md"],
        {"socrates": {"docs/note.md": "see docs/x.md\n"}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--check", "--repos-home", str(home)]) == 1
    out = capsys.readouterr().out
    assert f"{path}:1: docs/x.md -> notes/x.md" in out

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    capsys.readouterr()
    assert pp.main([str(manifest), "--check", "--repos-home", str(home)]) == 0
    assert lines(capsys) == []


def test_default_mode_prints_pointers_and_exits_zero(tmp_path: Path, capsys) -> None:
    home, manifest = build(
        tmp_path,
        ["socrates/docs/x.md\tsocrates/notes/x.md"],
        {"socrates": {"docs/note.md": "docs/x.md\n"}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--repos-home", str(home)]) == 0
    assert lines(capsys) == [f"{path}:1: docs/x.md -> notes/x.md"]


def test_excluded_folders_large_files_and_binary_files_are_not_scanned(tmp_path: Path, capsys) -> None:
    text = "docs/x.md\n"
    excluded = {
        ".git/x.md": text,
        "node_modules/x.md": text,
        "__pycache__/x.md": text,
        "tmp/x.md": text,
        ".claude/worktrees/x.md": text,
    }
    home, manifest = build(
        tmp_path,
        ["socrates/docs/x.md\tsocrates/notes/x.md"],
        {"socrates": {"docs/note.md": text, "docs/ok.md": text, **excluded}},
    )
    (home / "socrates" / "docs" / "big.md").write_bytes(text.encode() + b"a" * (2 * 1024 * 1024))
    (home / "socrates" / "docs" / "binary.md").write_bytes(b"docs/x.md\n\x00")

    assert pp.main([str(manifest), "--repos-home", str(home)]) == 0
    found = lines(capsys)
    assert len(found) == 2
    assert all("/docs/note.md:" in line or "/docs/ok.md:" in line for line in found)


def test_a_basename_inside_a_pointer_span_is_not_reported_again(tmp_path: Path, capsys) -> None:
    # "steps.md" starts after a space in the longer path, so it is also a bare-name match;
    # it sits inside that pointer's span and must not be reported a second time.
    old = "socrates/docs/2026-05-16 next steps.md"
    new = "socrates/agent/records/2026-05-16 next steps.md"
    home, manifest = build(
        tmp_path,
        [f"{old}\t{new}", "socrates/docs/steps.md\tsocrates/notes/steps.md"],
        {"socrates": {"docs/note.md": f"{old}\n"}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--repos-home", str(home)]) == 0
    assert lines(capsys) == [f"{path}:1: {old} -> {new}"]


def test_a_basename_alone_is_reported_but_never_rewritten(tmp_path: Path, capsys) -> None:
    home, manifest = build(
        tmp_path,
        ["socrates/docs/x.md\tsocrates/notes/x.md"],
        {"socrates": {"docs/note.md": "see x.md for details\nother/x.md\n"}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--repos-home", str(home)]) == 0
    assert lines(capsys) == [f"{path}:1: basename only: x.md"]

    assert pp.main([str(manifest), "--check", "--repos-home", str(home)]) == 0
    capsys.readouterr()
    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "0 files changed" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == "see x.md for details\nother/x.md\n"


def test_a_pointer_written_only_with_percent20_is_not_skipped(tmp_path: Path, capsys) -> None:
    # The file-name prefilter must accept %20: "with space.md" is written nowhere literally here.
    home, manifest = build(
        tmp_path,
        ["socrates/docs/with space.md\tsocrates/notes/with space.md"],
        {"socrates": {"docs/note.md": "see docs/with%20space.md\n"}},
    )
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--repos-home", str(home)]) == 0
    assert lines(capsys) == [f"{path}:1: docs/with%20space.md -> notes/with%20space.md"]

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "1 files changed" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == "see notes/with%20space.md\n"


def test_every_move_is_matched_in_one_pass_with_the_longest_path_first(tmp_path: Path, capsys) -> None:
    # Twenty moves at once: each old path and folder, and no move may shadow another.
    rows = [f"socrates/docs/f{number:02d}.md\tsocrates/notes/f{number:02d}.md" for number in range(20)]
    text = "".join(f"docs/f{number:02d}.md\n" for number in range(20))
    home, manifest = build(tmp_path, rows, {"socrates": {"docs/note.md": text}})
    path = home / "socrates" / "docs" / "note.md"

    assert pp.main([str(manifest), "--apply", "--repos-home", str(home)]) == 0
    assert "1 files changed" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == "".join(
        f"notes/f{number:02d}.md\n" for number in range(20)
    )
