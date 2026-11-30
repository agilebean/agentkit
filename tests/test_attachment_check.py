"""The attachment label check (skills/evernote/scripts/attachment_check.py).

Failure 282: a note filed the contract under "Text 1 내용증명", the label of the
termination letter, and nothing compared the file with its label. These tests
hold the contract of the check: the note's documents come from its code blocks,
a label that names a document must open that way in the file, and the EPUB-free
PDF path is tested with a PDF built in the test.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "skills" / "evernote" / "scripts" / "attachment_check.py"
_spec = importlib.util.spec_from_file_location("attachment_check", SCRIPT_PATH)
assert _spec and _spec.loader
ac = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ac)

LETTER = (
    "내용증명\n"
    "\n"
    "수신: 주식회사 선우 (㈜선우)\n"
    "주소: 서울특별시 종로구 평창문화로 108, 2층\n"
    "발신: 소재한\n"
)
CONTRACT = (
    "선우 VIP 커플매니저매칭 서비스 이용 개별약정서\n"
    "본인은 회사 ㈜선우와 아래와 같이 약정합니다.\n"
    "계약서 서명 이후에는 환불이 불가합니다. 내용증명은 별도로 발송합니다.\n"
)
GOOD_LABEL = "Text 1 내용증명: the termination letter"
CONTRACT_LABEL = "Text 1 내용증명: 개별약정서 (서명완료)"
EVIDENCE_LABEL = "Text 2 evidence (증거): 개별약정서 (서명완료)"

ENML_NOTE = (
    "<en-note>"
    "<div>Attachments</div>"
    '<div style="--en-codeblock:true; box-sizing: border-box;"><div>내용증명</div>'
    "<div><br/></div>"
    "<div>수신: 주식회사 선우 (㈜선우)</div>"
    "<div>주소: 서울특별시 종로구 평창문화로 108, 2층</div>"
    "<div>발신: 소재한</div></div>"
    "</en-note>"
)

MD_NOTE = (
    "# Attachments\n"
    "\n"
    "```\n"
    "내용증명\n"
    "\n"
    "수신: 주식회사 선우 (㈜선우)\n"
    "주소: 서울특별시 종로구 평창문화로 108, 2층\n"
    "발신: 소재한\n"
    "```\n"
)


def _files(tmp_path):
    letter = tmp_path / "letter.txt"
    letter.write_text(LETTER, encoding="utf-8")
    contract = tmp_path / "contract.txt"
    contract.write_text(CONTRACT, encoding="utf-8")
    return letter, contract


def _run(note, label, path):
    return ac.main(["--note", note, "--label", label, "--file", str(path)])


def test_enml_note_contract_file_under_the_letter_label_fails(tmp_path, capsys) -> None:
    _letter, contract = _files(tmp_path)
    assert _run(ENML_NOTE, CONTRACT_LABEL, contract) == 1
    out = capsys.readouterr().out
    assert CONTRACT_LABEL in out
    assert "내용증명" in out
    assert "수신: 주식회사 선우 (㈜선우)" in out
    assert "The file opens with" in out
    assert CONTRACT.splitlines()[0] in out


def test_enml_note_letter_file_under_the_letter_label_passes(tmp_path, capsys) -> None:
    letter, _contract = _files(tmp_path)
    assert _run(ENML_NOTE, GOOD_LABEL, letter) == 0
    assert "PASS" in capsys.readouterr().out


def test_a_label_that_names_no_document_passes(tmp_path, capsys) -> None:
    _letter, contract = _files(tmp_path)
    assert _run(ENML_NOTE, EVIDENCE_LABEL, contract) == 0
    assert "the label names no document of the note" in capsys.readouterr().out


def test_markdown_note_contract_file_under_the_letter_label_fails(tmp_path) -> None:
    _letter, contract = _files(tmp_path)
    assert _run(MD_NOTE, CONTRACT_LABEL, contract) == 1


def test_markdown_note_letter_file_under_the_letter_label_passes(tmp_path) -> None:
    letter, _contract = _files(tmp_path)
    assert _run(MD_NOTE, GOOD_LABEL, letter) == 0


def test_a_markdown_file_note_is_read_from_its_path(tmp_path) -> None:
    letter, _contract = _files(tmp_path)
    note = tmp_path / "note.md"
    note.write_text(MD_NOTE, encoding="utf-8")
    assert _run(str(note), GOOD_LABEL, letter) == 0
    assert _run(str(note), CONTRACT_LABEL, tmp_path / "contract.txt") == 1


def _pdf(path, lines):
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path))
    y = 800
    for line in lines:
        c.drawString(72, y, line)
        y -= 20
    c.save()
    return path


def test_a_pdf_whose_text_opens_the_document_passes(tmp_path) -> None:
    note = "```\nAgreement\nParty: Sunoo Inc.\nAmount: USD 5500\n```\n"
    pdf = _pdf(tmp_path / "agreement.pdf", ["Agreement", "Party: Sunoo Inc.", "Amount: USD 5500"])
    assert ac.main(["--note", note, "--label", "Text 2 Agreement (signed)", "--file", str(pdf)]) == 0


def test_a_pdf_that_does_not_open_the_document_fails(tmp_path, capsys) -> None:
    note = "```\nAgreement\nParty: Sunoo Inc.\nAmount: USD 5500\n```\n"
    pdf = _pdf(tmp_path / "other.pdf", ["Termination letter", "To: Sunoo Inc."])
    assert ac.main(["--note", note, "--label", "Text 1 Agreement", "--file", str(pdf)]) == 1
    out = capsys.readouterr().out
    assert '"Agreement"' in out
    assert "Termination letter" in out


def test_a_pdf_without_text_fails_with_its_reason(tmp_path, capsys) -> None:
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "blank.pdf"
    canvas.Canvas(str(pdf)).save()
    note = "```\nAgreement\nParty: Sunoo Inc.\n```\n"
    assert ac.main(["--note", note, "--label", "Text 1 Agreement", "--file", str(pdf)]) == 1
    assert "no extractable text, so the label cannot be checked" in capsys.readouterr().out


AFFINITY = Path("/Users/chaehan/Library/CloudStorage/GoogleDrive-chaehan.so@virtualfriend.chat/"
                "My Drive/1 Projects/Affinity")
SOCRATES_DOCS = Path("/Users/chaehan/Software/Prototypes/socrates/docs")


def _real_note() -> Path | None:
    """The 2026-11-30 filings note, found by its date since its name is private."""
    for path in sorted(SOCRATES_DOCS.glob("2026-11-30 *.md")):
        if "내용증명" in path.read_text(encoding="utf-8"):
            return path
    return None


REAL_CONTRACT = AFFINITY / "2026-06-30 선우 VVIP 약정서 (서명완료).pdf"
REAL_LETTER = AFFINITY / "2026-11-30 내용증명.pdf"


# `private` declares the host dependency; a Mac with socrates checked out and the
# Drive folder unmounted skips here, since a missing file is not a defect of the check.
FILINGS_SKIP = "the 2026-11-30 filings are not on this machine"


@pytest.fixture
def filings_note():
    """The private note, read only by the private test that needs it.

    Reading it at import made the module reach the socrates checkout during
    collection, where no marker can exempt it.
    """
    note = _real_note()
    if not (note and note.exists() and REAL_CONTRACT.exists() and REAL_LETTER.exists()):
        pytest.skip(FILINGS_SKIP)
    return note


@pytest.mark.private
def test_the_2026_11_30_note_labels_its_texts(filings_note) -> None:
    note = str(filings_note)
    assert ac.main(["--note", note, "--label", CONTRACT_LABEL, "--file", str(REAL_CONTRACT)]) == 1
    assert ac.main(["--note", note, "--label", GOOD_LABEL, "--file", str(REAL_LETTER)]) == 0
