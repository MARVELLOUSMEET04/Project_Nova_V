import os
import re
import shutil
import subprocess
from urllib.error import URLError
from urllib.parse import quote_plus, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import webbrowser
from pathlib import Path

from app.utils.paths import get_app_root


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
        self.allowed_folders = {"project": self.project_root}

    def open_app(self, name: str) -> str:
        """Launch one application by its approved alias, without a shell."""
        alias = self._normalize(name)
        if alias not in self.allowed_apps:
            raise ValueError(f"'{name}' is not an approved app.")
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

    def open_folder(self, name: str) -> str:
        """Open one approved folder in Windows File Explorer."""
        alias = self._normalize(name)
        folder = self.allowed_folders.get(alias)
        if folder is None:
            raise ValueError(f"'{name}' is not an approved folder.")

        subprocess.Popen(["explorer.exe", str(folder)], shell=False)
        return f"Opened the {alias} folder."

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
