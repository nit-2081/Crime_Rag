# Phase 7 Plan — LangGraph Integration

**Status:** Approved plan, implementation in progress\
**Scope:** Connect the Phase 1–6 components into one LangGraph workflow, expose it
through FastAPI, add SSE stage streaming, and add a Streamlit frontend.\
**Constraint:** Preserve existing Phase 1–6 behavior. Reuse existing components.
Do not replace the working deterministic pipelines.

------------------------------------------------------------------------

## 1. Locked decisions

| Area | Decision |
| --- | --- |
| Orchestration | LangGraph `StateGraph` |
| Checkpointing | LangGraph `SqliteSaver` alongside the existing `SqliteConversationStore` |
| Streaming | SSE stage events plus a final payload |
| Frontend | Streamlit application in `frontend/` |
| Feedback loops | Keep the existing planner and analyzer one-shot repairs; no graph-level retry layer |

Two persistence stores are used deliberately:

- `data/conversations.db` — existing `SqliteConversationStore`; source of truth
  for chat history and pending clarification.
- `data/checkpoints.db` — LangGraph `SqliteSaver`; graph state keyed by
  `thread_id = conversation_id`.

The existing Phase 4 planner repair and Phase 6 analyzer repair are already
bounded to one attempt. The graph does not add a second retry layer. The runtime
SQL step now generates T-SQL with the selected LLM, binds values from the
validated plan, and always runs the deterministic SQL safety validator before
execution. It rejects invalid output rather than falling back to the reference
deterministic renderer.

------------------------------------------------------------------------

## 2. Final graph

```mermaid
flowchart TD
    START --> load_context
    load_context --> understand
    understand -->|out_of_scope| finalize
    understand -->|clarification| finalize
    understand -->|database query| retrieve
    retrieve --> plan
    plan --> validate_plan
    validate_plan -->|valid| execute
    validate_plan -->|invalid| error
    execute -->|success| analyze
    execute -->|SQL error| error
    analyze --> finalize
    finalize --> END
    error --> END
```

### Node responsibilities

| Node | Calls | Notes |
| --- | --- | --- |
| `load_context` | `store.recent_messages`, `store.pending_clarification` | Reads history before the new turn is persisted |
| `understand` | `app.agents.context_classifier.understand` | Context classifier and router |
| `retrieve` | `app.knowledge.knowledge_retriever.retrieve` | Chroma + LLM retrieval |
| `plan` | `app.agents.query_planner.plan` | Includes its existing one-shot validation repair |
| `validate_plan` | `app.planning.plan_validator.validate_plan` | Explicit deterministic gate |
| `execute` | `app.sql.pipeline.execute_plan` | Build + SQL safety validation + read-only execution |
| `analyze` | `app.agents.result_analyzer.analyze` | Existing evidence and grounding checks |
| `finalize` | `store.append_message` | Persists the user and assistant turn together |
| `error` | none | Produces a safe error result; no fallback answer |

### State

`AgentState` is a JSON-safe `TypedDict`. Pydantic models are stored with
`model_dump()` and reconstructed inside nodes. This keeps the SQLite
checkpointer portable and avoids serializing arbitrary Python objects.

SQL statements and bound parameters are removed before state is checkpointed.
They are not needed by the analyzer or the API and may contain user values.

------------------------------------------------------------------------

## 3. Checkpointing and SQLite concurrency

### Configuration

```env
GRAPH_CHECKPOINT_BACKEND=sqlite
GRAPH_CHECKPOINT_PATH=./data/checkpoints.db
GRAPH_CHECKPOINT_BUSY_TIMEOUT_MS=5000
```

`GRAPH_CHECKPOINT_BACKEND=memory` uses `InMemorySaver` for tests or ephemeral
runs. The default is `sqlite`.

### Lifecycle

- The checkpointer is opened once during the FastAPI lifespan and closed on
  shutdown.
- `init_checkpointer()` is idempotent and fails fast if the database cannot be
  opened or the schema cannot be created.
- A startup failure is logged and does not crash the API, matching the existing
  database and conversation-store startup behavior. The first chat request will
  surface the failure if the checkpointer remains unavailable.
- The process-wide connection uses `check_same_thread=False` because FastAPI
  runs synchronous handlers in a thread pool.
- `SqliteSaver` serializes access with its internal lock.
- The connection uses WAL mode, `busy_timeout`, `synchronous=NORMAL` and foreign
  keys, so separate processes or tools do not fail immediately on a locked
  database.
- `shutdown_checkpointer()` closes the connection and resets the singleton.

If concurrent load later exposes SQLite contention, the fallback is
`AsyncSqliteSaver` with async graph invocation. This is not part of Step 1.

------------------------------------------------------------------------

## 4. API contract

### `POST /api/chat`

Request:

```json
{
  "conversation_id": "optional-existing-id",
  "message": "how many accused are female"
}
```

Response:

```json
{
  "conversation_id": "uuid",
  "answer": "There are 816 female accused.",
  "status": "ok",
  "data": {
    "query_type": "new_question",
    "plan": {},
    "result": {
      "result_sets": [],
      "elapsed_ms": 120
    }
  }
}
```

Status values: `ok`, `clarification`, `out_of_scope`, `error`.

The response payload never contains SQL statements or bound parameters.

### `POST /api/chat/stream`

SSE events:

```text
event: stage
data: {"stage": "retrieve", "label": "Retrieving database knowledge"}

event: final
data: {"conversation_id": "...", "status": "ok", "answer": "...", "data": {}}

event: error
data: {"code": "turn_failed", "message": "I couldn't complete that request."}
```

The stream starts with an `understanding` stage, advances as graph nodes
complete, and ends with `final` or `error`. Provider calls are not token-streamed;
the events describe workflow progress.

### `GET /api/conversations/{id}`

