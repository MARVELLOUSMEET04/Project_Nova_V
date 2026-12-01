"""Read-only, offline summary of the local PC's basic system resources."""

import ctypes
import os
import platform
import shutil
from pathlib import Path

from app.utils.paths import get_app_root


class SystemInfoSkill:
    """Report basic operating system, CPU, memory, and project-drive details."""

    def execute(self, action: str = "summary") -> str:
        if action != "summary":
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
