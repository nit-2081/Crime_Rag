# Agentic RAG Chatbot for SQL Databases

## Architecture and Implementation Plan

**Document type:** Technical architecture and development plan\
**Status:** Proposed baseline --- ready for Phase 1\
**Architecture:** Reasoning-driven Agentic RAG\
**Primary orchestration:** LangGraph\
**LLM strategy:** Ollama + OpenAI API\
**Database:** Microsoft SQL Server\
**Knowledge graph:** NetworkX\
**Vector store:** ChromaDB\
**Backend/interface:** FastAPI with a separate frontend\
**Local model family:** Qwen3

------------------------------------------------------------------------

## 1. Project Overview

The goal is to build a conversational Agentic RAG chatbot that can
answer natural-language questions about a SQL database.

The system should behave like a database analyst. It should:

1.  Understand the user's question and relevant conversation history.
2.  Retrieve the database knowledge needed to answer the question.
3.  Identify relevant entities, tables, columns, filters and
    relationships.
4.  Build and validate a logical query plan.
5.  Generate SQL using an LLM.
6.  Validate and safely execute the SQL against the database.
7.  Interpret the actual database results.
8.  Respond in natural language and support relevant follow-up
    questions.

This is not intended to be only a Text-to-SQL application. Retrieval,
reasoning, query planning, SQL generation, execution and conversational
context are separate responsibilities coordinated through a LangGraph
workflow.

### 1.1 Core design principles

-   Use LLMs for language understanding, knowledge-selection decisions,
    reasoning, query planning, SQL generation and result interpretation.
-   Use deterministic code for parsing, catalog lookups, validation,
    permissions, SQL execution and other operations that require
    predictable behavior.
-   Keep DBML and YAML as authoritative knowledge sources.
-   Use the knowledge graph to navigate relationships and the vector
    store to supplement semantic retrieval.
-   Keep the initial implementation as a modular monolith rather than
    introducing unnecessary microservices.
-   Add components only when they solve a concrete requirement.
-   Use read-only database access for chatbot queries.
-   Do not automatically inherit unrelated filters from previous turns.
-   Implement incrementally, one phase at a time.

------------------------------------------------------------------------

## 2. Technology Stack

  -----------------------------------------------------------------------
  Technology                          Purpose
  ----------------------------------- -----------------------------------
  Python                              Main application language

  LangChain                           LLM integrations, prompts, tools
                                      and structured model interactions

  LangGraph                           Agent workflow, state, conditional
                                      routing, retries and persistence

  Ollama                              Local LLM inference

  OpenAI API                          External LLM inference for more
                                      demanding reasoning and SQL tasks

  Microsoft SQL Server                Target relational database

  SQLAlchemy / pyodbc                 Database connectivity and execution

  DBML                                Structural database schema
                                      description

  YAML                                Business definitions, metadata,
                                      aliases and rules

  NetworkX                            Initial in-process knowledge graph

  ChromaDB                            Semantic vector retrieval

  Pydantic                            Structured data models and
                                      validation

  FastAPI                             Backend API

  Separate frontend                   Chat interface consuming the
                                      backend API
  -----------------------------------------------------------------------

### 2.1 LLM provider strategy

The application should use a shared LLM provider layer. Agents should
request a configured model through this layer instead of creating
provider-specific clients throughout the codebase.

Initial model allocation:

  Component                       Initial provider
  ------------------------------- -------------------------
  Context Classifier              Ollama
  Knowledge Retrieval decisions   Ollama
  Router Agent                    OpenAI API
  Query Planner                   OpenAI API
  SQL Agent                       OpenAI API
  Result Analyzer                 Ollama, with API option

The allocation must be configurable. It is a starting point, not a
permanent restriction.

The exact Qwen3 model variant should be selected after checking the
available machine memory, GPU/CPU capacity and latency requirements. Do
not assume that every Qwen3 size will run comfortably on the development
machine.

The provider layer should support:

-   Per-agent provider and model selection.
-   API key and endpoint configuration through environment variables.
-   Timeouts and controlled retries.
-   Structured output where supported.
-   Provider-specific error handling.
-   Optional fallback behavior when a provider is unavailable.

