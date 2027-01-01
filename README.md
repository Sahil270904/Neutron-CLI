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
- **Tools ("arms"):** `lookup_contact`, `rag_search`, `search_conversations`, `read_conversation`, `search_memory`, `save_memory`, `update_memory`, `delete_memory`, `send_email`, filesystem tools (`list_dir`, `read_text_file`, `create_folder`, `write_text_file`, `move_or_rename`, `delete_path`) — each with strict Pydantic schemas and audit logging.
- **System & shell tools (guardrailed):** `get_system_info`, `clipboard_read`, `clipboard_write`, `open_app`, `open_url`, `run_command` — every call goes through a risk tier (`READ` / `LAUNCH` / `SHELL` / `DESTRUCTIVE`), human approval and a JSONL audit log.
- **Web browsing (`web_fetch`):** fast HTTP(S) fetching with SSRF protection (private/local ranges blocked), readability extraction to clean Markdown, link extraction, size caps and clean truncation.
- **Browser control (`browser_navigate`, `browser_get_dom`, `browser_click`, `browser_type`, `browser_scroll`, `browser_screenshot`, `browser_close`):** lazy, stateful Playwright Chromium per conversation (visible window by default, headless optional), with a compact interactive DOM snapshot (refs like `n1`, `n2`) and idle auto-cleanup.
- **Code execution (`run_code`):** sandboxed Python / JavaScript / Bash runner (Docker isolation by default, local subprocess fallback for trusted dev machines) with strict timeouts and output truncation.
- **Independent feature flags:** `ENABLE_WEB_BROWSING`, `ENABLE_BROWSER_CONTROL`, `ENABLE_CODE_EXECUTION`, `ENABLE_SYSTEM_TOOLS`, `ENABLE_SHELL_TOOLS` can switch each toolset off.
- **Audit trail:** every tool call and rejection is written to `action_logs`.
- **Flexible providers:** OpenAI / any OpenAI-compatible gateway, Anthropic / local Anthropic-format proxy, Ollama, or Gemini. Embeddings can run locally (model2vec, no API key).
- **Interfaces:** a Windows desktop app (pywebview), an interactive CLI and a FastAPI server with streaming + approval endpoints.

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
#    Browser control needs the Chromium build once (one-time, ~150 MB):
.\.venv\Scripts\python.exe -m playwright install chromium
#    Optional: pre-pull the code-sandbox images (Docker backend only):
#    docker pull python:3.12-slim ; docker pull node:20-slim ; docker pull alpine:3.20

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
.\.venv\Scripts\python.exe cli.py          # terminal CLI
# or launch the desktop app (no console window):
.\.venv\Scripts\pythonw.exe Neutron.pyw    # Desktop shortcut "Neutron" does the same
```

> On Windows PowerShell, calling `.\.venv\Scripts\python.exe` directly avoids execution-policy issues with `Activate.ps1`. On macOS/Linux, activate the venv and use `python`.

Try:

> Send an email to Rahul about the launch delay

Neutron calls `lookup_contact` and `rag_search`, drafts the email, pauses for approval (`y`/`n`), then sends (or dry-runs) and confirms. Casual chat works too — `hi`, `what's up`, `tell me about project orion`, `remember that I prefer tea over coffee`.

`startup.txt` contains a copy-paste PowerShell block for day-to-day startup.

## Desktop app

The desktop app (`Neutron.pyw` → `desktop/main.py`) is a pywebview window using Edge WebView2, with its HTML/CSS/JS frontend in `desktop/web/` and the Python bridge in `desktop/bridge.py`. It shares the same agent graph, tools and `users` table as the CLI.

