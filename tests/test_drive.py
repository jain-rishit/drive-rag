import json
from unittest.mock import Mock

import httpx
import pytest
from pydantic import ValidationError

from app.api.main import create_app
from app.config import ROOT, Settings
from app.connectors.drive import SCOPE, GoogleDrive
from app.embedding.ollama import Ollama
from app.search.store import Store
from app.service import Library
from app.types import DOC, FOLDER, PDF, TEXT, Document, DocumentError, ServiceError


@pytest.fixture
def credentials(monkeypatch):
    account = Mock(valid=True, token="test-token")
    loader = Mock(return_value=account)
    monkeypatch.setattr("app.connectors.drive.Credentials.from_service_account_file", loader)
    return loader


def config(tmp_path):
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        drive_folder_id="root",
        google_application_credentials="/dummy/key.json",
        embed_model="nomic-embed-text",
        min_similarity=0.56,
    )


async def test_drive_to_answer_through_real_api(tmp_path, credentials):
    """Replace only external services. Run actual parsing, storage, FAISS and routes."""
    calls = []

    def route(request):
        path, params = request.url.path, request.url.params
        calls.append(path)
        if request.url.host == "www.googleapis.com":
            assert request.headers["Authorization"] == "Bearer test-token"
            if path.endswith("/root"):
                return httpx.Response(200, json={"mimeType": FOLDER, "driveId": "team"})
            if path.endswith("/files"):
                assert params["corpora"] == "drive" and params["driveId"] == "team"
                assert "trashed = false" in params["q"]
                if "'sub'" in params["q"]:
                    return httpx.Response(
                        200,
                        json={
                            "files": [
                                {
                                    "id": "txt",
                                    "name": "Notes.txt",
                                    "mimeType": TEXT,
                                    "version": "3",
                                },
                                {"id": "bad", "name": "Photo", "mimeType": "image/jpeg"},
                            ]
                        },
                    )
                if "pageToken" in params:
                    assert params["pageToken"] == "next"
                    return httpx.Response(
                        200,
                        json={
                            "files": [
                                {
                                    "id": "pdf",
                                    "name": "Refund.pdf",
                                    "mimeType": PDF,
                                    "md5Checksum": "a1",
                                }
                            ]
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "nextPageToken": "next",
                        "files": [
                            {"id": "sub", "name": "Folder", "mimeType": FOLDER},
                            {"id": "doc", "name": "Benefits", "mimeType": DOC, "version": "12"},
                        ],
                    },
                )
            if path.endswith("/doc/export"):
                assert params == httpx.QueryParams({"mimeType": TEXT})
                return httpx.Response(200, text="Eligible employees receive a transit pass.")
            assert params["alt"] == "media" and params["supportsAllDrives"] == "true"
            if path.endswith("/pdf"):
                return httpx.Response(200, content=(ROOT / "sample/Refund Policy.pdf").read_bytes())
            assert path.endswith("/txt")
            return httpx.Response(200, text="Stores close at noon.")
        data = json.loads(request.content)
        if path == "/api/embed":
            embeddings = []
            for prompt in data["input"]:
                assert prompt.startswith(("search_document: ", "search_query: "))
                embeddings.append([4, 0] if "transit pass" in prompt else [0, 7])
            return httpx.Response(200, json={"embeddings": embeddings})
        assert path == "/api/chat"
        prompt = json.loads(data["messages"][1]["content"])
        assert [p["file"] for p in prompt["passages"]] == ["Benefits"]
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {"answer": "Eligible employees receive a transit pass.", "evidence": [1]}
                    )
                }
            },
        )

    settings = config(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as upstream:
        drive = GoogleDrive(upstream, "root", settings.google_application_credentials, 200000)
        credentials.assert_called_once_with("/dummy/key.json", scopes=[SCOPE])
        service = Library(settings, drive, Ollama(upstream, settings), Store(settings.database))
        app = create_app(settings, service)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as client,
        ):
            question = {"query": "Who gets a transit pass?"}
            assert (await client.post("/ask", json=question)).status_code == 409
            sync = (await client.post("/sync-drive")).json()
            assert sync == {
                "indexed": 3,
                "deleted": 0,
                "failed": [],
                "chunks": 3,
                "unchanged": 0,
                "mode": "gdrive",
            }
            files = (await client.get("/library")).json()["documents"]
            assert len(files) == 3
            assert all(d["source"] == "gdrive" for d in files)
            result = (await client.post("/ask", json=question)).json()
            assert result["sources"] == ["Benefits"]
            assert result["citations"][0]["doc_id"] == "doc"
            assert result["citations"][0]["score"] == 1
            assert result["answer"] == "Eligible employees receive a transit pass."
            assert (await client.post("/sync-drive")).json()["unchanged"] == 3
            assert calls.count("/drive/v3/files/doc/export") == 1
            assert calls.count("/api/embed") == 2
            for body in [
                {"query": " "},
                {"query": "x", "top_k": 50},
                {"query": "x", "filters": {"typo": 1}},
            ]:
                assert (await client.post("/ask", json=body)).status_code == 422
            assert (
                await client.post("/sync-drive", headers={"Sec-Fetch-Site": "cross-site"})
            ).status_code == 403


@pytest.mark.parametrize(
    "reply",
    [
        {"incompleteSearch": True, "files": []},
        {},
        {"files": [{}]},
        {"files": [], "nextPageToken": "loop"},
    ],
)
async def test_incomplete_metadata_is_fatal(reply, credentials):
    def route(req):
        return httpx.Response(
            200, json={"mimeType": FOLDER} if req.url.path.endswith("/root") else reply
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        with pytest.raises(ServiceError, match="preserved"):
            await GoogleDrive(client, "root", "dummy", 128).list_files()


async def test_refresh_and_byte_limit(credentials):
    statuses = iter([401, 200])

    def route(req):
        return httpx.Response(next(statuses), content=b"too big")

    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        drive = GoogleDrive(client, "root", "dummy", 3)
        with pytest.raises(DocumentError, match="size limit"):
            await drive.download(Document("key", "Large.txt", TEXT, "1"))
        credentials.return_value.refresh.assert_called_once()


def test_bad_config_is_not_silently_treated_as_sample():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, drive_folder_id="specified", google_application_credentials="")
