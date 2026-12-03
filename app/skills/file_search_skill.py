"""Bounded filename search and privacy-safe document/code/PDF reading in approved folders."""

import os
from pathlib import Path
import re
import stat

from app.utils.doc_extract import extract_docx_text, extract_pdf_text
from app.utils.paths import get_app_root


_LANGUAGE_ALIASES = {
    "pdf": ".pdf",
    "docx": ".docx",
    "doc": ".docx",
    "word": ".docx",
    "txt": ".txt",
    "text": ".txt",
    "csv": ".csv",
    "xlsx": ".xlsx",
    "xls": ".xlsx",
    "excel": ".xlsx",
    "spreadsheet": ".xlsx",
    "pptx": ".pptx",
    "ppt": ".pptx",
    "powerpoint": ".pptx",
    "presentation": ".pptx",
    "slides": ".pptx",
    "md": ".md",
    "markdown": ".md",
    "python": ".py",
    "javascript": ".js",
    "typescript": ".ts",
    "react": ".jsx",
    "jsx": ".jsx",
    "tsx": ".tsx",
    "html": ".html",
    "css": ".css",
    "json": ".json",
    "yaml": ".yaml",
    "powershell": ".ps1",
}

_VIDEO_HINT_TOKENS = {
    "video",
    "videos",
    "movie",
    "movies",
    "clip",
    "clips",
    "film",
    "films",
    "mp4",
    "mkv",
    "webm",
    "mov",
    "avi",
    "wmv",
    "m4v",
}

_FILLER_TOKENS = {
    "the",
    "a",
    "an",
    "my",
    "on",
    "in",
    "from",
    "of",
    "for",
    "please",
    "named",
    "called",
    "file",
    "files",
    "code",
    "source",
    "script",
    "document",
    "doc",
    "spreadsheet",
    "presentation",
    "slides",
    "video",
    "videos",
    "movie",
    "movies",
    "clip",
    "clips",
    "film",
    "films",
    "laptop",
    "pc",
    "computer",
}

_CODE_FENCE_LANG = {
    ".py": "python",
    ".pyw": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "jsx",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".html": "html",
    ".css": "css",
    ".scss": "scss",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".sql": "sql",
    ".sh": "bash",
    ".ps1": "powershell",
    ".bat": "bat",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
}


