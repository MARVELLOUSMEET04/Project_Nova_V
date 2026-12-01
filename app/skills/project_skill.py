"""Project workspace registry and remote/local desktop launcher for NOVA."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Iterator

from app.controllers.pc_controller import PcController
from app.utils.paths import get_app_root


PROJECT_MARKERS = {
    ".git",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "README.md",
    "main.py",
}
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "$recycle.bin",
    "appdata",
    ".certs",
}


class ProjectSkill:
    """Discover, bookmark, and launch software projects on the desktop."""

    def __init__(
        self,
        controller: PcController | None = None,
        database_path: str | Path | None = None,
    ):
        self.controller = controller or PcController()
        if database_path is None:
            database_path = get_app_root() / "data" / "nova_projects.sqlite3"
        self.database_path = Path(database_path)
        self._db_initialized = False

    def _ensure_db(self) -> None:
        if self._db_initialized:
            return
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    path TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.commit()
        finally:
            connection.close()
        self._db_initialized = True

    def execute(self, action: str = "list", value=None) -> str:
        if action == "list":
            return self._list_projects()
        if action == "register":
            name, raw_path = value
            return self._register_project(str(name), str(raw_path))
        if action == "start":
            return self._start_project(str(value or ""))
        if action == "remove":
            return self._remove_project(str(value or ""))
        raise ValueError("Supported project actions are 'list', 'register', 'start', and 'remove'.")

    def _register_project(self, name: str, raw_path: str) -> str:
        cleaned_name = " ".join(name.strip().split())
        if not cleaned_name or len(cleaned_name) > 80:
            raise ValueError("Project name must be 1 to 80 characters.")
        resolved = Path(raw_path.strip().strip('"')).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"Project directory '{raw_path}' does not exist.")
        if not self.controller.is_in_workspace_roots(resolved):
            raise ValueError("Project folders must live inside NOVA's approved workspace roots.")

        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT id FROM projects WHERE lower(name) = lower(?)",
                (cleaned_name,),
            ).fetchone()
            if existing is not None:
                connection.execute(
                    "UPDATE projects SET name = ?, path = ?, created_at = ? WHERE id = ?",
                    (cleaned_name, str(resolved), now, existing[0]),
                )
            else:
                connection.execute(
                    "INSERT INTO projects (name, path, created_at) VALUES (?, ?, ?)",
                    (cleaned_name, str(resolved), now),
                )
        return f"Saved project '{cleaned_name}' -> {resolved}"

    def _remove_project(self, name: str) -> str:
        cleaned = " ".join(name.strip().split())
        if not cleaned:
            raise ValueError("Specify a saved project name to remove.")
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM projects WHERE lower(name) = lower(?)",
                (cleaned,),
            )
            if cursor.rowcount > 0:
                return f"Removed saved project '{cleaned}'."
        return f"I couldn't find saved project '{cleaned}'."

    def _list_saved(self) -> list[dict[str, str]]:
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT name, path FROM projects ORDER BY lower(name)"
            ).fetchall()
        return [{"name": str(r["name"]), "path": str(r["path"])} for r in rows]

    def _discover_projects(self, max_items: int = 30) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()

        def add_if_project(candidate: Path) -> None:
            key = str(candidate).lower()
            try:
                if key in seen or not candidate.is_dir():
                    return
                has_marker = any((candidate / marker).exists() for marker in PROJECT_MARKERS)
            except OSError:
                return
            if has_marker:
                seen.add(key)
                found.append(candidate)

        add_if_project(self.controller.project_root)
        for root in self.controller.workspace_roots:
            add_if_project(root)
            try:
                children = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for child in children:
                if len(found) >= max_items:
                    return found
                if child.name.startswith(".") or child.name.lower() in SKIP_DIRS:
                    continue
                if child.is_dir() and not child.is_symlink():
                    add_if_project(child)
        return found

    def _list_projects(self) -> str:
        saved = self._list_saved()
        discovered = self._discover_projects()
        lines: list[str] = []
        if saved:
            lines.append("Saved projects:")
            lines.extend(f"- {item['name']} -> {item['path']}" for item in saved)
        if discovered:
            if lines:
                lines.append("")
            lines.append("Detected workspace projects:")
            lines.extend(f"- {path.name} ({path})" for path in discovered[:15])
        if not lines:
            return "No projects found yet. Save one with `save project <name> at <path>`."
        lines.append("\nSay `start working on <project> on my desktop` to open one in VS Code.")
        return "\n".join(lines)

    def _resolve_project(self, raw_query: str) -> tuple[str, Path]:
        query = " ".join(raw_query.strip().strip('"').split())
        if not query or query.lower() in {
            "this",
            "this project",
            "current",
            "current project",
            "nova",
            "project nova",
            "nova project",
            "my nova project",
        }:
            return self.controller.project_root.name, self.controller.project_root

        # Check saved bookmarks first (exact then substring).
        saved = self._list_saved()
        for item in saved:
            if item["name"].lower() == query.lower():
                return item["name"], Path(item["path"])
        saved_matches = [item for item in saved if query.lower() in item["name"].lower()]
        if len(saved_matches) == 1:
            return saved_matches[0]["name"], Path(saved_matches[0]["path"])

        # Check explicit directory path inside approved roots.
        path_candidate = Path(query).expanduser()
        if path_candidate.is_absolute() and path_candidate.is_dir():
            resolved = path_candidate.resolve()
            if self.controller.is_in_workspace_roots(resolved):
                return resolved.name, resolved
            raise ValueError("That folder is outside NOVA's approved workspace roots.")

        # Match discovered project folder names.
        discovered = self._discover_projects(max_items=50)
        exact = [p for p in discovered if p.name.lower() == query.lower()]
        if len(exact) == 1:
            return exact[0].name, exact[0]

        partial = [p for p in discovered if query.lower() in p.name.lower()]
        if len(partial) == 1:
            return partial[0].name, partial[0]
        if len(partial) > 1:
            listing = "\n".join(f"- {p.name} ({p})" for p in partial[:8])
            raise ValueError(f"Multiple projects match '{query}'. Be more specific:\n{listing}")

        # Fallback: direct child folder in any workspace root even without markers.
        for root in self.controller.workspace_roots:
            candidate = root / query
            if candidate.is_dir() and not candidate.is_symlink():
                return candidate.name, candidate.resolve()

        raise ValueError(
            f"I couldn't find a project named '{query}'. Use `list projects` or `save project <name> at <path>`."
        )

    def _start_project(self, query: str) -> str:
        name, folder = self._resolve_project(query)
        launch_msg = self.controller.open_folder_in_vscode(folder)
        key_files = [
            marker
            for marker in ("README.md", "main.py", "package.json", "pyproject.toml", "requirements.txt")
            if (folder / marker).exists()
        ]
        files_note = f"\nKey files: {', '.join(key_files)}" if key_files else ""
        return f"Started working on '{name}' on your desktop. {launch_msg}{files_note}"

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._ensure_db()
        connection = sqlite3.connect(self.database_path)
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
