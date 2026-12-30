"""Folio's own Google Desktop OAuth client. The server never starts a browser sign-in."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from app.types import ServiceError

SCOPE = "https://www.googleapis.com/auth/drive.readonly"


def private_write(path: Path, content: str):
    """Replace the whole file atomically. Never create a world-readable token."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        tmp.write(content)
    os.replace(tmp.name, path)


def load_user(path: Path) -> Credentials:
    try:
        credentials = Credentials.from_authorized_user_file(str(path))
        if set(credentials.scopes or []) != {SCOPE} or not credentials.refresh_token:
            raise ValueError
        return credentials
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ServiceError(
            "Google authorization is missing or invalid. Run the Drive setup again."
        ) from exc


def authorize(client_path: Path) -> Credentials:
    try:
        client = json.loads(client_path.read_text(encoding="utf-8"))["installed"]
        if (
            not client["client_id"].endswith(".apps.googleusercontent.com")
            or not client["client_secret"]
        ):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ServiceError(
            "Choose a Google OAuth Desktop app JSON file from Google Cloud."
        ) from exc

    # Always use Google's OAuth endpoints, even if the supplied file contains other URLs.
    flow = InstalledAppFlow.from_client_config(
        {
            "installed": {
                "client_id": client["client_id"],
                "client_secret": client["client_secret"],
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        },
        scopes=[SCOPE],
        autogenerate_code_verifier=True,
    )
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=0,
            prompt="consent",
            access_type="offline",
            authorization_prompt_message=None,
            timeout_seconds=300,
            success_message="Google returned to Folio. Check your terminal to confirm setup.",
        )
    except Exception as exc:
        # Authorization exceptions can include sensitive values from the callback URL.
        raise ServiceError(
            "Sign-in did not finish. Check your Google test user and try again."
        ) from exc
    if not credentials.refresh_token or set(
        credentials.granted_scopes or credentials.scopes or []
    ) != {SCOPE}:
        raise ServiceError("Folio needs offline, read-only Drive access. Please reconnect.")
    return credentials