Returns all stored messages for a conversation. Returns `404` for an unknown
conversation. The store gains `all_messages()` and `conversation_exists()`;
`recent_messages(limit=6)` remains the prompt-history method.

### Error handling

- `clarification` and `out_of_scope` are normal `200` responses.
- Unexpected failures are logged in full and returned as a sanitized
  `status="error"` response.
- SSE emits a sanitized `error` event after the stream has started.
- No raw SQL errors, credentials, provider responses or stack traces reach the
  client.
- A failed turn persists nothing, so it cannot pollute the next turn's history.

------------------------------------------------------------------------

## 5. Streamlit frontend

Files:

```text
frontend/app.py       # UI
frontend/client.py    # HTTP + SSE parsing
```

Behavior:

- Sidebar with backend URL, health indicator and a "New conversation" button.
- `st.session_state` holds `conversation_id` and rendered messages.
- On refresh, load history from `GET /api/conversations/{id}`.
- `st.chat_input` submits to `POST /api/chat/stream`.
- `st.status` updates from each `stage` event.
- On `final`, render the answer and an expander with the plan and result tables.
- Result sets are rendered with `st.dataframe`; row count and truncation are
  shown. SQL is never rendered.
- On `error`, show `st.error`.
- Backend URL defaults to `http://127.0.0.1:8000`, configurable by sidebar or
  `BACKEND_URL`.

Run:

```powershell
pyvenv\Scripts\python.exe -m uvicorn app.main:app --reload
pyvenv\Scripts\python.exe -m streamlit run frontend\app.py
```

------------------------------------------------------------------------

## 6. Dependencies

Add to `requirements.txt`:

```text
langgraph==1.2.24
langgraph-checkpoint-sqlite==3.1.3
sse-starlette==3.7.1
streamlit==1.67.0
httpx==0.28.1
```

No LangChain agent framework is introduced. Graph nodes call the existing plain
functions. `httpx` is already used directly by the LLM provider layer; it is
pinned explicitly here.

------------------------------------------------------------------------

## 7. File changes

```text
Docs/phase_7_plan.md              # this plan
app/graph/state.py                # AgentState, stage/error types
app/graph/nodes.py                # node functions
app/graph/workflow.py             # graph builder, routing, compiled graph
app/graph/checkpoints.py          # checkpointer factory and lifecycle
app/api/routes/chat.py            # POST /chat, POST /chat/stream
app/api/routes/conversations.py   # real history endpoint
app/schemas/api_models.py         # status values and stream event model
app/config/settings.py            # checkpoint backend/path/timeouts
app/memory/conversation_memory.py # full-history read and existence check
app/main.py                       # checkpointer startup/shutdown
frontend/app.py                   # Streamlit UI
frontend/client.py                # HTTP + SSE client
scripts/verify_graph.py           # graph routing and checkpoint checks
scripts/verify_api.py             # API and SSE contract checks
.env.example
README.md
requirements.txt
```

Existing Phase 1–6 modules are reused as-is unless a small additive change is
needed. `answer_turn()` remains a compatibility facade for existing verification
scripts; the graph becomes the runtime chat path.

------------------------------------------------------------------------

## 8. Implementation order

1. Save the plan, add dependencies, implement checkpoint settings and the
   SQLite checkpointer lifecycle.
2. Implement graph state, nodes, checkpoints and workflow.
3. Wire `POST /api/chat` and `GET /api/conversations/{id}`.
4. Add SSE streaming.
5. Build the Streamlit client and UI.
6. Add graph and API verification scripts.
7. Update `.env.example` and `README.md`.
8. Run the full verification suite only after user approval.

### Step status

- [x] Step 1 — plan, dependencies, checkpoint settings and lifecycle
- [x] Step 2 — graph state, nodes and workflow
- [x] Step 3 — API chat and conversation history
- [x] Step 4 — SSE streaming
- [x] Step 5 — Streamlit frontend
- [x] Step 6 — verification scripts
- [x] Step 7 — environment and README updates
- [ ] Step 8 — full verification (deferred until approval)

------------------------------------------------------------------------

## 9. Verification plan (deferred until approval)

Deterministic checks with `InMemorySaver` and stubbed nodes:

- out-of-scope routes to `finalize` and stores two messages;
- clarification routes to `finalize` and stores the pending question;
- a valid plan passes retrieve → plan → validate → execute → analyze;
- plan validation failure routes to `error` and stores nothing;
- SQL execution failure routes to `error` and stores nothing;
- the same `thread_id` resumes state; different `thread_id` values are isolated.

API checks:

- `POST /api/chat` maps all four statuses;
- `GET /api/conversations/{id}` returns history and `404` for unknown IDs;
- SSE emits stage events in order, then `final`;
- the error path emits `error` and closes cleanly;
- response payload omits SQL statements and parameters.

Real end-to-end checks, opt-in because they need the database and an LLM:

- count question compared against direct SQL;
- follow-up question without inheriting the previous filter;
- clarification turn through the API;
- Streamlit manual smoke test.

------------------------------------------------------------------------

## 10. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| SQLite checkpointer thread safety | `check_same_thread=False`, `SqliteSaver` internal lock, WAL, busy timeout; escalate to `AsyncSqliteSaver` if needed |
| Checkpoint serialization | JSON-safe state dicts; strip SQL and parameters before checkpointing |
| Streamlit SSE parsing and long requests | Small tested parser, no read timeout, stage status updates |
| Two persistence layers diverging | Store owns transcript; checkpointer owns graph state; `thread_id = conversation_id` |
| `answer_turn()` drifting from the graph path | Graph is the runtime path; `answer_turn()` stays a compatibility facade for existing scripts |
| Provider layer is not token-streaming | Stream stage events, not tokens; token streaming is a separate change |