Fallback should be explicit and observable. The system must not silently
switch models if doing so changes expected behavior or output quality.

------------------------------------------------------------------------

## 3. High-Level Architecture

``` mermaid
flowchart TD
    A[User / Frontend] --> B[FastAPI Backend]
    B --> C[Conversation Context Builder]
    C --> D[Context Classifier]

    D -->|Greeting or general chat| E[Conversational Response]
    D -->|Ambiguous request| F[Clarification]
    D -->|Database query| G[Knowledge Retrieval]

    G --> H[DBML Schema Catalog]
    G --> I[YAML Business Knowledge]
    G --> J[NetworkX Knowledge Graph]
    G --> K[Chroma Semantic Retrieval]

    H --> L[Router / Reasoning Agent]
    I --> L
    J --> L
    K --> L

    L --> M[Query Planner]
    M --> N[Plan Validator]
    N -->|Incomplete or invalid| G
    N -->|Valid| O[LLM SQL Agent]

    O --> P[SQL Validator / Guard]
    P -->|Rejected| F
    P -->|Accepted| Q[SQL Executor]
    Q -->|Execution error| O
    Q -->|Success| R[Result Analyzer]
    R --> S[Final Response]
    E --> S
    F --> S
    S --> B
    B --> A
```

LangGraph coordinates the workflow and its state transitions. Individual
components should remain ordinary Python functions or focused LLM nodes
unless a more complex agent is genuinely needed.

### 3.1 Main workflow paths

**Conversational path** - Greetings and general conversation should not
trigger database retrieval or SQL execution. - The system should return
a normal conversational response.

**Database-query path** - Retrieve relevant database knowledge. - Reason
about the user's intent and entities. - Plan the query. - Validate the
plan. - Generate, validate and execute SQL. - Analyze the returned rows
and produce an answer.

**Clarification path** - Ask the user when the request is materially
ambiguous or required information is missing. - Do not guess at
ambiguous labels, entities, date ranges or requested output structures.

------------------------------------------------------------------------

## 4. Component Responsibilities

  -----------------------------------------------------------------------
  Component               Responsibility          LLM?
  ----------------------- ----------------------- -----------------------
  Conversation Context    Collect the current     No
  Builder                 question and relevant   
                          conversation context    

  Context Classifier      Classify greeting,      Yes
                          general question,       
                          database query,         
                          follow-up or            
                          clarification reply     

  DBML Parser             Parse tables, columns,  No
                          keys and relationships  

  YAML Loader             Load descriptions,      No
                          business rules, aliases 
                          and metadata            

  Schema Catalog          Provide structured      No
                          access to schema        
                          metadata                

  Knowledge Graph Builder Build graph nodes and   No
                          edges from schema and   
                          metadata                

  Knowledge Retrieval     Select and retrieve     LLM-assisted +
                          relevant knowledge      retrieval

  Router Agent            Identify intent,        Yes
                          entities, attributes,   
                          filters and candidate   
                          tables                  

  Query Planner           Build a logical plan    Yes
                          for the requested       
                          result                  

  Plan Validator          Check that selected     No
                          tables, columns and     
                          relationships exist and 
                          are allowed             

  SQL Agent               Generate SQL from the   Yes
                          validated plan and      
                          retrieved knowledge     

  SQL Validator           Enforce SQL safety and  No
                          policy                  

  SQL Executor            Execute approved SQL    No
                          against SQL Server      

  Result Analyzer         Interpret returned data Yes
                          and identify relevant   
                          findings                

  Response Generator      Produce the final       Yes
                          conversational response 

  LangGraph Workflow      Coordinate state,       No
                          routing, loops and      
                          execution               
  -----------------------------------------------------------------------

The Router and Query Planner have separate responsibilities, but they do
not need separate agent frameworks. They can be implemented as focused
LLM nodes in one LangGraph workflow.

------------------------------------------------------------------------

## 5. Database Knowledge Architecture

