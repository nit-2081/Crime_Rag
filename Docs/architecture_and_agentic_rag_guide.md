# Crime Investigation RAG Chatbot: Architecture and How It Works

This guide describes the running system: how a message flows through the
agents, how database knowledge is retrieved, how SQL is kept safe, and where
DBML/YAML fit in.

## At a glance

The application combines a Streamlit chat UI, a FastAPI service, a LangGraph
workflow, LLM-powered agents, a schema/knowledge catalog, and a read-only SQL
Server connection.

```mermaid
flowchart LR
    U[User] --> UI[Streamlit frontend]
    UI -->|POST /api/chat/stream| API[FastAPI]
    API --> G[LangGraph workflow]
    G --> C[Conversation context]
    G --> I[Understanding agent]
    G --> R[Retrieval agent]
    R --> V[(Chroma semantic index)]
    R --> K[Schema catalog: DBML + YAML]
    G --> P[Query planner]
    P --> K
    G --> PV[Deterministic plan validator]
    G --> B[LLM SQL generator]
    B --> SV[Deterministic SQL safety validator]
    SV --> DB[(SQL Server, read-only queries)]
    DB --> A[Result analyzer]
    A --> G
    G --> S[(SQLite conversation store)]
    G -. checkpoints .-> CP[(SQLite LangGraph checkpoints)]
    G -->|SSE stages + final/error| UI
```

The LLM is not given direct database access. It proposes interpretations,
logical plans, and SQL templates; deterministic code binds values, validates
plans and SQL, and executes only permitted reads.

## Knowledge sources: DBML and YAML

The schema catalog is assembled from local knowledge files and cached for the
process:

- **DBML** is the structural schema source: tables, columns, SQL types, primary
  keys, and parsed row counts.
- **Metadata YAML** enriches the structure with descriptions, aliases, examples,
  null percentages, and core/lookup flags.
- **Dataset-profile YAML** declares analyst-known relationships between source
  columns and master tables. The catalog also adds conservative inferred
  relationships where appropriate.
- **Business-rules/domain-terms YAML** supplies domain constraints and terms
  such as PID, FIR, and police-station rules.
- **ChromaDB** indexes semantic descriptions for table and column retrieval. It
  helps find relevant schema knowledge; it is not the source of query results.

These sources serve different purposes. DBML/YAML tell the system what the
database means structurally. Chroma finds useful candidates. SQL Server remains
the source of factual records and counts.

## One chat turn, step by step

The runtime workflow is a LangGraph `StateGraph`:

```text
load_context → understand → retrieve → plan → validate_plan → execute → analyze → finalize
```

Any failed node routes to the terminal `error` node. Out-of-scope messages and
clarification requests go from `understand` directly to `finalize`.

### 1. Load conversation context

`load_context` reads recent user/assistant messages and any pending
clarification from SQLite. It does not write a new turn yet, so a failed request
does not pollute conversation history.

### 2. Understand the message

The understanding agent uses an LLM structured output to identify:

- whether the message is new, a follow-up, a clarification answer, or outside
  the database domain;
- a standalone resolved question;
- intent (retrieve, count, or aggregate), filters, grouping, ordering, and
  limits.

Follow-up context can resolve references, but should not silently carry filters
the user did not repeat. A grouped count is treated as an aggregate. For
greetings or small talk, a conversational reply is generated without entering
the SQL path; if that call fails, a safe fixed reply is used.

### 3. Retrieve database knowledge

Retrieval is a two-stage decision:

1. Semantic search over Chroma finds candidate tables from table/column
   descriptions.
2. The retrieval agent selects relevant candidate tables using a structured
   response. Table names are checked against the catalog; unknown names are not
   accepted as a fallback.

The retrieval result includes the selected tables, their columns and types, and
the known relationships between them. Required bridge or lookup tables can be
added when a validated dimension needs them.

### 4. Plan the query

The planner binds concepts such as “gender”, “district”, and “robbery” to
catalog tables and columns. It returns a logical plan, not SQL. Relationship
joins are selected deterministically from retrieved relationships rather than
being trusted as free-form SQL from the model.

Readable values for coded columns must use the corresponding lookup label. For
example, gender is grouped or filtered by `Gender.GenderName`, not by an
unrelated `GenderCode` column on the person table. The existing planner repair
is limited to one attempt; narrow catalog-based normalization handles known
dimension bindings where needed.

### 5. Validate the plan

The deterministic plan validator checks table and column existence, join
relationships, filter shape, lookup configuration, aggregation/grouping
consistency, and limits. Invalid plans stop here; the system does not execute
best-guess SQL.

### 6. Generate, validate, and execute SQL

The SQL-generation agent converts the validated logical plan into parameterized
T-SQL. Filter values are represented to the model as backend-owned tokens; the
backend binds those tokens to values from the plan and never interpolates them
into SQL. There is no deterministic SQL-rendering fallback in the runtime path.

