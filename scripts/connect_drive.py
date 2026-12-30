"""Connect a private Drive folder using a dedicated read-only Google OAuth client."""

import argparse
import asyncio
import re
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.config import ROOT
from app.connectors.drive import GoogleDrive
from app.connectors.oauth import authorize, load_user, private_write
from app.types import FOLDER, ServiceError


def folder_id(value: str) -> str:
    value = value.strip()
    if value.startswith("https://"):
        url = urlparse(value)
        if url.hostname != "drive.google.com" or "/folders/" not in url.path:
            raise ValueError("Use a Google Drive folder link.")
        value = url.path.rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value) or value == "root":
        raise ValueError("Choose a specific Drive folder or paste its ID.")
    return value


def select_folder(path: Path, folder: str):
    """Preserve unrelated settings. Only store a local token file path here."""
    settings = {
        "DRIVE_FOLDER_ID": folder_id(folder),
        "DRIVE_OAUTH_TOKEN": "./secrets/drive-token.json",
        "GOOGLE_APPLICATION_CREDENTIALS": "",
    }
    lines = path.read_text().splitlines() if path.exists() else []
    output = [
        line
        for line in lines
        if line.partition("=")[0].strip().removeprefix("export ") not in settings
    ]
    output.extend(f"{key}={value}" for key, value in settings.items())
    private_write(path, "\n".join(output) + "\n")


async def check_folder(folder: str, token: Path):
    async with httpx.AsyncClient(timeout=30) as client:
        drive = GoogleDrive(client, folder, "", 0, user_token=str(token))
        meta = await drive._metadata(
            f"/{folder}", {"fields": "mimeType,trashed", "supportsAllDrives": True}
        )
        if meta.get("mimeType") != FOLDER or meta.get("trashed"):
            raise ServiceError("Choose an accessible, active Drive folder.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, help="Path to Google Desktop app client JSON")
    parser.add_argument("--reconnect", action="store_true", help="Renew browser authorization")
    args = parser.parse_args()
    token = ROOT / "secrets/drive-token.json"
    client = args.client or ROOT / "secrets/desktop-client.json"
    try:
        if args.client or args.reconnect or not token.exists():
            print("Complete the read-only Google Drive sign-in in your browser.")
            credentials = authorize(client.expanduser())
            private_write(token, credentials.to_json())
        else:
            load_user(token)
        folder = folder_id(input("Private Drive folder link or ID: "))
        asyncio.run(check_folder(folder, token))
        select_folder(ROOT / ".env", folder)
    except (ValueError, ServiceError) as exc:
        raise SystemExit(str(exc)) from None
    print("Folder verified. Restart Folio and click Sync.")


if __name__ == "__main__":
    main()
