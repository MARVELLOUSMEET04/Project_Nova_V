from contextlib import contextmanager
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.memory.semantic import rank_documents
from app.utils.paths import get_app_root


class LongTermMemory:
    """Store explicitly saved NOVA memories in a local SQLite database."""

    def __init__(self, database_path: str | Path | None = None):
        if database_path is None:
            database_path = get_app_root() / "data" / "nova_memory.sqlite3"

        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def remember(self, content: str) -> int:
        """Save a non-empty memory and return its local numeric ID."""
        if not isinstance(content, str):
            raise TypeError("Memory content must be text.")

        content = content.strip()
        if not content:
            raise ValueError("Memory content cannot be empty.")
        if len(content) > 2000:
            raise ValueError("Memory content must be 2,000 characters or fewer.")

        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO memories (content, created_at) VALUES (?, ?)",
                (content, created_at),
            )
            return int(cursor.lastrowid)

    def search(self, query: str = "", limit: int = 20) -> list[dict[str, object]]:
        """Search saved memories, or list the newest ones when query is blank."""
        if not isinstance(query, str):
            raise TypeError("Memory search must be text.")
        if not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Memory search limit must be between 1 and 100.")

        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            if query.strip():
                escaped_query = (
                    query.strip()
                    .replace("\\", "\\\\")
                    .replace("%", "\\%")
                    .replace("_", "\\_")
                )
                rows = connection.execute(
                    """
                    SELECT id, content, created_at FROM memories
                    WHERE content LIKE ? ESCAPE '\\'
                    ORDER BY id DESC LIMIT ?
                    """,
                    (f"%{escaped_query}%", limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT id, content, created_at FROM memories
                    ORDER BY id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        return [dict(row) for row in rows]

    def recall_relevant(self, query: str, limit: int = 4) -> list[dict[str, object]]:
        """Rank saved memories semantically against the active user prompt."""
        if not isinstance(query, str) or not query.strip():
            return []
        capped = max(1, min(int(limit), 10))
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT id, content, created_at FROM memories
                ORDER BY id DESC LIMIT 250
                """
            ).fetchall()
        candidates = [dict(row) for row in rows]
        return rank_documents(query, candidates, text_key="content", limit=capped, min_score=0.10)

    def forget(self, memory_id: int) -> bool:
        """Delete one saved memory; return whether an entry was removed."""
        if not isinstance(memory_id, int) or memory_id < 1:
            raise ValueError("Memory ID must be a positive integer.")

        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cursor.rowcount > 0

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path)
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
