"""Authenticated local file-sharing queue and inbox for laptop <-> phone transfers."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sqlite3
from typing import Iterator

from app.skills.file_search_skill import FileSearchSkill
from app.utils.paths import get_app_root


MAX_SHARE_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
SHARE_TTL_HOURS = 24

BLOCKED_FILENAMES = {".env", ".env.local"}
BLOCKED_EXTENSIONS = {
    ".bat",
    ".cer",
    ".cmd",
    ".com",
    ".cpl",
    ".db",
    ".dll",
    ".exe",
    ".hta",
    ".key",
    ".lnk",
    ".msi",
    ".msp",
    ".p12",
    ".pem",
    ".pfx",
    ".ps1",
    ".reg",
    ".scr",
    ".sqlite",
    ".sqlite3",
    ".vbs",
}


class FileShareManager:
    """Manage short-lived approved file shares and safe phone-to-laptop uploads."""

    def __init__(
        self,
        database_path: str | Path | None = None,
        search_roots: list[str | Path] | None = None,
        inbox_dir: str | Path | None = None,
    ):
        project_root = get_app_root()
        if database_path is None:
            database_path = project_root / "data" / "nova_shares.sqlite3"
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.file_search = FileSearchSkill(search_roots=search_roots)
        self.inbox_dir = (
            Path(inbox_dir).expanduser()
            if inbox_dir is not None
            else (Path.home() / "Downloads" / "NOVA_Inbox")
        )
        self._init_db()

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS file_shares (
                    share_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mime_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _is_blocked_file(path: Path) -> bool:
        name = path.name.lower()
        if name in BLOCKED_FILENAMES or name.startswith(".env.") or name.startswith("."):
            return True
        return path.suffix.lower() in BLOCKED_EXTENSIONS

    def _validate_shareable_path(self, candidate: Path) -> Path:
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as error:
            raise ValueError(f"I couldn't find '{candidate}'.") from error
        if not resolved.is_file():
            raise ValueError(f"'{resolved}' is not a regular file.")
        if candidate.is_symlink():
            raise ValueError("Symlinks cannot be shared.")
        if not any(
            FileSearchSkill._contains(root, resolved)
            for root in self.file_search.search_roots
        ):
            raise ValueError("I can share only files inside NOVA's approved folders.")
        if self._is_blocked_file(resolved):
            raise ValueError(
                f"Sharing '{resolved.name}' is blocked for security (.env, key/cert, database, or executable files)."
            )
        size_bytes = resolved.stat().st_size
        if size_bytes > MAX_SHARE_BYTES:
            raise ValueError("Files larger than 25 MB cannot be shared through NOVA.")
        return resolved

    def share_file(self, query_or_path: str) -> dict[str, object]:
        """Resolve one unique approved file by path or search query and stage a share."""
        if not isinstance(query_or_path, str) or not query_or_path.strip():
            raise ValueError("Specify a filename or approved path to share, e.g. `share file roadmap.pdf to phone`.")
        cleaned = query_or_path.strip().strip('"')

        path_candidate = Path(cleaned)
        if path_candidate.is_absolute():
            resolved = self._validate_shareable_path(path_candidate)
        else:
            matches, limited, truncated = self.file_search._find_matches(cleaned)
            if not matches:
                suffix = " The scan limit was reached; try a more specific name." if limited else ""
                raise ValueError(f"I couldn't find a file matching '{cleaned}'.{suffix}")
            if limited or truncated:
                raise ValueError("Too many files matched; use a more specific filename.")
            if len(matches) != 1:
                listing = "\n".join(f"- {item}" for item in matches)
                raise ValueError(
                    "I found multiple matching files. Share one by pasting its full path:\n"
                    f"{listing}"
                )
            resolved = self._validate_shareable_path(matches[0])

        return self._create_share_record(resolved)

    def _create_share_record(self, resolved: Path) -> dict[str, object]:
        self.prune_expired()
        now = datetime.now()
        expires = now + timedelta(hours=SHARE_TTL_HOURS)
        share_id = secrets.token_urlsafe(12)
        size_bytes = resolved.stat().st_size
        mime_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"

        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO file_shares (share_id, filename, file_path, size_bytes, mime_type, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    share_id,
                    resolved.name,
                    str(resolved),
                    size_bytes,
                    mime_type,
                    now.isoformat(timespec="seconds"),
                    expires.isoformat(timespec="seconds"),
                ),
            )
        return {
            "share_id": share_id,
            "filename": resolved.name,
            "file_path": str(resolved),
            "size_bytes": size_bytes,
            "mime_type": mime_type,
            "created_at": now.isoformat(timespec="seconds"),
            "expires_at": expires.isoformat(timespec="seconds"),
        }

    def list_shares(self) -> list[dict[str, object]]:
        self.prune_expired()
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT share_id, filename, size_bytes, mime_type, created_at, expires_at
                FROM file_shares
                ORDER BY created_at DESC
                LIMIT 50
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_share(self, share_id: str) -> dict[str, object] | None:
        if not isinstance(share_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", share_id):
            return None
        self.prune_expired()
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM file_shares WHERE share_id = ?",
                (share_id,),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        try:
            resolved = self._validate_shareable_path(Path(record["file_path"]))
        except ValueError:
            self.remove_share(share_id)
            return None
        record["file_path"] = str(resolved)
        return record

    def remove_share(self, share_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM file_shares WHERE share_id = ?", (share_id,))
            return cursor.rowcount > 0

    def clear_shares(self) -> int:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM file_shares")
            return int(cursor.rowcount)

    def prune_expired(self) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            connection.execute("DELETE FROM file_shares WHERE expires_at <= ?", (now,))

    def save_upload(self, raw_filename: str, content: bytes) -> dict[str, object]:
        """Save an uploaded file from the phone safely into the NOVA inbox folder."""
        if not isinstance(content, (bytes, bytearray)) or len(content) == 0:
            raise ValueError("Uploaded file must not be empty.")
        if len(content) > MAX_UPLOAD_BYTES:
            raise ValueError("Uploaded files are capped at 10 MB.")

        base_name = Path(str(raw_filename or "")).name.strip()
        if base_name and self._is_blocked_file(Path(base_name)):
            raise ValueError("Uploading secret, database, or executable files is blocked.")
        sanitized = re.sub(r"[^A-Za-z0-9._ -]+", "_", base_name).strip(" .")
        if not sanitized:
            sanitized = f"upload_{datetime.now():%Y%m%d_%H%M%S}.bin"
        candidate = Path(sanitized)
        if self._is_blocked_file(candidate):
            raise ValueError("Uploading secret, database, or executable files is blocked.")

        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        target = self.inbox_dir / sanitized
        counter = 1
        while target.exists():
            target = self.inbox_dir / f"{candidate.stem}_{counter}{candidate.suffix}"
            counter += 1
        target.write_bytes(bytes(content))
        return {
            "filename": target.name,
            "path": str(target),
            "size_bytes": len(content),
        }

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
