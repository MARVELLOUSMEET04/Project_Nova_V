import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.brain.brain import Brain
from app.memory.conversation_store import ConversationStore
from app.memory.knowledge_base import KnowledgeBase
from app.skills.clipboard_skill import ClipboardSkill
from app.skills.skill_manager import SkillManager
from app.skills.weather_skill import WeatherSkill


class ClipboardSkillTests(unittest.TestCase):
    def test_clipboard_read_write_clear_and_brain_routing(self):
        state = {"text": ""}
        skill = ClipboardSkill(
            get_clipboard=lambda: state["text"],
            set_clipboard=lambda value: state.__setitem__("text", value),
        )
        manager = SkillManager()
        manager.register_skill("clipboard", skill)
        brain = Brain(skill_manager=manager, fallback_provider="none")

        self.assertEqual(brain.think("read clipboard"), "Your clipboard is empty.")
        self.assertEqual(brain.think("Can you read the clipboard?"), "Your clipboard is empty.")
        self.assertEqual(brain.think("/clipboard"), "Your clipboard is empty.")
        self.assertIn("Copied 11 character(s)", brain.think("copy to clipboard: hello world"))
        self.assertEqual(state["text"], "hello world")
        self.assertIn("hello world", brain.think("what's in my clipboard"))
        self.assertIn("hello world", brain.think("check my clipboard"))
        self.assertEqual(brain.think("clear the clipboard"), "Cleared your clipboard.")
        self.assertEqual(state["text"], "")

    def test_clipboard_rejects_oversized_writes(self):
        skill = ClipboardSkill(get_clipboard=lambda: "", set_clipboard=lambda _v: None)
        with self.assertRaises(ValueError):
            skill.execute("write", "x" * 4001)


class WeatherSkillTests(unittest.TestCase):
    def test_weather_skill_formats_forecast_and_routes_through_brain(self):
        def fake_fetch(url: str):
            if "geocoding-api" in url:
                return {
                    "results": [
                        {
                            "name": "Mumbai",
                            "admin1": "Maharashtra",
                            "country": "India",
                            "latitude": 19.07,
                            "longitude": 72.87,
                        }
                    ]
                }
            return {
                "current": {
                    "temperature_2m": 29.4,
                    "apparent_temperature": 32.0,
                    "relative_humidity_2m": 68,
                    "weather_code": 2,
                    "wind_speed_10m": 14.5,
                },
                "daily": {"temperature_2m_max": [31.2], "temperature_2m_min": [24.8]},
            }

        manager = SkillManager()
        manager.register_skill("weather", WeatherSkill(fetch_json=fake_fetch))
        brain = Brain(skill_manager=manager, fallback_provider="none")

        with patch("app.brain.brain.chat") as chat:
            reply = brain.think("What's the weather in Mumbai?")
            chat.assert_not_called()

        self.assertIn("Weather for Mumbai, Maharashtra, India", reply)
        self.assertIn("Partly cloudy", reply)
        self.assertIn("29.4°C", reply)
        self.assertIn("24.8°C to 31.2°C", reply)

    def test_weather_handles_unknown_location_and_network_error(self):
        not_found = WeatherSkill(fetch_json=lambda _url: {"results": []})
        self.assertIn("couldn't find a location", not_found.execute("Atlantis"))

        def offline(_url: str):
            raise OSError("network down")

        failed = WeatherSkill(fetch_json=offline)
        self.assertIn("Couldn't reach the weather service", failed.execute("Delhi"))


class KnowledgeRagTests(unittest.TestCase):
    def test_knowledge_base_indexes_approved_files_excludes_secrets_and_answers_rag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            docs = root / "docs"
            docs.mkdir()
            (docs / "guide.md").write_text(
                "NOVA uses SQLite FTS5 for local document retrieval and keeps API keys in .env.",
                encoding="utf-8",
            )
            (root / ".env").write_text("GEMINI_API_KEY=super-secret-value", encoding="utf-8")
            outside = root.parent / "outside_secret_test.txt"
            outside.write_text("outside", encoding="utf-8")
            try:
                kb = KnowledgeBase(
                    database_path=root / "kb.sqlite3",
                    allowed_roots=[root],
                )
                with self.assertRaises(ValueError):
                    kb.index_path(outside)

                brain = Brain(knowledge_base=kb, fallback_provider="none")
                indexed_msg = brain.think(f"/kb index {root}")
                self.assertIn("Indexed 1 file(s)", indexed_msg)

                listed = brain.think("/kb list")
                self.assertIn("guide.md", listed)
                self.assertNotIn(".env", listed)

                searched = brain.think("/kb search SQLite FTS5?")
                self.assertIn("guide.md", searched)

                with patch("app.brain.brain.chat") as chat:
                    chat.return_value = SimpleNamespace(
                        message=SimpleNamespace(content="NOVA uses SQLite FTS5 [1] (guide.md).")
                    )
                    answer = brain.think("/ask How does NOVA retrieve local documents?")
                    self.assertIn("SQLite FTS5", answer)
                    prompt_sent = chat.call_args.kwargs["messages"][1]["content"]
                    self.assertIn("guide.md", prompt_sent)
                    self.assertNotIn("super-secret-value", prompt_sent)

                self.assertIn("Cleared", brain.think("/kb clear"))
                self.assertIn("couldn't find any indexed documents", brain.think("/ask anything"))
            finally:
                outside.unlink(missing_ok=True)