The system uses three primary knowledge sources, with vector retrieval
as a supplementary capability.

### 5.1 DBML --- Structural knowledge

DBML describes the database structure:

-   Tables.
-   Columns and data types.
-   Primary keys.
-   Foreign keys.
-   Relationships.
-   Relationship cardinality where available.

Illustrative example:

``` dbml
Table Cases {
  Case_ID int [pk]
  Case_Number varchar
  Crime_Type_ID int
  Person_ID int
  Location_ID int
}

Table Persons {
  Person_ID int [pk]
  Full_Name varchar
  Age int
  Gender varchar
}

Table Crime_Types {
  Crime_Type_ID int [pk]
  Crime_Name varchar
}

Ref: Cases.Person_ID > Persons.Person_ID
Ref: Cases.Crime_Type_ID > Crime_Types.Crime_Type_ID
```

DBML should be treated as the primary declared source for structural
relationships. The live SQL Server catalog can be inspected to identify
schema drift. Differences should be reported or reconciled rather than
silently changing the declared source.

### 5.2 YAML --- Semantic and business knowledge

YAML describes what database objects mean in the business domain.

It can contain:

-   Table and column descriptions.
-   Business terminology and synonyms.
-   Business rules.
-   Coded values and their labels.
-   Known exceptions.
-   Definitions of domain concepts.
-   Notes about how data should be interpreted.

Illustrative example:

``` yaml
tables:
  Persons:
    description: Information about individuals.
    columns:
      Age:
        description: Age of the person.
        type: integer
      Gender:
        description: Gender recorded for the person.

  Cases:
    description: Registered criminal cases.

business_rules:
  - A registered case represents one criminal case.
  - A person may be associated with multiple cases.
  - Age filters should use the person's age field.
```

The YAML structure should be designed around the actual database and
domain. The example is illustrative and must not be treated as an
assertion about the real schema.

### 5.3 Knowledge Graph --- Relationship navigation

The initial graph should be generated from DBML and enriched with YAML
metadata.

Possible graph elements:

-   Table nodes.
-   Column nodes, if column-level navigation is useful.
-   Relationship edges.
-   Business-concept nodes.
-   Synonym or alias links.
-   Relationship descriptions and cardinality metadata.

Example conceptual path:

``` text
Cases -> Persons -> Locations
```

The graph helps identify valid relationship paths. It does not replace
the schema catalog or SQL validation.

**Initial implementation:** NetworkX in the application process.
Introduce a dedicated graph database only if measured scale, persistence
or query requirements justify it.

### 5.4 ChromaDB --- Supplementary semantic retrieval

Use ChromaDB to retrieve semantically relevant descriptions and business
knowledge, such as:

-   Table descriptions.
-   Column descriptions.
-   Business rules.
-   Domain terminology.
-   Documentation.

Do not rely on vector similarity alone to determine whether a table or
join is valid. Structural decisions must be checked against the schema
catalog and relationship graph.

### 5.5 How the sources work together

1.  Parse DBML into a structured schema catalog.
2.  Load YAML metadata and business rules.
3.  Build the initial NetworkX graph from DBML relationships.
4.  Enrich graph metadata using YAML.
5.  Prepare searchable text documents for ChromaDB.
6.  At query time, retrieve only the relevant tables, columns,
    relationships and business rules.
7.  Validate all proposed schema references against the catalog.

DBML and YAML remain the maintained knowledge sources. Generated graph
and vector indexes should be rebuildable from them.

------------------------------------------------------------------------

## 6. Reasoning and Query Planning

The system must not jump directly from a natural-language question to
SQL.

The Router identifies what the user means. The Query Planner determines
how the requested information can be obtained. The Plan Validator checks
the proposed plan before SQL generation.

### 6.1 Router responsibilities

The Router should identify:

-   User intent: retrieve, count, aggregate, compare or another
    supported operation.
-   Requested entities.
-   Required attributes.
-   Filters and filter operators.
-   Date or numeric ranges.
-   Grouping and aggregation requirements.
-   Sorting and limits.
-   Ambiguities requiring clarification.
-   Candidate tables and columns, based on retrieved knowledge.

