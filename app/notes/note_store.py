"""SQLite storage for explicit, local NOVA notes."""

from contextlib import contextmanager
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.utils.paths import get_app_root


class NoteStore:
    """Create, search, read, and delete notes stored only on this computer."""

    def __init__(self, database_path: str | Path | None = None):
        if database_path is None:
            database_path = get_app_root() / "data" / "nova_notes.sqlite3"
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def create(self, title: str, content: str) -> int:
        """Save a note and return its local numeric ID."""
        if not isinstance(title, str) or not isinstance(content, str):
            raise TypeError("Note title and content must be text.")
        title = title.strip()
        content = content.strip()
        if not title:
            raise ValueError("A note needs a title.")
        if len(title) > 200:
            raise ValueError("Note titles must be 200 characters or fewer.")
        if not content:
            raise ValueError("A note needs some content.")
        if len(content) > 20_000:
            raise ValueError("Note content must be 20,000 characters or fewer.")

        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO notes (title, content, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (title, content, created_at, created_at),
            )
            return int(cursor.lastrowid)

    def search(self, query: str = "", limit: int = 20) -> list[dict[str, object]]:
        """List recent notes or search titles and content."""
        if not isinstance(query, str):
            raise TypeError("Note search must be text.")
        if len(query) > 200:
            raise ValueError("Note searches must be 200 characters or fewer.")
        if not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Note search limit must be between 1 and 100.")

        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            if query.strip():
                escaped = (
                    query.strip().replace("\\", "\\\\")
                    .replace("%", "\\%").replace("_", "\\_")
                )
                rows = connection.execute(
                    """
                    SELECT id, title, content, created_at, updated_at FROM notes
                    WHERE title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\'
                    ORDER BY id DESC LIMIT ?
                    """,
                    (f"%{escaped}%", f"%{escaped}%", limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT id, title, content, created_at, updated_at FROM notes
                    ORDER BY id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def get(self, note_id: int) -> dict[str, object] | None:
        """Read one note by ID."""
        if not isinstance(note_id, int) or note_id < 1:
            raise ValueError("Note ID must be a positive integer.")
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT id, title, content, created_at, updated_at FROM notes WHERE id = ?",
                (note_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def delete(self, note_id: int) -> bool:
        """Delete one note by ID."""
        if not isinstance(note_id, int) or note_id < 1:
            raise ValueError("Note ID must be a positive integer.")
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM notes WHERE id = ?", (note_id,))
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
