# Neutron

<p align="center">
  <img src="assets/neutron_logo.png" alt="Neutron logo" width="160">
</p>

A local-first, autonomous RAG assistant with **Brain** (LangGraph state machine), **Memory** (PostgreSQL + pgvector + LangGraph checkpoints), and **Arms** (audited tools with human-in-the-loop approval).

Neutron chats casually, remembers facts across sessions, searches your personal documents (RAG), looks up contacts, and drafts/sends emails — but never sends anything irreversible without your explicit approval.

## Screenshots

### Persistent Memory Recall Across Sessions
Starting Neutron in the terminal and immediately recalling stored user identity and preferences

<img width="1920" height="1020" alt="Screenshot 2026-12-20 142308" src="https://github.com/user-attachments/assets/65c8880f-682a-435e-8a42-4eaa335a2fae" />
<img width="1920" height="1020" alt="Screenshot 2026-12-20 142640" src="https://github.com/user-attachments/assets/7fb75085-4423-4c9f-b7a5-9fd700b12dee" />

## Features

- **Agentic graph (LangGraph):** `agent → approval (interrupt) → tools → agent`, with persistent thread memory via `PostgresSaver`.
- **RAG + long-term memory in one table:** `.txt` / `.md` / `.pdf` documents and remembered facts live in `rag_documents` (pgvector).
- **Human-in-the-loop email:** `send_email` pauses with `interrupt()`; you approve or reject (with feedback) in the CLI or via `POST /approve`.
- **Tools ("arms"):** `lookup_contact`, `rag_search`, `save_memory`, `delete_memory`, `send_email` — each with strict Pydantic schemas and audit logging.
- **Audit trail:** every tool call and rejection is written to `action_logs`.
- **Flexible providers:** OpenAI / any OpenAI-compatible gateway, Anthropic / local Anthropic-format proxy, Ollama, or Gemini. Embeddings can run locally (model2vec, no API key).
- **Interfaces:** interactive CLI and a FastAPI server with streaming + approval endpoints.

## Architecture

```
┌──────────────── Your machine ────────────────┐
│  cli.py  (in-process)      FastAPI (optional)│
│      └───────────┬───────────────┘           │
│                  ▼                           │
│        LangGraph StateGraph                  │
│  ┌────────┐  ┌───────────┐  ┌─────────────┐  │
│  │ agent  │─▶│ approval  │─▶│   tools     │  │
│  │ (LLM)  │◀─│ interrupt │  │ RAG/contact │  │
│  └────────┘  └───────────┘  │ memory/mail │  │
│        └───────────────────▶└─────────────┘  │
│                  │ SQLAlchemy / psycopg3     │
└──────────────────┼───────────────────────────┘
                   ▼
   PostgreSQL 16 + pgvector (Docker or Neon/Supabase)
   ├─ contacts, action_logs, rag_documents, users
   └─ LangGraph checkpoints (thread memory)
                   ▲
                   │ outbound calls only
        LLM / embeddings provider (cloud API or local)
```

## Quickstart

Requires Python 3.11+ and PostgreSQL with the `vector` extension (Docker Compose included, or a free Neon/Supabase database).

```powershell
# 1. Install
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Configure
Copy-Item .env.example .env
#    edit .env: set your LLM provider/key (and DATABASE_URL if not using Docker)

# 3. Start Postgres + pgvector (skip if using a cloud database)
docker compose up -d

# 4. Create the extension, tables and checkpoint tables
.\.venv\Scripts\python.exe -m app.db.init_db

# 5. Add a CLI user (invite-only login) and a contact
.\.venv\Scripts\python.exe scripts\add_user.py sahil      # prompts for a secret word twice
.\.venv\Scripts\python.exe scripts\add_contact.py "Rahul Sharma" rahul@example.com --relationship friend
#    put .txt/.md/.pdf files in data\inbox, then:
.\.venv\Scripts\python.exe scripts\ingest.py data\inbox

# 6. Talk to Neutron
.\.venv\Scripts\python.exe cli.py
```

> On Windows PowerShell, calling `.\.venv\Scripts\python.exe` directly avoids execution-policy issues with `Activate.ps1`. On macOS/Linux, activate the venv and use `python`.

Try:

> Send an email to Rahul about the launch delay

Neutron calls `lookup_contact` and `rag_search`, drafts the email, pauses for approval (`y`/`n`), then sends (or dry-runs) and confirms. Casual chat works too — `hi`, `what's up`, `tell me about project orion`, `remember that I prefer tea over coffee`.