The mandatory deterministic SQL safety validator parses each statement and
enforces the read-only contract, allowed tables/columns, single-statement
behavior, placeholder/parameter count, and row cap. The SQL executor uses the
read-only query path with configured timeouts and returns bounded result sets.

User values are bound as parameters. Special multi-value code fields (for
example, `$`-separated values) are handled as multi-value data rather than
compared by converting the entire string to a numeric key.

### 7. Analyze results

The result analyzer turns the executed result into a concise natural-language
answer. It is expected to ground claims and numbers in the returned rows; it
does not invent database results.

### 8. Finalize and persist

On success, clarification, or out-of-scope responses, `finalize` atomically
stores the user message and assistant response. A successful answer can also
store a sanitized plan/result summary for later context. Failed turns persist no
messages.

## What makes this “agentic RAG”

RAG means **retrieval-augmented generation**: the system retrieves relevant
knowledge and supplies it to an LLM before asking it to produce a structured
interpretation or plan. It is “agentic” because several specialized steps make
bounded decisions and pass validated state to the next step:

1. understand the conversation;
2. select database knowledge;
3. plan the query;
4. validate and execute deterministically;
5. analyze the real result.

It is not a single prompt that asks an LLM to write and run arbitrary SQL. The
retrieved context is primarily **schema and domain knowledge**; actual records
are fetched only by the validated SQL query.

## Agents and deterministic components

| Component | Uses an LLM? | Responsibility |
| --- | --- | --- |
| Understanding/context classifier | Yes | Resolve context and interpret intent, filters, and grouping |
| Retrieval selector | Yes | Select useful tables from retrieved candidates |
| Query planner | Yes | Bind the interpretation to catalog tables/columns |
| Plan validator | No | Reject invalid or inconsistent plans |
| SQL generator | Yes | Generate parameterized T-SQL from the validated plan |
| SQL safety validator/executor | No | Reject unsafe SQL, then execute permitted reads |
| Result analyzer | Yes | Explain actual results with grounding checks |
| LangGraph router | No | Route based on status/errors; it does not add a retry loop |

All agents use the model selected in the frontend for that request. The backend
returns only configured model IDs and labels; provider credentials stay in the
backend environment.

## API, streaming, and frontend

- `POST /api/chat` runs one graph turn and returns the final chat response.
- `POST /api/chat/stream` runs that same graph and emits Server-Sent Events:
  stage outputs, followed by `final` or a sanitized `error` event.
- `GET /api/conversations/{id}` returns the saved transcript, or `404` for an
  unknown conversation.
- `GET /api/models` lists configured model choices without exposing keys.
- `GET /api/health` and `/health` provide health status.

The Streamlit sidebar provides a backend health indicator, a configured-model
picker, and a new-conversation button. During a turn it shows progress and
structured output for the completed workflow steps. The trace deliberately
omits SQL text, bound parameters, provider credentials, stack traces, and
free-form model reasoning. In Query details, the UI can show generated,
parameterized SQL with `?` placeholders; the API includes it only when the
client opts in with `include_sql: true`. Bound parameter values are never
included. Final result details are shown separately.

## State and persistence

The graph state is JSON-serializable. Structured models are represented as JSON
data, and SQL statements/parameters are stripped before results enter graph
state.

There are two SQLite stores with distinct responsibilities:

- **Conversation store**: transcript and pending clarification; source of truth
  for conversation history.
- **LangGraph checkpointer**: workflow checkpoints, keyed by
  `thread_id = conversation_id`.

The graph is checkpointed for resumability/debugging; the conversation store
remains the source of truth for user-visible history.

## Main code locations

```text
app/graph/                 LangGraph state, nodes, routing, checkpoints
app/agents/                understanding, retrieval, planning, SQL generation, analysis
app/knowledge/             catalog, DBML/YAML loading, retrieval
app/retrieval/             Chroma semantic search
app/planning/              plan pipeline and deterministic validation
app/sql/                   SQL execution pipeline; deterministic renderer remains for verification
app/database/              SQL connection, safety validator, executor
app/memory/                SQLite conversation store
app/api/routes/            FastAPI chat, SSE, history, model, health endpoints
frontend/                  Streamlit UI and HTTP/SSE client
knowledge_base/            DBML and YAML knowledge sources
scripts/                   focused verification scripts
```

## Operational limitations

- LLM interpretation and table/plan selection can still be wrong. Deterministic
  validators should reject unsafe or inconsistent results rather than silently
  running them.
- The selected model may vary in quality and latency. Model selection changes
  which configured provider handles a request, not the validation rules.
- The stage trace is for application transparency, not a dump of hidden model
  reasoning or raw prompts.
- The Streamlit trace is held in the browser session. The saved conversation
  transcript is retrieved from the backend; per-node traces are not persisted as
  conversation history.
