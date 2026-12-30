import asyncio
from hashlib import sha256
from pathlib import Path

from app.config import ROOT
from app.types import PDF, TEXT, Document, DocumentError


class SampleLibrary:
    """Local fixtures use the same ingestion and retrieval path as Drive."""

    def __init__(self, folder: Path = ROOT / "sample"):
        self.folder = folder

    def _scan(self) -> list[Document]:
        types = {".txt": TEXT, ".pdf": PDF}
        return [
            Document(
                path.name,
                path.name,
                types[path.suffix],
                sha256(path.read_bytes()).hexdigest(),
                "sample",
            )
            for path in sorted(self.folder.iterdir())
            if path.suffix in types and path.is_file() and not path.is_symlink()
        ]

    async def list_files(self) -> list[Document]:
        return await asyncio.to_thread(self._scan)

    async def download(self, doc: Document) -> bytes:
        try:
            return await asyncio.to_thread((self.folder / doc.doc_id).read_bytes)
        except OSError as exc:
            raise DocumentError("The sample file could not be read.") from exc