`startup.txt` contains a copy-paste PowerShell block for day-to-day startup.

## CLI login (invite-only)

Starting the CLI requires a secret word that is checked against the `users` table on every launch (no saved sessions). Users are managed with `scripts/add_user.py`:

```powershell
.\.venv\Scripts\python.exe scripts\add_user.py sahil              # add or update a user (prompts for the secret word)
.\.venv\Scripts\python.exe scripts\add_user.py --disable sahil    # revoke access immediately
.\.venv\Scripts\python.exe scripts\add_user.py --enable sahil     # restore access
```

Only the bcrypt hash of the secret word is stored. Deactivated users cannot log in.

## Configuration

All settings live in `.env` (see `.env.example`). Key variables:

| Variable | Purpose |
|---|---|
| `LLM_PROVIDER` | `openai` \| `anthropic` \| `ollama` \| `gemini` |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | OpenAI or any OpenAI-compatible gateway |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` | Claude API or an Anthropic-format proxy |
| `LLM_MODEL` | Chat model name |
| `EMBEDDING_PROVIDER` | `auto` (follow `LLM_PROVIDER`) \| `local` \| `openai` \| `ollama` \| `gemini` |
| `EMBEDDING_DIM` | Must match the embedding model (1536 OpenAI, 512 local default) |
| `DATABASE_URL` | `postgresql+psycopg://user:pass@host:port/db` |
| `EMAIL_MODE` | `dry_run` (default, safe) or `smtp` |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_FROM` | Gmail SMTP credentials |
| `APPROVAL_REQUIRED_EMAIL` | Keep `true` to require HITL approval for sends |

### Provider examples

- **OpenAI:** `LLM_PROVIDER=openai`, `OPENAI_API_KEY=sk-...`, `LLM_MODEL=gpt-4o-mini`, `EMBEDDING_PROVIDER=auto`.
- **Anthropic-compatible / local proxy** (no embeddings endpoint): `LLM_PROVIDER=anthropic`, `ANTHROPIC_BASE_URL=http://127.0.0.1:3456`, `ANTHROPIC_API_KEY=...`, `LLM_MODEL=deepseek-v4.1-flash`, plus `EMBEDDING_PROVIDER=local`, `EMBEDDING_MODEL=minishlab/potion-retrieval-32M`, `EMBEDDING_DIM=512`.
- **Local embeddings (any provider):** `EMBEDDING_PROVIDER=local` uses `model2vec` static models (CPU, numpy only, no API key; downloaded once from Hugging Face).
- **Ollama:** `LLM_PROVIDER=ollama`, `pip install langchain-ollama`, `ollama pull llama3.2`, `ollama pull nomic-embed-text`, `EMBEDDING_DIM=768`.
- **Gemini:** `LLM_PROVIDER=gemini`, `pip install langchain-google-genai`, `GOOGLE_API_KEY=...`, set `LLM_MODEL`, `EMBEDDING_MODEL`, `EMBEDDING_DIM`.
- **Cloud Postgres:** point `DATABASE_URL` at Neon/Supabase (enable `vector` once), then run `python -m app.db.init_db`.

If you switch embedding models, update `EMBEDDING_MODEL` and `EMBEDDING_DIM`, then `DROP TABLE rag_documents;`, re-run `python -m app.db.init_db`, and re-ingest.

## Gmail SMTP (real sends)

1. Enable 2-Step Verification on your Google account.
2. Create an App Password: Google Account → Security → 2-Step Verification → App passwords.
3. In `.env`: `EMAIL_MODE=smtp`, `SMTP_USER=you@gmail.com`, `SMTP_PASSWORD=<16-char app password>`, `EMAIL_FROM=you@gmail.com`.
4. Keep `APPROVAL_REQUIRED_EMAIL=true` — every send pauses for approval via LangGraph `interrupt()`.

## Knowledge base (RAG)

- Put `.txt`, `.md`, or `.pdf` files in `data/inbox/` (or upload via `POST /ingest`).
- Ingest: `python scripts/ingest.py data/inbox` (or `python cli.py --ingest data/inbox`).
- Files are deduped by content hash; `--force` re-ingests after edits.
- `save_memory` stores remembered facts in the same `rag_documents` table (`source="memory"`), searchable across sessions.
- `delete_memory` removes a remembered fact by key phrase or exact text (e.g. "delete my tea preference"); if several memories match it returns candidates without deleting. Uploaded documents are never touched.
- `examples/sample_project_notes.md` is a demo document you can copy into `data/inbox/`.

