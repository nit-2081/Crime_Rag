"""SQLite-backed conversation history and simple profile memories."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from app.config.settings import BASE_DIR, get_settings

_LOCAL_USER_ID = "local"
_MEMORY_PATTERNS = (
    re.compile(r"\bremember(?: that)?\s+(.+)", re.IGNORECASE),
    re.compile(r"\bi prefer\s+(.+)", re.IGNORECASE),
    re.compile(r"\bmy preference is\s+(.+)", re.IGNORECASE),
)


def _database_path() -> Path:
    path = Path(get_settings().conversation_db_path)
    return path if path.is_absolute() else BASE_DIR / path


def _connect() -> sqlite3.Connection:
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id),
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL REFERENCES conversations(id)
                ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_conversations_updated
            ON conversations(user_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_messages_conversation
            ON messages(conversation_id, id);
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL REFERENCES users(id),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, content)
        );
        """
    )
    connection.execute(
        "INSERT OR IGNORE INTO users(id, created_at) VALUES (?, ?)",
        (_LOCAL_USER_ID, _now()),
    )
    connection.commit()
    return connection


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    connection = _connect()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_conversation() -> dict[str, str]:
    conversation_id = str(uuid4())
    now = _now()
    with _connection() as connection:
        connection.execute(
            """INSERT INTO conversations(id, user_id, title, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            (conversation_id, _LOCAL_USER_ID, "New conversation", now, now),
        )
    return {"id": conversation_id, "title": "New conversation", "updated_at": now}


def list_conversations() -> list[dict[str, str]]:
    with _connection() as connection:
        rows = connection.execute(
            """SELECT id, title, updated_at FROM conversations
               WHERE user_id = ? ORDER BY updated_at DESC""",
            (_LOCAL_USER_ID,),
        ).fetchall()
    return [dict(row) for row in rows]


def conversation_exists(conversation_id: str) -> bool:
    with _connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM conversations WHERE id = ? AND user_id = ?",
            (conversation_id, _LOCAL_USER_ID),
        ).fetchone()
    return row is not None


def get_messages(conversation_id: str) -> list[dict[str, str]]:
    with _connection() as connection:
        rows = connection.execute(
            """SELECT role, content FROM messages
               WHERE conversation_id = ? ORDER BY id""",
            (conversation_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_memories() -> list[str]:
    with _connection() as connection:
        rows = connection.execute(
            """SELECT content FROM memories WHERE user_id = ?
               ORDER BY id DESC LIMIT 20""",
            (_LOCAL_USER_ID,),
        ).fetchall()
    return [row["content"] for row in rows]


def _remembered_preference(message: str) -> str | None:
    for pattern in _MEMORY_PATTERNS:
        match = pattern.search(message.strip())
        if match:
            memory = match.group(1).strip().rstrip(".!?")
            return memory[:500] or None
    return None


def save_turn(conversation_id: str, user_message: str, answer: str) -> None:
    now = _now()
    title = user_message.strip().replace("\n", " ")[:60] or "New conversation"
    memory = _remembered_preference(user_message)
    with _connection() as connection:
        connection.execute(
            """INSERT INTO messages(conversation_id, role, content, created_at)
               VALUES (?, 'user', ?, ?)""",
            (conversation_id, user_message, now),
        )
        connection.execute(
            """INSERT INTO messages(conversation_id, role, content, created_at)
               VALUES (?, 'assistant', ?, ?)""",
            (conversation_id, answer, now),
        )
        connection.execute(
            """UPDATE conversations SET
                   title = CASE WHEN title = 'New conversation' THEN ? ELSE title END,
                   updated_at = ?
               WHERE id = ? AND user_id = ?""",
            (title, now, conversation_id, _LOCAL_USER_ID),
        )
        if memory:
            connection.execute(
                """INSERT OR IGNORE INTO memories(user_id, content, created_at)
                   VALUES (?, ?, ?)""",
                (_LOCAL_USER_ID, memory, now),
            )
