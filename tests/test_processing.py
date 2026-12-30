from io import BytesIO

import pytest
from pypdf import PdfWriter

from app.config import ROOT
from app.processing.evidence import verify
from app.processing.text import extract, normalize, split_text
from app.types import DOC, PDF, TEXT, Chunk, Document, DocumentError, Hit


def test_normalization():
    assert normalize("  ﬁle\r\n  A\t  B\x00\r\n\n\nend\u00ad  ") == "file\nA B\n\nend"


def test_split_boundaries_and_overlap():
    text = "First paragraph.\n\nShared.\n\nThird paragraph."
    chunks = list(split_text(text, limit=26, overlap=8))
    assert chunks == ["First paragraph.\n\nShared.", "Shared.\n\nThird paragraph."]
    assert list(split_text("A sentence. Second. Third.", 15, 0)) == [
        "A sentence.",
        "Second.\n\nThird.",
    ]


def test_long_tokens_are_bounded_without_losing_text():
    chunks = list(split_text("X" * 3001, limit=1200, overlap=0))
    assert list(map(len, chunks)) == [1200, 1200, 601]
    assert "".join(chunks) == "X" * 3001


@pytest.mark.parametrize(("mime", "codec"), [(DOC, "utf-8-sig"), (TEXT, "utf-16")])
def test_plain_text_and_doc_export(mime, codec):
    doc = Document("abc", "My file", mime, "1")
    assert extract(doc, "Café  expenses".encode(codec)) == [Chunk("abc", 0, "Café expenses")]


def test_pdf_page_citations():
    writer = PdfWriter()
    writer.append(ROOT / "sample/Refund Policy.pdf")
    writer.append(ROOT / "sample/Compliance Handbook.pdf")
    stream = BytesIO()
    writer.write(stream)
    chunks = extract(Document("pdf", "Example", PDF, "2"), stream.getvalue())
    assert [chunk.page for chunk in chunks] == [1, 2]
    assert "30 calendar days" in chunks[0].text
    assert "24 hours" in chunks[1].text


@pytest.mark.parametrize(("mime", "raw"), [(PDF, b"bad pdf"), (TEXT, b" \n "), (TEXT, b"\xff")])
def test_malformed_files_are_reported_individually(mime, raw):
    with pytest.raises(DocumentError):
        extract(Document("doc", "Test", mime, "1"), raw)


def test_answer_contains_only_original_sentences():
    original = "Gift cards and custom orders are non-refundable."
    hit = Hit(Chunk("abc", 0, original), "Policies.pdf", 0.9)
    assert verify("Yes, gift cards and custom orders are non-refundable.", [1], [hit]) == [
        (original, hit)
    ]
    assert verify("This purchase is free.", [1], [hit]) == []
    assert verify(original, [99], [hit]) == []
    assert verify(original, [], [hit]) == []
    assert verify(original + " Invented sentence.", [1], [hit]) == []
