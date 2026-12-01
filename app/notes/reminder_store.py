"""SQLite storage for explicit local NOVA reminders."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import sqlite3
from pathlib import Path
from typing import Iterator

from app.utils.paths import get_app_root


class ReminderStore:
    """Persist reminders using the PC's local wall-clock time."""

    def __init__(self, database_path: str | Path | None = None):
        if database_path is None:
            database_path = get_app_root() / "data" / "nova_reminders.sqlite3"
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    completed_at TEXT,
                    notified_at TEXT
                )
                """
            )
            columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(reminders)").fetchall()
            }
            if "notified_at" not in columns:
                connection.execute("ALTER TABLE reminders ADD COLUMN notified_at TEXT")

    def create(self, text: str, due_at: datetime) -> int:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("A reminder needs some text.")
        if len(text.strip()) > 1000:
            raise ValueError("Reminder text must be 1,000 characters or fewer.")
        if not isinstance(due_at, datetime) or due_at.tzinfo is not None:
            raise ValueError("Use a local date and time in YYYY-MM-DD HH:MM format.")
        if due_at <= datetime.now():
            raise ValueError("Choose a reminder time in the future.")
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO reminders (text, due_at) VALUES (?, ?)",
                (text.strip(), due_at.isoformat(timespec="minutes")),
            )
            return int(cursor.lastrowid)

    def list(self, include_completed: bool = False) -> list[dict[str, object]]:
        query = "SELECT id, text, due_at, completed_at FROM reminders"
        if not include_completed:
            query += " WHERE completed_at IS NULL"
        query += " ORDER BY due_at, id LIMIT 100"
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(query).fetchall()
        return [dict(row) for row in rows]

    def due(self) -> list[dict[str, object]]:
        now = datetime.now().isoformat(timespec="minutes")
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """SELECT id, text, due_at, completed_at, notified_at FROM reminders
                   WHERE completed_at IS NULL AND due_at <= ? ORDER BY due_at, id LIMIT 100""",
                (now,),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim_due_alerts(self) -> list[dict[str, object]]:
        """Atomically fetch due reminders not yet alerted and mark them notified."""
        now = datetime.now().isoformat(timespec="minutes")
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """SELECT id, text, due_at, completed_at, notified_at FROM reminders
                   WHERE completed_at IS NULL AND notified_at IS NULL AND due_at <= ?
                   ORDER BY due_at, id LIMIT 100""",
                (now,),
            ).fetchall()
            alerts = [dict(row) for row in rows]
            if alerts:
                placeholders = ",".join("?" for _ in alerts)
                ids = [item["id"] for item in alerts]
                connection.execute(
                    f"UPDATE reminders SET notified_at = ? WHERE id IN ({placeholders})",
                    [now, *ids],
                )
                for item in alerts:
                    item["notified_at"] = now
        return alerts

    def complete(self, reminder_id: int) -> bool:
        if not isinstance(reminder_id, int) or reminder_id < 1:
            raise ValueError("Reminder ID must be a positive integer.")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE reminders SET completed_at = ? WHERE id = ? AND completed_at IS NULL",
                (datetime.now().isoformat(timespec="minutes"), reminder_id),
            )
            return cursor.rowcount > 0

    def delete(self, reminder_id: int) -> bool:
        if not isinstance(reminder_id, int) or reminder_id < 1:
            raise ValueError("Reminder ID must be a positive integer.")
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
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
