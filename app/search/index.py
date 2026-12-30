"""Exact cosine search. A reader holds one immutable snapshot for its whole request."""

from collections import defaultdict
from datetime import datetime

import faiss
import numpy as np

from app.types import Chunk, Document, Hit, Indexed, ServiceError


class Snapshot:
    def __init__(self, entries: list[Indexed], synced_at: datetime | None = None):
        self.synced_at = synced_at
        self.documents: dict[str, Document] = {}
        self.chunks: list[Chunk] = []
        self.rows: dict[str, list[int]] = defaultdict(list)
        self.index = None
        for entry in entries:
            doc = entry.document
            self.documents[doc.doc_id] = doc
            vectors = np.ascontiguousarray(entry.vectors, dtype=np.float32)
            if self.index is None:
                self.index = faiss.IndexFlatIP(vectors.shape[1])
            if len(vectors) != len(entry.chunks) or vectors.shape[1] != self.index.d:
                raise ServiceError("Incompatible embeddings. Use a new data directory and resync.")
            self.index.add(vectors)
            for chunk in entry.chunks:
                self.rows[doc.doc_id].append(len(self.chunks))
                self.chunks.append(chunk)

    def search(
        self,
        vector: np.ndarray,
        k: int,
        threshold: float,
        doc_id: str | None = None,
        file_name: str | None = None,
    ) -> list[Hit]:
        if self.index is None:
            return []
        if len(vector) != self.index.d:
            raise ServiceError("Embedding dimension changed. Use a new data directory and resync.")
        params = None
        if doc_id or file_name:
            allowed = [
                row
                for doc in self.documents.values()
                if (not doc_id or doc.doc_id == doc_id)
                and (not file_name or doc.file_name == file_name)
                for row in self.rows[doc.doc_id]
            ]
            if not allowed:
                return []
            selector = faiss.IDSelectorBatch(np.asarray(allowed, dtype=np.int64))
            params = faiss.SearchParameters(sel=selector)
        scores, ids = self.index.search(vector.reshape(1, -1), k, params=params)
        hits = []
        # Avoid filling a short context window with much weaker matches.
        floor = max(threshold, float(scores[0, 0]) - 0.10)
        for score, row in zip(scores[0], ids[0], strict=True):
            if row < 0 or score < floor:
                continue
            chunk = self.chunks[row]
            hits.append(Hit(chunk, self.documents[chunk.doc_id].file_name, float(score)))
        return hits
