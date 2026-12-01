"""Local SQLite FTS5 knowledge base for bounded document indexing and RAG retrieval."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import re
import sqlite3
from typing import Iterator

from app.memory.semantic import rank_documents, score_documents
from app.utils.doc_extract import extract_docx_text, extract_pdf_text
from app.utils.paths import get_app_root


class KnowledgeBase:
    """Index approved local documents into SQLite FTS5 and retrieve ranked chunks."""

    allowed_extensions = {".csv", ".docx", ".json", ".md", ".pdf", ".py", ".rst", ".txt"}
    excluded_directories = {
        "$recycle.bin",
        "appdata",
        "cache",
        "node_modules",
        "programdata",
        "system volume information",
        "venv",
        ".certs",
        ".git",
        ".venv",
        "__pycache__",
    }
    excluded_filenames = {".env", ".env.local"}
    excluded_suffixes = {".cer", ".key", ".pem", ".sqlite3", ".db"}
    max_file_bytes = 200_000
    max_files_per_index = 300
    chunk_size = 700
    chunk_overlap = 120

    def __init__(
        self,
        database_path: str | Path | None = None,
        allowed_roots: list[str | Path] | None = None,
    ):
        project_root = get_app_root()
        if database_path is None:
            database_path = project_root / "data" / "nova_knowledge.sqlite3"
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)

        if allowed_roots is None:
            home = Path.home()
            allowed_roots = [
                project_root,
                home / "Documents",
                home / "Desktop",
                home / "Downloads",
            ]
        self.project_root = project_root.resolve()
        self.allowed_roots = [
            Path(root).expanduser().resolve()
            for root in allowed_roots
            if Path(root).expanduser().exists()
        ]
        self._init_db()

    def _init_db(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS kb_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    indexed_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS kb_chunks_fts
                USING fts5(content, source, tokenize='porter unicode61')
                """
            )

    def _is_in_allowed_roots(self, path: Path) -> bool:
        resolved = path.resolve()
        return any(
            resolved == root or resolved.is_relative_to(root)
            for root in self.allowed_roots
        )

    @classmethod
    def _is_excluded_file(cls, path: Path) -> bool:
        name = path.name.lower()
        if name in cls.excluded_filenames or name.startswith(".env."):
            return True
        if path.suffix.lower() in cls.excluded_suffixes:
            return True
        return path.suffix.lower() not in cls.allowed_extensions

    @classmethod
    def chunk_text(cls, text: str) -> list[str]:
        cleaned = text.replace("\r\n", "\n").strip()
        if not cleaned:
            return []
        if len(cleaned) <= cls.chunk_size:
            return [cleaned]

        chunks: list[str] = []
        step = max(1, cls.chunk_size - cls.chunk_overlap)
        start = 0
        while start < len(cleaned):
            end = min(len(cleaned), start + cls.chunk_size)
            chunk = cleaned[start:end].strip()
            if chunk:
                chunks.append(chunk)
            if end >= len(cleaned):
                break
            start += step
        return chunks

    def index_path(self, target: str | Path) -> tuple[int, int]:
        """Index an approved file or directory tree; return (files_indexed, chunks_added)."""
        raw = str(target).strip().strip('"')
        if not raw:
            raise ValueError("Specify a file path, folder path, or `project`.")
        path = self.project_root if raw.lower() == "project" else Path(raw).expanduser()
        if not path.is_absolute():
            path = self.project_root / path
        resolved = path.resolve()
        if not resolved.exists():
            raise ValueError(f"I couldn't find '{raw}'.")
        if not self._is_in_allowed_roots(resolved):
            raise ValueError("That path is outside NOVA's approved folders.")

        candidates: list[Path] = []
        if resolved.is_file():
            if self._is_excluded_file(resolved):
                raise ValueError(
                    "Only non-secret .md, .txt, .csv, .py, .json, and .rst files can be indexed."
                )
            candidates.append(resolved)
        elif resolved.is_dir():
            for item in self._walk_approved_files(resolved):
                candidates.append(item)
                if len(candidates) >= self.max_files_per_index:
                    break
        else:
            raise ValueError("Only regular files and directories can be indexed.")

        if not candidates:
            return 0, 0

        files_indexed = 0
        chunks_added = 0
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            for file_path in candidates:
                try:
                    size_limit = (
                        5 * 1024 * 1024
                        if file_path.suffix.lower() in {".pdf", ".docx"}
                        else self.max_file_bytes
                    )
                    if file_path.stat().st_size > size_limit:
                        continue
                    text = self._read_indexable_text(file_path)
                except OSError:
                    continue
                if not text or not text.strip():
                    continue
                chunks = self.chunk_text(text)
                if not chunks:
                    continue
                source_label = self._format_source(file_path)
                self._delete_source_in_tx(connection, source_label)
                for idx, chunk in enumerate(chunks):
                    cursor = connection.execute(
                        "INSERT INTO kb_chunks (source, chunk_index, content, indexed_at) VALUES (?, ?, ?, ?)",
                        (source_label, idx, chunk, now),
                    )
                    connection.execute(
                        "INSERT INTO kb_chunks_fts (rowid, content, source) VALUES (?, ?, ?)",
                        (cursor.lastrowid, chunk, source_label),
                    )
                files_indexed += 1
                chunks_added += len(chunks)
        return files_indexed, chunks_added

    def add_snippet(self, source: str, content: str) -> int:
        """Index a text snippet directly under a named source label."""
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Knowledge source name must be non-empty.")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Knowledge content must be non-empty.")
        source_label = source.strip()[:200]
        chunks = self.chunk_text(content)
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            self._delete_source_in_tx(connection, source_label)
            for idx, chunk in enumerate(chunks):
                cursor = connection.execute(
                    "INSERT INTO kb_chunks (source, chunk_index, content, indexed_at) VALUES (?, ?, ?, ?)",
                    (source_label, idx, chunk, now),
                )
                connection.execute(
                    "INSERT INTO kb_chunks_fts (rowid, content, source) VALUES (?, ?, ?)",
                    (cursor.lastrowid, chunk, source_label),
                )
        return len(chunks)

    def search(self, query: str, limit: int = 4) -> list[dict[str, object]]:
        """Return top ranked chunks combining FTS5 BM25 and offline semantic similarity."""
        if not isinstance(query, str) or not query.strip():
            return []
        capped = max(1, min(int(limit), 10))
        terms = re.findall(r"[A-Za-z0-9_]+", query)

        fts_results: list[dict[str, object]] = []
        fallback_rows: list[dict[str, object]] = []
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            if terms:
                fts_query = " OR ".join(f'"{term}"' for term in dict.fromkeys(terms[:12]))
                fts_rows = connection.execute(
                    """
                    SELECT c.id, c.source, c.chunk_index, c.content, bm25(kb_chunks_fts) AS rank
                    FROM kb_chunks_fts
                    JOIN kb_chunks c ON c.id = kb_chunks_fts.rowid
                    WHERE kb_chunks_fts MATCH ?
                    ORDER BY rank, c.id
                    LIMIT ?
                    """,
                    (fts_query, max(capped * 4, 16)),
                ).fetchall()
                fts_results = [dict(row) for row in fts_rows]

            if len(fts_results) < capped:
                stored = connection.execute(
                    """
                    SELECT id, source, chunk_index, content
                    FROM kb_chunks
                    ORDER BY id DESC
                    LIMIT 600
                    """
                ).fetchall()
                fallback_rows = [dict(row) for row in stored]

        combined: dict[int, dict[str, object]] = {}
        if fts_results:
            sem_map = {
                id(doc): score
                for doc, score in score_documents(query, fts_results, text_key="content", min_score=0.0)
            }
            for item in fts_results:
                bm25_raw = float(item.get("rank") or 0.0)
                bm25_boost = 1.0 / (1.0 + max(0.0, -bm25_raw if bm25_raw < 0 else bm25_raw))
                sem_score = sem_map.get(id(item), 0.0)
                entry = dict(item)
                entry["score"] = round(sem_score + (0.35 * (1.0 - bm25_boost)), 4)
                combined[int(entry["id"])] = entry

        if len(combined) < capped and fallback_rows:
            for item in rank_documents(query, fallback_rows, text_key="content", limit=capped * 2, min_score=0.09):
                cid = int(item["id"])
                if cid not in combined:
                    combined[cid] = item

        ranked = sorted(
            combined.values(),
            key=lambda row: (-float(row.get("score", 0.0)), int(row.get("id", 0))),
        )
        return ranked[:capped]

    def list_sources(self) -> list[dict[str, object]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT source, COUNT(*) AS chunk_count, MAX(indexed_at) AS indexed_at
                FROM kb_chunks
                GROUP BY source
                ORDER BY source
                LIMIT 200
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def clear(self) -> int:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM kb_chunks")
            connection.execute("DELETE FROM kb_chunks_fts")
            return int(cursor.rowcount)

    def _read_indexable_text(self, file_path: Path) -> str:
        suffix = file_path.suffix.lower()
        if suffix == ".pdf":
            text, _truncated, error = extract_pdf_text(file_path, max_chars=240_000)
            return "" if error else text
        if suffix == ".docx":
            text, _truncated, error = extract_docx_text(file_path, max_chars=240_000)
            return "" if error else text
        return file_path.read_text(encoding="utf-8", errors="ignore")

    def _walk_approved_files(self, directory: Path) -> Iterator[Path]:
        stack = [directory]
        while stack:
            current = stack.pop()
            try:
                entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir():
                        if entry.name.lower() not in self.excluded_directories:
                            stack.append(entry)
                    elif entry.is_file() and not self._is_excluded_file(entry):
                        yield entry
                except OSError:
                    continue

    def _format_source(self, path: Path) -> str:
        resolved = path.resolve()
        if resolved.is_relative_to(self.project_root):
            return str(resolved.relative_to(self.project_root)).replace("\\", "/")
        return str(resolved)

    @staticmethod
    def _delete_source_in_tx(connection: sqlite3.Connection, source: str) -> None:
        row_ids = [
            row[0]
            for row in connection.execute(
                "SELECT id FROM kb_chunks WHERE source = ?", (source,)
            ).fetchall()
        ]
        if row_ids:
            placeholders = ",".join("?" for _ in row_ids)
            connection.execute(f"DELETE FROM kb_chunks_fts WHERE rowid IN ({placeholders})", row_ids)
            connection.execute(f"DELETE FROM kb_chunks WHERE id IN ({placeholders})", row_ids)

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
