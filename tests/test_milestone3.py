import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.api.file_share import FileShareManager
from app.brain.brain import Brain
from app.skills.file_editor_skill import FileEditorSkill
from app.skills.skill_manager import SkillManager
from app.skills.system_control_skill import (
    SystemControlSkill,
    VK_MEDIA_NEXT_TRACK,
    VK_MEDIA_PLAY_PAUSE,
    VK_MEDIA_PREV_TRACK,
    VK_VOLUME_DOWN,
    VK_VOLUME_MUTE,
    VK_VOLUME_UP,
)


class FileEditorSkillTests(unittest.TestCase):
    def test_create_append_replace_stage_diff_and_create_backups_on_apply(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            editor = FileEditorSkill(allowed_roots=[root], project_root=root)
            manager = SkillManager()
            manager.register_skill("file_editor", editor)
            brain = Brain(skill_manager=manager, fallback_provider="none")

            # Stage new file — must NOT exist before /file apply.
            staged = brain.think("/file create notes/todo.md: - buy milk")
            target = root / "notes" / "todo.md"
            self.assertIn("Staged new file", staged)
            self.assertIn("+- buy milk", staged)
            self.assertFalse(target.exists())

            applied = brain.think("/file apply")
            self.assertIn("Applied:", applied)
            self.assertEqual(target.read_text(encoding="utf-8"), "- buy milk")

            # Stage append + cancel leaves file unchanged.
            brain.think("/file append notes/todo.md: - call alex")
            self.assertIn("Cancelled", brain.think("/file cancel"))
            self.assertEqual(target.read_text(encoding="utf-8"), "- buy milk")

            # Stage replace + apply creates .bak backup of previous contents.
            replace_preview = brain.think("/file replace notes/todo.md | buy milk => buy oat milk")
            self.assertIn("-- buy milk", replace_preview)
            self.assertIn("+- buy oat milk", replace_preview)
            applied_replace = brain.think("/file apply")
            self.assertIn("backup saved as todo.md.bak", applied_replace)
            self.assertEqual(target.read_text(encoding="utf-8"), "- buy oat milk")
            self.assertEqual((root / "notes" / "todo.md.bak").read_text(encoding="utf-8"), "- buy milk")

    def test_file_editor_blocks_secrets_outside_roots_and_ambiguous_replace(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "dup.txt").write_text("apple\napple\n", encoding="utf-8")
            outside = root.parent / "outside_edit_test.txt"
            outside.write_text("secret", encoding="utf-8")
            try:
                editor = FileEditorSkill(allowed_roots=[root], project_root=root)
                with self.assertRaises(ValueError):
                    editor.execute("stage_create", (".env", "SECRET=1"))
                with self.assertRaises(ValueError):
                    editor.execute("stage_create", ("bin.exe", "MZ"))
                with self.assertRaises(ValueError):
                    editor.execute("stage_append", (str(outside), "x"))
                with self.assertRaisesRegex(ValueError, "2 occurrences"):
                    editor.execute("stage_replace", ("dup.txt", "apple", "pear"))
            finally:
                outside.unlink(missing_ok=True)

    def test_folder_organization_previews_then_moves_safely(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            messy = root / "Downloads"
            messy.mkdir()
            (messy / "photo.png").write_bytes(b"png")
            (messy / "notes.txt").write_text("hi", encoding="utf-8")
            (messy / ".hidden").write_text("ignore", encoding="utf-8")

            editor = FileEditorSkill(allowed_roots=[root], project_root=root)
            preview = editor.execute("stage_organize", str(messy))
            self.assertIn("Images/photo.png", preview)
            self.assertIn("Documents/notes.txt", preview)
            self.assertTrue((messy / "photo.png").exists())

            done = editor.execute("apply")
            self.assertIn("Organized 2 file(s)", done)
            self.assertTrue((messy / "Images" / "photo.png").is_file())
            self.assertTrue((messy / "Documents" / "notes.txt").is_file())
            self.assertTrue((messy / ".hidden").is_file())


class SystemControlSkillTests(unittest.TestCase):
    def test_volume_media_lock_and_screenshot_share_route_through_brain(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            keys_sent: list[tuple[int, int]] = []
            locked: list[bool] = []

            def fake_capture(path: Path) -> Path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"\x89PNG\r\n\x1a\n")
                return path

            share_mgr = FileShareManager(
                database_path=root / "shares.sqlite3",
                search_roots=[root],
                inbox_dir=root / "inbox",
            )
            sys_ctrl = SystemControlSkill(
                key_sender=lambda vk, repeat: keys_sent.append((vk, repeat)),
                locker=lambda: locked.append(True),
                screenshot_taker=fake_capture,
                screenshots_dir=root / "screens",
                file_share_manager=share_mgr,
            )
            manager = SkillManager()
            manager.register_skill("system_control", sys_ctrl)
            brain = Brain(skill_manager=manager, file_share_manager=share_mgr, fallback_provider="none")

            with patch("app.brain.brain.chat") as chat:
                self.assertIn("Turned volume up", brain.think("volume up"))
                self.assertIn("Turned volume down", brain.think("turn down the volume"))
                self.assertIn("mute", brain.think("mute"))
                self.assertIn("play/pause", brain.think("pause music"))
                self.assertIn("next media track", brain.think("next track"))
                self.assertIn("previous media track", brain.think("previous song"))
                self.assertIn("Locked", brain.think("lock my pc"))
                shot_reply = brain.think("take a screenshot and share to phone")
                chat.assert_not_called()

            self.assertEqual(
                keys_sent,
                [
                    (VK_VOLUME_UP, 5),
                    (VK_VOLUME_DOWN, 5),
                    (VK_VOLUME_MUTE, 1),
                    (VK_MEDIA_PLAY_PAUSE, 1),
                    (VK_MEDIA_NEXT_TRACK, 1),
                    (VK_MEDIA_PREV_TRACK, 1),
                ],
            )
            self.assertEqual(locked, [True])
            self.assertIn("shared", shot_reply)
            self.assertEqual(len(share_mgr.list_shares()), 1)


class AgentMilestone3Tests(unittest.TestCase):
    @patch("app.brain.brain.chat")
    def test_agent_can_stage_and_apply_file_creation(self, chat):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manager = SkillManager()
            manager.register_skill("file_editor", FileEditorSkill(allowed_roots=[root], project_root=root))
            brain = Brain(skill_manager=manager, fallback_provider="none")
            chat.return_value = SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(
                        {
                            "steps": [
                                {
                                    "action": "file_edit.create",
                                    "args": {"path": "summary.txt", "content": "Milestone 3 ready"},
                                    "reason": "Create summary file",
                                }
                            ]
                        }
                    )
                )
            )
            review = brain.think("/agent create summary.txt")
            self.assertIn("file_edit.create", review)
            self.assertFalse((root / "summary.txt").exists())

            outcome = brain.think("/approve")
            self.assertIn("Applied:", outcome)
            self.assertEqual((root / "summary.txt").read_text(encoding="utf-8"), "Milestone 3 ready")


if __name__ == "__main__":
    unittest.main()