class ConversationStoreTests(unittest.TestCase):
    def test_sessions_save_list_load_delete_across_brain_instances(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "conversations.sqlite3"
            store = ConversationStore(db_path)

            first_brain = Brain(conversation_store=store, fallback_provider="none")
            with patch(
                "app.brain.brain.chat",
                return_value=SimpleNamespace(message=SimpleNamespace(content="I am NOVA.")),
            ):
                first_brain.think("Who are you?")

            saved_msg = first_brain.think("/session save intro-chat")
            self.assertIn("Saved conversation [1] 'intro-chat'", saved_msg)

            second_brain = Brain(conversation_store=ConversationStore(db_path), fallback_provider="none")
            self.assertIn("intro-chat", second_brain.think("/session list"))
            loaded_msg = second_brain.think("/session load intro-chat")
            self.assertIn("Loaded conversation [1] 'intro-chat'", loaded_msg)
            self.assertTrue(
                any(m["content"] == "I am NOVA." for m in second_brain.messages)
            )

            fresh_msg = second_brain.think("/session new")
            self.assertIn("fresh conversation", fresh_msg)
            self.assertEqual(len(second_brain.messages), 1)

            deleted_msg = second_brain.think("/session delete 1")
            self.assertIn("Deleted saved conversation", deleted_msg)
            self.assertIn("No saved conversations yet", second_brain.think("/session list"))

    def test_upsert_thread_persists_lists_and_reloads_auto_saved_chats(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "conversations.sqlite3"
            store = ConversationStore(db_path)

            meta = store.upsert_thread(
                "thread-abc",
                [
                    {"role": "system", "content": "ignored"},
                    {"role": "user", "content": "Find budget spreadsheet on my laptop"},
                    {"role": "assistant", "content": "Opened budget.xlsx."},
                ],
            )
            self.assertIsNotNone(meta)
            self.assertEqual(meta["thread_key"], "thread-abc")

            store.upsert_thread(
                "thread-abc",
                [
                    {"role": "user", "content": "Find budget spreadsheet on my laptop"},
                    {"role": "assistant", "content": "Opened budget.xlsx."},
                    {"role": "user", "content": "Thanks!"},
                    {"role": "assistant", "content": "You're welcome!"},
                ],
            )
            items = store.list()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["turn_count"], 4)
            self.assertIn("welcome", items[0]["preview"])

            loaded = store.load("thread-abc")
            self.assertIsNotNone(loaded)
            self.assertEqual(len(loaded["messages"]), 4)


class AgentNewActionTests(unittest.TestCase):
    @patch("app.brain.brain.chat")
    def test_agent_can_stage_and_run_weather_action(self, chat):
        manager = SkillManager()
        manager.register_skill(
            "weather",
            WeatherSkill(
                fetch_json=lambda url: (
                    {"results": [{"name": "Pune", "country": "India", "latitude": 18.5, "longitude": 73.8}]}
                    if "geocoding" in url
                    else {
                        "current": {
                            "temperature_2m": 27.0,
                            "apparent_temperature": 28.0,
                            "relative_humidity_2m": 55,
                            "weather_code": 0,
                            "wind_speed_10m": 8.0,
                        },
                        "daily": {"temperature_2m_max": [30.0], "temperature_2m_min": [20.0]},
                    }
                )
            ),
        )
        brain = Brain(skill_manager=manager, fallback_provider="none")
        chat.return_value = SimpleNamespace(
            message=SimpleNamespace(
                content=json.dumps(
                    {"steps": [{"action": "weather.get", "args": {"location": "Pune"}, "reason": "Check Pune weather"}]}
                )
            )
        )
        review = brain.think("/agent check weather in Pune")
        self.assertIn("weather.get", review)
        result = brain.think("/approve")
        self.assertIn("Weather for Pune, India: Clear sky, 27.0°C", result)


if __name__ == "__main__":
    unittest.main()
