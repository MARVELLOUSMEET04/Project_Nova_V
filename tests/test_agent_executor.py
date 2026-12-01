import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.agents.executor import MAX_AGENT_STEPS, TaskExecutor
from app.brain.brain import Brain
from app.notes.note_store import NoteStore
from app.notes.notes_skill import NotesSkill
from app.notes.reminder_store import ReminderStore
from app.notes.reminders_skill import RemindersSkill


class AgentExecutorTests(unittest.TestCase):
    def _isolated_brain(self, temp_dir: str, gemini_provider=None) -> Brain:
        brain = Brain(fallback_provider="none", gemini_provider=gemini_provider)
        brain.skill_manager.register_skill(
            "notes", NotesSkill(NoteStore(Path(temp_dir) / "notes.sqlite3"))
        )
        brain.skill_manager.register_skill(
            "reminders", RemindersSkill(ReminderStore(Path(temp_dir) / "reminders.sqlite3"))
        )
        return brain

    @patch("app.brain.brain.chat")
    def test_empty_or_oversized_agent_goal_does_not_call_ai(self, chat):
        brain = Brain(fallback_provider="none")
        self.assertIn("Add a goal", brain.think("/agent"))
        self.assertIn("under 1000 characters", brain.think("/agent " + "x" * 1001))
        chat.assert_not_called()

    @patch("app.brain.brain.chat", side_effect=ConnectionError("offline"))
    def test_agent_uses_local_ollama_only_without_gemini_fallback(self, chat):
        gemini = Mock()
        brain = Brain(gemini_provider=gemini)

        reply = brain.think("/agent check due reminders")

        self.assertIn("Ollama", reply)
        gemini.generate.assert_not_called()
        chat.assert_called_once()

    @patch("app.brain.brain.chat")
    def test_agent_stages_plan_without_executing_until_approved(self, chat):
        with tempfile.TemporaryDirectory() as temp_dir:
            brain = self._isolated_brain(temp_dir)
            plan_json = json.dumps(
                {
                    "steps": [
                        {
                            "action": "notes.create",
                            "args": {"title": "Groceries", "content": "milk, eggs"},
                            "reason": "Save grocery note",
                        },
                        {
                            "action": "calculator.eval",
                            "args": {"expression": "12 * 3"},
                            "reason": "Calculate total",
                        },
                    ]
                }
            )
            chat.return_value = SimpleNamespace(
                message=SimpleNamespace(content=f"```json\n{plan_json}\n```")
            )

            review = brain.think("/agent save groceries note and compute 12 * 3")

            self.assertIn("nothing executed yet", review.lower())
            self.assertIn("[WRITE - CONFIRM]", review)
            self.assertIn("[READ]", review)
            # Confirm nothing wrote to notes yet.
            self.assertIn("couldn't find any matching notes", brain.think("list notes").lower())

            result = brain.think("/approve")
            self.assertIn("Step 1 [DONE] (notes.create):", result)
            self.assertIn("Saved note 1: Groceries", result)
            self.assertIn("Step 2 [DONE] (calculator.eval):", result)
            self.assertIn("36", result)
            self.assertIn("Plan execution complete.", result)
            self.assertIn("[1] Groceries", brain.think("list notes"))

    @patch("app.brain.brain.chat")
    def test_agent_step_skip_status_and_cancel_workflow(self, chat):
        with tempfile.TemporaryDirectory() as temp_dir:
            brain = self._isolated_brain(temp_dir)
            plan_json = json.dumps(
                {
                    "steps": [
                        {"action": "calculator.eval", "args": {"expression": "2 + 2"}, "reason": "Add"},
                        {"action": "notes.create", "args": {"title": "SkipMe", "content": "x"}, "reason": "Write"},
                        {"action": "date.today", "args": {}, "reason": "Check date"},
                    ]
                }
            )
            chat.return_value = SimpleNamespace(message=SimpleNamespace(content=plan_json))

            brain.think("/agent run three steps")

            # Cannot silently overwrite active pending plan.
            blocked = brain.think("/agent start another plan")
            self.assertIn("already have a staged plan", blocked)

            step1 = brain.think("/approve step")
            self.assertIn("Step 1 [DONE] (calculator.eval):", step1)
            self.assertIn("4", step1)

            skipped = brain.think("/skip")
            self.assertIn("Skipped step 2", skipped)

            status = brain.think("/agent status")
            self.assertIn("[DONE]", status)
            self.assertIn("[SKIPPED]", status)
            self.assertIn("[PENDING]", status)

            cancelled = brain.think("/cancel")
            self.assertIn("Cancelled the agent plan", cancelled)
            self.assertIn("No agent plan is active", brain.think("/agent status"))

    @patch("app.brain.brain.chat")
    def test_agent_rejects_non_allowlisted_or_malformed_plans(self, chat):
        brain = Brain(fallback_provider="none")

        chat.return_value = SimpleNamespace(
            message=SimpleNamespace(
                content=json.dumps(
                    {"steps": [{"action": "notes.delete", "args": {"id": 1}, "reason": "Delete"}]}
                )
            )
        )
        reply = brain.think("/agent delete note 1")
        self.assertIn("not allowlisted", reply)
        self.assertIsNone(brain.executor.active_plan)

        too_many = {
            "steps": [
                {"action": "time.now", "args": {}, "reason": f"Step {i}"}
                for i in range(MAX_AGENT_STEPS + 1)
            ]
        }
        chat.return_value = SimpleNamespace(message=SimpleNamespace(content=json.dumps(too_many)))
        self.assertIn(f"capped at {MAX_AGENT_STEPS}", brain.think("/agent too many steps"))

        chat.return_value = SimpleNamespace(message=SimpleNamespace(content="not json at all"))
        self.assertIn("couldn't stage an executable plan", brain.think("/agent broken output"))

    @patch("app.brain.brain.chat")
    def test_agent_halts_immediately_when_step_fails(self, chat):
        with tempfile.TemporaryDirectory() as temp_dir:
            brain = self._isolated_brain(temp_dir)
            plan_json = json.dumps(
                {
                    "steps": [
                        {"action": "calculator.eval", "args": {"expression": "10 / 0"}, "reason": "Divide by zero"},
                        {"action": "notes.create", "args": {"title": "ShouldNotRun", "content": "x"}, "reason": "Save note"},
                    ]
                }
            )
            chat.return_value = SimpleNamespace(message=SimpleNamespace(content=plan_json))

            brain.think("/agent divide and save")
            outcome = brain.think("/approve")

            self.assertIn("Step 1 [FAILED] (calculator.eval):", outcome)
            self.assertIn("Execution paused after a failed step", outcome)
            self.assertNotIn("Step 2", outcome)
            self.assertIn("couldn't find any matching notes", brain.think("list notes").lower())

    @patch("app.brain.brain.chat")
    def test_agent_reminder_validation_and_execution(self, chat):
        with tempfile.TemporaryDirectory() as temp_dir:
            brain = self._isolated_brain(temp_dir)
            bad_date = json.dumps(
                {
                    "steps": [
                        {
                            "action": "reminders.create",
                            "args": {"task": "Standup", "due_at": "tomorrow morning"},
                            "reason": "Bad date format",
                        }
                    ]
                }
            )
            chat.return_value = SimpleNamespace(message=SimpleNamespace(content=bad_date))
            self.assertIn("couldn't stage an executable plan", brain.think("/agent bad reminder"))

            future_due = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 09:30")
            valid = json.dumps(
                {
                    "steps": [
                        {
                            "action": "reminders.create",
                            "args": {"task": "Standup", "due_at": future_due},
                            "reason": "Add standup reminder",
                        },
                        {"action": "reminders.list", "args": {}, "reason": "List reminders"},
                    ]
                }
            )
            chat.return_value = SimpleNamespace(message=SimpleNamespace(content=valid))
            brain.think("/agent add standup reminder")
            reply = brain.think("/approve")
            self.assertIn(f"Saved reminder 1 for {future_due}", reply)
            self.assertIn("Standup", reply)

    def test_executor_noop_commands_return_helpful_messages(self):
        executor = TaskExecutor()
        self.assertIn("No agent plan is active", executor.status())
        self.assertIn("no active agent plan", executor.cancel().lower())
        self.assertIn("No agent plan is active", executor.skip_next())


if __name__ == "__main__":
    unittest.main()
