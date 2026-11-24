"""Application settings loaded from environment variables and the .env file.

All values are read once and cached. Secrets are wrapped in ``SecretStr`` so
they are not leaked through logs or ``repr`` output.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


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
    embedding_model: str = ""

    # ---- LLM provider routing: ollama | openrouter | gemini | openai ----
    llm_provider: str = "ollama"

    # ---- OpenRouter ----
    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_model: str = ""
    openrouter_allowed_models: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # ---- Gemini ----
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = ""

    # ---- ChromaDB ----
    chroma_persist_directory: str = "./data/chroma"

    # ---- Conversation persistence ----
    checkpoint_database_url: str = ""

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


@lru_cache
def get_settings() -> Settings:
    """Return the cached application settings."""
    return Settings()
