"""Every docs folder carries an index that matches its files."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INDEX_TOOL = REPO_ROOT / "scripts" / "docs_index.py"

pytestmark = pytest.mark.skipif(
    not INDEX_TOOL.is_file(),
    reason=f"docs_index.py not found at {INDEX_TOOL}",
)

FOLDERS = [
    "docs",
    "docs/plans",
    "docs/runbooks",
    "docs/reports",
    "docs/analyses",
    "docs/archive",
    "docs/virtualfriend",
]


@pytest.mark.parametrize("folder", FOLDERS)
def test_index_matches_folder(folder: str) -> None:
    result = subprocess.run(
        [sys.executable, str(INDEX_TOOL), folder, "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"{folder}/index.md is out of date; rebuild it with "
        f"python3 {INDEX_TOOL} {folder} --write\n"
        f"{result.stdout}{result.stderr}"
    )
