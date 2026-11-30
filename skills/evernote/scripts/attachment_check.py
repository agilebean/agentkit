#!/usr/bin/env python3
"""Check that a note's attachment label names the document the file really is.

Failure 282: a note filed the contract "선우 VVIP 약정서 (서명완료)" under the
label "Text 1 내용증명", and Text 1 was the termination letter. The file went in
by the slot its name filled, and nothing compared the file with its label. The
same session wrote an enclosure line that named evidence no envelope held.

    python3 attachment_check.py --note NOTE --label "LABEL" --file ATTACHMENT

`--note` is the ENML a get_note returns (it contains `<en-note`) or a markdown
file. A note's documents are its code blocks: in ENML a div whose style has
`--en-codeblock:true`, its child divs as lines; in markdown the fenced ``` blocks.
A document's name is its first non-empty line and its opening its first three.

Every document whose name occurs in the label and is at least two characters
long has each line of its opening in the attachment's text, whitespace removed
on both sides. A PDF is read through pypdf, page by page; a
.txt or .md file as UTF-8. Exit 0 prints a PASS line; exit 1 names the label,
the document, the first opening line the file lacks and the file's own first
line. A PDF with no extractable text fails as unchecked, since its label cannot
be compared with anything.
"""
from __future__ import annotations

import argparse
import re
import sys
from argparse import ArgumentParser
from html.parser import HTMLParser
from pathlib import Path

PASS = "PASS"
FAIL = "FAIL"


def _squeeze(text: str) -> str:
    """The text with every whitespace removed, since a PDF breaks lines inside
    a sentence and a label wraps."""
    return re.sub(r"\s+", "", text)


class _CodeBlocks(HTMLParser):
    """The note's code-block divs as lists of lines."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[list[str]] = []
        self._depth = 0
        self._block_depth: int | None = None
        self._lines: list[str] = []
        self._line: list[str] | None = None

    def _close_line(self) -> None:
        if self._line is not None:
            for part in "".join(self._line).split("\n"):
                self._lines.append(part.strip())
            self._line = None

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "div":
            self._depth += 1
            style = (dict(attrs).get("style") or "").replace(" ", "").lower()
            if self._block_depth is None and "--en-codeblock:true" in style:
                self._block_depth = self._depth
                self._lines = []
            elif self._block_depth is not None and self._depth == self._block_depth + 1:
                self._close_line()
                self._line = []
        elif tag == "br" and self._line is not None:
            self._line.append("\n")

    def handle_data(self, data: str) -> None:
        if self._line is not None:
            self._line.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "div":
            return
        if self._block_depth is not None:
            if self._depth == self._block_depth + 1:
                self._close_line()
            elif self._depth == self._block_depth:
                self._close_line()
                self.blocks.append(self._lines)
                self._lines = []
                self._block_depth = None
        self._depth -= 1


def enml_documents(enml: str) -> list[list[str]]:
    parser = _CodeBlocks()
    parser.feed(enml)
    parser.close()
    return parser.blocks


def markdown_documents(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    lines: list[str] | None = None
    for raw in text.splitlines():
        if re.match(r"^\s*(?:```|~~~)", raw):
            if lines is None:
                lines = []
            else:
                blocks.append(lines)
                lines = None
        elif lines is not None:
            lines.append(raw.strip())
    if lines is not None:
        blocks.append(lines)
    return blocks


def note_documents(note: str) -> list[list[str]]:
    """The note's documents, from the ENML text or from a markdown file."""
    path = Path(note)
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    else:
        text = note
    if "<en-note" in text:
        return enml_documents(text)
    return markdown_documents(text)


def opening(lines: list[str]) -> list[str]:
    return [line for line in lines if line][:3]


def attachment_text(path: Path) -> str:
    """The file's text, or an empty string for a PDF with nothing to extract."""
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    return path.read_text(encoding="utf-8")


def check(note: str, label: str, file: Path) -> tuple[int, str]:
    """(exit code, the report line) for one label and one attachment."""
    if not file.exists():
        return 1, f"{FAIL}: {file} does not exist, so the label cannot be checked"

    documents = note_documents(note)
    text = attachment_text(file)
    if file.suffix.lower() == ".pdf" and not _squeeze(text):
        return 1, f"{FAIL}: {file} has no extractable text, so the label cannot be checked"

    squeezed_text = _squeeze(text)
    squeezed_label = _squeeze(label)
    named = [lines for lines in documents
             if len((lines and next((l for l in lines if l), "")) or "") >= 2
             and _squeeze(next(l for l in lines if l)) in squeezed_label]
    if not named:
        return 0, f"{PASS}: the label names no document of the note"

    for lines in named:
        name = next(l for l in lines if l)
        for line in opening(lines):
            if _squeeze(line) not in squeezed_text:
                first = next((l for l in text.splitlines() if l.strip()), "")
                return 1, (f"{FAIL}: the label \"{label}\" names the note's document \"{name}\", "
                           f"but its opening line \"{line}\" is not in {file.name}. "
                           f"The file opens with \"{first.strip()}\"")
    name = next(l for l in named[0] if l)
    return 0, f"{PASS}: the label \"{label}\" names the note's document \"{name}\", whose opening lines are in {file.name}"


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description="Check that an attachment's label names the document the file is.")
    parser.add_argument("--note", required=True, help="the ENML of a get_note call, or a markdown file")
    parser.add_argument("--label", required=True, help="the label the note gives the attachment")
    parser.add_argument("--file", required=True, type=Path, help="the attachment, .pdf, .txt or .md")
    args = parser.parse_args(argv)
    code, report = check(args.note, args.label, args.file)
    print(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
