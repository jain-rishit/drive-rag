import json
from unittest.mock import Mock

import httpx
import pytest
from google.oauth2.credentials import Credentials
from pydantic import ValidationError

from app.config import Settings
from app.connectors.drive import GoogleDrive
from app.connectors.oauth import SCOPE, authorize, load_user, private_write
from app.types import DOC, FOLDER, TEXT, ServiceError
from scripts.connect_drive import folder_id, select_folder


def test_setup_preserves_other_configuration(tmp_path):
    env = tmp_path / ".env"
    env.write_text("CHAT_MODEL=mine\nDRIVE_FOLDER_ID=old\nGOOGLE_APPLICATION_CREDENTIALS=old\n")
    select_folder(env, "https://drive.google.com/drive/u/0/folders/0123-ab_c/?usp=sharing")
    settings = Settings(_env_file=env)
    assert settings.drive_folder_id == "0123-ab_c"
    assert settings.drive_oauth_token == "./secrets/drive-token.json"
    assert not settings.google_application_credentials and settings.chat_model == "mine"
    assert env.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "value", ["root", "", "https://other.invalid/folders/private", "a/b", "bad\nkey=value"]
)
def test_invalid_folder_rejected(value):
    with pytest.raises(ValueError):
        folder_id(value)


def test_mixed_authentication_rejected():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            drive_folder_id="id",
            drive_oauth_token="one",
            google_application_credentials="two",
        )


def test_personal_client_requests_only_read_only_access(tmp_path, monkeypatch):
    path = tmp_path / "client.json"
    path.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "fixture.apps.googleusercontent.com",
                    "client_secret": "fixture",
                    "auth_uri": "https://untrusted.invalid",
                    "token_uri": "https://untrusted.invalid",
                }
            }
        )
    )
    credentials = Credentials(
        "test",
        refresh_token="fixture",
        scopes=[SCOPE],
        client_id="fixture",
        client_secret="fixture",
        token_uri="https://oauth2.googleapis.com/token",
    )
    call = Mock(return_value=credentials)
    monkeypatch.setattr("app.connectors.oauth.InstalledAppFlow.run_local_server", call)
    result = authorize(path)
    assert result is credentials
    assert call.call_args.kwargs["host"] == "127.0.0.1"
    assert call.call_args.kwargs["port"] == 0
    saved = tmp_path / "secrets/token.json"
    private_write(saved, result.to_json())
    assert saved.stat().st_mode & 0o077 == 0
    assert load_user(saved).scopes == [SCOPE]


@pytest.mark.parametrize("invalid", ["{}", "not-json", '{"web":{"client_id":"test"}}'])
def test_invalid_desktop_client_does_not_open_a_browser(tmp_path, invalid):
    path = tmp_path / "client.json"
    path.write_text(invalid)
    with pytest.raises(ServiceError, match="Desktop"):
        authorize(path)


def test_reject_extra_scopes(tmp_path):
    token = tmp_path / "token.json"
    private_write(
        token,
        json.dumps(
            {
                "client_id": "fixture",
                "client_secret": "fixture",
                "refresh_token": "fixture",
                "scopes": [SCOPE, "extra"],
            }
        ),
    )
    with pytest.raises(ServiceError):
        load_user(token)


async def test_personal_oauth_lists_and_downloads_by_id(tmp_path):
    token = tmp_path / "token.json"
    private_write(
        token,
        json.dumps(
            {
                "token": "test",
                "client_id": "fixture",
                "client_secret": "fixture",
                "refresh_token": "fixture",
                "expiry": "2099-01-01T00:00:00Z",
                "scopes": [SCOPE],
            }
        ),
    )

    def route(request):
        assert request.headers["authorization"] == "Bearer test"
        if request.url.path.endswith("/folder"):
            return httpx.Response(200, json={"mimeType": FOLDER})
        if request.url.path.endswith("/files"):
            assert request.url.params["q"] == "'folder' in parents and trashed = false"
            return httpx.Response(
                200,
                json={"files": [{"name": "Note", "id": "one", "version": "3", "mimeType": DOC}]},
            )
        assert request.url.path.endswith("/one/export")
        assert request.url.params["mimeType"] == TEXT
        return httpx.Response(200, content=b"Verified.")

    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        drive = GoogleDrive(client, "folder", "", 1024, user_token=str(token))
        docs = await drive.list_files()
        assert docs[0].doc_id == "one"
        assert await drive.download(docs[0]) == b"Verified."
