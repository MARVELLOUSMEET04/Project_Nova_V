"""Voice/chat skill to share approved local files with the paired phone UI."""

from __future__ import annotations

from app.api.file_share import FileShareManager


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


class FileShareSkill:
    """Stage local files for phone download and manage the active share queue."""

    def __init__(self, manager: FileShareManager | None = None):
        self.manager = manager

    def _get_manager(self) -> FileShareManager:
        if self.manager is None:
            self.manager = FileShareManager()
        return self.manager

    def execute(self, action: str = "list", value: str | None = None) -> str:
        manager = self._get_manager()
        if action == "share":
            entry = manager.share_file(str(value or ""))
            size_text = _format_size(int(entry["size_bytes"]))
            return (
                f"Shared '{entry['filename']}' ({size_text}) to your phone.\n"
                "Open the NOVA Web UI (Files) or Phone Companion to download it."
            )

        if action == "list":
            shares = manager.list_shares()
            if not shares:
                return "No files are currently shared with your phone. Say `share file <name> to phone` to send one."
            lines = [f"Shared files ready for phone download ({len(shares)}):"]
            for item in shares:
                size_text = _format_size(int(item["size_bytes"]))
                lines.append(f"- {item['filename']} ({size_text}) [id: {item['share_id']}]")
            return "\n".join(lines)

        if action == "clear":
            removed = manager.clear_shares()
            return f"Cleared {removed} shared file(s)."

        raise ValueError("Supported file-share actions are 'share', 'list', and 'clear'.")
