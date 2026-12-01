import tempfile
import unittest
from pathlib import Path

from app.memory.long_term import LongTermMemory


class LongTermMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_directory.name) / "memories.sqlite3"
        self.memory = LongTermMemory(self.database)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_memories_persist_search_and_can_be_forgotten(self):
        memory_id = self.memory.remember("My NOVA project uses Python")
        self.assertEqual(self.memory.search("Python")[0]["content"], "My NOVA project uses Python")

        reopened = LongTermMemory(self.database)
        self.assertEqual(reopened.search()[0]["id"], memory_id)
        self.assertTrue(reopened.forget(memory_id))
        self.assertFalse(reopened.forget(memory_id))
        self.assertEqual(reopened.search(), [])

    def test_memory_input_is_validated(self):
        with self.assertRaises(ValueError):
            self.memory.remember("   ")
        with self.assertRaises(ValueError):
            self.memory.remember("x" * 2001)
        with self.assertRaises(ValueError):
            self.memory.search(limit=0)


if __name__ == "__main__":
    unittest.main()
