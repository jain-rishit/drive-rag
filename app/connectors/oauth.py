"""Google Drive via a dedicated rclone OAuth remote. Tokens stay with rclone."""

import asyncio
import json
import re
from collections import Counter
from pathlib import Path

from app.types import DOC, PDF, TEXT, Document, DocumentError, ServiceError


class OAuthDrive:
    """Only read the configured folder, without following shortcuts into other folders."""

    def __init__(self, folder: str, config: str, max_bytes: int):
        self.config = str(Path(config).expanduser().resolve())
        self.folder = folder
        self.max_bytes = max_bytes
        self.paths: dict[str, str] = {}
        self.ambiguous: set[str] = set()

    async def _run(self, *args: str, limit: int | None = None) -> bytes:
        try:
            proc = await asyncio.create_subprocess_exec(
                "rclone",
                *args,
                "--config",
                self.config,
                "--drive-root-folder-id",
                self.folder,
                "--drive-skip-shortcuts",
                "--drive-export-formats",
                "txt",
                "--ask-password=false",
                "--retries",
                "2",
                "--low-level-retries",
                "3",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as exc:
            raise ServiceError("Install rclone to use Google Drive OAuth.") from exc
        try:
            async with asyncio.timeout(180):
                result = bytearray()
                while block := await proc.stdout.read(65536):
                    result.extend(block)
                    if limit is not None and len(result) > limit:
                        raise DocumentError("File exceeds the configured size limit.")
                if await proc.wait() != 0:
                    raise ServiceError(
                        "Drive could not complete the request. Check the folder and rclone sign-in.",
                        502,
                    )
                return bytes(result)
        except TimeoutError as exc:
            raise ServiceError("Google Drive timed out. Try syncing again.", 504) from exc
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()

    async def _metadata(self, *args: str):
        try:
            return json.loads(await self._run("lsjson", *args))
        except ValueError as exc:
            raise ServiceError("Invalid Drive listing. The index was preserved.", 502) from exc

    async def list_files(self) -> list[Document]:
        items = await self._metadata("folio:", "--files-only", "--recursive", "--hash-type", "MD5")
        if not isinstance(items, list):
            raise ServiceError("Incomplete Drive listing. The index was preserved.", 502)
        paths = {}
        documents = []
        for item in items:
            if not isinstance(item, dict):
                raise ServiceError("Invalid Drive metadata.", 502)
            mime = item.get("MimeType", "").split(";")[0].lower()
            if mime not in {TEXT, PDF, DOC}:
                continue
            path, doc_id = item.get("Path", ""), item.get("ID", "")
            hashes = item.get("Hashes") or {}
            version = hashes.get("md5") or hashes.get("MD5") or item.get("ModTime")
            if (
                not re.fullmatch(r"[A-Za-z0-9_-]+", doc_id)
                or not version
                or not path
                or any(part in {"", ".", ".."} for part in path.split("/"))
            ):
                raise ServiceError(
                    "Missing or invalid Drive metadata. The index was preserved.", 502
                )
            name = path.split("/")[-1]
            # rclone represents native Google documents as exports of unknown byte size.
            if mime == TEXT and item.get("Size") == -1:
                mime = DOC
                name = name.removesuffix(".txt") or name
            paths[doc_id] = path
            documents.append(Document(doc_id, name, mime, version))
        self.paths = paths
        self.ambiguous = {path for path, count in Counter(paths.values()).items() if count > 1}
        return documents

    async def download(self, doc: Document) -> bytes:
        path = self.paths[doc.doc_id]
        if path in self.ambiguous:
            raise DocumentError("Duplicate Drive path. Give these files distinct names and resync.")
        remote = "folio:" + path
        # Drive permits duplicate names. Reject a mismatched path instead of citing the wrong ID.
        actual = await self._metadata(remote, "--stat")
        if not isinstance(actual, dict) or actual.get("ID") != doc.doc_id or actual.get("IsDir"):
            raise ServiceError("A Drive file changed while indexing. Sync again.", 409)
        if actual.get("Size", -1) > self.max_bytes:
            raise DocumentError("File exceeds the configured size limit.")
        return await self._run("cat", remote, limit=self.max_bytes)
