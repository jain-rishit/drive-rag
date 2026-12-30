import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.connectors.oauth import OAuthDrive
from app.types import DOC, PDF, TEXT, DocumentError, ServiceError
from scripts.connect_drive import folder_id, select_folder


def test_setup_preserves_other_configuration(tmp_path):
    env = tmp_path / ".env"
    env.write_text("CHAT_MODEL=mine\nDRIVE_FOLDER_ID=old\nGOOGLE_APPLICATION_CREDENTIALS=old\n")
    select_folder(env, "https://drive.google.com/drive/u/0/folders/0123-ab_c/?usp=sharing")
    settings = Settings(_env_file=env)
    assert settings.drive_folder_id == "0123-ab_c"
    assert settings.drive_rclone_config == "./secrets/rclone.conf"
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
            drive_rclone_config="one",
            google_application_credentials="two",
        )


@pytest.fixture
def drive():
    return OAuthDrive("folder-id", "/example/folio.conf", 100000)


def row(key, path, mime=TEXT, size=12):
    return {
        "ID": key,
        "Path": path,
        "MimeType": mime,
        "Size": size,
        "ModTime": "2026-03-01T12:36:30Z",
    }


async def test_oauth_listing_and_export(drive, monkeypatch):
    native = row("a", "Private/Plan.txt", "text/plain; charset=utf-8", -1)
    pdf = row("b", "Info.pdf", PDF)
    pdf["Hashes"] = {"md5": "content-version"}
    txt = row("c", "Notes.txt")
    image = row("d", "image.png", "image/png")
    mock = AsyncMock(
        side_effect=[json.dumps([native, pdf, txt, image]), json.dumps(native), b"Plan text"]
    )
    monkeypatch.setattr(drive, "_run", mock)
    docs = await drive.list_files()
    assert [d.mime_type for d in docs] == [DOC, PDF, TEXT]
    assert docs[1].version == "content-version"
    assert docs[0].source == "gdrive" and docs[0].file_name == "Plan"
    assert await drive.download(docs[0]) == b"Plan text"
    mock.assert_awaited_with("cat", "folio:Private/Plan.txt", limit=100000)


async def test_oauth_ambiguous_paths_and_replacements(drive, monkeypatch):
    rows = [row("1", "Policy.txt"), row("2", "Policy.txt"), row("3", "Other.txt")]
    monkeypatch.setattr(drive, "_metadata", AsyncMock(side_effect=[rows, row("4", "Other.txt")]))
    docs = await drive.list_files()
    with pytest.raises(DocumentError, match="Duplicate"):
        await drive.download(docs[0])
    with pytest.raises(ServiceError, match="changed"):
        await drive.download(docs[2])


async def test_oauth_subprocess_stays_in_folder(drive, monkeypatch):
    process = AsyncMock()
    process.returncode = 0
    process.stdout.read.side_effect = [b"[]", b""]
    process.wait.return_value = 0
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    assert await drive.list_files() == []
    args = spawn.await_args.args
    assert args[:3] == ("rclone", "lsjson", "folio:")
    assert args[args.index("--drive-root-folder-id") + 1] == "folder-id"
    assert "--drive-skip-shortcuts" in args
    assert "--recursive" in args


async def test_oauth_subprocess_failure_is_not_an_empty_listing(drive, monkeypatch):
    process = AsyncMock()
    process.returncode = 1
    process.stdout.read.return_value = b""
    process.wait.return_value = 1
    monkeypatch.setattr("asyncio.create_subprocess_exec", AsyncMock(return_value=process))
    with pytest.raises(ServiceError, match="sign-in"):
        await drive.list_files()
