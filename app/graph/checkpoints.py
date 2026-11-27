"""LangGraph checkpoint persistence (Phase 7).

The graph state is checkpointed separately from the conversation transcript:

* ``SqliteConversationStore`` owns messages and pending clarification.
* The LangGraph checkpointer owns graph state, keyed by
  ``thread_id = conversation_id``.

``SqliteSaver`` is used with one process-wide connection. It serializes access
through an internal lock, and the connection is opened with
``check_same_thread=False`` because FastAPI runs synchronous handlers in a
thread pool. WAL mode and a busy timeout keep separate processes from failing
immediately on a locked database.

The saver is opened once by the FastAPI lifespan and closed on shutdown. Lazy
initialization is also supported so scripts can use the checkpointer without
starting the API.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver

from app.config.settings import Settings, get_settings

logger = logging.getLogger("app.graph.checkpoints")

CheckpointerBackend = Literal["sqlite", "memory"]


@dataclass
class CheckpointerHandle:
    """A live checkpointer plus the SQLite connection it owns, if any."""

    saver: BaseCheckpointSaver
    backend: CheckpointerBackend
    path: Path | None = None
    connection: sqlite3.Connection | None = None

    def close(self) -> None:
        connection = self.connection
        self.connection = None
        if connection is None:
            return
        try:
            connection.close()
        except Exception:  # noqa: BLE001 - shutdown must not crash the API
            logger.exception("Failed to close the LangGraph checkpoint database")


_handle: CheckpointerHandle | None = None
_handle_lock = threading.Lock()


def _normalise_backend(value: str) -> CheckpointerBackend:
    backend = (value or "sqlite").strip().lower()
    if backend not in {"sqlite", "memory"}:
        raise ValueError(
            "GRAPH_CHECKPOINT_BACKEND must be 'sqlite' or 'memory', "
            f"got {value!r}"
        )
    return backend


def _sqlite_target(settings: Settings) -> tuple[str, Path | None]:
    """Return the connection target and the on-disk path, if not in-memory."""
    raw_path = settings.graph_checkpoint_path.strip()
    if raw_path == ":memory:":
        return ":memory:", None

    path = settings.graph_checkpoint_path_resolved
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path), path


def _configure_connection(
    connection: sqlite3.Connection, settings: Settings
) -> None:
    """Apply concurrency settings before the saver creates its tables."""
    busy_timeout_ms = max(int(settings.graph_checkpoint_busy_timeout_ms), 0)
    connection.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA synchronous=NORMAL")

    journal_mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()
    if journal_mode and str(journal_mode[0]).lower() != "wal":
        logger.warning(
            "Checkpoint database is not in WAL mode (reported %s); "
            "concurrent access may be slower",
            journal_mode[0],
        )


def create_checkpointer(settings: Settings | None = None) -> CheckpointerHandle:
    """Create a checkpointer without registering it as the process singleton.

    The caller owns the returned handle and must call ``close()``.
    """
    settings = settings or get_settings()
    backend = _normalise_backend(settings.graph_checkpoint_backend)

    if backend == "memory":
        return CheckpointerHandle(saver=InMemorySaver(), backend=backend)

    target, path = _sqlite_target(settings)
    busy_timeout_ms = max(int(settings.graph_checkpoint_busy_timeout_ms), 0)
    connection = sqlite3.connect(
        target,
        timeout=busy_timeout_ms / 1000,
        check_same_thread=False,
    )

    try:
        _configure_connection(connection, settings)
        saver = SqliteSaver(connection)
        # Create the checkpoint tables eagerly so a broken path or permission
        # problem is reported at startup, not on the first chat request.
        saver.setup()
    except Exception:
        connection.close()
        raise

    return CheckpointerHandle(
        saver=saver,
        backend=backend,
        path=path,
        connection=connection,
    )


def init_checkpointer(settings: Settings | None = None) -> CheckpointerHandle:
    """Open the process-wide checkpointer once and return it."""
    global _handle

    with _handle_lock:
        if _handle is not None:
            return _handle

        handle = create_checkpointer(settings)
        _handle = handle
        logger.info(
            "LangGraph checkpointer ready: backend=%s path=%s",
            handle.backend,
            handle.path or ":memory:",
        )
        return handle


def get_checkpointer(settings: Settings | None = None) -> BaseCheckpointSaver:
    """Return the process-wide saver, creating it lazily if necessary."""
    return init_checkpointer(settings).saver


def get_checkpointer_handle() -> CheckpointerHandle | None:
    """Return the current handle without creating one."""
    return _handle


def shutdown_checkpointer() -> None:
    """Close and clear the process-wide checkpointer."""
    global _handle

    with _handle_lock:
        handle = _handle
        _handle = None

    if handle is None:
        return

    handle.close()
    logger.info(
        "LangGraph checkpointer closed: backend=%s path=%s",
        handle.backend,
        handle.path or ":memory:",
    )


def checkpointer_status() -> dict[str, Any]:
    """Small, secret-free status payload for health and diagnostics."""
    handle = _handle
    if handle is None:
        return {"initialized": False, "backend": None, "path": None}
    return {
        "initialized": True,
        "backend": handle.backend,
        "path": str(handle.path) if handle.path else ":memory:",
    }
