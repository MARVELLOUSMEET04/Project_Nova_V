"""Read-only, offline summary of the local PC's basic system resources and telemetry."""

from __future__ import annotations

import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
from typing import Callable

from app.utils.paths import get_app_root
from app.utils.windows_app import silent_subprocess_kwargs


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _default_battery_summary() -> str:
    if sys.platform != "win32":
        return "Battery telemetry is only available on Windows."
    status = _SystemPowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return "Power status unavailable."
    if status.BatteryFlag == 128 or status.BatteryLifePercent == 255:
        return "Power: AC connected (no system battery detected)."
    plugged = status.ACLineStatus == 1
    pct = min(100, int(status.BatteryLifePercent))
    if plugged:
        state = "Charging / plugged in" if pct < 100 else "Fully charged / plugged in"
    else:
        mins = int(status.BatteryLifeTime // 60) if status.BatteryLifeTime not in (0, 0xFFFFFFFF) else 0
        if mins >= 60:
            state = f"On battery (~{mins // 60}h {mins % 60}m remaining)"
        elif mins > 0:
            state = f"On battery (~{mins}m remaining)"
        else:
            state = "On battery"
    return f"Battery: {pct}% ({state})"


def _default_windows_summary() -> str:
    if sys.platform != "win32":
        return "Active window inspection is only supported on Windows."
    user32 = ctypes.windll.user32
    fg = user32.GetForegroundWindow()
    fg_buf = ctypes.create_unicode_buffer(512)
    if fg:
        user32.GetWindowTextW(fg, fg_buf, 512)
    active_title = fg_buf.value.strip() or "(No focused window title)"

    titles: list[str] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _collect(hwnd, _lparam) -> bool:
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(min(length + 1, 256))
                user32.GetWindowTextW(hwnd, buf, len(buf))
                name = " ".join(buf.value.split()).strip()
                if name and name not in titles and name not in {"Program Manager", "Settings"}:
                    titles.append(name)
        return len(titles) < 12

    user32.EnumWindows(enum_proc(_collect), 0)
    lines = [f"Active window: {active_title}"]
    if titles:
        lines.append("Open windows:")
        lines.extend(f"- {title}" for title in titles[:10])
    return "\n".join(lines)


def _default_network_summary() -> str:
    if sys.platform != "win32":
        return f"Host: {platform.node() or 'local'}"
    try:
        completed = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
            **silent_subprocess_kwargs(),
        )
        out = completed.stdout or ""
        ssid_m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.MULTILINE)
        state_m = re.search(r"^\s*State\s*:\s*(.+)$", out, re.MULTILINE)
        sig_m = re.search(r"^\s*Signal\s*:\s*(.+)$", out, re.MULTILINE)
        if ssid_m:
            state = state_m.group(1).strip() if state_m else "connected"
            signal = sig_m.group(1).strip() if sig_m else ""
            extra = f", signal {signal}" if signal else ""
            return f"Wi-Fi: {ssid_m.group(1).strip()} ({state}{extra})"
    except Exception:
        pass
    return f"Network host: {platform.node() or 'local'}"


class SystemInfoSkill:
    """Report local OS, CPU, memory, disk, battery, open windows, and Wi-Fi telemetry."""

    def __init__(
        self,
        battery_fn: Callable[[], str] | None = None,
        windows_fn: Callable[[], str] | None = None,
        network_fn: Callable[[], str] | None = None,
    ):
        self._battery_fn = battery_fn or _default_battery_summary
        self._windows_fn = windows_fn or _default_windows_summary
        self._network_fn = network_fn or _default_network_summary

    def execute(self, action: str = "summary") -> str:
        act = str(action or "summary").strip().lower()
        if act == "battery":
            return self._battery_fn()
        if act == "windows":
            return self._windows_fn()
        if act == "network":
            return self._network_fn()
        if act != "summary":
            return "That system information action is not supported."

        lines = [
            f"Operating system: {platform.system()} {platform.release()} ({platform.version()})",
            f"Architecture: {platform.machine() or 'unknown'}",
            f"Processor: {platform.processor() or 'unknown'}",
            f"Logical CPU cores: {os.cpu_count() or 'unknown'}",
        ]
        memory = self._memory_summary()
        if memory:
            lines.append(memory)

        try:
            disk = shutil.disk_usage(get_app_root())
            lines.append(
                f"Project drive: {self._format_bytes(disk.free)} free of "
                f"{self._format_bytes(disk.total)}"
            )
        except OSError:
            lines.append("Project drive: unable to read disk space")

        try:
            batt = self._battery_fn()
            if batt:
                lines.append(batt)
        except Exception:
            pass

        return "\n".join(lines)

    @classmethod
    def _memory_summary(cls) -> str | None:
        if os.name == "nt":
            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return (
                    f"Memory: {cls._format_bytes(status.ullAvailPhys)} available of "
                    f"{cls._format_bytes(status.ullTotalPhys)}"
                )
            return None

        if hasattr(os, "sysconf"):
            try:
                page_size = os.sysconf("SC_PAGE_SIZE")
                total_pages = os.sysconf("SC_PHYS_PAGES")
                available_pages = os.sysconf("SC_AVPHYS_PAGES")
                return (
                    f"Memory: {cls._format_bytes(page_size * available_pages)} available of "
                    f"{cls._format_bytes(page_size * total_pages)}"
                )
            except (OSError, ValueError):
                return None
        return None

    @staticmethod
    def _format_bytes(value: int) -> str:
        amount = float(value)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if amount < 1024 or unit == "TB":
                return f"{amount:.1f} {unit}"
            amount /= 1024
        return f"{amount:.1f} TB"
