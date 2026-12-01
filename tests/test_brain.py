import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ollama import RequestError, ResponseError

from app.brain.brain import Brain
from app.brain.prompts import SYSTEM_PROMPT
from app.brain.providers import GeminiProviderError
from app.memory.long_term import LongTermMemory


class BrainTests(unittest.TestCase):
    def setUp(self):
        self.brain = Brain(fallback_provider="none")

    @patch("app.brain.brain.chat")
    def test_general_chat_receives_system_prompt_and_session_history(self, chat):
        chat.side_effect = [
            SimpleNamespace(message=SimpleNamespace(content="First reply")),
            SimpleNamespace(message=SimpleNamespace(content="Second reply")),
        ]

        self.brain.think("My project is NOVA")
        self.brain.think("What is my project?")

        messages = chat.call_args.kwargs["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": SYSTEM_PROMPT})
        self.assertEqual(messages[1]["content"], "My project is NOVA")
        self.assertEqual(messages[2], {"role": "assistant", "content": "First reply"})
        self.assertEqual(messages[3]["content"], "What is my project?")

    @patch("app.brain.brain.chat")
    def test_time_and_date_requests_use_skills(self, chat):
        self.assertTrue(self.brain.think("What time is it?").startswith("The current time is "))
        self.assertTrue(self.brain.think("What's today's date?").startswith("Today is "))
        chat.assert_not_called()

    @patch("app.brain.brain.chat")
    def test_calculator_handles_arithmetic_without_model(self, chat):
        self.assertEqual(self.brain.think("Calculate 18 * (4 + 2)"), "108")
        self.assertIn("couldn't calculate", self.brain.think("calculate 5 / 0").lower())
        chat.assert_not_called()

    @patch("app.brain.brain.chat", side_effect=ConnectionError("offline"))
    def test_connection_error_is_actionable_and_kept_in_history(self, chat):
        reply = self.brain.think("Hello")
        self.assertIn("Start the Ollama app or service", reply)
        self.assertEqual(self.brain.messages[-1]["content"], reply)

    @patch(
        "app.brain.brain.chat",
        side_effect=ResponseError("model not found", status_code=404),
    )
    def test_missing_model_error_includes_install_command(self, chat):
        self.assertIn("ollama pull qwen2.5:3b", self.brain.think("Hello"))

    def test_model_can_be_switched(self):
        self.brain.set_model("qwen2.5:7b")
        self.assertEqual(self.brain.model, "qwen2.5:7b")
        with self.assertRaises(ValueError):
            self.brain.set_model("  ")
        self.assertEqual(self.brain.model, "qwen2.5:7b")

    @patch("app.brain.brain.chat")
    def test_plan_command_uses_review_only_planner_prompt(self, chat):
        chat.return_value = SimpleNamespace(
            message=SimpleNamespace(content="1. Review the notes.\n2. Sort them.")
        )

        reply = self.brain.think("/plan organize my NOVA project notes")

        self.assertIn("1. Review", reply)
        system_message = chat.call_args.kwargs["messages"][0]["content"]
        self.assertIn("Do not execute tools or actions", system_message)
        self.assertEqual(self.brain.messages[-2]["content"], "/plan organize my NOVA project notes")

    @patch("app.brain.brain.chat")
    def test_empty_or_oversized_plan_goal_does_not_call_ai(self, chat):
        self.assertIn("Add a goal", self.brain.think("/plan"))
        self.assertIn("under 1000 characters", self.brain.think("/plan " + "x" * 1001))
        chat.assert_not_called()

    @patch("app.brain.brain.chat", side_effect=ConnectionError("offline"))
    def test_plan_does_not_use_gemini_when_local_ollama_is_unavailable(self, chat):
        gemini = Mock()
        brain = Brain(gemini_provider=gemini)

        reply = brain.think("/plan prepare a study schedule")

        self.assertIn("Ollama", reply)
        gemini.generate.assert_not_called()

    @patch("app.brain.brain.chat", side_effect=ConnectionError("offline"))
    def test_ollama_failure_falls_back_to_gemini(self, chat):
        gemini = Mock()
        gemini.generate.return_value = "Gemini replied"
        brain = Brain(
            primary_provider="ollama",
            fallback_provider="gemini",
            gemini_provider=gemini,
        )

        self.assertEqual(brain.think("Hello"), "Gemini replied")
        gemini.generate.assert_called_once()

    @patch(
        "app.brain.brain.chat",
        return_value=SimpleNamespace(message=SimpleNamespace(content="Ollama replied")),
    )
    def test_gemini_failure_falls_back_to_ollama(self, chat):
        gemini = Mock()
        gemini.generate.side_effect = GeminiProviderError("offline")
        brain = Brain(
            primary_provider="gemini",
            fallback_provider="ollama",
            gemini_provider=gemini,
        )

        self.assertEqual(brain.think("Hello"), "Ollama replied")
        chat.assert_called_once()

    @patch("app.brain.brain.chat")
    def test_explicit_memories_persist_and_can_be_forgotten(self, chat):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "memories.sqlite3"
            self.brain = Brain(memory_store=LongTermMemory(database), fallback_provider="none")

            saved = self.brain.think("Remember that I prefer Python")
            self.assertIn("I'll remember that", saved)
            self.assertIn("I prefer Python", self.brain.think("recall Python"))

            next_session = Brain(memory_store=LongTermMemory(database), fallback_provider="none")
            self.assertIn("I prefer Python", next_session.think("what do you remember"))
            memory_id = int(saved.split("Memory ")[1].rstrip(")"))
            self.assertIn(f"I forgot memory {memory_id}", next_session.think(f"forget memory {memory_id}"))
            self.assertIn("don't have any", next_session.think("recall"))

        chat.assert_not_called()

    @patch("app.brain.brain.chat", side_effect=RequestError("bad request"))
    def test_request_error_is_reported_without_crashing(self, chat):
        self.assertIn("Ollama rejected that request", self.brain.think("Hello"))

    @patch("app.brain.brain.chat")
    def test_request_stop_cancels_in_flight_generation_and_skips_fallback_and_history(self, chat):
        gemini = Mock()
        brain = Brain(
            primary_provider="ollama",
            fallback_provider="gemini",
            gemini_provider=gemini,
        )

        def slow_chat(**_kwargs):
            brain.request_stop()
            raise ConnectionError("aborted")

        chat.side_effect = slow_chat
        reply = brain.think("Mistaken long question")
        self.assertEqual(reply, "Response stopped.")
        gemini.generate.assert_not_called()
        self.assertEqual(len(brain.messages), 1)


if __name__ == "__main__":
    unittest.main()
