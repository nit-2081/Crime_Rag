# Agentic RAG SQL Chatbot

A conversational Agentic RAG chatbot that answers natural-language questions
about a Microsoft SQL Server database. It behaves like a database analyst:
it understands the question and conversation history, retrieves the database
knowledge it needs, builds and validates a logical query plan, generates and
safely executes read-only SQL, interprets the real results, and answers in
natural language with follow-up support.

This is not a plain Text-to-SQL app. Retrieval, reasoning, query planning, SQL
generation, execution and conversational context are separate responsibilities
coordinated through a **LangGraph** workflow. LLMs handle language
understanding, knowledge selection, planning, SQL generation and result
interpretation; deterministic code handles parsing, catalog lookups,
validation, permissions and execution.

See `Docs/agentic_rag_sql_chatbot_architecture.md` for the full architecture and
`Docs/phase_7_plan.md` for the Phase 7 (LangGraph + API + frontend) plan.

---

## Architecture at a glance

| Layer | Technology |
| --- | --- |
| Orchestration | LangGraph `StateGraph` |
| Backend / API | FastAPI (+ SSE streaming) |
| Frontend | Streamlit |
| LLM providers | Ollama, OpenAI, OpenRouter, Gemini (one active at a time) |
| Vector store | ChromaDB |
| Knowledge graph | NetworkX |
| Database | Microsoft SQL Server (read-only execution) |
| Conversation store | SQLite |
| Graph checkpoints | LangGraph `SqliteSaver` |

### The turn workflow

One chat turn runs through the graph in this order:

```
load_context → understand → retrieve → plan → validate_plan → execute → analyze → finalize
```

`understand` short-circuits to `finalize` for out-of-scope messages and
clarifications. Any node failure routes to a terminal `error` node that
persists nothing. The planner and analyzer keep their own bounded one-shot
repairs; the graph does not add a retry layer.

Two persistence stores are used deliberately:

- `data/conversations.db` — the SQLite conversation store; the source of truth
  for chat history and pending clarifications.
- `data/checkpoints.db` — the LangGraph checkpointer; graph state keyed by
  `thread_id = conversation_id`.

---

## Requirements

- Windows with access to the target SQL Server database
- Python (the project uses a local virtual environment at `pyvenv/`)
- An ODBC driver for SQL Server (default: `ODBC Driver 17 for SQL Server`)
- A configured LLM provider (local Ollama, or an API key for OpenAI /
  OpenRouter / Gemini)

---

## Setup

1. **Create `.env`** from the template and fill in the values:

   ```powershell
   Copy-Item .env.example .env
   ```

   Set the database connection, choose an `LLM_PROVIDER`, and provide the
   matching model/credentials. The Phase 7 defaults (SQLite checkpointer at
   `./data/checkpoints.db`) work out of the box.

2. **Install dependencies** into the project virtual environment:

   ```powershell
   pyvenv\Scripts\python.exe -m pip install -r requirements.txt
   ```

---

## Running

Start the backend and the frontend from the project root.

**Backend (FastAPI):**

```powershell
pyvenv\Scripts\python.exe -m uvicorn app.main:app --reload
```

**Frontend (Streamlit):**

```powershell
pyvenv\Scripts\python.exe -m streamlit run frontend\app.py
```

The Streamlit app reads `BACKEND_URL` (default `http://127.0.0.1:8000`) and also
exposes the backend URL and configured chat-model picker in its sidebar. The
sidebar shows a live health indicator and a "New conversation" button; past
turns are reloaded from the backend on refresh. Configure each provider's API
key and model in `.env`; secrets remain on the backend.

---

## API

Base path: `/api`.

### `POST /api/chat`

Request:

```json
{ "conversation_id": "optional-existing-id", "message": "how many accused are female" }
```

Response:

```json
{
  "conversation_id": "uuid",
  "answer": "There are 816 female accused.",
  "status": "ok",
  "data": {
    "query_type": "new_question",
    "plan": { },
    "result": { "result_sets": [], "elapsed_ms": 120 }
  }
}
```

`status` is one of `ok`, `clarification`, `out_of_scope`, `error`. `data` is
populated only for `ok` turns. SQL is omitted by default. Clients may opt in
with `"include_sql": true`; returned SQL contains parameter placeholders only,
never bound values. Credentials, internal error codes and stack traces are not
returned.

### `POST /api/chat/stream`

Server-Sent Events for one turn. Stage events arrive in workflow order, then a
single final payload:

```text
event: stage
data: {"stage": "retrieve", "label": "Retrieving database knowledge"}

event: final
data: {"conversation_id": "...", "status": "ok", "answer": "...", "data": {}}

event: error
data: {"code": "turn_failed", "message": "I couldn't complete that request."}
```

Stages are `understanding`, `retrieve`, `plan`, `validate`, `execute`,
`analyze`. A failure emits a sanitized `error` event and closes cleanly.

### `GET /api/conversations/{id}`

Returns the full transcript for a conversation. Returns `404` for an unknown id.

### `GET /api/health`

Reports application health, environment and version.

---

## Configuration

Settings are loaded from `.env` (see `.env.example` for all keys). Phase 7 adds:

| Variable | Default | Purpose |
| --- | --- | --- |
| `GRAPH_CHECKPOINT_BACKEND` | `sqlite` | `sqlite` or `memory` |
| `GRAPH_CHECKPOINT_PATH` | `./data/checkpoints.db` | checkpoint database path |
| `GRAPH_CHECKPOINT_BUSY_TIMEOUT_MS` | `5000` | SQLite busy timeout |
| `BACKEND_URL` | `http://127.0.0.1:8000` | backend URL used by the Streamlit app |

---

## Verification scripts

Each phase has a focused verification script in `scripts/`. The Phase 7 graph
and API scripts are deterministic and stub all external components (no LLM,
database or Chroma access):

```powershell
pyvenv\Scripts\python.exe scripts\verify_graph.py
pyvenv\Scripts\python.exe scripts\verify_api.py
```

Earlier phase scripts (`verify_knowledge.py`, `verify_retrieval.py`,
`verify_planning.py`, `verify_sql.py`, `verify_response.py`, `verify_llm.py`)
exercise the Phase 1–6 pipelines and may require the database and a configured
LLM provider.

---

## Project layout

```text
app/
  api/routes/        FastAPI routes (chat, chat/stream, conversations, health)
  agents/            context, retrieval, query planning, SQL generation, analysis agents
  graph/             LangGraph state, nodes, workflow and checkpointing (Phase 7)
  knowledge/         catalog, knowledge graph and retrieval
  llm/               provider-agnostic LLM layer (Ollama / OpenAI / OpenRouter / Gemini)
  memory/            SQLite conversation store
  planning/          plan pipeline and deterministic plan validator
  sql/               SQL pipeline, safety validation and read-only execution
  analysis/          evidence shaping and grounded response analysis
  schemas/           Pydantic models (API, agents, query, SQL, response)
  config/            settings
  main.py            FastAPI app, lifespan, checkpointer startup/shutdown
frontend/
  app.py             Streamlit UI
  client.py          HTTP + SSE client
scripts/             per-phase verification scripts
Docs/                architecture and phase plans
```
