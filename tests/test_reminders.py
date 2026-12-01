import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from app.brain.brain import Brain
from app.notes.reminder_store import ReminderStore
from app.notes.reminder_watcher import (
    ReminderWatcher,
    format_reminder_alerts,
    resolve_reminder_store,
)
from app.notes.reminders_skill import RemindersSkill
from app.skills.skill_manager import SkillManager
from app.ui.desktop import NovaDesktopApp


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_directory.name) / "reminders.sqlite3"
        self.store = ReminderStore(self.database)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_reminders_persist_due_complete_and_delete(self):
        reminder_id = self.store.create(
            "Review NOVA", datetime(2099, 4, 5, 9, 30)
        )
        reopened = ReminderStore(self.database)
        self.assertEqual(reopened.list()[0]["text"], "Review NOVA")
        self.assertEqual(reopened.due(), [])

        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE reminders SET due_at = ? WHERE id = ?",
                ("2000-01-01T09:00", reminder_id),
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(reopened.due()[0]["id"], reminder_id)
        self.assertTrue(reopened.complete(reminder_id))
        self.assertEqual(reopened.due(), [])
        self.assertEqual(reopened.list(), [])
        self.assertFalse(reopened.complete(reminder_id))
        self.assertTrue(reopened.delete(reminder_id))

    def test_reminder_data_is_validated(self):
        with self.assertRaises(ValueError):
            self.store.create("  ", datetime(2099, 1, 1, 9, 0))
        with self.assertRaises(ValueError):
            self.store.create("Past", datetime(2000, 1, 1, 9, 0))
        with self.assertRaises(ValueError):
            self.store.create("x" * 1001, datetime(2099, 1, 1, 9, 0))

    def test_brain_routes_reminder_commands_to_local_storage(self):
        manager = SkillManager()
        manager.register_skill("reminders", RemindersSkill(self.store))
        brain = Brain(
            skill_manager=manager,
            primary_provider="ollama",
            fallback_provider="none",
            gemini_provider=Mock(),
        )

        saved = brain.think("/remind add 2099-04-05 09:30 Review NOVA roadmap")

        self.assertIn("Saved reminder", saved)
        self.assertIn("Review NOVA roadmap", brain.think("/reminders list"))
        self.assertIn("Completed reminder", brain.think("/remind done 1"))
        self.assertIn("no pending reminders", brain.think("/reminders list"))

    def test_invalid_reminder_date_does_not_call_ai(self):
        brain = Brain(fallback_provider="none")
        self.assertIn("does not match format", brain.think("/remind add 2099-99-40 09:30 Bad date"))

    def test_claim_due_alerts_notifies_once_and_preserves_due_until_completed(self):
        future_id = self.store.create("Future task", datetime(2099, 1, 1, 9, 0))
        due_id = self.store.create("Pay electricity bill", datetime(2099, 1, 2, 9, 0))
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE reminders SET due_at = ? WHERE id = ?",
                ("2000-01-01T09:00", due_id),
            )
            connection.commit()
        finally:
            connection.close()

        first_claim = self.store.claim_due_alerts()
        self.assertEqual([item["id"] for item in first_claim], [due_id])
        self.assertIsNotNone(first_claim[0]["notified_at"])

        # Subsequent alert polls do not repeat the same alert.
        self.assertEqual(self.store.claim_due_alerts(), [])
        # Manual /reminders due still reports the uncompleted due item.
        self.assertEqual([item["id"] for item in self.store.due()], [due_id])
        # Future reminder remains untouched.
        self.assertEqual([item["id"] for item in self.store.list()], [due_id, future_id])

    def test_legacy_reminder_table_is_migrated_for_notified_at(self):
        legacy_db = Path(self.temp_directory.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_db)
        try:
            connection.execute(
                """
                CREATE TABLE reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    completed_at TEXT
                )
                """
            )
            connection.execute(
                "INSERT INTO reminders (text, due_at) VALUES (?, ?)",
                ("Legacy due task", "2000-01-01T09:00"),
            )
            connection.commit()
        finally:
            connection.close()

        migrated = ReminderStore(legacy_db)
        alerts = migrated.claim_due_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["text"], "Legacy due task")
        self.assertEqual(migrated.claim_due_alerts(), [])

    def test_reminder_watcher_polls_in_background_and_formats_alerts(self):
        reminder_id = self.store.create("Take a break", datetime(2099, 1, 1, 10, 0))
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE reminders SET due_at = ? WHERE id = ?",
                ("2000-01-01T09:00", reminder_id),
            )
            connection.commit()
        finally:
            connection.close()

        seen: list[list[dict[str, object]]] = []
        notified = threading.Event()

        def on_alert(alerts: list[dict[str, object]]) -> None:
            seen.append(alerts)
            notified.set()

        watcher = ReminderWatcher(self.store, on_alert, poll_interval_seconds=0.1)
        watcher.start()
        try:
            self.assertTrue(notified.wait(timeout=2.0))
        finally:
            watcher.stop()

        self.assertEqual(len(seen), 1)
        formatted = format_reminder_alerts(seen[0])
        self.assertIn("Reminder due:", formatted)
        self.assertIn("Take a break", formatted)
        self.assertIn("/remind done <id>", formatted)

    def test_resolve_reminder_store_ignores_non_reminder_skills(self):
        manager = SkillManager()
        manager.register_skill("reminders", RemindersSkill(self.store))
        brain = Brain(skill_manager=manager, fallback_provider="none")
        self.assertIs(resolve_reminder_store(brain), self.store)

        class DisabledSkill:
            def execute(self, *args, **kwargs):
                return "disabled"

        manager.register_skill("reminders", DisabledSkill())
        self.assertIsNone(resolve_reminder_store(brain))

    def test_desktop_app_polls_and_formats_due_reminders(self):
        reminder_id = self.store.create("Check desktop alert", datetime(2099, 1, 1, 10, 0))
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE reminders SET due_at = ? WHERE id = ?",
                ("2000-01-01T09:00", reminder_id),
            )
            connection.commit()
        finally:
            connection.close()

        app = NovaDesktopApp.__new__(NovaDesktopApp)
        app._reminder_store = self.store
        app._reminder_interval_ms = 15_000
        app._reminder_after_id = None
        app.root = Mock()
        app.root.after.return_value = "after-1"
        appended: list[tuple[str, str, str | None]] = []
        app._append = lambda speaker, text, tag=None: appended.append((speaker, text, tag))

        app._poll_reminders()

        self.assertEqual(len(appended), 1)
        self.assertEqual(appended[0][0], "NOVA")
        self.assertIn("Check desktop alert", appended[0][1])
        self.assertEqual(appended[0][2], "alert")
        app.root.bell.assert_called_once()
        app.root.after.assert_called_once_with(15_000, app._poll_reminders)
        self.assertEqual(app._reminder_after_id, "after-1")

        # Second poll does not duplicate the same alert.
        app._poll_reminders()
        self.assertEqual(len(appended), 1)


if __name__ == "__main__":
    unittest.main()
