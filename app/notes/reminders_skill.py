"""Explicit commands for NOVA's local reminders."""

from datetime import datetime

from app.notes.reminder_store import ReminderStore


class RemindersSkill:
    """Create and manage reminders stored on the local PC."""

    def __init__(self, store: ReminderStore | None = None):
        self.store = store

    def _get_store(self) -> ReminderStore:
        if self.store is None:
            self.store = ReminderStore()
        return self.store

    def execute(self, action: str, value=None) -> str:
        store = self._get_store()
        if action == "create":
            text, due_text = value
            due_at = datetime.strptime(due_text, "%Y-%m-%d %H:%M")
            reminder_id = store.create(text, due_at)
            return f"Saved reminder {reminder_id} for {due_at:%Y-%m-%d %H:%M} local time: {text.strip()}"

        if action in {"list", "due"}:
            reminders = store.due() if action == "due" else store.list()
            if not reminders:
                return "There are no due reminders." if action == "due" else "You have no pending reminders."
            title = "Due reminders:" if action == "due" else "Pending reminders:"
            lines = [title]
            lines.extend(
                f"[{item['id']}] {item['due_at'].replace('T', ' ')} — {item['text']}"
                for item in reminders
            )
            return "\n".join(lines)

        if action == "complete":
            reminder_id = int(value)
            return (
                f"Completed reminder {reminder_id}."
                if store.complete(reminder_id)
                else f"No pending reminder found with ID {reminder_id}."
            )

        if action == "delete":
            reminder_id = int(value)
            return (
                f"Deleted reminder {reminder_id}."
                if store.delete(reminder_id)
                else f"Couldn't find reminder {reminder_id}."
            )

        return "Reminder action not recognized."
