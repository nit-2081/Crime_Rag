"""FastAPI application entry point.

Run from the project root with the project virtual environment:

    pyvenv\\Scripts\\python.exe -m uvicorn app.main:app --reload
"""

import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import chat, conversations, health, models
from app.config.settings import get_settings
from app.database.connection import check_database_connection
from app.graph.checkpoints import init_checkpointer, shutdown_checkpointer
from app.memory.conversation_memory import get_store

settings = get_settings()
logger = logging.getLogger("app")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Report database connectivity at startup without blocking the API: the
    # health endpoint and the chat contract stay usable if the DB is down.
    try:
        info = check_database_connection()
        logger.info(
            "Database connected: server=%s database=%s driver=%s",
            info["server"],
            info["database"],
            info["driver"],
        )
    except Exception as exc:  # noqa: BLE001 - startup must not crash
        logger.warning("Database connection failed at startup: %s", exc)

    # Create the conversation store schema on first use. A failure here is
    # reported but does not stop the API: health checks still work, and chat
    # requests will surface the error when they try to persist a turn.
    try:
        get_store()
        logger.info("Conversation store ready")
    except Exception as exc:  # noqa: BLE001 - startup must not crash
        logger.warning("Conversation store initialization failed: %s", exc)

    # Open the LangGraph checkpoint database once for the process. The graph is
    # compiled against this handle in Phase 7 Step 2. A failure is reported but
    # does not stop the API; the first chat request will surface it again.
    try:
        handle = init_checkpointer()
        logger.info(
            "LangGraph checkpointer ready: backend=%s path=%s",
            handle.backend,
            handle.path or ":memory:",
        )
    except Exception as exc:  # noqa: BLE001 - startup must not crash
        logger.warning(
            "LangGraph checkpointer initialization failed: %s", exc
        )

    try:
        yield
    finally:
        # Closing is idempotent and safe even when initialization failed.
        shutdown_checkpointer()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Agentic RAG SQL Chatbot",
        version=settings.app_version,
        description=(
            "Conversational agentic RAG backend for natural-language questions "
            "against a SQL Server database."
        ),
        lifespan=lifespan,
    )

    # The frontend is a separate application; allow it to call the API.
    # Tighten allow_origins before deployment.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router, prefix="/api", tags=["health"])
    # Also expose a bare /health for load-balancer and uptime probes that do
    # not use the /api prefix. Both paths share the same handler.
    app.include_router(health.router, tags=["health"])
    app.include_router(chat.router, prefix="/api", tags=["chat"])
    app.include_router(conversations.router, prefix="/api", tags=["conversations"])
    app.include_router(models.router, prefix="/api", tags=["models"])

    return app


app = create_app()


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=settings.is_development,
    )
