"""Preserve document order, page numbers and natural boundaries when possible."""

import re
import unicodedata
from io import BytesIO

from pypdf import PdfReader

from app.types import PDF, Chunk, Document, DocumentError


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _units(text: str, limit: int):
    for paragraph in text.split("\n\n"):
        if not paragraph:
            continue
        if len(paragraph) <= limit:
            yield paragraph
            continue
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", paragraph):
            while len(sentence) > limit:
                end = sentence.rfind(" ", 0, limit + 1)
                if end <= 0:
                    end = limit
                yield sentence[:end]
                sentence = sentence[end:].lstrip()
            if sentence:
                yield sentence


def split_text(text: str, limit: int = 1250, overlap: int = 180):
    """Pack paragraphs or sentences. Carry complete trailing units if they fit."""
    if not 0 <= overlap < limit:
        raise ValueError("Overlap must be non-negative and smaller than the chunk limit.")
    window = []
    size = 0
    for unit in _units(text, limit):
        if window and size + 2 + len(unit) > limit:
            yield "\n\n".join(window)
            while window and (size > overlap or size + 2 + len(unit) > limit):
                size -= len(window.pop(0)) + (2 if window else 0)
        size += len(unit) + (2 if window else 0)
        window.append(unit)
    if window:
        yield "\n\n".join(window)


def extract(doc: Document, raw: bytes) -> list[Chunk]:
    chunks = []
    try:
        if doc.mime_type == PDF:
            reader = PdfReader(BytesIO(raw))
            if reader.is_encrypted and not reader.decrypt(""):
                raise DocumentError("This PDF is password protected.")
            pages = ((n, p.extract_text()) for n, p in enumerate(reader.pages, 1))
        else:
            codec = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            pages = [(None, raw.decode(codec))]
        for page, text in pages:
            for part in split_text(normalize(text)):
                chunks.append(Chunk(doc.doc_id, len(chunks), part, page))
    except DocumentError:
        raise
    except UnicodeError as exc:
        raise DocumentError("Save this text file as UTF-8 and retry.") from exc
    except Exception as exc:
        # Malformed PDFs can raise several exceptions outside pypdf's hierarchy.
        raise DocumentError("This document could not be parsed.") from exc
    if not chunks:
        raise DocumentError("No readable text. Scanned PDFs require OCR.")
    return chunks