Illustrative structured output:

``` json
{
  "intent": "count",
  "entities": ["Cases", "Persons"],
  "required_attributes": [],
  "filters": [
    {
      "concept": "crime_type",
      "operator": "equals",
      "value": "Theft"
    },
    {
      "concept": "gender",
      "operator": "equals",
      "value": "Female"
    },
    {
      "concept": "age",
      "operator": "between",
      "value": [20, 25]
    }
  ],
  "aggregation": {
    "operation": "count"
  }
}
```

This is an illustrative semantic representation. The actual output
schema should be defined with Pydantic and aligned to the database's
real concepts.

### 6.2 Query Planner responsibilities

The Query Planner should determine:

-   Required tables.
-   Required columns.
-   Valid join paths.
-   Join conditions.
-   Relationship cardinality.
-   Filter placement.
-   Aggregation and grouping.
-   Whether DISTINCT is needed to avoid duplicate entities.
-   Expected output structure.

### 6.3 Output structure

Support at least two result structures:

-   `both`: return the requested primary entities and their related
    entities in a clearly defined representation.
-   `combined`: return a combined row structure containing the requested
    attributes.

For multi-entity queries, use `both` as the default when no other output
preference is specified. The plan must define what each result
represents and how one-to-many relationships are handled. Do not assume
that a SQL join automatically produces one row per real-world entity.

### 6.4 Plan validation

The validator should check:

-   Every table exists in the catalog.
-   Every column belongs to the selected table.
-   Join paths are supported by declared relationships or explicitly
    approved mappings.
-   Filter fields and operators are valid.
-   Aggregation is compatible with the requested output.
-   The plan does not request prohibited data.
-   The output structure is internally consistent.

If the plan is incomplete, return the necessary feedback to retrieval or
the Router/Planner. If user intent itself is unclear, ask for
clarification instead of repeatedly retrying.

------------------------------------------------------------------------

## 7. SQL Generation, Validation and Execution

### 7.1 SQL Agent

The SQL Agent is LLM-based.

It receives:

-   Original user question.
-   Resolved question and relevant conversation context.
-   Validated logical query plan.
-   Relevant table and column definitions.
-   Relevant relationship and join information.
-   Relevant business rules.
-   Database dialect information.
-   SQL execution constraints.

It generates SQL that implements the plan. It should not independently
invent tables, columns or relationships.

### 7.2 SQL Validator

The validator is deterministic and runs before execution.

It should enforce:

-   SQL Server dialect compatibility.
-   Read-only query policy.
-   Allowed statement types.
-   Single-statement policy unless explicitly supported.
-   No data modification or schema modification.
-   No unauthorized system or metadata access.
-   Table and column allowlists where applicable.
-   Query size and complexity limits.
-   Appropriate row limits and execution timeouts.

A simple check that SQL begins with `SELECT` is not sufficient. Use a
proper SQL parser and database-level permissions as separate protection
layers. Account for CTEs, multiple statements, stored procedures,
comments and other dialect-specific constructs.

### 7.3 SQL Executor

The executor should:

1.  Use a dedicated read-only SQL Server account.
2.  Execute only validated statements.
3.  Apply statement timeouts and result-size limits.
4.  Return structured results.
5.  Return sanitized error information to the workflow.
6.  Avoid exposing credentials or sensitive internal details.

### 7.4 Error correction

When execution fails:

1.  Capture the relevant, sanitized database error.
2.  Send the error and previous SQL to the SQL Agent.
3.  Ask for a corrected query consistent with the original validated
    plan.
4.  Validate the new SQL again.
5.  Execute only if it passes validation.

Use a small, configurable retry budget, initially no more than two SQL
correction attempts. Stop and return a useful error or clarification
request when the retry budget is exhausted.

------------------------------------------------------------------------

## 8. Result Analysis and Conversational Memory

### 8.1 Result Analyzer

The Result Analyzer receives the actual SQL result, the original
question and the query plan.

It should:

