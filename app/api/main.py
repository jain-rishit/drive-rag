from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.models import Answer, LibraryInfo, Question, SyncResult
from app.config import Settings
from app.connectors.drive import GoogleDrive
from app.connectors.oauth import OAuthDrive
from app.connectors.sample import SampleLibrary
from app.embedding.ollama import Ollama
from app.search.store import Store
from app.service import Library
from app.types import ServiceError

STATIC = Path(__file__).resolve().parents[1] / "static"


def create_app(config: Settings | None = None, library: Library | None = None) -> FastAPI:
    settings = config or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(timeout=45) as client:
            if library is None:
                max_bytes = settings.max_file_mb * 1024**2
                if settings.mode == "sample":
                    connector = SampleLibrary()
                elif settings.drive_rclone_config:
                    connector = OAuthDrive(
                        settings.drive_folder_id, settings.drive_rclone_config, max_bytes
                    )
                else:
                    connector = GoogleDrive(
                        client,
                        settings.drive_folder_id,
                        settings.google_application_credentials,
                        max_bytes,
                    )
                app.state.library = Library(
                    settings, connector, Ollama(client, settings), Store(settings.database)
                )
            else:
                app.state.library = library
            await app.state.library.start()
            yield

    app = FastAPI(title="Folio · Drive RAG", version="1.0.0", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if request.method == "POST" and request.headers.get("sec-fetch-site") in {
            "cross-site",
            "same-site",
        }:
            return JSONResponse({"detail": "Use the local application."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(ServiceError)
    async def operational_error(_request: Request, exc: ServiceError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/", include_in_schema=False)
    async def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/health")
    async def health():
        return {"status": "ok", "mode": app.state.library.config.mode}

    @app.get("/library")
    async def library_info() -> LibraryInfo:
        """List indexed files and current sync status."""
        return app.state.library.info()

    @app.post("/sync-drive")
    async def sync_drive() -> SyncResult:
        """Refresh the selected connector. With no Drive configuration, only sample files are read."""
        return await app.state.library.sync()

    @app.post("/ask")
    async def ask(request: Question) -> Answer:
        """Ask a standalone question. Exact file filters apply before ranking."""
        return await app.state.library.ask(request)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
