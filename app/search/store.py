"""SQLite is the durable source of truth. FAISS is rebuilt from normalized vectors."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from app.search.index import Snapshot
from app.types import Chunk, Document, Indexed

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    version TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    page INTEGER,
    embedding BLOB NOT NULL,
    PRIMARY KEY (doc_id, position)
);
CREATE TABLE IF NOT EXISTS sync_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    synced_at TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _read(db: sqlite3.Connection) -> Snapshot:
        entries = []
        for row in db.execute("SELECT * FROM documents ORDER BY file_name COLLATE NOCASE, doc_id"):
            doc = Document(*row)
            chunks, vectors = [], []
            for pos, text, page, blob in db.execute(
                "SELECT position, chunk_text, page, embedding FROM chunks WHERE doc_id=? ORDER BY position",
                (doc.doc_id,),
            ):
                chunks.append(Chunk(doc.doc_id, pos, text, page))
                vectors.append(np.frombuffer(blob, dtype="<f4"))
            entries.append(Indexed(doc, chunks, np.stack(vectors)))
        state = db.execute("SELECT synced_at FROM sync_state WHERE id=1").fetchone()
        return Snapshot(entries, datetime.fromisoformat(state[0]) if state else None)

    def load(self) -> Snapshot:
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)
            return self._read(db)

    def commit(self, removed: set[str], updates: list[Indexed]) -> Snapshot:
        # Build inside the transaction. An invalid vector must not replace a working index.
        with closing(self._connect()) as db, db:
            db.executemany("DELETE FROM documents WHERE doc_id=?", ((key,) for key in removed))
            for entry in updates:
                doc = entry.document
                db.execute(
                    "INSERT INTO documents VALUES(?,?,?,?,?)",
                    (doc.doc_id, doc.file_name, doc.mime_type, doc.version, doc.source),
                )
                db.executemany(
                    "INSERT INTO chunks VALUES(?,?,?,?,?)",
                    (
                        (
                            doc.doc_id,
                            c.position,
                            c.text,
                            c.page,
                            v.astype("<f4", copy=False).tobytes(),
                        )
                        for c, v in zip(entry.chunks, entry.vectors, strict=True)
                    ),
                )
            db.execute(
                "INSERT OR REPLACE INTO sync_state VALUES(1,?)", (datetime.now(UTC).isoformat(),)
            )
            return self._read(db)
