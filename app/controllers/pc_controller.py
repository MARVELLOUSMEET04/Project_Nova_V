import json
import os
import re
import shutil
import string
import subprocess
from urllib.error import URLError
from urllib.parse import quote_plus, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import webbrowser
from pathlib import Path

from app.utils.paths import get_app_root
from app.utils.windows_app import silent_subprocess_kwargs


class PcController:
    """Perform a small set of allowlisted, non-destructive Windows actions."""

    def __init__(
        self,
        project_root: str | Path | None = None,
        vscode_executable: str | Path | None = None,
        workspace_roots: list[str | Path] | None = None,
    ):
        self.project_root = Path(project_root or get_app_root()).resolve()
        self.vscode_executable = Path(vscode_executable) if vscode_executable else None
        if workspace_roots is None:
            home = Path.home()
            candidates = [
                self.project_root,
                self.project_root.parent,
                home / "Documents",
                home / "Desktop",
                home / "Downloads",
                home / "Projects",
                home / "OneDrive" / "Documents",
                home / "OneDrive" / "Desktop",
            ]
        else:
            candidates = workspace_roots
        self.workspace_roots = self._resolve_existing_dirs(candidates)
        self.allowed_apps = {
            "calculator": ["calc.exe"],
            "notepad": ["notepad.exe"],
            "file explorer": ["explorer.exe"],
            "paint": ["mspaint.exe"],
            "task manager": ["taskmgr.exe"],
            "cmd": ["cmd.exe"],
            "command prompt": ["cmd.exe"],
            "powershell": ["powershell.exe"],
            "settings": ["explorer.exe", "ms-settings:"],
            "camera": ["explorer.exe", "microsoft.windows.camera:"],
            "clock": ["explorer.exe", "ms-clock:"],
            "vscode": None,
            "browser": None,
            "chrome": None,
            "edge": None,
            "firefox": None,
            "brave": None,
            "terminal": None,
        }
        home = Path.home()
        self.allowed_folders: dict[str, Path] = {"project": self.project_root}
        folder_candidates = {
            "home": home,
            "user": home,
            "desktop": home / "Desktop",
            "downloads": home / "Downloads",
            "documents": home / "Documents",
            "pictures": home / "Pictures",
            "music": home / "Music",
            "videos": home / "Videos",
        }
        for key, path_obj in folder_candidates.items():
            if path_obj.is_dir():
                self.allowed_folders[key] = path_obj
        for drive in self._detect_local_drives():
            letter = drive.rstrip(":\\/").lower()
            drive_path = Path(drive)
            self.allowed_folders[letter] = drive_path
            self.allowed_folders[f"{letter} drive"] = drive_path
            self.allowed_folders[f"{letter}:"] = drive_path
        self._start_apps_cache: dict[str, str] | None = None

    @staticmethod
    def _detect_local_drives() -> list[str]:
        if os.name != "nt":
            return []
        drives: list[str] = []
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.isdir(root):
                drives.append(root)
        return drives

    @staticmethod
    def _is_safe_app_query(name: str) -> bool:
        cleaned = " ".join(str(name or "").strip().split())
        if not cleaned or len(cleaned) < 2 or len(cleaned) > 64:
            return False
        # Block shell flags/switches or command-injection characters (e.g. "powershell -Command ...")
        if re.search(r"(?:^|\s)[-–/]|[\r\n\x00;|&><$`\"'()]", cleaned):
            return False
        return bool(re.fullmatch(r"[A-Za-z0-9 ._+&:]+", cleaned))

    @staticmethod
    def _find_start_menu_shortcut(alias: str) -> Path | None:
        if os.name != "nt":
            return None
        roots = [
            Path(os.getenv("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.getenv("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path.home() / "Desktop",
        ]
        target = " ".join(alias.lower().split())
        compact = re.sub(r"[^a-z0-9]+", "", target)
        tokens = [t for t in re.split(r"\s+", target) if t]
        exact_match: Path | None = None
        token_match: Path | None = None
        for root in roots:
            try:
                if not str(root) or not root.is_dir():
                    continue
                for item in root.rglob("*.lnk"):
                    stem = " ".join(item.stem.lower().split())
                    if "uninstall" in stem:
                        continue
                    stem_compact = re.sub(r"[^a-z0-9]+", "", stem)
                    if stem == target or (compact and stem_compact == compact):
                        exact_match = item
                        break
                    if token_match is None and tokens and all(tok in stem for tok in tokens):
                        token_match = item
                if exact_match is not None:
                    break
            except OSError:
                continue
        return exact_match or token_match

    def _get_start_apps(self) -> dict[str, str]:
        if self._start_apps_cache is not None:
            return self._start_apps_cache
        if os.name != "nt":
            self._start_apps_cache = {}
            return self._start_apps_cache
        mapping: dict[str, str] = {}
        try:
            completed = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=6,
                check=False,
                **silent_subprocess_kwargs(),
            )
            raw = (completed.stdout or "").strip()
            if raw:
                parsed = json.loads(raw)
                rows = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
                for row in rows:
                    if isinstance(row, dict) and row.get("Name") and row.get("AppID"):
                        mapping[" ".join(str(row["Name"]).lower().split())] = str(row["AppID"])
        except Exception:
            pass
        self._start_apps_cache = mapping
        return mapping

    def _find_start_app_id(self, alias: str) -> tuple[str, str] | None:
        apps = self._get_start_apps()
        if not apps:
            return None
        target = " ".join(alias.lower().split())
        compact = re.sub(r"[^a-z0-9]+", "", target)
        tokens = [t for t in re.split(r"\s+", target) if t]
        if target in apps:
            return target, apps[target]
        partial: tuple[str, str] | None = None
        for app_name, app_id in apps.items():
            if "uninstall" in app_name:
                continue
            if compact and re.sub(r"[^a-z0-9]+", "", app_name) == compact:
                return app_name, app_id
            if partial is None and tokens and all(tok in app_name for tok in tokens):
                partial = (app_name, app_id)
        return partial

    def can_launch_app(self, name: str) -> bool:
        """Return True if target is either a static allowlisted app or a safe Windows app name."""
        if not self._is_safe_app_query(name):
            return False
        alias = self._normalize(name)
        if alias in self.allowed_apps:
            return True
        if self._find_start_menu_shortcut(alias) is not None:
            return True
        if self._find_start_app_id(alias) is not None:
            return True
        exe_candidate = shutil.which(alias) or shutil.which(f"{alias}.exe")
        return bool(exe_candidate)

    def open_app(self, name: str) -> str:
        """Launch any allowlisted or installed Windows application safely without a shell."""
        if not self._is_safe_app_query(name):
            raise ValueError(f"'{name}' is not an approved app.")
        alias = self._normalize(name)
        if alias in self.allowed_apps:
            command = self.allowed_apps.get(alias)
            if command is None:
                if alias == "vscode":
                    command = [str(self._find_vscode())]
                elif alias == "terminal":
                    wt_exe = shutil.which("wt.exe")
                    command = [wt_exe] if wt_exe else ["cmd.exe"]
                elif alias in {"browser", "chrome", "edge", "firefox", "brave"}:
                    browser_exe = self._find_browser(None if alias == "browser" else alias)
                    if browser_exe is not None:
                        subprocess.Popen([str(browser_exe)], shell=False)
                        label = "browser" if alias == "browser" else browser_exe.stem
                        return f"Opened {label}."
                    if alias == "browser" and webbrowser.open("https://www.google.com", new=2):
                        return "Opened your default browser."
                    raise FileNotFoundError(f"Could not find {alias} installed on this PC.")
                else:
                    raise ValueError(f"'{name}' is not an approved app.")

            subprocess.Popen(command, shell=False)
            return f"Opened {alias}."

        shortcut = self._find_start_menu_shortcut(alias)
        if shortcut is not None:
            os.startfile(str(shortcut))
            return f"Opened {shortcut.stem}."

        app_match = self._find_start_app_id(alias)
        if app_match is not None:
            matched_name, app_id = app_match
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], shell=False)
            return f"Opened {matched_name}."

        exe_candidate = shutil.which(alias) or shutil.which(f"{alias}.exe")
        if exe_candidate:
            subprocess.Popen([str(exe_candidate)], shell=False)
            return f"Opened {alias}."

        raise ValueError(f"'{name}' is not an approved app.")

    def open_folder(self, name: str) -> str:
        """Open an approved folder, drive root, or local directory in Windows File Explorer."""
        alias = self._normalize(name)
        folder = self.allowed_folders.get(alias)
        if folder is None:
            raw_path = Path(str(name).strip().strip('"')).expanduser()
            if raw_path.is_dir():
                folder = raw_path.resolve()
                label = str(folder)
            else:
                raise ValueError(f"'{name}' is not an approved folder.")
        else:
            label = f"the {alias} folder"

        subprocess.Popen(["explorer.exe", str(folder)], shell=False)
        return f"Opened {label}."

    def open_project_in_vscode(self) -> str:
        """Open this fixed workspace folder in VS Code, if installed."""
        executable = self._find_vscode()
        subprocess.Popen(
            [str(executable), "--new-window", str(self.project_root)],
            shell=False,
        )
        return "Opened the NOVA project in VS Code."

    def is_in_workspace_roots(self, path: Path) -> bool:
        resolved = path.resolve()
        return any(
            resolved == root or resolved.is_relative_to(root)
            for root in self.workspace_roots
        )

    def open_folder_in_vscode(self, folder_path: str | Path) -> str:
        """Open any verified project directory inside approved workspace roots in VS Code."""
        resolved = Path(folder_path).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"Project folder '{folder_path}' does not exist.")
        if not self.is_in_workspace_roots(resolved):
            raise ValueError("I can open projects only inside approved workspace folders.")
        executable = self._find_vscode()
        subprocess.Popen(
            [str(executable), "--new-window", str(resolved)],
            shell=False,
        )
        return f"Opened '{resolved.name}' in VS Code ({resolved})."

    def open_directory(self, folder_path: str | Path) -> str:
        """Open a verified directory inside approved workspace roots in File Explorer."""
        resolved = Path(folder_path).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"Folder '{folder_path}' does not exist.")
        if not self.is_in_workspace_roots(resolved):
            raise ValueError("I can open folders only inside approved workspace folders.")
        subprocess.Popen(["explorer.exe", str(resolved)], shell=False)
        return f"Opened {resolved}."

    @staticmethod
    def _resolve_existing_dirs(roots: list[str | Path]) -> list[Path]:
        resolved_roots: list[Path] = []
        seen: set[str] = set()
        for root in roots:
            try:
                path = Path(root).expanduser().resolve()
                key = os.path.normcase(str(path))
                if path.is_dir() and key not in seen:
                    seen.add(key)
                    resolved_roots.append(path)
            except OSError:
                continue
        return resolved_roots

    @staticmethod
    def open_website(address: str) -> str:
        """Open one explicit HTTP(S) website in the user's normal browser."""
        if not isinstance(address, str):
            raise ValueError("Provide a website address such as example.com.")
        address = address.strip()
        if not address or len(address) > 2048 or any(character.isspace() for character in address):
            raise ValueError("Use a valid website address up to 2,048 characters.")
        if "://" not in address:
            address = "https://" + address

        try:
            parsed = urlsplit(address)
            port = parsed.port
        except ValueError:
            raise ValueError("That website address has an invalid port.") from None
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError("Only normal HTTP or HTTPS website addresses can be opened.")

        normalized = urlunsplit(
            (parsed.scheme.lower(), parsed.netloc, parsed.path, parsed.query, parsed.fragment)
        )
        if not webbrowser.open(normalized, new=2):
            raise RuntimeError("Windows couldn't find a default browser to open the website.")
        return f"Opened {normalized} in your browser."

    def play_youtube_video(self, query: str, page_fetcher=None) -> str:
        """Open a YouTube video (direct top match or search fallback) in the laptop browser."""
        cleaned = " ".join(str(query or "").split())
        if len(cleaned) < 2 or len(cleaned) > 200 or any(ord(c) < 32 for c in cleaned):
            raise ValueError("Provide a short video title or search query (2 to 200 characters).")

        search_url = f"https://www.youtube.com/results?search_query={quote_plus(cleaned)}"
        target_url = search_url

        fetcher = page_fetcher or self._fetch_youtube_search_html
        try:
            html = fetcher(search_url)
            if isinstance(html, str):
                match = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
                if match:
                    target_url = f"https://www.youtube.com/watch?v={match.group(1)}"
        except Exception:
            target_url = search_url

        if not webbrowser.open(target_url, new=2):
            raise RuntimeError("Windows couldn't find a default browser to play YouTube.")
        if "/watch?v=" in target_url:
            return f"Playing '{cleaned}' on YouTube on your laptop ({target_url})."
        return f"Opened YouTube search for '{cleaned}' on your laptop ({target_url})."

    @staticmethod
    def _fetch_youtube_search_html(url: str) -> str:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        try:
            with urlopen(req, timeout=3.0) as resp:
                return resp.read(400_000).decode("utf-8", errors="ignore")
        except (OSError, URLError):
            return ""

    def _find_vscode(self) -> Path:
        candidates = []
        if self.vscode_executable is not None:
            candidates.append(self.vscode_executable)
        found_on_path = shutil.which("Code.exe")
        if found_on_path:
            candidates.append(Path(found_on_path))
        local_app_data = os.getenv("LOCALAPPDATA")
        program_files = os.getenv("PROGRAMFILES")
        if local_app_data:
            candidates.append(
                Path(local_app_data) / "Programs" / "Microsoft VS Code" / "Code.exe"
            )
        if program_files:
            candidates.append(Path(program_files) / "Microsoft VS Code" / "Code.exe")

        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        raise FileNotFoundError(
            "VS Code was not found. Install it or set VSCODE_EXE in .env."
        )

    @staticmethod
    def _find_browser(preferred: str | None = None) -> Path | None:
        prog_files = os.getenv("PROGRAMFILES", r"C:\Program Files")
        prog_x86 = os.getenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app = os.getenv("LOCALAPPDATA", "")

        browser_paths = {
            "chrome": [
                Path(prog_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(prog_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe" if local_app else Path(),
            ],
            "edge": [
                Path(prog_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(prog_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ],
            "brave": [
                Path(prog_files) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe",
                Path(local_app) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe" if local_app else Path(),
            ],
            "firefox": [
                Path(prog_files) / "Mozilla Firefox" / "firefox.exe",
                Path(prog_x86) / "Mozilla Firefox" / "firefox.exe",
            ],
        }
        order = [preferred] if preferred in browser_paths else ["chrome", "edge", "brave", "firefox"]
        for key in order:
            exe_name = {"chrome": "chrome.exe", "edge": "msedge.exe", "brave": "brave.exe", "firefox": "firefox.exe"}[key]
            found = shutil.which(exe_name)
            if found:
                return Path(found).resolve()
            for candidate in browser_paths[key]:
                if str(candidate) and candidate.is_file():
                    return candidate.resolve()
        return None

    @staticmethod
    def _normalize(name: str) -> str:
        if not isinstance(name, str):
            raise ValueError("Choose an approved app or folder name.")
        return " ".join(name.strip().lower().split())
