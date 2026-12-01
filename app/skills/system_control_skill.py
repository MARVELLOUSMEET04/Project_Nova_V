"""Windows volume, media playback, lock screen, and screenshot skill for NOVA."""

from __future__ import annotations

import ctypes
from datetime import datetime
from pathlib import Path
import subprocess
import sys
from typing import Callable

from app.utils.windows_app import silent_subprocess_kwargs


VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002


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


class SystemControlSkill:
    """Control local volume, media playback, workstation lock, and screenshots."""

    def __init__(
        self,
        key_sender: Callable[[int, int], None] | None = None,
        locker: Callable[[], None] | None = None,
        screenshot_taker: Callable[[Path], Path] | None = None,
        screenshots_dir: str | Path | None = None,
        file_share_manager=None,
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
