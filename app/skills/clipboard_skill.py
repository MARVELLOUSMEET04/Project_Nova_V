"""Local Windows clipboard read, write, and clear skill for NOVA."""

from __future__ import annotations

import subprocess
from typing import Callable

from app.utils.windows_app import silent_subprocess_kwargs


MAX_CLIPBOARD_LENGTH = 4_000


def _default_get_clipboard() -> str:
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-STA",
            "-Command",
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-Clipboard -Raw",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=5,
        check=False,
        **silent_subprocess_kwargs(),
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "Could not access the Windows clipboard."
        raise RuntimeError(
            f"Couldn't read the clipboard ({detail}). "
            "If you are running in a restricted or headless session, desktop clipboard access may be blocked."
        )
    return completed.stdout or ""


def _default_set_clipboard(text: str) -> None:
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-STA",
            "-Command",
            (
                "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
                "$value = [Console]::In.ReadToEnd(); "
                "if ([string]::IsNullOrEmpty($value)) { Set-Clipboard -Value $null } "
                "else { Set-Clipboard -Value $value }"
            ),
        ],
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=5,
        check=False,
        **silent_subprocess_kwargs(),
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "Could not update the Windows clipboard."
        raise RuntimeError(f"Couldn't update the clipboard ({detail}).")


class ClipboardSkill:
    """Safely read, write, or clear plain text on the local clipboard."""

    def __init__(
        self,
        get_clipboard: Callable[[], str] | None = None,
        set_clipboard: Callable[[str], None] | None = None,
    ):
        self._get_clipboard = get_clipboard or _default_get_clipboard
        self._set_clipboard = set_clipboard or _default_set_clipboard

    def execute(self, action: str = "read", text: str | None = None) -> str:
        if action == "read":
            content = self._get_clipboard().rstrip("\r\n")
            if not content:
                return "Your clipboard is empty."
            if len(content) > MAX_CLIPBOARD_LENGTH:
                return (
                    f"Clipboard contents (truncated to {MAX_CLIPBOARD_LENGTH} characters):\n"
                    f"{content[:MAX_CLIPBOARD_LENGTH]}"
                )
            return f"Clipboard contents:\n{content}"

        if action == "write":
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Tell me the text to copy to your clipboard.")
            cleaned = text.strip()
            if len(cleaned) > MAX_CLIPBOARD_LENGTH:
                raise ValueError(
                    f"Clipboard writes are capped at {MAX_CLIPBOARD_LENGTH} characters."
                )
            self._set_clipboard(cleaned)
            return f"Copied {len(cleaned)} character(s) to your clipboard."

        if action == "clear":
            self._set_clipboard("")
            return "Cleared your clipboard."

        raise ValueError("Supported clipboard actions are 'read', 'write', and 'clear'.")
