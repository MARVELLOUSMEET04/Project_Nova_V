"""Persistent local conversation session storage for NOVA."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Iterator

from app.memory.semantic import rank_documents
from app.utils.paths import get_app_root


class ConversationStore:
    """Save, list, load, and delete named conversation transcripts locally."""

    def __init__(self, database_path: str | Path | None = None):
        if database_path is None:
            database_path = get_app_root() / "data" / "nova_conversations.sqlite3"
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    thread_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cols = {row[1] for row in connection.execute("PRAGMA table_info(sessions)").fetchall()}
            if "thread_key" not in cols:
                connection.execute("ALTER TABLE sessions ADD COLUMN thread_key TEXT")
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_thread_key "
                "ON sessions(thread_key) WHERE thread_key IS NOT NULL"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES sessions(id) ON DELETE CASCADE
                )
                """
            )

    @staticmethod
    def _derive_title(turns: list[dict[str, str]]) -> str:
        first_user = next(
            (turn["content"] for turn in turns if turn.get("role") == "user" and turn.get("content")),
            turns[0].get("content", "") if turns else "",
        )
        collapsed = " ".join(str(first_user).split()).strip()
        if not collapsed:
            return "Conversation"
        return (collapsed[:45].rstrip() + "...") if len(collapsed) > 48 else collapsed

    def upsert_thread(
        self,
        thread_key: str,
        messages: list[dict[str, str]],
        title: str | None = None,
    ) -> dict[str, object] | None:
        cleaned_key = str(thread_key or "").strip()[:64]
        if not cleaned_key:
            return None
        turns = [
            msg
            for msg in messages
            if msg.get("role") in {"user", "assistant"} and isinstance(msg.get("content"), str)
        ]
        if not turns:
            return None

        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            existing = connection.execute(
                "SELECT id, name FROM sessions WHERE thread_key = ?",
                (cleaned_key,),
            ).fetchone()
            if existing is not None:
                session_id = int(existing[0])
                final_name = (title.strip()[:80] if isinstance(title, str) and title.strip() else str(existing[1]))
                connection.execute(
                    "UPDATE sessions SET name = ?, updated_at = ? WHERE id = ?",
                    (final_name, now, session_id),
                )
                connection.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
            else:
                base_name = (title.strip()[:80] if isinstance(title, str) and title.strip() else self._derive_title(turns))
                final_name = base_name
                suffix = 2
                while connection.execute(
                    "SELECT 1 FROM sessions WHERE lower(name) = lower(?)",
                    (final_name,),
                ).fetchone() is not None:
                    tag = f" ({suffix})"
                    final_name = base_name[: max(1, 80 - len(tag))] + tag
                    suffix += 1
                cursor = connection.execute(
                    "INSERT INTO sessions (name, thread_key, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (final_name, cleaned_key, now, now),
                )
                session_id = int(cursor.lastrowid)

            for turn in turns:
                connection.execute(
                    "INSERT INTO turns (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                    (session_id, turn["role"], turn["content"], now),
                )
        return {
            "id": session_id,
            "name": final_name,
            "thread_key": cleaned_key,
            "updated_at": now,
            "turn_count": len(turns),
        }

    def ensure_thread_key(self, session_id: int, default_key: str) -> str:
        cleaned = str(default_key).strip()[:64]
        with self._connect() as connection:
            row = connection.execute(
                "SELECT thread_key FROM sessions WHERE id = ?",
                (int(session_id),),
            ).fetchone()
            if row is not None and row[0]:
                return str(row[0])
            connection.execute(
                "UPDATE sessions SET thread_key = ? WHERE id = ? AND thread_key IS NULL",
                (cleaned, int(session_id)),
            )
        return cleaned

    def save(self, name: str, messages: list[dict[str, str]]) -> int:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Provide a session name, for example: `/session save nova-planning`.")
        cleaned_name = name.strip()[:80]
        turns = [
            msg
            for msg in messages
            if msg.get("role") in {"user", "assistant"} and isinstance(msg.get("content"), str)
        ]
        if not turns:
            raise ValueError("There are no conversation turns to save yet.")

        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            existing = connection.execute(
                "SELECT id FROM sessions WHERE lower(name) = lower(?)",
                (cleaned_name,),
            ).fetchone()
            if existing is not None:
                session_id = int(existing[0])
                connection.execute(
                    "UPDATE sessions SET name = ?, updated_at = ? WHERE id = ?",
                    (cleaned_name, now, session_id),
                )
                connection.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
            else:
                cursor = connection.execute(
                    "INSERT INTO sessions (name, created_at, updated_at) VALUES (?, ?, ?)",
                    (cleaned_name, now, now),
                )
                session_id = int(cursor.lastrowid)

            for turn in turns:
                connection.execute(
                    "INSERT INTO turns (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                    (session_id, turn["role"], turn["content"], now),
                )
        return session_id

    def list(self) -> list[dict[str, object]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT s.id, s.name, s.thread_key, s.updated_at, COUNT(t.id) AS turn_count,
                    (SELECT content FROM turns WHERE session_id = s.id ORDER BY id DESC LIMIT 1) AS last_message
                FROM sessions s
                LEFT JOIN turns t ON t.session_id = s.id
                GROUP BY s.id
                ORDER BY s.updated_at DESC, s.id DESC
                LIMIT 50
                """
            ).fetchall()
        results: list[dict[str, object]] = []
        for row in rows:
            item = dict(row)
            preview = " ".join(str(item.pop("last_message") or "").split())
            item["preview"] = (preview[:87].rstrip() + "...") if len(preview) > 90 else preview
            results.append(item)
        return results

    def load(self, identifier: str | int) -> dict[str, object] | None:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = self._find_session(connection, identifier)
            if row is None:
                return None
            turns = connection.execute(
                "SELECT role, content FROM turns WHERE session_id = ? ORDER BY id",
                (row["id"],),
            ).fetchall()
            return {
                "id": int(row["id"]),
                "name": str(row["name"]),
                "thread_key": row["thread_key"],
                "updated_at": str(row["updated_at"]),
                "messages": [{"role": t["role"], "content": t["content"]} for t in turns],
            }

    def delete(self, identifier: str | int) -> bool:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            row = self._find_session(connection, identifier)
            if row is None:
                return False
            cursor = connection.execute("DELETE FROM sessions WHERE id = ?", (row["id"],))
            return cursor.rowcount > 0

    def search_turns(self, query: str, limit: int = 3) -> list[dict[str, object]]:
        """Semantically search recent saved conversation turns across sessions."""
        if not isinstance(query, str) or not query.strip():
            return []
        capped = max(1, min(int(limit), 8))
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT s.name AS session_name, t.role, t.content, t.created_at
                FROM turns t
                JOIN sessions s ON s.id = t.session_id
                ORDER BY t.id DESC
                LIMIT 300
                """
            ).fetchall()
        candidates = [
            {
                "session_name": str(row["session_name"]),
                "role": str(row["role"]),
                "content": str(row["content"]),
                "created_at": str(row["created_at"]),
            }
            for row in rows
            if row["content"]
        ]
        return rank_documents(query, candidates, text_key="content", limit=capped, min_score=0.14)

    @staticmethod
    def _find_session(connection: sqlite3.Connection, identifier: str | int):
        if isinstance(identifier, int) or (isinstance(identifier, str) and identifier.strip().isdigit()):
            return connection.execute(
                "SELECT id, name, thread_key, updated_at FROM sessions WHERE id = ?",
                (int(str(identifier).strip()),),
            ).fetchone()
        cleaned = str(identifier).strip()
        if not cleaned:
            return None
        row = connection.execute(
            "SELECT id, name, thread_key, updated_at FROM sessions WHERE lower(name) = lower(?)",
            (cleaned,),
        ).fetchone()
        if row is not None:
            return row
        return connection.execute(
            "SELECT id, name, thread_key, updated_at FROM sessions WHERE thread_key = ?",
            (cleaned,),
        ).fetchone()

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
