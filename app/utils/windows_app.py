"""Windows desktop integration helpers: ICO generation, shortcuts, prefs, startup, and app window."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import time
import webbrowser


from app.utils.paths import get_app_root, get_asset_path


PROJECT_ROOT = get_app_root()
DEFAULT_ICON_PNG = get_asset_path("app", "api", "web", "icon-192.png")
DEFAULT_ICON_ICO = get_asset_path("assets", "nova.ico")
DEFAULT_PREFS_PATH = PROJECT_ROOT / "data" / "desktop_prefs.json"

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass
class DesktopPrefs:
    auto_start_web: bool = True
    lan_mode: bool = False
    auto_start_windows: bool = True
    auto_start_ollama: bool = True
    auto_start_hands_free: bool = True
    remember_local_token: bool = True
    auto_morning_briefing: bool = True
    briefing_hour: int = 8
    last_briefing_date: str = ""
    audio_input_device: int | None = None
    audio_input_name: str = ""


def load_desktop_prefs(prefs_path: Path | None = None) -> DesktopPrefs:
    path = prefs_path or DEFAULT_PREFS_PATH
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw_hour = raw.get("briefing_hour", 8)
            try:
                briefing_hour = max(0, min(23, int(raw_hour)))
            except (TypeError, ValueError):
                briefing_hour = 8
            raw_mic = raw.get("audio_input_device")
            try:
                audio_input_device = int(raw_mic) if raw_mic is not None and raw_mic != "" else None
            except (TypeError, ValueError):
                audio_input_device = None
            return DesktopPrefs(
                auto_start_web=bool(raw.get("auto_start_web", True)),
                lan_mode=bool(raw.get("lan_mode", False)),
                auto_start_windows=bool(raw.get("auto_start_windows", True)),
                auto_start_ollama=bool(raw.get("auto_start_ollama", True)),
                auto_start_hands_free=bool(raw.get("auto_start_hands_free", True)),
                remember_local_token=bool(raw.get("remember_local_token", True)),
                auto_morning_briefing=bool(raw.get("auto_morning_briefing", True)),
                briefing_hour=briefing_hour,
                last_briefing_date=str(raw.get("last_briefing_date", "") or "")[:10],
                audio_input_device=audio_input_device,
                audio_input_name=str(raw.get("audio_input_name", "") or "")[:120],
            )
    except (OSError, ValueError):
        pass
    return DesktopPrefs()


def save_desktop_prefs(prefs: DesktopPrefs, prefs_path: Path | None = None) -> Path:
    path = prefs_path or DEFAULT_PREFS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(prefs), indent=2) + "\n", encoding="utf-8")
    return path


def build_ico_from_png(png_path: Path, ico_path: Path) -> Path:
    """Wrap a PNG image in a single-image Windows ICO container without Pillow."""
    png_bytes = Path(png_path).read_bytes()
    if len(png_bytes) < 24 or png_bytes[:8] != _PNG_SIGNATURE:
        raise ValueError(f"Expected a valid PNG image at {png_path}")
    width, height = struct.unpack(">II", png_bytes[16:24])
    width_byte = 0 if width >= 256 else max(1, width)
    height_byte = 0 if height >= 256 else max(1, height)
    header = struct.pack(
        "<HHHBBBBHHII",
        0,
        1,
        1,
        width_byte,
        height_byte,
        0,
        0,
        1,
        32,
        len(png_bytes),
        22,
    )
    out_path = Path(ico_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header + png_bytes)
    return out_path


def find_pythonw_executable(project_root: Path | None = None) -> Path:
    root = Path(project_root or PROJECT_ROOT)
    candidates = [
        root / ".venv" / "Scripts" / "pythonw.exe",
        Path(sys.executable).with_name("pythonw.exe"),
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def _create_shortcut_com(
    shortcut_path: Path,
    target_exe: Path,
    arguments: str,
    working_dir: Path,
    icon_path: Path | None,
    description: str,
) -> Path:
    import win32com.client  # type: ignore[import-not-found]

    shell = win32com.client.Dispatch("WScript.Shell")
    if not shortcut_path.parent.exists():
        shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    shortcut = shell.CreateShortcut(str(shortcut_path))
    shortcut.TargetPath = str(target_exe)
    shortcut.Arguments = arguments
    shortcut.WorkingDirectory = str(working_dir)
    if icon_path is not None and Path(icon_path).is_file():
        shortcut.IconLocation = f"{icon_path},0"
    shortcut.Description = description
    shortcut.WindowStyle = 1
    shortcut.Save()
    return shortcut_path


def _resolve_special_folder(name: str, fallback: Path) -> Path:
    try:
        import win32com.client  # type: ignore[import-not-found]

        shell = win32com.client.Dispatch("WScript.Shell")
        folder = str(shell.SpecialFolders(name) or "").strip()
        if folder:
            return Path(folder)
    except Exception:
        pass
    return fallback


def resolve_startup_dir(startup_dir: Path | None = None) -> Path:
    if startup_dir is not None:
        return Path(startup_dir)
    appdata = os.getenv("APPDATA", str(Path.home()))
    fallback = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return _resolve_special_folder("Startup", fallback)


def resolve_launcher_command(project_root: Path | None = None, tray: bool = False) -> tuple[Path, str]:
    """Use compiled NOVA.exe when available, falling back to windowless pythonw.exe."""
    root = Path(project_root or PROJECT_ROOT).resolve()
    exe_candidates = [root / "dist" / "NOVA" / "NOVA.exe", root / "NOVA.exe"]
    if getattr(sys, "frozen", False):
        exe_candidates.insert(0, Path(sys.executable).resolve())
    for exe in exe_candidates:
        if exe.is_file():
            return exe, ("--tray" if tray else "")
    target_exe = find_pythonw_executable(root)
    launcher = root / "nova_app.pyw"
    args = f'"{launcher}"' + (" --tray" if tray else "")
    return target_exe, args


def set_windows_startup(
    enabled: bool,
    project_root: Path | None = None,
    startup_dir: Path | None = None,
) -> Path | None:
    """Create or remove the Windows login Startup shortcut for silent tray launch."""
    root = Path(project_root or PROJECT_ROOT).resolve()
    link_path = resolve_startup_dir(startup_dir) / "NOVA.lnk"
    if not enabled:
        if link_path.exists():
            link_path.unlink()
        return None

    target_exe, arguments = resolve_launcher_command(root, tray=True)
    ico_path = root / "assets" / "nova.ico"
    icon_arg = ico_path if ico_path.is_file() else (DEFAULT_ICON_ICO if DEFAULT_ICON_ICO.is_file() else None)
    return _create_shortcut_com(
        link_path,
        target_exe,
        arguments,
        root,
        icon_arg,
        "NOVA Background Assistant (Zero-Click Startup)",
    )


def is_windows_startup_enabled(startup_dir: Path | None = None) -> bool:
    try:
        return (resolve_startup_dir(startup_dir) / "NOVA.lnk").is_file()
    except OSError:
        return False


def install_nova_shortcuts(
    project_root: Path | None = None,
    desktop_dir: Path | None = None,
    start_menu_dir: Path | None = None,
    startup_dir: Path | None = None,
    icon_source: Path | None = None,
    install_startup: bool = True,
) -> dict[str, Path]:
    """Build nova.ico and create Desktop, Start Menu, and optional Startup shortcuts."""
    root = Path(project_root or PROJECT_ROOT).resolve()
    png_path = Path(icon_source) if icon_source else (root / "app" / "api" / "web" / "icon-192.png")
    if not png_path.is_file() and DEFAULT_ICON_PNG.is_file():
        png_path = DEFAULT_ICON_PNG
    ico_path = root / "assets" / "nova.ico"
    if png_path.is_file():
        build_ico_from_png(png_path, ico_path)

    target_exe, arguments = resolve_launcher_command(root, tray=False)

    resolved_desktop = desktop_dir or _resolve_special_folder("Desktop", Path.home() / "Desktop")
    resolved_programs = start_menu_dir or _resolve_special_folder(
        "Programs",
        Path(os.getenv("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    )

    desktop_link = resolved_desktop / "NOVA.lnk"
    start_menu_link = resolved_programs / "NOVA" / "NOVA.lnk"

    icon_arg = ico_path if ico_path.is_file() else None
    _create_shortcut_com(
        desktop_link,
        target_exe,
        arguments,
        root,
        icon_arg,
        "NOVA Personal Desktop Assistant",
    )
    _create_shortcut_com(
        start_menu_link,
        target_exe,
        arguments,
        root,
        icon_arg,
        "NOVA Personal Desktop Assistant",
    )

    result: dict[str, Path] = {
        "icon": ico_path,
        "desktop_shortcut": desktop_link,
        "start_menu_shortcut": start_menu_link,
    }
    if install_startup:
        startup_link = set_windows_startup(True, project_root=root, startup_dir=startup_dir)
        if startup_link is not None:
            result["startup_shortcut"] = startup_link
    return result


def find_app_browser_executable() -> Path | None:
    """Locate Microsoft Edge or Google Chrome for chromeless standalone --app windows."""
    program_files = os.getenv("ProgramFiles", r"C:\Program Files")
    program_files_x86 = os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_appdata = os.getenv("LOCALAPPDATA", "")

    candidates: list[Path] = []
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    candidates.extend([
        Path(program_files_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(program_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ])
    if local_appdata:
        candidates.extend([
            Path(local_appdata) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(local_appdata) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ])

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def silent_subprocess_kwargs() -> dict:
    """Return Windows Popen/run flags that suppress console/Terminal tab popups."""
    if os.name != "nt":
        return {}
    kwargs: dict = {}
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        kwargs["creationflags"] = create_no_window
    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
    startf = getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
    if startupinfo_cls is not None and startf:
        si = startupinfo_cls()
        si.dwFlags |= startf
        si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        kwargs["startupinfo"] = si
    return kwargs


def open_nova_app_window(url: str, project_root: Path | None = None) -> str:
    """Open the NOVA 2026 UI in a clean chromeless desktop app window."""
    browser = find_app_browser_executable()
    if browser is None:
        webbrowser.open(url)
        return "default-browser"

    root = Path(project_root or PROJECT_ROOT).resolve()
    profile_dir = root / "data" / "app_browser_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            str(browser),
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1280,820",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
        **silent_subprocess_kwargs(),
    )
    return browser.name


def find_ollama_executable() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    local_app = os.getenv("LOCALAPPDATA", "").strip()
    candidates = []
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Ollama" / "ollama.exe")
    candidates.append(Path("C:/Program Files/Ollama/ollama.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def is_ollama_running(host: str = "127.0.0.1", port: int = 11434, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def launch_ollama_background() -> str:
    """Start Ollama silently in the background if installed and not already listening."""
    if is_ollama_running():
        return "Ollama is already running on 127.0.0.1:11434."
    exe = find_ollama_executable()
    if not exe:
        return "Ollama executable was not found. Install Ollama or add it to PATH."
    subprocess.Popen(
        [exe, "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
        **silent_subprocess_kwargs(),
    )
    deadline = time.monotonic() + 2.5
    while time.monotonic() < deadline:
        if is_ollama_running(timeout=0.25):
            return "Ollama started in the background."
        time.sleep(0.15)
    return "Launched Ollama in the background (still warming up)."
