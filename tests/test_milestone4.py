import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.brain.brain import Brain
from app.brain.providers import GeminiProvider
from app.controllers.pc_controller import PcController
from app.skills.coding_skill import CodingSkill
from app.skills.skill_manager import SkillManager
from app.skills.system_control_skill import SystemControlSkill
from app.skills.vision_skill import VisionSkill


class VisionSkillTests(unittest.TestCase):
    def test_vision_skill_uses_local_ollama_vision_when_configured_and_falls_back_to_gemini(self):
        ollama_calls = []

        def fake_ollama_chat(model, messages):
            ollama_calls.append((model, messages))
            return SimpleNamespace(message=SimpleNamespace(content="Local vision sees a diagram."))

        gemini = Mock()
        vision = VisionSkill(
            gemini_provider=gemini,
            ollama_chat=fake_ollama_chat,
            vision_model="qwen2.5vl",
        )
        reply = vision.analyze_bytes(b"\x89PNG\r\n", "image/png", "What is this?")
        self.assertIn("Local vision sees a diagram", reply)
        self.assertEqual(ollama_calls[0][0], "qwen2.5vl")
        self.assertEqual(
            ollama_calls[0][1][1]["images"][0],
            base64.b64encode(b"\x89PNG\r\n").decode("ascii"),
        )
        gemini.analyze_image.assert_not_called()

        # Fallback to Gemini if local vision model errors
        def broken_ollama(**_kwargs):
            raise ConnectionError("offline")

        gemini.analyze_image.return_value = "Gemini vision sees a chart."
        fallback_vision = VisionSkill(
            gemini_provider=gemini,
            ollama_chat=broken_ollama,
            vision_model="qwen2.5vl",
        )
        self.assertEqual(
            fallback_vision.analyze_bytes(b"\x89PNG\r\n", "image/png", "Describe"),
            "Gemini vision sees a chart.",
        )

    def test_see_command_captures_screenshot_and_analyzes_it_safely(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            def fake_capture(path: Path) -> Path:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"\x89PNG\r\n\x1a\n")
                return path

            gemini = Mock()
            gemini.analyze_image.return_value = "A VS Code editor window with Python tests."
            sys_ctrl = SystemControlSkill(
                screenshot_taker=fake_capture,
                screenshots_dir=root / "screens",
            )
            vision = VisionSkill(
                gemini_provider=gemini,
                allowed_roots=[root],
                project_root=root,
                vision_model="",
            )
            manager = SkillManager()
            manager.register_skill("system_control", sys_ctrl)
            manager.register_skill("vision", vision)
            brain = Brain(skill_manager=manager, gemini_provider=gemini, fallback_provider="none")

            reply = brain.think("/see What window is open?")
            self.assertEqual(reply, "A VS Code editor window with Python tests.")
            gemini.analyze_image.assert_called_once()

            r2 = brain.think("what's on the screen")
            self.assertEqual(r2, "A VS Code editor window with Python tests.")
            r3 = brain.think("can you see what's on my laptop screen right now")
            self.assertEqual(r3, "A VS Code editor window with Python tests.")
            self.assertEqual(gemini.analyze_image.call_count, 3)

    def test_vision_rejects_outside_roots_and_non_images(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            txt = root / "notes.txt"
            txt.write_text("hi", encoding="utf-8")
            outside = root.parent / "outside_vision_test.png"
            outside.write_bytes(b"\x89PNG")
            try:
                vision = VisionSkill(allowed_roots=[root], project_root=root, vision_model="")
                with self.assertRaises(ValueError):
                    vision.analyze_path(str(txt), "read")
                with self.assertRaises(ValueError):
                    vision.analyze_path(str(outside), "read")
            finally:
                outside.unlink(missing_ok=True)

    @patch("app.brain.providers.urlopen")
    def test_gemini_provider_analyze_image_sends_inline_data(self, urlopen_mock):
        response = Mock()
        response.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "Looks like a laptop."}]}}]}
        ).encode("utf-8")
        cm = Mock()
        cm.__enter__ = Mock(return_value=response)
        cm.__exit__ = Mock(return_value=False)
        urlopen_mock.return_value = cm

        provider = GeminiProvider(api_key="test-key", model="gemini-3.8-flash")
        reply = provider.analyze_image(b"abc", "image/png", "What is this?", "System prompt")
        self.assertEqual(reply, "Looks like a laptop.")
        sent_body = json.loads(urlopen_mock.call_args.args[0].data.decode("utf-8"))
        parts = sent_body["contents"][0]["parts"]
        self.assertEqual(parts[1]["inlineData"]["mimeType"], "image/png")
        self.assertEqual(parts[1]["inlineData"]["data"], base64.b64encode(b"abc").decode("ascii"))


class CodingSkillTests(unittest.TestCase):
    def test_coding_inspect_test_and_plan_route_through_brain(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            proj = root / "SamplePy"
            proj.mkdir()
            (proj / "main.py").write_text("print('hi')", encoding="utf-8")
            (proj / "tests").mkdir()

            commands_run: list[tuple[list[str], Path]] = []

            def fake_runner(cmd: list[str], cwd: Path, _timeout: int) -> tuple[int, str]:
                commands_run.append((cmd, cwd))
                return 0, "Ran 3 tests in 0.01s\nOK"

            controller = PcController(project_root=proj, workspace_roots=[root])
            coding = CodingSkill(controller=controller, runner=fake_runner)
            manager = SkillManager()
            manager.register_skill("coding", coding)
            brain = Brain(skill_manager=manager, pc_controller=controller, fallback_provider="none")

            inspect_reply = brain.think("/code inspect")
            self.assertIn("Project: SamplePy", inspect_reply)
            self.assertIn("Python unittest", inspect_reply)

            test_reply = brain.think("/code test")
            self.assertIn("PASSED", test_reply)
            self.assertIn("Ran 3 tests", test_reply)
            self.assertEqual(commands_run[0][1], proj.resolve())
            self.assertIn("unittest", commands_run[0][0])

            with patch("app.brain.brain.chat") as chat:
                chat.return_value = SimpleNamespace(
                    message=SimpleNamespace(content="1. Read main.py.\n2. Run /code test.")
                )
                plan_reply = brain.think("/code plan add greeting flag")
                self.assertIn("Read main.py", plan_reply)
                self.assertIn("SamplePy", chat.call_args.kwargs["messages"][1]["content"])

    @patch("app.brain.brain.chat")
    def test_agent_can_inspect_and_test_project_with_confirmation(self, chat):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            proj = root / "DemoProj"
            proj.mkdir()
            (proj / "tests").mkdir()
            controller = PcController(project_root=proj, workspace_roots=[root])
            coding = CodingSkill(controller=controller, runner=lambda *_a: (0, "OK"))
            manager = SkillManager()
            manager.register_skill("coding", coding)
            brain = Brain(skill_manager=manager, pc_controller=controller, fallback_provider="none")

            chat.return_value = SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(
                        {
                            "steps": [
                                {"action": "coding.inspect", "args": {"project": ""}, "reason": "Inspect repo"},
                                {"action": "coding.test", "args": {"project": ""}, "reason": "Run unit tests"},
                            ]
                        }
                    )
                )
            )
            review = brain.think("/agent inspect and test project")
            self.assertIn("coding.inspect", review)
            self.assertIn("coding.test", review)
            result = brain.think("/approve")
            self.assertIn("PASSED", result)


if __name__ == "__main__":
    unittest.main()