- **Login gate:** asks for the same invite-only secret word as the CLI (checked against `users`, no saved session).
- **Chats sidebar:** every launch starts on a fresh empty chat; earlier conversations stay in the sidebar, can be renamed or deleted, and are persisted in `.neutron/desktop_chats.json`. Each chat is its own `desktop-*` LangGraph thread.
- **Approvals:** emails, filesystem actions, `run_code`, `browser_*` and system/shell tools open in-app approval cards with edit/reject/typed-`YES` flows instead of terminal prompts.
- **Shortcuts:** `Ctrl+N` new chat, `Ctrl+B` toggle chat list, `Ctrl+O` toggle session panel, `Ctrl+Q` quit, `Enter` send, `Ctrl+Enter` / `Ctrl+J` newline.
- **Slash commands:** `/new`, `/clear`, `/help` (also `/keys`), `/sidebar`, `/exit`, `/quit`.
- **Single instance:** WebView2's user data folder (`.neutron/webview/EBWebView`) is exclusive, so only one app instance can run at a time.
- **Headless bridge test:** `.\.venv\Scripts\python.exe desktop\smoke_test.py` (no window, LLM or DB needed).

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
| `AGENT_HISTORY_MAX_MESSAGES`, `AGENT_HISTORY_MAX_CHARS` | Prompt window sent to the model each turn (default 16 messages / 24,000 chars; full thread stays in the checkpoint) |
| `APPROVAL_REQUIRED_CODE_EXEC` | Require approval for every `run_code` call (default `true`) |
| `APPROVAL_REQUIRED_BROWSER_ACTIONS` | Require approval for `browser_click` / `browser_type` (default `true`) |
| `ENABLE_WEB_BROWSING`, `ENABLE_BROWSER_CONTROL`, `ENABLE_CODE_EXECUTION` | Feature flags to disable a toolset entirely (default `true`) |
| `WEB_FETCH_TIMEOUT_SEC`, `WEB_FETCH_MAX_CHARS`, `WEB_FETCH_MAX_BYTES` | `web_fetch` timeout, Markdown truncation limit (<= 20,000), download size cap |
| `ALLOW_LOCAL_NETWORK_FETCH` | Allow fetching localhost/private IPs (default `false`; SSRF risk) |
| `ENABLE_SYSTEM_TOOLS`, `ENABLE_SHELL_TOOLS` | Feature flags for the guardrail-wrapped system tools (default `true`) |
| `NEUTRON_AUDIT_LOG_PATH` | JSONL audit log written by every guarded tool (default `logs/neutron_audit.jsonl`) |
| `NEUTRON_BROWSER_HEADLESS` | Playwright headless mode (default `false` = visible window) |
| `NEUTRON_BROWSER_PROFILE_DIR` | Dedicated Playwright profile folder (default `.neutron/browser_profile`) |
| `NEUTRON_ALLOW_HARD_BLOCKED_COMMANDS` | Permit `format`, `diskpart`, registry writes behind a typed `YES` (default `false` = hard-blocked) |
| `BROWSER_HEADLESS`, `BROWSER_IDLE_TTL_SEC`, `BROWSER_ACTION_TIMEOUT_MS`, `BROWSER_NAV_TIMEOUT_MS` | Playwright browser settings (`BROWSER_HEADLESS` is superseded by `NEUTRON_BROWSER_HEADLESS`; idle sessions auto-close) |
| `CODE_EXEC_BACKEND` | `docker` (recommended, isolated) or `local` (temp-dir subprocess, trusted dev only) |
| `CODE_EXEC_DEFAULT_TIMEOUT_SEC`, `CODE_EXEC_MAX_TIMEOUT_SEC`, `CODE_EXEC_MAX_OUTPUT_CHARS` | `run_code` limits |
| `CODE_EXEC_ALLOW_NETWORK` | Give the Docker sandbox network access (default `false`) |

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
- `search_memory` searches saved memories only and returns each match's `id`, fact, category and score. The agent always searches first when asked to remember, update, correct, or forget something.
- `save_memory` stores a remembered fact in the same `rag_documents` table (`source="memory"`), searchable across sessions. It is used only when `search_memory` finds no related or conflicting memory.
- `update_memory` overwrites an existing saved memory by `memory_id`, replacing its content (re-embedded and de-duplicated) instead of creating a duplicate; the agent then confirms the exact change. For example, "remember I now prefer coffee" updates "prefers tea" to "prefers coffee".
- `delete_memory` removes a remembered fact by `memory_id` or key phrase/exact text (e.g. "delete my tea preference"); if several memories match it returns candidates without deleting. Uploaded documents are never touched.
- **Saved conversations:** the desktop app starts a fresh empty conversation on every launch, while all earlier chats stay in the sidebar (`.neutron/desktop_chats.json`). `search_conversations` and `read_conversation` are read-only tools the agent uses to recall information from ANY saved conversation when asked, even from a brand-new chat. Each chat keeps its own `desktop-*` LangGraph thread.
- `examples/sample_project_notes.md` is a demo document you can copy into `data/inbox/`.

## Web browsing, browser control & code execution

