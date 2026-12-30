from hashlib import sha256
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", str_strip_whitespace=True)

    drive_folder_id: str = Field("", pattern=r"^[A-Za-z0-9_-]*$")
    google_application_credentials: str = ""
    drive_rclone_config: str = ""
    data_dir: Path = ROOT / "data"
    ollama_url: str = "http://127.0.0.1:11434"
    embed_model: str = "nomic-embed-text"
    chat_model: str = "qwen2.5:1.5b"
    min_similarity: float = Field(0.56, ge=0, le=1)
    batch_size: int = Field(16, ge=1, le=64)
    sync_concurrency: int = Field(4, ge=1, le=12)
    max_file_mb: int = Field(25, ge=1, le=100)

    @model_validator(mode="after")
    def check_drive(self):
        auth_count = bool(self.google_application_credentials) + bool(self.drive_rclone_config)
        if auth_count != int(bool(self.drive_folder_id)):
            raise ValueError(
                "For Drive, set DRIVE_FOLDER_ID with exactly one of DRIVE_RCLONE_CONFIG or GOOGLE_APPLICATION_CREDENTIALS."
            )
        return self

    @property
    def mode(self) -> str:
        return "gdrive" if self.drive_folder_id else "sample"

    @property
    def database(self) -> Path:
        # Never mix demo and private content or vectors from different embedding spaces.
        identity = (
            self.mode,
            self.drive_folder_id,
            self.google_application_credentials or self.drive_rclone_config,
            self.embed_model,
            "chunk-v1",
        )
        namespace = sha256(repr(identity).encode()).hexdigest()[:20]
        return self.data_dir.expanduser() / f"{self.mode}-{namespace}.sqlite3"