-   Explain the result accurately.
-   Preserve counts and values returned by the database.
-   Identify empty results.
-   Explain grouping or aggregation where relevant.
-   Avoid inventing missing information.
-   Respect output limits and sensitive-data rules.

The LLM must not invent a count or claim that a record exists unless
supported by the executed result.

### 8.2 Conversation Context

Conversation context should include only information relevant to the
current turn.

Potential context:

-   Recent user and assistant messages.
-   Previous query summaries.
-   Previous result references, where useful.
-   Explicitly established entities or filters.
-   Pending clarification state.

Do not automatically carry over old filters. For example, if a user
previously asked for female individuals and then asks for all
individuals, the previous gender filter must not silently remain active.

Use a conversation identifier and persistent LangGraph checkpointing for
multi-turn continuity. Choose a suitable persistence backend when
implementing the memory phase.

------------------------------------------------------------------------

## 9. LangGraph State and Workflow

All workflow nodes should operate on a shared, typed state.

Illustrative state:

``` python
class AgentState(TypedDict):
    # Conversation
    user_query: str
    conversation_id: str
    conversation_history: list

    # Context
    query_type: str
    resolved_query: str

    # Retrieved knowledge
    retrieved_tables: list
    retrieved_columns: list
    retrieved_relationships: list
    business_rules: list

    # Reasoning
    router_output: dict
    query_plan: dict

    # SQL
    generated_sql: str
    sql_validation: dict
    sql_result: dict

    # Response
    final_answer: str

    # Execution
    retry_count: int
    error: str | None
```

This is a starting point, not a final schema. Use typed Pydantic models
for important structured outputs and refine state fields as
implementation reveals actual needs.

### 9.1 Workflow behavior

The LangGraph workflow should support:

-   Conditional routing after context classification.
-   Retrieval and planning feedback.
-   SQL validation before execution.
-   Bounded SQL correction loops.
-   Clarification responses.
-   Checkpointing for conversations.
-   Streaming where useful.

Do not create a separate agent for every helper operation. Use normal
Python functions for parsing, validation, catalog access and execution.

------------------------------------------------------------------------

## 10. Proposed Project Structure

``` text
agentic_rag/
│
├── app/
│   ├── main.py
│   │
│   ├── config/
│   │   ├── settings.py
│   │   └── llm_config.py
│   │
│   ├── llm/
│   │   ├── provider_manager.py
│   │   ├── ollama_provider.py
│   │   └── openai_provider.py
│   │
│   ├── knowledge/
│   │   ├── dbml_parser.py
│   │   ├── yaml_loader.py
│   │   ├── schema_catalog.py
│   │   ├── graph_builder.py
│   │   └── knowledge_retriever.py
│   │
│   ├── retrieval/
│   │   ├── semantic_retriever.py
│   │   ├── graph_retriever.py
│   │   └── structured_retriever.py
│   │
│   ├── agents/
│   │   ├── context_classifier.py
│   │   ├── retrieval_agent.py
│   │   ├── router_agent.py
│   │   ├── query_planner.py
│   │   ├── sql_agent.py
│   │   └── result_analyzer.py
│   │
│   ├── database/
│   │   ├── connection.py
│   │   ├── sql_validator.py
│   │   └── sql_executor.py
│   │
│   ├── graph/
│   │   ├── state.py
│   │   ├── nodes.py
│   │   └── workflow.py
│   │
│   ├── memory/
│   │   └── conversation_memory.py
│   │
│   ├── prompts/
│   │   ├── context_prompt.py
│   │   ├── retrieval_prompt.py
│   │   ├── router_prompt.py
│   │   ├── planner_prompt.py
│   │   ├── sql_prompt.py
│   │   └── analysis_prompt.py
│   │
│   ├── schemas/
│   │   ├── agent_models.py
│   │   └── query_models.py
│   │
│   └── api/
│       └── routes/
│
├── knowledge_base/
│   ├── schema.dbml
│   ├── business_rules.yml
│   └── metadata.yml
│
├── frontend/
│
├── .env
├── .env.example
├── requirements.txt
└── README.md
```