class FileSearchSkill:
    """Search filenames/paths in approved folders and safely open or read local files."""

    max_results = 12
    max_directories = 8_000
    max_files = 120_000
    video_extensions = {
        ".mp4", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".m4v",
        ".flv", ".mpeg", ".mpg", ".3gp", ".ts",
    }
    openable_extensions = {
        ".csv", ".gif", ".jpeg", ".jpg", ".md", ".pdf", ".png", ".pptx", ".ppt", ".rtf",
        ".txt", ".webp", ".svg", ".bmp", ".ico", ".tif", ".tiff",
        ".docx", ".doc", ".xlsx", ".xls", ".odt", ".ods", ".odp", ".epub",
        ".py", ".pyw", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
        ".html", ".css", ".scss", ".json", ".yaml", ".yml", ".toml", ".xml", ".sql",
        ".log", ".ini", ".cfg", ".conf", ".rst", ".sh", ".java", ".c", ".cpp",
        ".h", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".vue", ".svelte", ".ipynb",
        ".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a",
        ".zip", ".7z", ".rar", ".tar", ".gz",
        ".mp4", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".m4v",
        ".flv", ".mpeg", ".mpg", ".3gp", ".ts",
    }
    readable_extensions = {
        ".csv", ".md", ".txt", ".rst", ".log", ".ini", ".cfg",
        ".pdf", ".docx",
        ".py", ".pyw", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
        ".html", ".css", ".scss", ".json", ".yaml", ".yml", ".toml",
        ".xml", ".sql", ".sh", ".ps1", ".bat", ".java", ".c", ".cpp",
        ".h", ".hpp", ".cs", ".go", ".rs", ".rb", ".php",
    }
    blocked_secret_names = {
        ".env",
        ".env.local",
        "secrets.json",
        "secret.json",
        "credentials.json",
        "client_secret.json",
        "id_rsa",
        "id_ed25519",
        ".npmrc",
        ".pypirc",
    }
    max_read_characters = 12_000
    excluded_directories = {
        "$recycle.bin",
        "$windows.~bt",
        "appdata",
        "app_browser_profile",
        "cache",
        "cacheclip",
        "msocache",
        "node_modules",
        "perflogs",
        "program files",
        "program files (x86)",
        "programdata",
        "recovery",
        "system volume information",
        "temp",
        "tmp",
        "venv",
        "webview2_profile",
        "windows",
        ".git",
        ".venv",
        "__pycache__",
        "dist",
        "build",
    }

    @staticmethod
    def _detect_drive_roots() -> list[Path]:
        if os.name != "nt":
            return []
        import string

        drives: list[Path] = []
        # Prioritize non-C data partitions first (D:\, E:\, ...), then C:\
        for letter in [ch for ch in string.ascii_uppercase if ch != "C"] + ["C"]:
            root = Path(f"{letter}:\\")
            if root.is_dir():
                drives.append(root)
        return drives

    def __init__(self, search_roots: list[str | Path] | None = None):
        if search_roots is None:
            project_root = get_app_root()
            home = Path.home()
            search_roots = [
                home / "Desktop",
                home / "Downloads",
                home / "Documents",
                home / "Pictures",
                home / "Music",
                home / "Videos",
                home / "OneDrive" / "Desktop",
                home / "OneDrive" / "Downloads",
                home / "OneDrive" / "Documents",
                home / "OneDrive" / "Pictures",
                home / "OneDrive" / "Videos",
                project_root,
                home / "Projects",
                home,
                *self._detect_drive_roots(),
            ]
        self.search_roots = self._existing_roots(search_roots)
        self._last_matches: list[Path] = []
        self._last_action: str = "open"

    @classmethod
    def _is_blocked_secret(cls, path: Path) -> bool:
        lower = path.name.casefold()
        if lower in cls.blocked_secret_names or lower.startswith(".env"):
            return True
        if any(tag in lower for tag in ("secret", "credential", "private_key", "service_account")):
            return True
        if lower.startswith(".") and lower not in {".gitignore", ".editorconfig"}:
            return True
        return False

    def execute(self, query: str, action: str = "search") -> str:
        """Search filenames/paths or safely open/read approved local files."""
        if action == "open_path":
            return self._open_path(query)
        if action == "read_path":
            return self._read_path(query)
        if action in {"open_index", "read_index"}:
            return self._select_last_match(query, "open" if action == "open_index" else "read")
        if action not in {"search", "open", "read", "open_if_found", "read_if_found", "play_local", "play_if_found"}:
            raise ValueError("Unsupported file action.")
        if not isinstance(query, str):
            raise ValueError("Tell me part of the filename to search for.")
        query = query.strip()
        if len(query) < 2 or len(query) > 80 or "\x00" in query:
            if action.endswith("_if_found"):
                return ""
            raise ValueError("Use a filename search term between 2 and 80 characters.")
        if not self.search_roots:
            if action.endswith("_if_found"):
                return ""
            return "I couldn't find any approved folders to search."

        matches, limited, results_truncated = self._find_matches(
            query,
            only_readable=action in {"read", "read_if_found"},
            only_video=action in {"play_local", "play_if_found"},
            only_openable=action in {"open", "open_if_found"},
        )
        if action.endswith("_if_found") and not matches and not limited:
            return ""
        if action in {"play_local", "play_if_found"}:
            return self._play_unique_video(query, matches, limited, results_truncated)
        if action in {"open", "open_if_found"}:
            return self._open_unique_match(query, matches, limited, results_truncated)
        if action in {"read", "read_if_found"}:
            return self._read_unique_match(query, matches, limited, results_truncated)

        if not matches:
            suffix = " The scan limit was reached; try a more specific name." if limited else ""
            return f"I couldn't find a filename containing '{query}'.{suffix}"

        lines = [f"Found {len(matches)} filename match(es) for '{query}':"]
        lines.extend(f"- {path}" for path in matches)
        if limited or results_truncated:
            lines.append("Search results may be incomplete; try a more specific name.")
        return "\n".join(lines)

    @staticmethod
    def _build_tokens(query: str) -> list[str]:
        raw_tokens = [tok for tok in re.split(r"[\s_\-/\\()\[\]{},]+", query.casefold()) if tok]
        significant = [tok for tok in raw_tokens if tok not in _FILLER_TOKENS]
        tokens = significant or raw_tokens
        mapped: list[str] = []
        for tok in tokens:
            alias = _LANGUAGE_ALIASES.get(tok)
            if alias and alias not in mapped:
                mapped.append(alias)
            elif tok not in mapped:
                mapped.append(tok)
        return mapped

    def _find_matches(
        self,
        query: str,
        only_readable: bool = False,
        only_video: bool = False,
        only_openable: bool = False,
    ) -> tuple[list[Path], bool, bool]:
        term = query.casefold()
        compact_term = re.sub(r"[^a-z0-9.]+", "", term)
        cleaned_stem = re.sub(
            r"\.(?:pdf|docx?|xlsx?|pptx?|txt|csv|md|py|js|jsx|ts|tsx|html|css|json|yaml|yml|mp4|mkv|webm|mov|avi)$",
            "",
            term,
            flags=re.IGNORECASE,
        ).strip()
        compact_query_stem = re.sub(r"[^a-z0-9]+", "", cleaned_stem)
        tokens = self._build_tokens(query)
        stem_exact_matches: list[Path] = []
        exact_matches: list[Path] = []
        filename_token_matches: list[Path] = []
        fallback_matches: list[Path] = []
        limited = False
        results_truncated = False
        completed_roots: list[Path] = []
        seen_paths: set[str] = set()

        for root in self.search_roots:
            root_completed = True
            directories_seen = 0
            files_seen = 0
            root_limited = False

            for current, directories, filenames in os.walk(
                root, topdown=True, onerror=lambda _error: None, followlinks=False
            ):
                current_path = Path(current)
                if any(
                    previous != current_path and self._contains(previous, current_path)
                    for previous in completed_roots
                ):
                    directories[:] = []
                    continue
                directories_seen += 1
                directories[:] = [
                    name
                    for name in directories
                    if name.casefold() not in self.excluded_directories
                    and not name.startswith(".")
                    and not self._is_reparse_point(current_path / name)
                ]

                for filename in filenames:
                    files_seen += 1
                    if files_seen > self.max_files:
                        root_limited = True
                        break
                    file_lower = filename.casefold()
                    if (
                        filename.startswith(".")
                        or filename.startswith("~$")
                        or file_lower.endswith((".bak", ".tmp"))
                        or (file_lower.endswith(".lnk") and (only_openable or only_readable))
                    ):
                        continue
                    candidate = current_path / filename
                    if only_readable and (
                        candidate.suffix.casefold() not in self.readable_extensions
                        or self._is_blocked_secret(candidate)
                    ):
                        continue
                    if only_video and candidate.suffix.casefold() not in self.video_extensions:
                        continue

                    stem_lower = candidate.stem.casefold()
                    compact_stem = re.sub(r"[^a-z0-9]+", "", stem_lower)
                    stem_exact_hit = (
                        file_lower == term
                        or (bool(cleaned_stem) and stem_lower == cleaned_stem)
                        or (bool(compact_query_stem) and compact_stem == compact_query_stem)
                    ) and (not only_openable or candidate.suffix.casefold() in self.openable_extensions)
                    exact_hit = stem_exact_hit or term in file_lower
                    filename_hit = False
                    fallback_hit = False
                    if not exact_hit and tokens:
                        norm_file = re.sub(r"[\s._\-\\/()\[\]{},]+", " ", file_lower)
                        compact_file = re.sub(r"[^a-z0-9.]+", "", file_lower)
                        if (compact_term and compact_term in compact_file) or all(
                            tok in norm_file or tok in compact_file for tok in tokens
                        ):
                            filename_hit = True
                        else:
                            try:
                                rel_text = os.path.relpath(candidate, root)
                            except ValueError:
                                rel_text = str(candidate)
                            norm_rel = re.sub(r"[\s._\-\\/()\[\]{},]+", " ", rel_text.casefold())
                            compact_rel = re.sub(r"[^a-z0-9.]+", "", rel_text.casefold())
                            if compact_term and compact_term in compact_rel:
                                fallback_hit = True
                            else:
                                fallback_hit = all(
                                    tok in norm_rel or tok in compact_rel for tok in tokens
                                )

                    if not exact_hit and not filename_hit and not fallback_hit:
                        continue
                    if candidate.is_symlink():
                        continue
                    candidate_key = os.path.normcase(str(candidate))
                    if candidate_key in seen_paths:
                        continue
                    seen_paths.add(candidate_key)

                    if stem_exact_hit:
                        if len(stem_exact_matches) >= self.max_results:
                            results_truncated = True
                        else:
                            stem_exact_matches.append(candidate)
                    elif exact_hit:
                        if len(exact_matches) < self.max_results:
                            exact_matches.append(candidate)
                        else:
                            results_truncated = True
                    elif filename_hit:
                        if len(filename_token_matches) < self.max_results:
                            filename_token_matches.append(candidate)
                        else:
                            results_truncated = True
                    else:
                        if len(fallback_matches) < self.max_results:
                            fallback_matches.append(candidate)
                        else:
                            results_truncated = True

                if root_limited or directories_seen >= self.max_directories:
                    root_limited = True
                    root_completed = False
                    break
            if root_limited:
                limited = True
            if root_completed:
                completed_roots.append(root)

        tiers = [stem_exact_matches, exact_matches, filename_token_matches, fallback_matches]
        if only_openable:
            openable_tiers = [
                [m for m in tier if m.suffix.casefold() in self.openable_extensions]
                for tier in tiers
            ]
            matches = next((tier for tier in openable_tiers if tier), [])
            if not matches:
                matches = next((tier for tier in tiers if tier), [])
        else:
            matches = next((tier for tier in tiers if tier), [])

        if (only_openable or only_video) and len(matches) > 1:
            raw_words = {tok for tok in re.split(r"[\s._\-\\/()\[\]{},]+", term) if tok}
            if raw_words & _VIDEO_HINT_TOKENS:
                video_only = [m for m in matches if m.suffix.casefold() in self.video_extensions]
                if video_only:
                    matches = video_only
        return matches, limited, results_truncated

    def _select_last_match(self, raw_index: str, mode: str) -> str:
        if not self._last_matches:
            return "There isn't a recent file list to pick from. Say the filename you want to open or read."
        try:
            idx = int(str(raw_index).strip())
        except ValueError:
            return f"Say a number from 1 to {len(self._last_matches)}, or tell me the filename."
        if not 1 <= idx <= len(self._last_matches):
            return f"Pick a number between 1 and {len(self._last_matches)}, or tell me the filename."
        chosen = self._last_matches[idx - 1]
        self._last_matches = []
        return self._read_path(str(chosen)) if mode == "read" else self._open_path(str(chosen))

    def _open_unique_match(
        self,
        query: str,
        matches: list[Path],
        limited: bool,
        results_truncated: bool,
    ) -> str:
        if not matches:
            self._last_matches = []
            suffix = " The scan limit was reached; use a more specific name." if limited else ""
            return f"I couldn't find a filename containing '{query}'.{suffix}"
        if limited or results_truncated:
            self._last_matches = []
            return "The search hit its limit; narrow the filename before I open anything."
        if len(matches) != 1:
            self._last_matches = list(matches)
            self._last_action = "open"
            lines = ['I found several matches. Say "open 1" (or tap a file) or narrow the filename:']
            lines.extend(f"{idx}. {path}" for idx, path in enumerate(matches, start=1))
            return "\n".join(lines)

        self._last_matches = []
        match = matches[0]
        if match.suffix.casefold() not in self.openable_extensions:
            return (
                f"I found {match}, but opening this file type is not enabled. "
                "I can open common documents, text files, spreadsheets, and images."
            )
        if not any(self._contains(root, match.resolve()) for root in self.search_roots):
            return "I can't open files outside the approved search folders."

        opener = getattr(os, "startfile", None)
        if opener is None:
            return "Opening files is only supported on Windows."
        try:
            opener(str(match))
        except OSError as error:
            return f"I couldn't open that file: {error}"
        return f"Opened {match}."

    def _play_unique_video(
        self,
        query: str,
        matches: list[Path],
        limited: bool,
        results_truncated: bool,
    ) -> str:
        if not matches:
            suffix = " The scan limit was reached; use a more specific name." if limited else ""
            return f"I couldn't find a local video matching '{query}'.{suffix}"
        outcome = self._open_unique_match(query, matches, limited, results_truncated)
        if outcome.startswith("Opened "):
            return "Playing " + outcome[len("Opened "):]
        return outcome

    def _open_path(self, raw_path: str) -> str:
        """Open an explicitly pasted path only when it resolves inside approved roots."""
        if not isinstance(raw_path, str) or len(raw_path) > 32_767:
            return "That file path is invalid or too long."
        path = Path(raw_path.strip().strip('"'))
        if not path.is_absolute():
            return "Paste the full path shown in the match list."
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            return f"I couldn't find {path}."
        if not resolved.is_file():
            return f"{resolved} is not a file."
        if not any(self._contains(root, resolved) for root in self.search_roots):
            return "I can only open files inside the approved search folders."
        if resolved.suffix.casefold() not in self.openable_extensions:
            return (
                f"Opening {resolved.suffix or 'this'} file type is not enabled. "
                "I can open common documents, text files, spreadsheets, and images."
            )
        return self._launch_file(resolved)

    def _read_unique_match(
        self,
        query: str,
        matches: list[Path],
        limited: bool,
        results_truncated: bool,
    ) -> str:
        if not matches:
            self._last_matches = []
            suffix = " The scan limit was reached; use a more specific name." if limited else ""
            return f"I couldn't find a file matching '{query}'.{suffix}"
        if limited or results_truncated:
            self._last_matches = []
            return "The search hit its limit; narrow the filename before I read anything."
        if len(matches) != 1:
            self._last_matches = list(matches)
            self._last_action = "read"
            lines = ['I found several matches. Say "read 1" (or tap a file) or narrow the filename:']
            lines.extend(f"{idx}. {path}" for idx, path in enumerate(matches, start=1))
            return "\n".join(lines)
        self._last_matches = []
        return self._read_path(str(matches[0]))

    def _read_pdf(self, resolved: Path) -> str:
        content, truncated, error = extract_pdf_text(resolved, max_chars=self.max_read_characters)
        if error:
            return error
        trunc_note = "\n\n[PDF content truncated at 12,000 characters.]" if truncated else ""
        return f"Contents of {resolved}:\n\n{content}{trunc_note}"

    def _read_docx(self, resolved: Path) -> str:
        content, truncated, error = extract_docx_text(resolved, max_chars=self.max_read_characters)
        if error:
            return error
        trunc_note = "\n\n[Document content truncated at 12,000 characters.]" if truncated else ""
        return f"Contents of {resolved}:\n\n{content}{trunc_note}"

    def _read_path(self, raw_path: str) -> str:
        if not isinstance(raw_path, str) or len(raw_path) > 32_767:
            return "That file path is invalid or too long."
        path = Path(raw_path.strip().strip('"'))
        if not path.is_absolute():
            return "Provide a full path from an approved folder."
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            return f"I couldn't find {path}."
        if not resolved.is_file():
            return f"{resolved} is not a file."
        if not any(self._contains(root, resolved) for root in self.search_roots):
            return "I can only read files inside the approved search folders."
        if self._is_blocked_secret(resolved):
            return "For privacy, I don't read secret, credential, or environment files."
        suffix_lower = resolved.suffix.casefold()
        if suffix_lower not in self.readable_extensions:
            return "For privacy, I can read only text, documentation, PDF, Word, CSV, and source code files."
        if suffix_lower == ".pdf":
            return self._read_pdf(resolved)
        if suffix_lower == ".docx":
            return self._read_docx(resolved)
        try:
            with resolved.open("r", encoding="utf-8-sig") as file:
                content = file.read(self.max_read_characters + 1)
        except (OSError, UnicodeError) as error:
            return f"I couldn't read that file as UTF-8 text: {error}"
        truncated = len(content) > self.max_read_characters
        if truncated:
            content = content[: self.max_read_characters]
        trunc_note = "\n\n[File content truncated at 12,000 characters.]" if truncated else ""
        lang = _CODE_FENCE_LANG.get(suffix_lower)
        if lang and "```" not in content:
            return f"Contents of {resolved}:\n\n```{lang}\n{content}\n```{trunc_note}"
        return f"Contents of {resolved}:\n\n{content}{trunc_note}"

    @staticmethod
    def _launch_file(path: Path) -> str:
        opener = getattr(os, "startfile", None)
        if opener is None:
            return "Opening files is only supported on Windows."
        try:
            opener(str(path))
        except OSError as error:
            return f"I couldn't open that file: {error}"
        return f"Opened {path}."

    @staticmethod
    def _existing_roots(roots: list[str | Path]) -> list[Path]:
        existing = []
        seen = set()
        for root in roots:
            try:
                path = Path(root).expanduser().resolve()
                key = os.path.normcase(str(path))
                if path.is_dir() and key not in seen:
                    seen.add(key)
                    existing.append(path)
            except OSError:
                continue
        return existing

    @staticmethod
    def _contains(parent: Path, child: Path) -> bool:
        try:
            return os.path.commonpath(
                [os.path.normcase(str(parent)), os.path.normcase(str(child))]
            ) == os.path.normcase(str(parent))
        except ValueError:
            return False

    @staticmethod
    def _is_reparse_point(path: Path) -> bool:
        try:
            file_stat = path.lstat()
        except OSError:
            return False
        attributes = getattr(file_stat, "st_file_attributes", 0)
        flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return path.is_symlink() or bool(attributes & flag)
