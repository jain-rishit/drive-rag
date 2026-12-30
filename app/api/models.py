from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Filters(Input):
    doc_id: str | None = Field(None, min_length=1, max_length=512)
    file_name: str | None = Field(None, min_length=1, max_length=1024)


class Question(Input):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(4, ge=1, le=6)
    filters: Filters = Field(default_factory=Filters)


class Citation(BaseModel):
    doc_id: str
    file_name: str
    source: str
    page: int | None
    position: int
    excerpt: str
    score: float


class Answer(BaseModel):
    answer: str
    sources: list[str]
    citations: list[Citation]


class Issue(BaseModel):
    file_name: str
    reason: str


class SyncResult(BaseModel):
    mode: Literal["gdrive", "sample"]
    indexed: int
    unchanged: int
    deleted: int
    failed: list[Issue]
    chunks: int


class FileInfo(BaseModel):
    doc_id: str
    file_name: str
    mime_type: str
    source: str
    chunks: int


class LibraryInfo(BaseModel):
    mode: Literal["gdrive", "sample"]
    documents: list[FileInfo]
    synced_at: datetime | None
    syncing: bool
    model: str
    issues: list[Issue]
    message: str | None
