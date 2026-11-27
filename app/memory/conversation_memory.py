"""Conversation persistence (SQLite).

Phase 4 needs multi-turn continuity: a follow-up has to be resolved against the
previous turn, and a pending clarification has to survive between requests.
Phase 7 will swap this for LangGraph checkpointing, so the public surface is a
small protocol rather than raw SQL.

Two tables:

* ``conversations`` - one row per conversation, plus the pending clarification.
* ``messages`` - every turn, with an optional JSON payload holding the plan or
  retrieval summary so a later turn can resolve references like "those".

SQLite is used through the standard library; there is no extra dependency.
Connections are opened per operation because FastAPI runs sync handlers in a
thread pool.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator, Protocol

from app.config.settings import get_settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    pending_clarification TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL
        REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    payload_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation
    ON messages(conversation_id, id);
"""


def _db_path() -> Path:
    settings = get_settings()
    path = Path(settings.conversation_db_path)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[2] / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class ConversationStore(Protocol):
    """Minimal persistence surface used by the planning pipeline."""

    def ensure_conversation(self, conversation_id: str) -> None: ...

    def append_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        payload: dict[str, Any] | None = None,
    ) -> None: ...

    def append_turn(
        self,
        conversation_id: str,
        user_content: str,
        assistant_content: str,
        payload: dict[str, Any] | None = None,
    ) -> None: ...

    def recent_messages(
        self, conversation_id: str, limit: int = 6
    ) -> list[dict[str, str]]: ...

    def all_messages(
        self, conversation_id: str
    ) -> list[dict[str, str]]: ...

    def conversation_exists(self, conversation_id: str) -> bool: ...

    def set_pending_clarification(
        self, conversation_id: str, question: str | None
    ) -> None: ...

    def pending_clarification(self, conversation_id: str) -> str | None: ...

    def last_plan(self, conversation_id: str) -> dict[str, Any] | None: ...


class SqliteConversationStore:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or _db_path()
        self.init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def init_db(self) -> None:
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    # ---- writes ---------------------------------------------------------

    def ensure_conversation(self, conversation_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO conversations (id) VALUES (?)",
                (conversation_id,),
            )

    def append_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.ensure_conversation(conversation_id)
        payload_json = json.dumps(payload, ensure_ascii=False) if payload else None
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO messages (conversation_id, role, content, payload_json) "
                "VALUES (?, ?, ?, ?)",
                (conversation_id, role, content, payload_json),
            )
            connection.execute(
                "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
                (conversation_id,),
            )

    def append_turn(
        self,
        conversation_id: str,
        user_content: str,
        assistant_content: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Write the user message and assistant answer in one transaction.

        A failed write leaves neither message behind, so a broken turn cannot
        pollute the next turn's history.
        """
        self.ensure_conversation(conversation_id)
        payload_json = json.dumps(payload, ensure_ascii=False) if payload else None
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO messages (conversation_id, role, content) "
                "VALUES (?, ?, ?)",
                (conversation_id, "user", user_content),
            )
            connection.execute(
                "INSERT INTO messages "
                "(conversation_id, role, content, payload_json) "
                "VALUES (?, ?, ?, ?)",
                (conversation_id, "assistant", assistant_content, payload_json),
            )
            connection.execute(
                "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
                (conversation_id,),
            )

    def set_pending_clarification(
        self, conversation_id: str, question: str | None
    ) -> None:
        self.ensure_conversation(conversation_id)
        with self._connect() as connection:
            connection.execute(
                "UPDATE conversations SET pending_clarification = ?, "
                "updated_at = datetime('now') WHERE id = ?",
                (question, conversation_id),
            )

    # ---- reads ----------------------------------------------------------

    def recent_messages(
        self, conversation_id: str, limit: int = 6
    ) -> list[dict[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT role, content FROM messages WHERE conversation_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]

    def all_messages(self, conversation_id: str) -> list[dict[str, str]]:
        """Full transcript in chronological order; empty for an unknown id."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT role, content FROM messages WHERE conversation_id = ? "
                "ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in rows]

    def conversation_exists(self, conversation_id: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        return row is not None

    def pending_clarification(self, conversation_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT pending_clarification FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        return row["pending_clarification"] if row else None

    def last_plan(self, conversation_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM messages "
                "WHERE conversation_id = ? AND payload_json IS NOT NULL "
                "ORDER BY id DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
        if not row or not row["payload_json"]:
            return None
        return json.loads(row["payload_json"])


@lru_cache
def get_store() -> ConversationStore:
    """Process-wide store; the SQLite schema is created on first use."""
    return SqliteConversationStore()