## FastAPI (optional)

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.api.main:app --host 127.0.0.1 --port 8000
```

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness + provider info |
| `POST /chat` | `{"message": "...", "thread_id": "api-default"}` → `completed` with `reply`, or `interrupted` with `pending_action` |
| `POST /chat/stream` | Same input; Server-Sent Events (`node`, `interrupt`, `final`, `error`) |
| `POST /approve` | `{"thread_id": "...", "approved": true}` (optional `feedback`, `edited_args`) → resumes the paused graph |
| `POST /ingest` | `multipart/form-data` with one or more `files` (optional `force=true`) |

```powershell
curl.exe -X POST http://127.0.0.1:8000/chat -H "Content-Type: application/json" -d '{\"message\":\"Send an email to Rahul about the launch delay\",\"thread_id\":\"t1\"}'
curl.exe -X POST http://127.0.0.1:8000/approve -H "Content-Type: application/json" -d '{\"thread_id\":\"t1\",\"approved\":true}'
```

## Project layout

```
Neutron/
├── cli.py                    # interactive CLI (in-process graph, approval prompts)
├── startup.txt               # copy-paste startup commands
├── docker-compose.yml        # Postgres 16 + pgvector (port 5433, memory-capped)
├── infra/init.sql            # CREATE EXTENSION vector
├── requirements.txt / .env.example / .gitignore
├── examples/                 # demo document for the RAG inbox
├── assets/                   # Neutron logo (PNG + SVG)
├── scripts/
│   ├── ingest.py             # ingest files/folders into pgvector
│   ├── add_contact.py        # add/update a contact
│   ├── add_user.py           # add/update/enable/disable CLI users
│   └── make_logo.py          # regenerate assets/neutron_logo.png
├── data/inbox/               # drop documents here (git-ignored)
└── app/
    ├── config.py             # pydantic-settings
    ├── db/                   # models, session, audit, checkpointer, init_db
    ├── rag/                  # loaders, store, ingest, retriever tool
    ├── tools/                # schemas, contacts, email, memory, registry/executor
    ├── agent/                # state, prompts, llm factory, graph, runner
    ├── ui/                   # terminal UI helpers (wordmark banner)
    └── api/                  # FastAPI main + schemas
```

## Safety model

- **HITL:** `send_email` routes to an `approval` node whose first action is `interrupt()`; state is checkpointed in Postgres, so approval survives restarts. Rejections go back to the agent as feedback.
- **Strict tool args:** every tool has a Pydantic schema; invalid arguments become an error `ToolMessage` (audited) instead of crashing the graph.
- **Audit log:** every tool call and rejection is written to `action_logs` (arguments, result, status, duration, thread_id, timestamp).
- **Dry-run default:** `EMAIL_MODE=dry_run` logs instead of sending until SMTP is configured.
- **Secrets:** all credentials live in `.env`, which is git-ignored; `.env.example` is the template.

## Adding a new tool ("arm")

1. Add a Pydantic args schema in `app/tools/schemas.py`.
2. Create `app/tools/<name>_tool.py` with `@tool(args_schema=YourArgs)`.
3. Register it in `ALL_TOOLS` in `app/tools/registry.py` (validation + audit come for free).
4. If it is irreversible, route it through the approval node in `app/agent/graph.py` like `send_email`.

## Troubleshooting

- **`content-blocked` from a gateway:** some OpenAI/Anthropic-compatible gateways apply keyword filters to short phrasings (e.g. `send an email to rahul`). Add context (`Send an email to Rahul about the launch delay`) or switch providers.
- **`401 unauthorized`:** verify the key/base URL for your selected `LLM_PROVIDER`.
- **Database unreachable:** check your network connection and `DATABASE_URL` in `.env`; the CLI prints a hint instead of a traceback when the database cannot be reached.
- **Access denied at CLI startup:** add or re-enable your user with `python scripts/add_user.py <username>`.
- **Embedding dimension mismatch:** align `EMBEDDING_DIM` with the model, drop `rag_documents`, re-run `init_db`, and re-ingest.
- **PowerShell `Activate.ps1` blocked:** call `.\.venv\Scripts\python.exe` directly instead of activating.
