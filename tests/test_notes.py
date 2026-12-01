import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.brain.brain import Brain
from app.memory.long_term import LongTermMemory
from app.notes.note_store import NoteStore
from app.notes.notes_skill import NotesSkill
from app.skills.skill_manager import SkillManager


class NoteStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_directory.name) / "notes.sqlite3"
        self.store = NoteStore(self.database)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_notes_persist_search_read_and_delete(self):
        note_id = self.store.create("Shopping", "Milk, eggs, and rice")
        reopened = NoteStore(self.database)

        self.assertEqual(reopened.search("eggs")[0]["id"], note_id)
        self.assertEqual(reopened.get(note_id)["content"], "Milk, eggs, and rice")
        self.assertTrue(reopened.delete(note_id))
        self.assertFalse(reopened.delete(note_id))
        self.assertEqual(reopened.search(), [])

    def test_note_content_is_validated(self):
        with self.assertRaises(ValueError):
            self.store.create("", "body")
        with self.assertRaises(ValueError):
            self.store.create("title", " ")
        with self.assertRaises(ValueError):
            self.store.create("title", "x" * 20_001)

    def test_brain_routes_explicit_note_commands_locally(self):
        memory = LongTermMemory(Path(self.temp_directory.name) / "memory.sqlite3")
        manager = SkillManager()
        manager.register_skill("notes", NotesSkill(self.store))
        brain = Brain(
            skill_manager=manager,
            memory_store=memory,
            primary_provider="ollama",
            fallback_provider="none",
            gemini_provider=Mock(),
        )

        result = brain.think("save note titled NOVA test: This stays on my PC")

        self.assertIn("Saved note", result)
        self.assertEqual(self.store.search("PC")[0]["title"], "NOVA test")
        self.assertIn("This stays on my PC", brain.think("read note 1"))


if __name__ == "__main__":
    unittest.main()
