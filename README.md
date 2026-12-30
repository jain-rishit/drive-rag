# Folio

Ask questions about PDFs, Google Docs and text files in one Google Drive folder. Folio returns answers with filenames, original passages and PDF page numbers. You can try it locally with five fictional documents before setting up Drive.

![Folio showing the five sample documents and suggested questions](docs/folio.png)

## Start locally

Install [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com/download). Open the Ollama app or run `ollama serve` in a separate terminal. From the project root, run the following commands.

```sh
uv sync --locked
ollama pull nomic-embed-text
ollama pull qwen2.5:1.5b
uv run uvicorn app.api.main:app --host 127.0.0.1 --port 8000
```

Open [Folio](http://127.0.0.1:8000) or the [interactive API reference](http://127.0.0.1:8000/docs). The first startup indexes the files in `sample/`. Subsequent starts load the existing index. Click **Sync** after changing source files. Select a file in the sidebar to limit your next question to that document. Click a source below an answer to read the passage.

The example configuration uses Python 3.12 and about 1.3 GB of model downloads. The API and browser interface run in the same process. Keep one Uvicorn worker because the FAISS index, cache and sync lock live in memory.

## Connect a Google Drive folder

Choose either personal OAuth or a service account. Both connectors index the selected folder and its subfolders, skip shortcuts, and keep sample and Drive indexes separate.

### Personal Google account

Use a Google **Desktop app** OAuth client for this installation. Folio sends requests directly to Google Drive. The sign-in quota belongs to your own Google Cloud project. Follow [Google's Python quickstart](https://developers.google.com/workspace/drive/api/quickstart/python) or use the steps below.

1. [Select or create a Google Cloud project](https://console.cloud.google.com/projectcreate) and [enable the Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com).
2. Set up the [Google Auth Platform](https://console.cloud.google.com/auth/branding). For a personal account, choose **External**, keep the app in **Testing**, and add the Google account you will use under [Audience → Test users](https://console.cloud.google.com/auth/audience).
3. In [Clients](https://console.cloud.google.com/auth/clients), create a **Desktop app** client. Download its JSON locally. Keep it private and never paste its contents into chat or source control.
4. Run the command below with the downloaded JSON path, or place the JSON at `secrets/desktop-client.json` and omit `--client`.

```sh
uv run python -m scripts.connect_drive --client /path/to/downloaded-client.json
```

Complete the Google sign-in, then paste a folder URL or ID in the terminal. Google grants read-only permission across Drive. Folio restricts indexing to the selected folder tree. The setup saves your authorization under `secrets/drive-token.json` and writes only the folder ID and local configuration paths to `.env`. Both locations are excluded from Git and Docker builds.

Restart Folio, click **Sync**, and check the library. Run the command without arguments to change folders. Testing authorizations may expire. Use `--reconnect` with the saved desktop client or provide `--client` again to renew. To disconnect, revoke the app in your [Google Account](https://myaccount.google.com/connections), clear the Drive entries in `.env`, remove the local token file and restart Folio. Remove any private indexes separately.

### Service account

1. [Enable the Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com) in a Google Cloud project.
2. [Create a service account](https://cloud.google.com/iam/docs/service-accounts-create) for this application. It does not need a project-wide role to read a folder shared with it. If your organization allows service account keys, [create a JSON key](https://cloud.google.com/iam/docs/keys-create-delete) and store it outside the repository. Keep the file private.
3. In Google Drive, share the desired folder with the service account's `client_email` as a **Viewer**. Copy the ID after `/folders/` in the folder URL. Exclude query parameters.
4. Copy `.env.example` to `.env` and set the two values below. Leave `DRIVE_OAUTH_TOKEN` empty. Use an absolute key path.

```dotenv
DRIVE_FOLDER_ID=your_folder_id
GOOGLE_APPLICATION_CREDENTIALS=/absolute/path/to/drive-reader.json
```

5. Restart the server, then click **Sync** or call `POST /sync-drive`. Check `mode` is `gdrive` and inspect `failed`. A second sync should report unchanged documents. Open a citation to follow its link back to Drive.

Leave all three Drive settings blank for the sample connector. The service account uses the [Drive read-only scope](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) and traverses only the configured folder and its subfolders. Use a dedicated account with access only to intended files.

## API

Run the examples below in a second terminal with the server running.

```sh
curl -sS -X POST http://127.0.0.1:8000/sync-drive
curl -sS http://127.0.0.1:8000/library
curl -sS http://127.0.0.1:8000/ask \
  -H 'Content-Type: application/json' \
  -d '{"query":"What is our refund policy?"}'
```

With the five sample files already indexed, an unchanged sync returns this response.

```json
{"mode":"sample","indexed":0,"unchanged":5,"deleted":0,"failed":[],"chunks":5}
```

The refund question produced this answer. The example omits the `citations` array for brevity. Each citation contains `doc_id`, `file_name`, `source`, `page`, zero-based chunk `position`, `excerpt` and cosine `score`.

```json
{
  "answer": "Customers can request a full refund within 30 calendar days of purchase. A receipt or order number is required. Gift cards and custom orders are non-refundable.",
  "sources": ["Refund Policy.pdf"]
}
```

Use an exact filename or the document ID from `GET /library` to restrict the candidate set before ranking. If both filters are supplied, both must match. Use the ID for duplicate filenames. The default `top_k` is 4 and the valid range is 1–6.

```sh
curl -sS http://127.0.0.1:8000/ask \
  -H 'Content-Type: application/json' \
  -d '{"query":"How much can I spend on meals while traveling?","filters":{"file_name":"Travel & Expenses.txt"},"top_k":2}'
```

| Sample question | Observed answer | Sources |
| --- | --- | --- |
| How much can I spend on meals while traveling? | The meal allowance is $65 per person per travel day, including tax and tips. | Travel & Expenses.txt |
| Can gift cards be returned? | Gift cards and custom orders are non-refundable. | Refund Policy.pdf |
| How do I request a refund and what is the travel meal allowance? | Email support@example.com with your order number and the reason for the return. The meal allowance is $65 per person per travel day, including tax and tips. | Refund Policy.pdf, Travel & Expenses.txt |
| Who is the CEO? | I couldn't find an answer in the selected documents. | None |

`GET /health` is a liveness check. `GET /library` reports the last sync time, per-file chunk counts, model and any current sync issues. HTTP 409 indicates a conflicting sync or an empty index. HTTP 422 indicates invalid input. Check Drive access and model availability for HTTP 502 or 503.

## How the system works

```mermaid
flowchart LR
  D[Drive or samples] --> P[Parse and normalize]
  P --> C[Page-aware chunks]
  C --> E[Batch embeddings]
  E --> S[(SQLite)]
  S --> F[FAISS]
  Q[Question] --> V[Query embedding]
  V --> F
  F --> L[Ollama chat]
  L --> A[Verify answer against cited passages]
  A --> R[Answer and sources]
```

- **Connectors** in `app/connectors/` page through [Drive listings](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/list), including shared-drive folders. The connector [downloads](https://developers.google.com/workspace/drive/api/guides/manage-downloads) PDF and text blobs and exports native Docs as plain text. It skips shortcuts, spreadsheets, slides and unsupported formats.
- **Processing** in `app/processing/` normalizes Unicode and whitespace, preserves PDF page boundaries, and packs paragraphs into chunks of up to 1,250 characters. Oversize paragraphs split at sentence or word boundaries. Complete trailing units up to 180 characters carry over when they fit.
- **Embedding** in `app/embedding/` sends batches of filename and passage text to [Ollama](https://docs.ollama.com/api/embed). Nomic uses separate document and query prefixes. Each embedding is normalized before storage or search.
- **Storage and retrieval** in `app/search/` persist documents, text, metadata and float32 vectors in SQLite. An in-memory FAISS `IndexFlatIP` computes exact cosine matches over normalized vectors. A candidate must clear the configured floor and be within 0.10 of the best score. This design suits a personal library that fits in memory.
- **Answers** in `app/service.py` use a structured [chat response](https://docs.ollama.com/api/chat) containing a draft and passage numbers. The verifier matches each sentence back to a cited passage and returns the original wording. It rejects invalid references or unmatched sentences. This favors direct factual questions and can abstain on valid paraphrases, calculations or complex summaries. Check citations for context.
- **API and interface** in `app/api/` and `app/static/` serve FastAPI routes and a dependency-free browser client. Each question stands alone. Recent questions last until the tab reloads.

### Sync and caching

Every sync scans metadata. Only new or changed files are downloaded and embedded. The manifest compares Drive IDs, filenames, MIME types and content checksums or revisions. A complete scan removes entries that disappeared. A bad revision is reported separately, excluded from search and retried on the next sync.

Downloads run with bounded concurrency. Parsing and database work run off the event loop. SQLite commits the changes only after a replacement FAISS snapshot builds successfully. An incomplete listing or model failure leaves the previous snapshot intact. A reader already in progress can finish on that snapshot. The 128-entry in-memory answer cache includes filters and `top_k` in its key and clears on content changes.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Endpoint that receives document text, questions and retrieved passages |
| `EMBED_MODEL` | `nomic-embed-text` | Embedding model. Changing it selects a separate index |
| `CHAT_MODEL` | `qwen2.5:1.5b` | Answer model with structured output |
| `DATA_DIR` | `./data` | SQLite storage directory |
| `MIN_SIMILARITY` | `0.56` | Cosine floor tuned on the English sample files. Re-evaluate with other models and corpora |
| `BATCH_SIZE` | `16` | Maximum embeddings per request |
| `SYNC_CONCURRENCY` | `4` | Files parsed concurrently |
| `MAX_FILE_MB` | `25` | Maximum downloaded bytes per Drive file in MiB |

The [Google Docs export limit](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/export) also applies. PDFs need a readable text layer. Run OCR separately for scanned pages. Text supports UTF-8 and UTF-16 with a byte order mark.

### Local data and access

This is a single-user application without sign-in. Keep it bound to localhost. It does not enforce per-user Drive permissions. Anyone with access to the app can query the indexed documents. A successful sync is required to reflect access changes. An older database can remain on disk when switching folders or models. Stop the server and remove the relevant file in `data/` to discard a local index. Treat the database as sensitive plaintext. Keep `.env`, keys and data out of source control.

## Verify

```sh
uv run pytest -q
uv run ruff check app tests scripts
uv run ruff format --check app tests scripts
uv run python -m scripts.evaluate
```

The offline tests use temporary databases, real PDFs and FAISS, with simulated Google Drive, OAuth and model responses. They cover pagination, exports, access errors, filtering, updates, deletions, concurrency, cache invalidation and rollback. The evaluation script uses Ollama and a fresh sample database to check nine questions, including a two-source answer and two unsupported requests. It does not access Drive. Results can change with model versions.

To check a live Drive connection, place a text file, a Google Doc and a PDF containing distinct facts in the shared folder. Sync, ask for each fact and check the citations. Edit one file and move another out of the folder. The next sync should report one indexed and one deleted file and return only the updated facts.

## Continuous integration

A workflow template in [docs/tests.yml](docs/tests.yml) runs the offline tests, linting, formatting and Compose checks on a Linux runner. To enable GitHub Actions, copy the template to `.github/workflows/tests.yml` and push with workflow permissions. The checks need no Google credentials.

## Docker Compose

To run the sample stack without a host Ollama installation, run `docker compose up --build`. The first start pulls both models into a named volume. To read a real folder, set the Drive values in `.env` and run the command below. The override mounts the key as a read-only secret. Make sure the container user can read it.

```sh
docker compose -f compose.yaml -f compose.drive.yaml up --build
```

The browser URL is the same as for the native server. Run one stack at a time on port 8000. Use `docker compose down` to stop the sample stack. The models and index stay in named volumes.
