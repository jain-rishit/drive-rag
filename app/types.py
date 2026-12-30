from dataclasses import dataclass
from typing import Protocol

import numpy as np

PDF = "application/pdf"
TEXT = "text/plain"
DOC = "application/vnd.google-apps.document"
FOLDER = "application/vnd.google-apps.folder"


class ServiceError(Exception):
    """An operational message safe to display in the API and local UI."""

    def __init__(self, message: str, status: int = 503):
        self.status = status
        super().__init__(message)


class DocumentError(Exception):
    """A problem with one file. Other files can still be indexed."""


@dataclass(frozen=True, slots=True)
class Document:
    doc_id: str
    file_name: str
    mime_type: str
    version: str
    source: str = "gdrive"


@dataclass(frozen=True, slots=True)
class Chunk:
    doc_id: str
    position: int
    text: str
    page: int | None = None


@dataclass(frozen=True, slots=True)
class Hit:
    chunk: Chunk
    file_name: str
    score: float


@dataclass(frozen=True, slots=True)
class Indexed:
    document: Document
    chunks: list[Chunk]
    vectors: np.ndarray


class Connector(Protocol):
    async def list_files(self) -> list[Document]: ...
    async def download(self, doc: Document) -> bytes: ...
