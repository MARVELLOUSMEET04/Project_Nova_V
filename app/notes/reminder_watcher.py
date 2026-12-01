"""Background due-reminder polling and alert formatting for NOVA."""

from __future__ import annotations

import threading
from typing import Callable

from app.notes.reminder_store import ReminderStore
from app.notes.reminders_skill import RemindersSkill


def resolve_reminder_store(brain) -> ReminderStore | None:
    """Return the active ReminderStore from a Brain instance, if available."""
    skill_manager = getattr(brain, "skill_manager", None)
    if skill_manager is None:
        return None
    skill = skill_manager.get_skill("reminders")
    if isinstance(skill, RemindersSkill):
        return skill._get_store()
    return None


def format_reminder_alerts(alerts: list[dict[str, object]]) -> str:
    """Format one or more due reminders into a user-facing alert message."""
    if not alerts:
        return ""
    header = "Reminder due:" if len(alerts) == 1 else f"{len(alerts)} reminders due:"
    lines = [header]
    for item in alerts:
        due_text = str(item.get("due_at", "")).replace("T", " ")
        lines.append(f"[{item.get('id')}] {due_text} — {item.get('text')}")
    lines.append("Use `/remind done <id>` when finished.")
    return "\n".join(lines)


class ReminderWatcher:
    """Poll a ReminderStore in the background and emit alerts once per due item."""

    def __init__(
        self,
        store: ReminderStore,
        on_alert: Callable[[list[dict[str, object]]], None],
        poll_interval_seconds: float = 15.0,
    ):
        self.store = store
        self.on_alert = on_alert
        self.poll_interval_seconds = max(0.1, float(poll_interval_seconds))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._check_lock = threading.Lock()

    def check_once(self) -> list[dict[str, object]]:
        """Claim any newly due reminders and notify the callback."""
        with self._check_lock:
            alerts = self.store.claim_due_alerts()
        if alerts:
            self.on_alert(alerts)
        return alerts

    def start(self) -> None:
        """Start background polling in a daemon thread if not already running."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="nova-reminder-watcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        """Signal the background watcher to exit and wait briefly."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.check_once()
            except Exception:
                # Never crash the host CLI or GUI on a transient DB check error.
                pass
            if self._stop_event.wait(self.poll_interval_seconds):
                break
