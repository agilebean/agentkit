import importlib.util
import subprocess
import sys
from pathlib import Path

_p = Path(__file__).resolve().parents[1] / "scripts/docs_index.py"
_spec = importlib.util.spec_from_file_location("docs_index", _p)
di = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(di)


def run(*args: object):
    return subprocess.run(
        [sys.executable, str(_p), *[str(a) for a in args]],
        capture_output=True,
        text=True,
    )


def test_header_and_row_with_space(tmp_path: Path) -> None:
    (tmp_path / "2026-01-02 quarterly plan.md").write_text("Plan the quarter.\n")
    lines = di.build_index(tmp_path).splitlines()
    assert lines[0] == f"# Index of {tmp_path.name}"
    assert lines[1] == ""
    assert lines[2] == "| Document | Kind | Date | First sentence |"
    assert lines[3] == "|---|---|---|---|"
    assert lines[4] == (
        "| [2026-01-02 quarterly plan.md](<2026-01-02 quarterly plan.md>)"
        " | plan | 2026-01-02 | Plan the quarter. |"
    )


def test_kind_and_date_extraction(tmp_path: Path) -> None:
    (tmp_path / "2026-02-03 spec.md").write_text("Spec body.\n")
    (tmp_path / "meeting 2026-03-04 brief.txt").write_text("Brief body.\n")
    (tmp_path / "diary.md").write_text("Diary body.\n")
    rows = [line for line in di.build_index(tmp_path).splitlines() if line.startswith("| [")]
    assert rows == [
        "| [2026-02-03 spec.md](<2026-02-03 spec.md>) | spec | 2026-02-03 | Spec body. |",
        "| [diary.md](<diary.md>) | - | - | Diary body. |",
        "| [meeting 2026-03-04 brief.txt](<meeting 2026-03-04 brief.txt>)"
        " | brief | 2026-03-04 | Brief body. |",
    ]


def test_first_sentence_rules(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("# Heading\n\n<!-- note -->\n\nReal first. Second.\n")
    (tmp_path / "b.md").write_text("| Name | Value |\n|---|---|\n\nAfter table. More.\n")
    (tmp_path / "c.md").write_text("One. Two. Three.\n")
    long_line = "x" * 150
    (tmp_path / "d.md").write_text(long_line + "\n")
    (tmp_path / "e.md").write_text("pipes | stay / out\n")
    (tmp_path / "f.pdf").write_text("binary\n")
    cells = {
        line.split(" | ")[0].split("[")[1].split("]")[0]: line.split(" | ")[-1].rstrip(" |")
        for line in di.build_index(tmp_path).splitlines()
        if line.startswith("| [")
    }
    assert cells["a.md"] == "Real first."
    assert cells["b.md"] == "After table."
    assert cells["c.md"] == "One."
    assert cells["d.md"] == long_line[:120]
    assert cells["e.md"] == "pipes / stay / out"
    assert cells["f.pdf"] == "-"


def test_hidden_and_index_excluded(tmp_path: Path) -> None:
    (tmp_path / ".secret.md").write_text("Hidden body.\n")
    (tmp_path / "index.md").write_text("# Index of old\n")
    (tmp_path / "a.md").write_text("Shown body.\n")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "cached.md").write_text("Cached body.\n")
    rows = [line for line in di.build_index(tmp_path).splitlines() if line.startswith("| [")]
    assert rows == ["| [a.md](<a.md>) | - | - | Shown body. |"]


def test_subfolder_table_counts_two_depths(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    (sub / "deep").mkdir(parents=True)
    (sub / "one.md").write_text("One.\n")
    (sub / "two.md").write_text("Two.\n")
    (sub / "deep" / "three.md").write_text("Three.\n")
    (sub / "index.md").write_text("# Index of sub\n")
    (tmp_path / "other").mkdir()
    lines = di.build_index(tmp_path).splitlines()
    assert "| Folder | Files |" in lines
    assert "| [sub](<sub/index.md>) | 3 |" in lines
    assert "| other | 0 |" in lines


def test_recursive_writes_every_subfolder(tmp_path: Path) -> None:
    sub = tmp_path / "sub"
    deep = sub / "deep"
    deep.mkdir(parents=True)
    (sub / "one.md").write_text("One.\n")
    (deep / "three.md").write_text("Three.\n")
    result = run(tmp_path, "--write", "--recursive")
    assert result.returncode == 0
    assert (tmp_path / "index.md").read_text().splitlines()[0] == f"# Index of {tmp_path.name}"
    assert (sub / "index.md").read_text().splitlines()[0] == "# Index of sub"
    assert "| [deep](<deep/index.md>) | 1 |" in (sub / "index.md").read_text().splitlines()
    assert (deep / "index.md").read_text().splitlines()[0] == "# Index of deep"


def test_write_then_check_exits_zero(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("Body.\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.md").write_text("Body.\n")
    assert run(tmp_path, "--write", "--recursive").returncode == 0
    checked = run(tmp_path, "--check", "--recursive")
    assert checked.returncode == 0
    assert checked.stdout == ""


def test_check_exits_one_when_index_missing(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("Body.\n")
    checked = run(tmp_path, "--check")
    assert checked.returncode == 1
    assert "missing index" in checked.stdout


def test_check_exits_one_after_adding_and_deleting(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("Body.\n")
    assert run(tmp_path, "--write").returncode == 0
    (tmp_path / "b.md").write_text("Body.\n")
    added = run(tmp_path, "--check")
    assert added.returncode == 1
    assert "missing from index: b.md" in added.stdout
    (tmp_path / "a.md").unlink()
    (tmp_path / "b.md").unlink()
    deleted = run(tmp_path, "--check")
    assert deleted.returncode == 1
    assert "no longer present: a.md" in deleted.stdout