This structure is a guide. Files should be created when their
corresponding phase requires them. Avoid empty modules and speculative
abstractions.

------------------------------------------------------------------------

## 11. Development Phases

Development will be completed in seven phases.

### Phase 1 --- Project Foundation

**Scope** - Establish the Python project and environment. - Configure
SQL Server connectivity. - Configure Ollama. - Configure the OpenAI
API. - Create a shared LLM provider interface. - Establish FastAPI
backend and frontend integration boundaries. - Load configuration
securely from environment variables.

**Deliverable:** A working application foundation with database and
model-provider connectivity.

### Phase 2 --- Database Knowledge Preparation

**Scope** - Parse DBML. - Load YAML metadata and business rules. - Build
the structured schema catalog. - Inspect the live SQL Server schema for
discrepancies. - Generate the NetworkX knowledge graph. - Prepare
semantic documents and ChromaDB indexing.

**Deliverable:** A unified, retrievable database knowledge layer.

### Phase 3 --- Agentic Retrieval

**Scope** - Implement structured schema retrieval. - Implement graph
relationship retrieval. - Implement semantic retrieval through
ChromaDB. - Add LLM-driven retrieval decisions. - Return relevant
tables, columns, relationships and business rules.

**Deliverable:** A retrieval component that supplies relevant database
knowledge for a natural-language question.

### Phase 4 --- Context and Reasoning

**Scope** - Implement Conversation Context Builder. - Implement Context
Classifier. - Implement Router Agent. - Implement Query Planner. -
Implement deterministic Plan Validator. - Support single-entity and
multi-entity requests.

**Deliverable:** A validated logical query plan.

### Phase 5 --- SQL Generation and Execution

**Scope** - Implement LLM-based SQL Agent. - Provide validated plan and
relevant knowledge to the SQL Agent. - Implement SQL safety
validation. - Implement read-only SQL Server execution. - Implement
bounded SQL correction using execution feedback.

**Deliverable:** Safe SQL generation and execution.

### Phase 6 --- Result Analysis and Memory

**Scope** - Implement Result Analyzer. - Implement final response
generation. - Support empty and large results appropriately. - Implement
conversation persistence. - Support follow-up queries without unintended
filter inheritance.

**Deliverable:** A conversational database chatbot.

### Phase 7 --- LangGraph Integration

**Scope** - Connect all components into the LangGraph workflow. -
Implement conditional routing. - Implement bounded feedback loops. - Add
checkpointing and streaming. - Integrate the FastAPI endpoints with the
frontend. - Handle errors and incomplete workflows consistently.

**Deliverable:** An integrated Agentic RAG chatbot.

------------------------------------------------------------------------

## 12. API and Frontend Direction

The initial application should expose a FastAPI backend and a separate
frontend.

A minimal API contract could include:

  Endpoint                        Purpose
  ------------------------------- -----------------------------------------
  `POST /api/chat`                Submit a message and receive a response
  `GET /api/conversations/{id}`   Retrieve conversation history
  `GET /api/health`               Check application health

The chat endpoint should accept a conversation identifier and user
message. It should return the answer and, where appropriate, a
structured representation of the result.

Streaming can be added through an appropriate streaming response
mechanism during integration.

The frontend should not have direct database access. All database
operations must pass through the backend workflow and its safety
controls.

------------------------------------------------------------------------

## 13. Security and Reliability Requirements

These are core requirements, not optional enhancements.

  -----------------------------------------------------------------------
  Area                                Requirement
  ----------------------------------- -----------------------------------
  Database credentials                Dedicated read-only account

  SQL execution                       Read-only policy

  SQL validation                      Validate every generated query
                                      before execution

  Query limits                        Enforce row limits and execution
                                      timeouts

  Sensitive information               Respect database permissions and
                                      column-level restrictions

  LLM output                          Validate structured outputs

  SQL errors                          Sanitize errors before sending them
                                      to the LLM or user

  Retry behavior                      Bounded retries

  Conversation context                Avoid unintended inheritance of
                                      filters

  API keys                            Store in environment variables or a
                                      secure secret manager

  Frontend access                     No direct database credentials or
                                      database connection
  -----------------------------------------------------------------------