Each toolset can be turned off independently with its `ENABLE_*` flag.

- **`web_fetch`** — fast, cheap static reading. Returns clean Markdown (`content_markdown`), title, final URL after redirects, optional `links` (`extract_links=true`), and `truncated`. Local/private network targets (localhost, RFC1918, link-local/metadata IPs, `::1`) are blocked unless `ALLOW_LOCAL_NETWORK_FETCH=true`; redirect hops are re-validated (max 5). PDFs/images are rejected with `unsupported_content_type`.
- **Browser tools** — one stateful headless Chromium context per conversation thread, started lazily on the first `browser_navigate`. `browser_get_dom` (and every navigate/click) returns an interactive snapshot where visible elements carry refs (`n1`, `n2`, ...): pass a ref, a CSS selector, or the visible text as `target` to `browser_click` / `browser_type`. `browser_screenshot` returns base64 PNG (`full_page=true` for the whole page). Sessions close after `BROWSER_IDLE_TTL_SEC` of inactivity or on `browser_close`/exit. Navigation uses the same SSRF guard as `web_fetch`.
- **`run_code`** — runs Python, JavaScript, or Bash. With `CODE_EXEC_BACKEND=docker` each run is a fresh `--rm` container with `--network none`, read-only root + 64 MB tmpfs `/tmp`, 512 MB RAM, 1 CPU, 64 PIDs and the `nobody` user, force-removed on timeout. With `CODE_EXEC_BACKEND=local` it runs in a fresh temp directory with a minimal environment (no secrets) and the process tree is killed on timeout; this backend is for trusted dev machines only. `stdout`/`stderr` keep head + tail when truncated so tracebacks stay visible. Bash on the local backend needs Git Bash/WSL (`sh`/`bash` on PATH); JavaScript needs `node` on PATH.
- **Approvals:** every guardrail-wrapped tool (`web_fetch`, `get_system_info`, `clipboard_*`, `open_app`, `open_url`, `run_command`, and all `browser_*`) pauses at the `approval` node or its CLI `[y/N]` prompt showing the tool name, exact resolved arguments and risk tier (`READ` / `LAUNCH` / `SHELL` / `DESTRUCTIVE`). `DESTRUCTIVE` calls (e.g. `Remove-Item`, `del`, `Stop-Process -Force`, `icacls`, `shutdown`) require typing `YES`; `format`, `diskpart` and registry writes are hard-blocked unless `NEUTRON_ALLOW_HARD_BLOCKED_COMMANDS=true`. Each call appends a JSON line to `logs/neutron_audit.jsonl` (`NEUTRON_AUDIT_LOG_PATH`) and returns `{"ok", "data", "error", "truncated"}`. `run_command` runs PowerShell with a 16 KB output cap and 30s default / 120s max timeout. `browser_*` uses a dedicated persistent profile under `.neutron/browser_profile` (never Brave's profile); `NEUTRON_BROWSER_HEADLESS=false` shows the window. `run_code` still has its own approval gate.

## System & shell tools (guardrailed)

Enabled by `ENABLE_SYSTEM_TOOLS` and `ENABLE_SHELL_TOOLS` (both default `true`). Every call is wrapped by `app/tools/guardrails.py` and requires approval (with a typed `YES` for `DESTRUCTIVE` risk).

- **`get_system_info`** (`READ`) — OS, CPU, memory, disk and hostname summary.
- **`clipboard_read`** (`READ`) / **`clipboard_write`** (`LAUNCH`) — read and set the Windows clipboard.
- **`open_app`** (`LAUNCH`) — start an installed application by name or path.
- **`open_url`** (`LAUNCH`) — open an HTTP(S) URL in Brave (with optional fallback to the default browser).
- **`run_command`** (`SHELL` / `DESTRUCTIVE`) — run a PowerShell command with a 16 KB output cap and 30s default / 120s max timeout. `DESTRUCTIVE` commands require typing `YES`; `format`, `diskpart` and registry writes are hard-blocked unless `NEUTRON_ALLOW_HARD_BLOCKED_COMMANDS=true`.
- Every guarded call appends a JSON line to `logs/neutron_audit.jsonl` (`NEUTRON_AUDIT_LOG_PATH`) and returns `{"ok", "data", "error", "truncated"}`.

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
├── Neutron.pyw               # desktop app launcher (no console window)
├── desktop/                  # desktop app: pywebview window, HTML/CSS/JS frontend, bridge
│   ├── main.py               # window setup (pywebview + Edge WebView2, Win32 icon)
│   ├── bridge.py             # Python ↔ JS bridge (chats, streaming, approvals)
│   ├── decisions.py          # approval decision payload helpers
│   ├── smoke_test.py         # headless bridge smoke test
│   └── web/                  # index.html, styles.css, app.js
├── startup.txt               # copy-paste startup commands
├── docker-compose.yml        # Postgres 16 + pgvector (port 5433, memory-capped)
├── infra/init.sql            # CREATE EXTENSION vector
├── requirements.txt / .env.example / .gitignore
├── examples/                 # demo document for the RAG inbox
├── assets/                   # Neutron logo (PNG + SVG) and app icon (neutron.ico)
├── scripts/
│   ├── ingest.py             # ingest files/folders into pgvector
│   ├── add_contact.py        # add/update a contact
│   ├── add_user.py           # add/update/enable/disable CLI/desktop users
│   ├── make_logo.py          # regenerate assets/neutron_logo.png
│   ├── smoke_test_tools.py   # guardrail/system/shell/browser tool smoke test
│   └── smoke_test_conversations.py  # saved-conversation recall smoke test
├── data/inbox/               # drop documents here (git-ignored)
└── app/
    ├── config.py             # pydantic-settings
    ├── db/                   # models, session, audit, checkpointer, init_db
    ├── rag/                  # loaders, store, ingest, retriever tool
    ├── tools/                # schemas, contacts, email, memory, registry/executor
    │   ├── fs_tool.py / fs_permissions.py   # full-device filesystem tools + permission gate
    │   ├── system_tool.py / guardrails.py   # system/shell tools, risk tiers, approval + audit wrapper
    │   ├── conversation_tool.py             # search_conversations / read_conversation
    │   ├── web_browsing/     # fetcher (SSRF guard), parser (HTML→Markdown), web_fetch tool
    │   ├── browser_control/  # session manager, DOM snapshot, actions, browser_* tools
    │   ├── code_execution/   # docker + local sandboxes, runner, run_code tool
    │   └── session_allow.py  # in-memory "allow for session" list
    ├── agent/                # state, prompts, llm factory, graph, runner
    ├── ui/                   # terminal UI helpers (wordmark banner, selectable menu)
    └── api/                  # FastAPI main + schemas
```

Runtime state (desktop chats, WebView2 data, browser profile, filesystem audit log) lives in `.neutron/` and `logs/`, both git-ignored.

## Safety model

- **HITL:** `send_email`, filesystem tools, `run_code`, and `browser_click` / `browser_type` route to an `approval` node whose first action is `interrupt()`; state is checkpointed in Postgres, so approval survives restarts. Rejections go back to the agent as feedback with optional user feedback. CLI prompts are selectable menus (arrow keys / Enter / number keys).
- **Sandboxing:** `web_fetch` and browser navigation block local/private network ranges; `run_code` uses isolated, network-less Docker containers by default; the local subprocess fallback strips secrets from the environment and kills the process tree on timeout.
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

- **`content-blocked` from a gateway:** some OpenAI/Anthropic-compatible gateways apply keyword filters to short phrasings (e.g. `hii neutron, how are you?`, `send an email to rahul`). Neutron automatically retries once with the message phrased as "The user says: …", which gets past the filter. If it still fails, add context (`Send an email to Rahul about the launch delay`) or switch providers.
- **`401 unauthorized`:** verify the key/base URL for your selected `LLM_PROVIDER`.
- **Database unreachable:** check your network connection and `DATABASE_URL` in `.env`; the CLI prints a hint instead of a traceback when the database cannot be reached.
- **Access denied at CLI startup:** add or re-enable your user with `python scripts/add_user.py <username>`.
- **Desktop app won't open a second window:** WebView2's user data folder is exclusive — close the running Neutron instance first (a second launch fails with `0x8007139F`).
- **Desktop app shows a connection error to `127.0.0.1:3456`:** the local Anthropic-format proxy from your `.env` isn't running; start it and relaunch.
- **Embedding dimension mismatch:** align `EMBEDDING_DIM` with the model, drop `rag_documents`, re-run `init_db`, and re-ingest.
- **PowerShell `Activate.ps1` blocked:** call `.\.venv\Scripts\python.exe` directly instead of activating.
