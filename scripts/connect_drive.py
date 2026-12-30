"""Set up a private, read-only rclone remote and select a Drive folder for Folio."""

import argparse
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from app.config import ROOT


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
    """Preserve unrelated values and never open the OAuth config in Python."""
    settings = {
        "DRIVE_FOLDER_ID": folder_id(folder),
        "DRIVE_RCLONE_CONFIG": "./secrets/rclone.conf",
        "GOOGLE_APPLICATION_CREDENTIALS": "",
    }
    lines = path.read_text().splitlines() if path.exists() else []
    output = [
        line
        for line in lines
        if line.partition("=")[0].strip().removeprefix("export ") not in settings
    ]
    output.extend(f"{key}={value}" for key, value in settings.items())
    with path.open("w") as f:
        os.chmod(path, 0o600)
        f.write("\n".join(output) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reconnect", action="store_true", help="Renew authorization in the browser"
    )
    args = parser.parse_args()
    if not shutil.which("rclone"):
        raise SystemExit("Install rclone first. On macOS run brew install rclone.")
    try:
        folder = folder_id(input("Private Drive folder link or ID: "))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    secrets = ROOT / "secrets"
    secrets.mkdir(mode=0o700, exist_ok=True)
    config = secrets / "rclone.conf"
    base = ["rclone", "--config", str(config)]
    if not config.exists() or args.reconnect:
        print("Complete the read-only Google Drive sign-in in your browser.")
        action = "update" if config.exists() else "create"
        provider = [] if action == "update" else ["drive"]
        subprocess.run(
            [
                *base,
                "config",
                action,
                "folio",
                *provider,
                "scope",
                "drive.readonly",
                "config_is_local",
                "true",
                "config_team_drive",
                "false",
                "--no-output",
            ],
            check=True,
        )
    check = subprocess.run(
        [
            *base,
            "lsjson",
            "folio:",
            "--drive-root-folder-id",
            folder,
            "--drive-skip-shortcuts",
            "--max-depth",
            "1",
        ],
        stdout=subprocess.DEVNULL,
    )
    if check.returncode:
        raise SystemExit("Could not list this folder. Check its ID or retry with --reconnect.")
    select_folder(ROOT / ".env", folder)
    print("Folder configured. Restart Folio and click Sync.")


if __name__ == "__main__":
    main()