Read-only credentials reduce risk but do not replace SQL validation.
Both controls are required.

------------------------------------------------------------------------

## 14. Development and Testing Policy

The implementation should proceed phase by phase.

Development rules:

1.  Do not build all phases simultaneously.
2.  Do not introduce unnecessary agents or microservices.
3.  Keep the Router Agent and SQL Agent LLM-driven.
4.  Keep safety checks, schema validation and execution deterministic.
5.  Keep DBML and YAML authoritative.
6.  Do not add infrastructure without a concrete need.
7.  Do not run tests automatically during development.
8.  Testing will be performed after development, only with the user's
    approval.
9.  Do not generate test reports unless explicitly requested.
10. Explain implementation changes and important design decisions
    clearly.

Testing and verification are still necessary before production use. The
policy is to defer test execution until the user approves it, not to
skip validation permanently.

------------------------------------------------------------------------

## 15. Initial Configuration

The agreed starting configuration is:

  Setting            Selection
  ------------------ -------------------------------
  Database           Microsoft SQL Server
  Knowledge graph    NetworkX
  Vector database    ChromaDB
  Backend            FastAPI
  Frontend           Separate frontend application
  Local LLM          Qwen3 family through Ollama
  External LLM       OpenAI API
  Orchestration      LangGraph
  LLM integrations   LangChain

### 15.1 Example environment configuration

The following is a template. Actual values must be supplied locally.

``` env
# Application
APP_ENV=development
APP_HOST=127.0.0.1
APP_PORT=8000

# SQL Server
DATABASE_URL=

# Ollama
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=

# OpenAI
OPENAI_API_KEY=
OPENAI_MODEL=

# Embeddings
EMBEDDING_PROVIDER=ollama
EMBEDDING_MODEL=

# ChromaDB
CHROMA_PERSIST_DIRECTORY=./data/chroma

# Conversation persistence
CHECKPOINT_DATABASE_URL=
```

Do not commit `.env` or API keys to source control. Keep a
`.env.example` containing placeholder values only.

The exact SQL Server connection format, model identifiers and embedding
model should be selected during Phase 1 based on the user's environment.

------------------------------------------------------------------------

## 16. Phase 1 Starting Checklist

The first implementation phase should begin with these tasks:

-   [ ] Confirm the existing Python environment and project location.
-   [ ] Confirm SQL Server connection details are available.
-   [ ] Confirm that a read-only database account can be used.
-   [ ] Confirm Ollama is installed and running.
-   [ ] Check machine resources and select a suitable Qwen3 model
    variant.
-   [ ] Confirm the OpenAI API key and model availability.
-   [ ] Establish the shared LLM provider interface.
-   [ ] Establish the FastAPI application entry point.
-   [ ] Confirm the frontend-to-backend API contract.

No database password or API key should be placed in this document.

------------------------------------------------------------------------

## 17. Final Architecture Decisions

The following decisions form the agreed baseline:

1.  Build a reasoning-driven Agentic RAG chatbot, not a fixed
    Text-to-SQL pipeline.
2.  Use Ollama and OpenAI through a shared provider layer.
3.  Use LangChain for model and tool integrations.
4.  Use LangGraph for orchestration and workflow state.
5.  Use DBML for database structure.
6.  Use YAML for semantic and business knowledge.
7.  Generate the initial knowledge graph using NetworkX.
8.  Use ChromaDB for supplementary semantic retrieval.
9.  Use Microsoft SQL Server as the target database.
10. Use an LLM-based Router Agent and SQL Agent.
11. Use a separate Query Planner and deterministic Plan Validator.
12. Enforce read-only SQL execution and bounded correction attempts.
13. Use FastAPI with a separate frontend.
14. Develop in seven incremental phases.
15. Defer test execution until the user's approval.

**Immediate next step:** Begin Phase 1 --- Project Foundation. Confirm
the existing development environment, SQL Server connectivity, Ollama
model availability and OpenAI configuration before implementing the rest
of the system.
