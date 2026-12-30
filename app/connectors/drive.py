"""Read-only Drive v3 connector. The manifest must be complete before reconciliation."""

import asyncio
import json
import re
from collections import deque
from pathlib import Path

import httpx
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.service_account import Credentials

from app.connectors.oauth import SCOPE, load_user
from app.types import DOC, FOLDER, PDF, TEXT, Document, DocumentError, ServiceError

BASE = "https://www.googleapis.com/drive/v3/files"
SUPPORTED = {DOC, PDF, TEXT}


class GoogleDrive:
    def __init__(
        self,
        client: httpx.AsyncClient,
        folder: str,
        key_path: str,
        max_bytes: int,
        *,
        user_token: str = "",
    ):
        self.client = client
        self.folder = folder
        self.max_bytes = max_bytes
        self._auth_lock = asyncio.Lock()
        self.user_auth = bool(user_token)
        if self.user_auth:
            self.credentials = load_user(Path(user_token).expanduser())
            return
        try:
            self.credentials = Credentials.from_service_account_file(
                str(Path(key_path).expanduser()), scopes=[SCOPE]
            )
        except (OSError, ValueError, GoogleAuthError) as exc:
            raise ServiceError("Check your Google service account JSON file and path.") from exc

    async def _token(self, rejected: str | None) -> str:
        async with self._auth_lock:
            if not self.credentials.valid or self.credentials.token == rejected:
                try:
                    await asyncio.to_thread(self.credentials.refresh, Request())
                except GoogleAuthError as exc:
                    if self.user_auth:
                        raise ServiceError(
                            "Google authorization expired. Run the Drive setup with --reconnect."
                        ) from exc
                    raise ServiceError(
                        "Google authentication failed. Check the service account."
                    ) from exc
            return self.credentials.token

    async def _get(self, path: str, params: dict, *, media: bool = False) -> bytes:
        rejected = None
        for attempt in range(3):
            token = await self._token(rejected)
            try:
                async with self.client.stream(
                    "GET", BASE + path, params=params, headers={"Authorization": f"Bearer {token}"}
                ) as response:
                    status = response.status_code
                    if status == 401 and not rejected:
                        rejected = token
                        continue
                    if status == 200:
                        buf = bytearray()
                        async for part in response.aiter_bytes():
                            buf.extend(part)
                            if media and len(buf) > self.max_bytes:
                                raise DocumentError("File exceeds the configured size limit.")
                        return bytes(buf)
                    if status != 429 and status < 500:
                        if media and status in (400, 403, 404):
                            raise DocumentError(
                                f"Drive could not download this file (HTTP {status})."
                            )
                        raise ServiceError(
                            f"Drive returned HTTP {status}. Check the folder ID, sharing and API access.",
                            502,
                        )
            except httpx.TransportError:
                pass
            if attempt < 2:
                await asyncio.sleep(2**attempt)
        raise ServiceError("Drive is unavailable or rate limited. Try syncing again.", 502)

    async def _metadata(self, path: str, params: dict) -> dict:
        try:
            result = json.loads(await self._get(path, params))
            if not isinstance(result, dict):
                raise ValueError
            return result
        except ValueError as exc:
            raise ServiceError("Invalid Drive response. The index was preserved.", 502) from exc

    async def list_files(self) -> list[Document]:
        root = await self._metadata(
            f"/{self.folder}", {"fields": "mimeType,trashed,driveId", "supportsAllDrives": True}
        )
        if root.get("mimeType") != FOLDER or root.get("trashed"):
            raise ServiceError("DRIVE_FOLDER_ID must identify an accessible, active folder.", 502)

        pending = deque([self.folder])
        seen = {self.folder}
        result = {}
        while pending:
            folder = pending.popleft()
            params = {
                "q": f"'{folder}' in parents and trashed = false",
                "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,version,modifiedTime,md5Checksum)",
                "pageSize": 1000,
                "supportsAllDrives": True,
                "includeItemsFromAllDrives": True,
            }
            if root.get("driveId"):
                params.update(corpora="drive", driveId=root["driveId"])
            pages = set()
            while True:
                page = await self._metadata("", params)
                if page.get("incompleteSearch") or not isinstance(page.get("files"), list):
                    raise ServiceError("Incomplete Drive listing. The index was preserved.", 502)
                for item in page["files"]:
                    if not isinstance(item, dict):
                        raise ServiceError("Invalid Drive metadata. The index was preserved.", 502)
                    doc_id, mime = item.get("id", ""), item.get("mimeType")
                    if not re.fullmatch(r"[A-Za-z0-9_-]+", doc_id) or not mime:
                        raise ServiceError("Invalid Drive metadata. The index was preserved.", 502)
                    if mime == FOLDER and doc_id not in seen:
                        seen.add(doc_id)
                        pending.append(doc_id)
                    elif mime in SUPPORTED:
                        version = (
                            item.get("md5Checksum")
                            or item.get("version")
                            or item.get("modifiedTime")
                        )
                        if not version or not item.get("name"):
                            raise ServiceError("Missing Drive revision or filename.", 502)
                        result[doc_id] = Document(doc_id, item["name"], mime, str(version))
                token = page.get("nextPageToken")
                if not token:
                    break
                if token in pages:
                    raise ServiceError(
                        "Drive returned a repeated page. The index was preserved.", 502
                    )
                params["pageToken"] = token
                pages.add(token)
        return list(result.values())

    async def download(self, doc: Document) -> bytes:
        if doc.mime_type == DOC:
            return await self._get(f"/{doc.doc_id}/export", {"mimeType": TEXT}, media=True)
        return await self._get(
            f"/{doc.doc_id}", {"alt": "media", "supportsAllDrives": True}, media=True
        )
