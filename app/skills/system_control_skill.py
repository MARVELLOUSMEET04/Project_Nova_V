"""Windows volume, media playback, lock screen, and screenshot skill for NOVA."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Callable

from app.utils.windows_app import silent_subprocess_kwargs


VK_LWIN = 0x5B
VK_M_KEY = 0x4D
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002
SW_RESTORE = 9
WM_CLOSE = 0x0010
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_PROTECTED_PROCESS_EXES = frozenset({
    "system",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "winlogon.exe",
    "dwm.exe",
    "svchost.exe",
    "explorer.exe",
    "sihost.exe",
    "ctfmon.exe",
})

_CLOSE_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "browser": ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"),
    "web browser": ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"),
    "chrome": ("chrome.exe",),
    "google chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "microsoft edge": ("msedge.exe",),
    "firefox": ("firefox.exe",),
    "brave": ("brave.exe",),
    "vscode": ("code.exe",),
    "vs code": ("code.exe",),
    "visual studio code": ("code.exe",),
    "calculator": ("calculatorapp.exe", "calc.exe", "applicationframehost.exe"),
    "calc": ("calculatorapp.exe", "calc.exe", "applicationframehost.exe"),
    "notepad": ("notepad.exe",),
    "paint": ("mspaint.exe",),
    "ms paint": ("mspaint.exe",),
    "task manager": ("taskmgr.exe",),
    "terminal": ("windowsterminal.exe", "wt.exe", "cmd.exe"),
    "command prompt": ("cmd.exe",),
    "cmd": ("cmd.exe",),
    "powershell": ("powershell.exe", "pwsh.exe"),
    "spotify": ("spotify.exe",),
    "discord": ("discord.exe",),
    "whatsapp": ("whatsapp.exe",),
    "telegram": ("telegram.exe",),
    "vlc": ("vlc.exe",),
    "word": ("winword.exe",),
    "excel": ("excel.exe",),
    "powerpoint": ("powerpnt.exe",),
    "zoom": ("zoom.exe",),
    "steam": ("steam.exe",),
    "obs": ("obs64.exe", "obs32.exe"),
    "camera": ("windowscamera.exe",),
    "clock": ("time.exe",),
    "settings": ("systemsettings.exe",),
}

WINDOWS_SETTINGS_URIS = {
    "wifi": "ms-settings:network-wifi",
    "network": "ms-settings:network",
    "bluetooth": "ms-settings:bluetooth",
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "audio": "ms-settings:sound",
    "power": "ms-settings:powersleep",
    "battery": "ms-settings:batterysaver",
    "windows": "ms-settings:",
}


def _default_send_vk(vk_code: int, repeat: int = 1) -> None:
    if sys.platform != "win32":
        raise RuntimeError("System media and volume keys are only supported on Windows.")
    user32 = ctypes.windll.user32
    for _ in range(max(1, min(int(repeat), 25))):
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)


def _default_lock_workstation() -> None:
    if sys.platform != "win32":
        raise RuntimeError("Locking the workstation is only supported on Windows.")
    if not ctypes.windll.user32.LockWorkStation():
        raise RuntimeError("Windows could not lock the workstation.")


def _default_capture_screenshot(target_path: Path) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import ImageGrab

        image = ImageGrab.grab(all_screens=True)
        image.save(target_path, format="PNG")
        return target_path
    except ImportError:
        pass

    if sys.platform != "win32":
        raise RuntimeError("Screenshots require Pillow on non-Windows platforms.")

    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "Add-Type -AssemblyName System.Drawing; "
        "$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
        "$bmp = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height); "
        "$graphics = [System.Drawing.Graphics]::FromImage($bmp); "
        "$graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size); "
        "$path = [Console]::In.ReadToEnd().Trim(); "
        "$bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png); "
        "$graphics.Dispose(); $bmp.Dispose()"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
        input=str(target_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=False,
        **silent_subprocess_kwargs(),
    )
    if completed.returncode != 0 or not target_path.is_file():
        raise RuntimeError(completed.stderr.strip() or "Screenshot capture failed.")
    return target_path


def _default_set_brightness(mode: str, amount: int) -> str:
    if sys.platform != "win32":
        raise RuntimeError("Display brightness control is only supported on Windows.")
    ps_script = (
        "$b = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue; "
        "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction SilentlyContinue; "
        "if (-not $b -or -not $m) { Write-Output 'UNSUPPORTED'; exit 0 }; "
        "$cur = [int]$b[0].CurrentBrightness; "
        f"$mode = '{mode}'; $val = {int(amount)}; "
        "if ($mode -eq 'delta') { $target = $cur + $val } else { $target = $val }; "
        "if ($target -lt 5) { $target = 5 }; if ($target -gt 100) { $target = 100 }; "
        "$m[0] | Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{Timeout=1; Brightness=$target} | Out-Null; "
        "Write-Output $target"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=5,
        check=False,
        **silent_subprocess_kwargs(),
    )
    out = (completed.stdout or "").strip()
    if out == "UNSUPPORTED" or not out:
        return "Screen brightness control is unavailable on this monitor (no internal WMI brightness panel)."
    if out.isdigit():
        return f"Set screen brightness to {out}%."
    raise RuntimeError(completed.stderr.strip() or "Could not update screen brightness.")


def _default_minimize_all() -> None:
    if sys.platform != "win32":
        raise RuntimeError("Window management is only supported on Windows.")
    user32 = ctypes.windll.user32
    user32.keybd_event(VK_LWIN, 0, 0, 0)
    user32.keybd_event(VK_M_KEY, 0, 0, 0)
    user32.keybd_event(VK_M_KEY, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, 0)


def _default_focus_window(query: str) -> str:
    if sys.platform != "win32":
        raise RuntimeError("Window focus control is only supported on Windows.")
    needle = " ".join(str(query or "").lower().split()).strip()
    if not needle:
        raise ValueError("Specify which window name to focus.")
    user32 = ctypes.windll.user32
    matches: list[tuple[int, str]] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _visit(hwnd, _lparam) -> bool:
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(min(length + 1, 256))
                user32.GetWindowTextW(hwnd, buf, len(buf))
                title = " ".join(buf.value.split()).strip()
                if title and needle in title.lower():
                    matches.append((hwnd, title))
        return True

    user32.EnumWindows(enum_proc(_visit), 0)
    if not matches:
        return f"No visible open window matched '{query}'."
    hwnd, matched_title = matches[0]
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    return f"Focused window '{matched_title}'."


def _default_open_settings(page: str) -> str:
    if sys.platform != "win32":
        raise RuntimeError("Windows Settings shortcuts are only supported on Windows.")
    key = str(page or "windows").strip().lower()
    uri = WINDOWS_SETTINGS_URIS.get(key)
    if not uri:
        supported = ", ".join(sorted(WINDOWS_SETTINGS_URIS))
        raise ValueError(f"Unsupported settings page '{page}'. Choose from: {supported}.")
    os.startfile(uri)
    return f"Opened Windows {key.capitalize()} settings."


def _get_hwnd_process_name(hwnd: int) -> tuple[int, str]:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return 0, ""
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return int(pid.value), ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return int(pid.value), Path(buf.value).name.lower()
    finally:
        kernel32.CloseHandle(handle)
    return int(pid.value), ""


def _default_close_window() -> str:
    if sys.platform != "win32":
        raise RuntimeError("Closing windows is only supported on Windows.")
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "There is no active window to close."
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, min(length + 1, 256)))
    if length > 0:
        user32.GetWindowTextW(hwnd, buf, len(buf))
    title = " ".join(buf.value.split()).strip()
    _pid, exe_name = _get_hwnd_process_name(hwnd)
    if exe_name == "explorer.exe" and title.lower() in {"", "program manager"}:
        return "Won't close the Windows desktop shell."
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return f"Closed window '{title or exe_name or 'active window'}'."


def _default_close_app(target: str) -> str:
    if sys.platform != "win32":
        raise RuntimeError("Closing applications is only supported on Windows.")
    cleaned = " ".join(str(target or "").strip().split())
    if not cleaned:
        raise ValueError("Specify which app or window to close.")
    needle = cleaned.lower()
    compact_needle = re.sub(r"[^a-z0-9]+", "", needle)
    alias_exes = _CLOSE_APP_ALIASES.get(needle, ())

    user32 = ctypes.windll.user32
    matched_windows: list[tuple[int, str, str]] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    own_pid = os.getpid()

    def _visit(hwnd, _lparam) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(max(1, min(length + 1, 256)))
        if length > 0:
            user32.GetWindowTextW(hwnd, buf, len(buf))
        title = " ".join(buf.value.split()).strip()
        if not title:
            return True
        pid, exe_name = _get_hwnd_process_name(hwnd)
        if pid == own_pid and "nova" not in needle:
            return True
        if exe_name == "explorer.exe" and title.lower() in {"program manager", ""}:
            return True
        title_low = title.lower()
        exe_stem = exe_name[:-4] if exe_name.endswith(".exe") else exe_name
        is_match = (
            (exe_name in alias_exes)
            or (needle in title_low)
            or (compact_needle and compact_needle in re.sub(r"[^a-z0-9]+", "", exe_stem))
        )
        if is_match:
            matched_windows.append((hwnd, title, exe_name))
        return True

    user32.EnumWindows(enum_proc(_visit), 0)
    if matched_windows:
        for hwnd, _title, _exe in matched_windows:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        time.sleep(0.25)
        return f"Closed {cleaned} ({len(matched_windows)} window(s))."

    # Fallback: kill matching user-space app process if headless/tray-only (never touch OS shell)
    candidates: list[str] = list(alias_exes)
    if not candidates and re.fullmatch(r"[a-z0-9._-]+", compact_needle):
        candidates.append(f"{compact_needle}.exe")

    terminated: list[str] = []
    for exe in candidates:
        exe_low = exe.lower()
        if exe_low in _PROTECTED_PROCESS_EXES or (exe_low == "nova.exe" and "nova" not in needle):
            continue
        res = subprocess.run(
            ["taskkill", "/IM", exe_low, "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            **silent_subprocess_kwargs(),
        )
        if res.returncode == 0:
            terminated.append(exe_low)
    if terminated:
        return f"Closed {cleaned}."
    return f"No open window or running app matched '{cleaned}'."


class SystemControlSkill:
    """Control local volume, brightness, windows, apps, media playback, settings, lock screen, and screenshots."""

    def __init__(
        self,
        key_sender: Callable[[int, int], None] | None = None,
        locker: Callable[[], None] | None = None,
        screenshot_taker: Callable[[Path], Path] | None = None,
        screenshots_dir: str | Path | None = None,
        file_share_manager=None,
        brightness_setter: Callable[[str, int], str] | None = None,
        minimizer: Callable[[], None] | None = None,
        window_focuser: Callable[[str], str] | None = None,
        settings_opener: Callable[[str], str] | None = None,
        app_closer: Callable[[str], str] | None = None,
        window_closer: Callable[[], str] | None = None,
    ):
        self._send_vk = key_sender or _default_send_vk
        self._lock = locker or _default_lock_workstation
        self._take_screenshot = screenshot_taker or _default_capture_screenshot
        self.screenshots_dir = (
            Path(screenshots_dir).expanduser()
            if screenshots_dir is not None
            else (Path.home() / "Downloads" / "NOVA_Screenshots")
        )
        self.file_share_manager = file_share_manager
        self._set_brightness = brightness_setter or _default_set_brightness
        self._minimize_all = minimizer or _default_minimize_all
        self._focus_window = window_focuser or _default_focus_window
        self._open_settings = settings_opener or _default_open_settings
        self._close_app = app_closer or _default_close_app
        self._close_window = window_closer or _default_close_window

    def execute(self, action: str, value=None) -> str:
        if action == "volume_up":
            steps = self._clamp_steps(value, default=5)
            self._send_vk(VK_VOLUME_UP, steps)
            return f"Turned volume up ({steps} step(s))."

        if action == "volume_down":
            steps = self._clamp_steps(value, default=5)
            self._send_vk(VK_VOLUME_DOWN, steps)
            return f"Turned volume down ({steps} step(s))."

        if action == "volume_mute":
            self._send_vk(VK_VOLUME_MUTE, 1)
            return "Toggled audio mute."

        if action == "media_play_pause":
            self._send_vk(VK_MEDIA_PLAY_PAUSE, 1)
            return "Toggled media play/pause."

        if action == "media_next":
            self._send_vk(VK_MEDIA_NEXT_TRACK, 1)
            return "Skipped to next media track."

        if action == "media_prev":
            self._send_vk(VK_MEDIA_PREV_TRACK, 1)
            return "Returned to previous media track."

        if action == "lock_pc":
            self._lock()
            return "Locked the computer."

        if action in {"screenshot", "screenshot_share"}:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            target = self.screenshots_dir / f"nova_screenshot_{stamp}.png"
            saved = self._take_screenshot(target)
            if action == "screenshot_share":
                manager = self.file_share_manager
                if manager is None:
                    from app.api.file_share import FileShareManager

                    manager = FileShareManager()
                entry = manager.share_file(str(saved))
                return (
                    f"Captured screenshot at {saved} and shared '{entry['filename']}' to your phone."
                )
            return f"Captured screenshot at {saved}."

        if action == "brightness_set":
            try:
                level = max(5, min(int(value), 100))
            except (TypeError, ValueError) as error:
                raise ValueError("Provide a brightness percentage between 5 and 100.") from error
            return self._set_brightness("set", level)

        if action == "brightness_up":
            delta = self._clamp_steps(value, default=15)
            return self._set_brightness("delta", delta)

        if action == "brightness_down":
            delta = self._clamp_steps(value, default=15)
            return self._set_brightness("delta", -delta)

        if action == "minimize_all":
            self._minimize_all()
            return "Minimized open desktop windows."

        if action == "focus_window":
            target = str(value or "").strip()
            if not target:
                raise ValueError("Specify which open window title to focus.")
            return self._focus_window(target)

        if action == "close_app":
            target = str(value or "").strip()
            if not target:
                raise ValueError("Specify which app or window to close.")
            return self._close_app(target)

        if action == "close_window":
            return self._close_window()

        if action == "open_settings":
            page = str(value or "windows").strip().lower()
            return self._open_settings(page)

        raise ValueError("Unsupported system control action.")

    @staticmethod
    def _clamp_steps(value, default: int = 5) -> int:
        if value is None:
            return default
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(1, min(parsed, 20))
