"""Safe, review-first file creation, editing, and folder organization for NOVA."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import difflib
import os
from pathlib import Path
import shutil

from app.skills.file_search_skill import FileSearchSkill
from app.utils.paths import get_app_root


EDITABLE_EXTENSIONS = {
    ".css",
    ".csv",
    ".html",
    ".js",
    ".json",
    ".jsx",
    ".md",
    ".py",
    ".rst",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".yaml",
    ".yml",
}
BLOCKED_FILENAMES = {".env", ".env.local"}
MAX_EDIT_CHARS = 200_000

CATEGORY_EXTENSIONS = {
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".csv", ".xlsx", ".pptx"},
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"},
    "Archives": {".zip", ".7z", ".rar", ".tar", ".gz"},
    "Audio_Video": {".mp3", ".wav", ".flac", ".mp4", ".mkv", ".mov", ".webm"},
    "Code": {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".json", ".yml", ".yaml"},
}


@dataclass
class PendingFileOperation:
    """A staged file edit or folder organization waiting for explicit `/file apply`."""

    kind: str  # "write" | "organize"
    summary: str
    diff_text: str
    target_path: Path
    new_content: str = ""
    create_parent: bool = False
    moves: list[tuple[Path, Path]] = field(default_factory=list)


class FileEditorSkill:
    """Create, append, replace text, and organize approved folders with backups."""

    def __init__(
        self,
        allowed_roots: list[str | Path] | None = None,
        project_root: str | Path | None = None,
    ):
        default_root = get_app_root()
        valid_root = (
            project_root
            if isinstance(project_root, (str, os.PathLike))
            else default_root
        )
        self.project_root = Path(valid_root).resolve()
        if allowed_roots is None:
            home = Path.home()
            allowed_roots = [
                self.project_root,
                home / "Documents",
                home / "Desktop",
                home / "Downloads",
                home,
                *[d for d in FileSearchSkill._detect_drive_roots() if str(d).upper() != "C:\\"],
            ]
        self.allowed_roots = FileSearchSkill._existing_roots(allowed_roots)
        self.pending: PendingFileOperation | None = None

    def _resolve_target(self, raw_path: str, must_exist: bool) -> Path:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("Provide a file path inside NOVA's approved folders.")
        cleaned = raw_path.strip().strip('"')
        candidate = Path(cleaned).expanduser()
        if not candidate.is_absolute():
            candidate = self.project_root / candidate
        resolved = candidate.resolve(strict=must_exist)
        if not any(FileSearchSkill._contains(root, resolved) for root in self.allowed_roots):
            raise ValueError("That path is outside NOVA's approved folders.")
        if any(part.lower() in {".git", ".venv", "venv", "node_modules", ".certs"} for part in resolved.parts):
            raise ValueError("Editing files inside .git, .venv, node_modules, or .certs is blocked.")
        name = resolved.name.lower()
        if name in BLOCKED_FILENAMES or name.startswith(".env."):
            raise ValueError("Editing .env files is blocked for security.")
        if resolved.suffix.lower() not in EDITABLE_EXTENSIONS:
            raise ValueError(
                f"Editing '{resolved.suffix or 'unknown'}' files is not allowed; "
                "use text, Markdown, JSON, YAML, TOML, or source code files."
            )
        if candidate.is_symlink() or (resolved.exists() and resolved.is_symlink()):
            raise ValueError("Symlinks cannot be edited.")
        return resolved

    @staticmethod
    def _unified_diff(path: Path, old_text: str, new_text: str) -> str:
        lines = list(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{path.name}",
                tofile=f"b/{path.name}",
                n=2,
            )
        )
        diff = "".join(lines).strip()
        if len(diff) > 3000:
            diff = diff[:3000] + "\n... [diff truncated]"
        return diff or "(no textual changes)"

    @staticmethod
    def _backup_existing(path: Path) -> Path | None:
        if not path.exists():
            return None
        backup = path.with_name(f"{path.name}.bak")
        if backup.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = path.with_name(f"{path.name}.{stamp}.bak")
        shutil.copy2(path, backup)
        return backup

    def execute(self, action: str, value=None) -> str:
        if action == "status":
            if self.pending is None:
                return "No file edit is currently staged."
            return f"Staged file operation: {self.pending.summary}\n\n{self.pending.diff_text}\n\nUse `/file apply` or `/file cancel`."

        if action == "cancel":
            if self.pending is None:
                return "There is no staged file edit to cancel."
            summary = self.pending.summary
            self.pending = None
            return f"Cancelled staged operation: {summary}"

        if action == "apply":
            return self._apply_pending()

        if action in {"stage_create", "direct_create"}:
            raw_path, content = value
            return self._handle_create(str(raw_path), str(content), direct=(action == "direct_create"))

        if action in {"stage_append", "direct_append"}:
            raw_path, content = value
            return self._handle_append(str(raw_path), str(content), direct=(action == "direct_append"))

        if action in {"stage_replace", "direct_replace"}:
            raw_path, old_text, new_text = value
            return self._handle_replace(
                str(raw_path),
                str(old_text),
                str(new_text),
                direct=(action == "direct_replace"),
            )

        if action == "stage_organize":
            return self._stage_organize(str(value or ""))

        raise ValueError("Unsupported file editor action.")

    def _handle_create(self, raw_path: str, content: str, direct: bool) -> str:
        if len(content) > MAX_EDIT_CHARS:
            raise ValueError(f"File content must be {MAX_EDIT_CHARS} characters or fewer.")
        resolved = self._resolve_target(raw_path, must_exist=False)
        if resolved.exists():
            raise ValueError(f"'{resolved}' already exists. Use `/file append` or `/file replace` instead.")
        diff = self._unified_diff(resolved, "", content)
        op = PendingFileOperation(
            kind="write",
            summary=f"Create {resolved}",
            diff_text=diff,
            target_path=resolved,
            new_content=content,
            create_parent=True,
        )
        if direct:
            return self._execute_operation(op)
        self.pending = op
        return f"Staged new file {resolved}:\n\n{diff}\n\nReply with `/file apply` to write it or `/file cancel` to discard."

    def _handle_append(self, raw_path: str, addition: str, direct: bool) -> str:
        if not addition:
            raise ValueError("Specify text to append.")
        resolved = self._resolve_target(raw_path, must_exist=True)
        existing = resolved.read_text(encoding="utf-8-sig")
        separator = "" if (not existing or existing.endswith("\n")) else "\n"
        updated = existing + separator + addition
        if len(updated) > MAX_EDIT_CHARS:
            raise ValueError(f"Resulting file exceeds {MAX_EDIT_CHARS} characters.")
        diff = self._unified_diff(resolved, existing, updated)
        op = PendingFileOperation(
            kind="write",
            summary=f"Append to {resolved}",
            diff_text=diff,
            target_path=resolved,
            new_content=updated,
        )
        if direct:
            return self._execute_operation(op)
        self.pending = op
        return f"Staged append to {resolved}:\n\n{diff}\n\nReply with `/file apply` to save (with .bak backup) or `/file cancel`."

    def _handle_replace(self, raw_path: str, old_text: str, new_text: str, direct: bool) -> str:
        if not old_text:
            raise ValueError("Specify the existing text to replace.")
        resolved = self._resolve_target(raw_path, must_exist=True)
        existing = resolved.read_text(encoding="utf-8-sig")
        occurrences = existing.count(old_text)
        if occurrences == 0:
            raise ValueError(f"I couldn't find the target text in {resolved.name}.")
        if occurrences > 1:
            raise ValueError(
                f"Found {occurrences} occurrences in {resolved.name}; provide a more specific snippet so only one match is replaced."
            )
        updated = existing.replace(old_text, new_text, 1)
        if len(updated) > MAX_EDIT_CHARS:
            raise ValueError(f"Resulting file exceeds {MAX_EDIT_CHARS} characters.")
        diff = self._unified_diff(resolved, existing, updated)
        op = PendingFileOperation(
            kind="write",
            summary=f"Replace text in {resolved}",
            diff_text=diff,
            target_path=resolved,
            new_content=updated,
        )
        if direct:
            return self._execute_operation(op)
        self.pending = op
        return f"Staged edit for {resolved}:\n\n{diff}\n\nReply with `/file apply` to save (with .bak backup) or `/file cancel`."

    def _stage_organize(self, folder_name: str) -> str:
        home = Path.home()
        named = {
            "downloads": home / "Downloads",
            "desktop": home / "Desktop",
            "documents": home / "Documents",
        }
        key = folder_name.strip().lower()
        target = named.get(key)
        if target is None:
            candidate = Path(folder_name.strip().strip('"')).expanduser()
            if not candidate.is_absolute():
                raise ValueError("Specify `downloads`, `desktop`, `documents`, or a full folder path inside approved roots.")
            target = candidate
        resolved = target.resolve()
        if not resolved.is_dir():
            raise ValueError(f"Folder '{resolved}' does not exist.")
        if not any(FileSearchSkill._contains(root, resolved) for root in self.allowed_roots):
            raise ValueError("I can organize only folders inside NOVA's approved roots.")

        moves: list[tuple[Path, Path]] = []
        preview_lines: list[str] = []
        for entry in sorted(resolved.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or entry.is_symlink() or entry.name.startswith("."):
                continue
            ext = entry.suffix.lower()
            category = next(
                (cat for cat, exts in CATEGORY_EXTENSIONS.items() if ext in exts),
                None,
            )
            if category is None:
                continue
            dest = resolved / category / entry.name
            if dest.exists():
                continue
            moves.append((entry, dest))
            preview_lines.append(f"- {entry.name} -> {category}/{entry.name}")
            if len(moves) >= 100:
                break

        if not moves:
            return f"No unorganized files needed moving in {resolved}."

        diff_text = "\n".join(preview_lines[:30])
        if len(preview_lines) > 30:
            diff_text += f"\n... and {len(preview_lines) - 30} more file(s)"
        self.pending = PendingFileOperation(
            kind="organize",
            summary=f"Organize {len(moves)} file(s) in {resolved}",
            diff_text=diff_text,
            target_path=resolved,
            moves=moves,
        )
        return (
            f"Staged organization of {len(moves)} file(s) in {resolved}:\n\n"
            f"{diff_text}\n\nReply with `/file apply` to move them or `/file cancel` to abort."
        )

    def _apply_pending(self) -> str:
        if self.pending is None:
            return "No file edit is currently staged."
        op = self.pending
        self.pending = None
        return self._execute_operation(op)

    def _execute_operation(self, op: PendingFileOperation) -> str:
        if op.kind == "write":
            if op.create_parent:
                op.target_path.parent.mkdir(parents=True, exist_ok=True)
            backup = self._backup_existing(op.target_path)
            op.target_path.write_text(op.new_content, encoding="utf-8")
            backup_note = f" (backup saved as {backup.name})" if backup else ""
            return f"Applied: {op.summary}{backup_note}."

        if op.kind == "organize":
            moved = 0
            for src, dest in op.moves:
                if not src.exists() or dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dest)
                moved += 1
            return f"Organized {moved} file(s) in {op.target_path}."

        raise ValueError("Unknown pending file operation.")
