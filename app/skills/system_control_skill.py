"""Windows volume, media playback, lock screen, and screenshot skill for NOVA."""

from __future__ import annotations

import ctypes
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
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


class SystemControlSkill:
    """Control local volume, brightness, windows, media playback, settings, lock screen, and screenshots."""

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
