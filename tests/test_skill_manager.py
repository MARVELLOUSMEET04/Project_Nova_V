import unittest

from app.skills.skill_manager import SkillManager


class SkillManagerTests(unittest.TestCase):
    def test_skill_names_are_normalized_and_executable(self):
        class ExampleSkill:
            def execute(self):
                return "ok"

        manager = SkillManager()
        manager.register_skill("  Example  ", ExampleSkill())
        self.assertEqual(manager.execute_skill("EXAMPLE"), "ok")

    def test_registration_rejects_invalid_entries(self):
        manager = SkillManager()

        with self.assertRaises(ValueError):
            manager.register_skill("  ", object())
        with self.assertRaises(TypeError):
            manager.register_skill("invalid", object())
        with self.assertRaises(KeyError):
            manager.execute_skill("missing")


if __name__ == "__main__":
    unittest.main()
