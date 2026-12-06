"""Application settings loaded from environment variables and the .env file.

All values are read once and cached. Secrets are wrapped in ``SecretStr`` so
they are not leaked through logs or ``repr`` output.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


def _resolve(value: str) -> Path:
    """Anchor a configured path at the project root when it is relative."""
    path = Path(value)
    return path if path.is_absolute() else BASE_DIR / path


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- Application ----
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    app_version: str = "0.1.0"

    # ---- SQL Server ----
    sql_server_host: str = "localhost"
    sql_server_db: str = ""
    sql_odbc_driver: str = "ODBC Driver 17 for SQL Server"
    sql_trusted_connection: str = "yes"
    sql_server_user: str = ""
    sql_server_password: SecretStr = SecretStr("")

    # ---- Ollama ----
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = ""
    embedding_model: str = "nomic-embed-text"

    # ---- LLM provider routing: ollama | gemini | openrouter | openai ----
    # One provider serves every agent; nothing is mixed.
    llm_provider: str = "ollama"
    llm_timeout_seconds: int = 120
    llm_max_retries: int = 2
    ollama_think: bool = False

    # ---- OpenRouter ----
    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_model: str = ""
    openrouter_allowed_models: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # ---- Gemini ----
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com"

    # ---- OpenAI ----
    openai_api_key: SecretStr = SecretStr("")
    openai_model: str = ""
    openai_base_url: str = "https://api.openai.com/v1"

    # ---- ChromaDB ----
    chroma_persist_directory: str = "./chroma_db"
    chroma_collection: str = "knowledge"

    # ---- Simple RAG ----
    rag_enabled: bool = True
    rag_top_k: int = 4
    knowledge_base_dir: str = "./knowledge_base/documents"
    knowledge_base_schema_dir: str = "./knowledge_base/schema"
    knowledge_base_master_data_dir: str = "./knowledge_base/master_data"

    # ---- Conversation persistence ----
    checkpoint_database_url: str = ""
    conversation_db_path: str = "./data/conversations.db"

    # ---- LangGraph checkpointing (Phase 7) ----
    graph_checkpoint_backend: str = "sqlite"  # sqlite | memory
    graph_checkpoint_path: str = "./data/checkpoints.db"
    graph_checkpoint_busy_timeout_ms: int = 5000

    # ---- SQL execution (Phase 5) ----
    sql_max_rows: int = 200
    sql_hard_max_rows: int = 1000
    sql_timeout_seconds: int = 30
    # Reserved for a dedicated read-only login. Unused until one is provisioned;
    # the validator is the guard in the meantime.
    sql_readonly_user: str = ""
    sql_readonly_password: SecretStr = SecretStr("")

    @property
    def is_development(self) -> bool:
        return self.app_env.strip().lower() in {"development", "dev", "local"}

    @property
    def openrouter_allowed_model_list(self) -> list[str]:
        return [
            model.strip()
            for model in self.openrouter_allowed_models.split(",")
            if model.strip()
        ]

    @property
    def graph_checkpoint_path_resolved(self) -> Path:
        """Checkpoint database path, relative paths anchored at the project root."""
        path = Path(self.graph_checkpoint_path)
        if not path.is_absolute():
            path = BASE_DIR / path
        return path

    @property
    def chroma_path_resolved(self) -> Path:
        """ChromaDB directory, relative paths anchored at the project root."""
        return _resolve(self.chroma_persist_directory)

    @property
    def knowledge_base_path_resolved(self) -> Path:
        """Knowledge base directory, relative paths anchored at the project root."""
        return _resolve(self.knowledge_base_dir)

    @property
    def knowledge_base_schema_path_resolved(self) -> Path:
        """Schema directory (DBML), relative paths anchored at the project root."""
        return _resolve(self.knowledge_base_schema_dir)

    @property
    def knowledge_base_master_data_path_resolved(self) -> Path:
        """Master-data directory (SQL), relative paths anchored at the project root."""
        return _resolve(self.knowledge_base_master_data_dir)


@lru_cache
def get_settings() -> Settings:
    """Return the cached application settings."""
    return Settings()
