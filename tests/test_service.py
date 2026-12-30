import asyncio
from dataclasses import replace

import httpx
import numpy as np
import pytest

from app.api.models import Filters, Question
from app.config import Settings
from app.embedding.ollama import Completion, Ollama
from app.search.store import Store
from app.service import NO_EVIDENCE, Library
from app.types import TEXT, Chunk, Document, Indexed, ServiceError


class Files:
    def __init__(self):
        self.docs = {
            "a": Document("a", "Policy.txt", TEXT, "1"),
            "b": Document("b", "Meals.txt", TEXT, "1"),
        }
        self.content = {"a": b"Returns are allowed within 30 days.", "b": b"Meals cost $65."}
        self.downloaded = []
        self.failed = False

    async def list_files(self):
        if self.failed:
            raise ServiceError("Listing unavailable")
        return list(self.docs.values())

    async def download(self, doc):
        self.downloaded.append(doc.doc_id)
        return self.content[doc.doc_id]


class Models:
    def __init__(self):
        self.batches = []
        self.calls = 0
        self.broken = False

    async def embed(self, texts, *, query=False):
        if self.broken:
            raise ServiceError("Embeddings unavailable")
        if not query:
            self.batches.append(len(texts))
        # Both are relevant. Document B should win only under an explicit filter.
        return np.array([[0.96, 0.28] if "Meals" in t else [1.0, 0.0] for t in texts], dtype="f")

    async def answer(self, question, hits):
        self.calls += 1
        return Completion(evidence=[1], answer=hits[0].chunk.text)


@pytest.fixture
async def lib(tmp_path):
    config = Settings(
        _env_file=None,
        data_dir=tmp_path,
        drive_folder_id="test",
        google_application_credentials="fake",
        batch_size=8,
        sync_concurrency=4,
        min_similarity=0.56,
    )
    library = Library(config, Files(), Models(), Store(config.database))
    await library.start()
    await library.sync()
    return library


async def test_incremental_update_delete_restart_and_cache(lib):
    request = Question(query="How do returns work?")
    assert lib.models.batches == [2]
    first = await lib.ask(request)
    assert first.sources == ["Policy.txt"]
    assert "30 days" in first.answer
    assert (await lib.sync()).unchanged == 2
    assert await lib.ask(request) == first
    assert lib.models.calls == 1
    assert sorted(lib.connector.downloaded) == ["a", "b"]

    lib.connector.docs["a"] = replace(lib.connector.docs["a"], version="2", file_name="Updated.txt")
    lib.connector.content["a"] = b"Returns are allowed within 15 days."
    del lib.connector.docs["b"]
    sync = await lib.sync()
    assert (sync.deleted, sync.indexed, sync.chunks) == (1, 1, 1)
    assert lib.models.batches == [2, 1]
    second = await lib.ask(request)
    assert second.sources == ["Updated.txt"] and "15 days" in second.answer
    assert lib.models.calls == 2
    restarted = Library(lib.config, lib.connector, Models(), Store(lib.config.database))
    await restarted.start()
    assert await restarted.ask(request) == second
    assert restarted.models.batches == []


async def test_filter_runs_before_top_k_and_changes_cache_key(lib):
    question = "How much?"
    a = await lib.ask(Question(query=question, top_k=1))
    b = await lib.ask(Question(query=question, top_k=1, filters=Filters(file_name="Meals.txt")))
    assert a.sources == ["Policy.txt"]
    assert b.answer == "Meals cost $65."
    unknown = await lib.ask(Question(query=question, filters=Filters(doc_id="c")))
    assert unknown.answer == NO_EVIDENCE and unknown.sources == []
    assert lib.models.calls == 2


async def test_document_errors_do_not_leave_stale_passages(lib):
    lib.connector.docs["a"] = replace(lib.connector.docs["a"], version="2")
    lib.connector.content["a"] = b""
    result = await lib.sync()
    assert result.failed[0].file_name == "Policy.txt"
    assert list(lib.snapshot.documents) == ["b"]
    lib.connector.content["a"] = b"Recovered."
    assert (await lib.sync()).indexed == 1


async def test_operational_failure_preserves_snapshot_and_storage(lib):
    initial = lib.snapshot
    lib.connector.failed = True
    with pytest.raises(ServiceError, match="Listing"):
        await lib.sync()
    lib.connector.failed = False
    lib.models.broken = True
    lib.connector.docs["a"] = replace(lib.connector.docs["a"], version="2")
    del lib.connector.docs["b"]
    with pytest.raises(ServiceError, match="Embeddings"):
        await lib.sync()
    assert lib.snapshot is initial
    assert lib.store.load().documents == initial.documents


async def test_transaction_rolls_back_when_dimensions_change(lib):
    before = lib.snapshot
    change = Indexed(before.documents["a"], [Chunk("a", 0, "New text")], np.ones((1, 3), dtype="f"))
    with pytest.raises(ServiceError, match="Incompatible"):
        lib.store.commit({"a"}, [change])
    assert lib.store.load().chunks == before.chunks


async def test_conflicting_sync_gets_explicit_error(lib, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def paused():
        started.set()
        await release.wait()
        return list(lib.connector.docs.values())

    monkeypatch.setattr(lib.connector, "list_files", paused)
    first = asyncio.create_task(lib.sync())
    await started.wait()
    try:
        assert lib.info().syncing
        with pytest.raises(ServiceError) as error:
            await lib.sync()
        assert error.value.status == 409
        assert (await lib.ask(Question(query="policy"))).sources == ["Policy.txt"]
    finally:
        release.set()
        await first


async def test_delayed_answer_cannot_poison_new_cache(lib, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(question, hits):
        started.set()
        await release.wait()
        return Completion(answer=hits[0].chunk.text, evidence=[1])

    monkeypatch.setattr(lib.models, "answer", delayed)
    question = Question(query="policy")
    request = asyncio.create_task(lib.ask(question))
    await started.wait()
    lib.connector.docs["a"] = replace(lib.connector.docs["a"], version="2")
    lib.connector.content["a"] = b"A new policy."
    await lib.sync()
    release.set()
    assert "30 days" in (await request).answer
    assert (await lib.ask(question)).answer == "A new policy."


@pytest.mark.parametrize("vectors", [[], [[0, 0]], [[1], [1]], [[1, 2], [1]], [[None]]])
async def test_malformed_embeddings_are_never_indexed(vectors, lib):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"embeddings": vectors}))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ServiceError, match="invalid embeddings"):
            await Ollama(client, lib.config).embed(["example"])


async def test_data_scopes_are_separate(lib):
    first = lib.config
    sample = first.model_copy(update={"drive_folder_id": "", "google_application_credentials": ""})
    other = first.model_copy(update={"drive_folder_id": "other"})
    new_model = first.model_copy(update={"embed_model": "new"})
    assert len({item.database for item in [first, sample, other, new_model]}) == 4
