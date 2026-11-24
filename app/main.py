"""FastAPI application entry point.

Run from the project root with the project virtual environment:

    pyvenv\\Scripts\\python.exe -m uvicorn app.main:app --reload
"""

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import chat, conversations, health
from app.config.settings import get_settings

settings = get_settings()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Agentic RAG SQL Chatbot",
        version=settings.app_version,
        description=(
            "Conversational agentic RAG backend for natural-language questions "
            "against a SQL Server database."
        ),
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
    app.include_router(chat.router, prefix="/api", tags=["chat"])
    app.include_router(conversations.router, prefix="/api", tags=["conversations"])

    return app


app = create_app()


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=settings.is_development,
    )
