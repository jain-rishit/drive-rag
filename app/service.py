"""Incremental indexing and citation-backed question answering."""

import asyncio
from collections import OrderedDict

import numpy as np

from app.api.models import Answer, Citation, FileInfo, Issue, LibraryInfo, Question, SyncResult
from app.config import Settings
from app.embedding.ollama import Ollama
from app.processing.evidence import verify
from app.processing.text import extract
from app.search.index import Snapshot
from app.search.store import Store
from app.types import Chunk, Connector, Document, DocumentError, Indexed, ServiceError

NO_EVIDENCE = "I couldn't find an answer in the selected documents."


class Library:
    def __init__(self, config: Settings, connector: Connector, models: Ollama, store: Store):
        self.config = config
        self.connector = connector
        self.models = models
        self.store = store
        self.snapshot = Snapshot([])
        self._sync_lock = asyncio.Lock()
        self._cache: OrderedDict[tuple, Answer] = OrderedDict()
        self.issues: list[Issue] = []
        self.message: str | None = None

    async def start(self):
        self.snapshot = await asyncio.to_thread(self.store.load)
        if self.config.mode == "sample" and not self.snapshot.documents:
            try:
                await self.sync()
            except ServiceError as exc:
                # Keep the setup screen and sync endpoint available before models are installed.
                self.message = str(exc)

    def info(self) -> LibraryInfo:
        view = self.snapshot
        return LibraryInfo(
            mode=self.config.mode,
            model=self.config.chat_model,
            synced_at=view.synced_at,
            syncing=self._sync_lock.locked(),
            issues=self.issues,
            message=self.message,
            documents=[
                FileInfo(
                    doc_id=d.doc_id,
                    file_name=d.file_name,
                    mime_type=d.mime_type,
                    source=d.source,
                    chunks=len(view.rows[d.doc_id]),
                )
                for d in view.documents.values()
            ],
        )

    async def _parse(self, doc: Document) -> list[Chunk] | Issue:
        try:
            raw = await self.connector.download(doc)
            return await asyncio.to_thread(extract, doc, raw)
        except DocumentError as exc:
            return Issue(file_name=doc.file_name, reason=str(exc))

    async def _prepare(self, changed: list[Document]) -> tuple[list[Indexed], list[Issue]]:
        updates, failed = [], []
        width, batch = self.config.sync_concurrency, self.config.batch_size
        for i in range(0, len(changed), width):
            group = changed[i : i + width]
            parsed = await asyncio.gather(*(self._parse(d) for d in group), return_exceptions=True)
            docs, texts = [], []
            for doc, chunks in zip(group, parsed, strict=True):
                if isinstance(chunks, BaseException):
                    raise chunks
                if isinstance(chunks, Issue):
                    failed.append(chunks)
                    continue
                docs.append((doc, chunks))
                texts.extend(f"{doc.file_name}\n{chunk.text}" for chunk in chunks)
            if texts:
                vectors = np.concatenate(
                    [
                        await self.models.embed(texts[j : j + batch])
                        for j in range(0, len(texts), batch)
                    ]
                )
                offset = 0
                for doc, chunks in docs:
                    end = offset + len(chunks)
                    updates.append(Indexed(doc, chunks, vectors[offset:end]))
                    offset = end
        return updates, failed

    async def sync(self) -> SyncResult:
        if self._sync_lock.locked():
            raise ServiceError("A sync is already running.", 409)
        async with self._sync_lock:
            current = self.snapshot.documents
            incoming = {doc.doc_id: doc for doc in await self.connector.list_files()}
            changed = [d for d in incoming.values() if current.get(d.doc_id) != d]
            deleted = current.keys() - incoming.keys()
            updates, failed = await self._prepare(changed)
            # Do not keep stale passages from unreadable revisions.
            removed = deleted | {doc.doc_id for doc in changed}
            view = await asyncio.to_thread(self.store.commit, removed, updates)
            self.snapshot = view
            self.issues, self.message = failed, None
            if removed:
                self._cache.clear()
            return SyncResult(
                mode=self.config.mode,
                indexed=len(updates),
                unchanged=len(incoming) - len(changed),
                deleted=len(deleted),
                failed=failed,
                chunks=len(view.chunks),
            )

    async def ask(self, request: Question) -> Answer:
        view = self.snapshot
        if not view.documents:
            raise ServiceError(self.message or "Sync the library before asking a question.", 409)
        filters = request.filters
        key = (request.query, request.top_k, filters.doc_id, filters.file_name)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]

        vector = (await self.models.embed([request.query], query=True))[0]
        hits = await asyncio.to_thread(
            view.search,
            vector,
            request.top_k,
            self.config.min_similarity,
            filters.doc_id,
            filters.file_name,
        )
        result = Answer(answer=NO_EVIDENCE, sources=[], citations=[])
        if hits:
            output = await self.models.answer(request.query, hits)
            verified = verify(output.answer, output.evidence, hits)
            if verified:
                citations = []
                for hit in dict.fromkeys(hit for _, hit in verified):
                    chunk = hit.chunk
                    citations.append(
                        Citation(
                            doc_id=chunk.doc_id,
                            file_name=hit.file_name,
                            source=view.documents[chunk.doc_id].source,
                            page=chunk.page,
                            position=chunk.position,
                            excerpt=chunk.text,
                            score=round(hit.score, 4),
                        )
                    )
                result = Answer(
                    answer=" ".join(sentence for sentence, _ in verified),
                    citations=citations,
                    sources=list(dict.fromkeys(c.file_name for c in citations)),
                )
        # An older, slow completion must never populate the new snapshot's cache.
        if view is self.snapshot:
            self._cache[key] = result
            if len(self._cache) > 128:
                self._cache.popitem(last=False)
        return result
