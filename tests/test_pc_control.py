import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from unittest.mock import patch

from app.brain.brain import Brain
from app.controllers.pc_controller import PcController


class PcControllerTests(unittest.TestCase):
    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_open_app_uses_allowlisted_command_without_shell(self, popen):
        controller = PcController()
        self.assertEqual(controller.open_app("Calculator"), "Opened calculator.")
        popen.assert_called_once_with(["calc.exe"], shell=False)

    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_only_project_folder_is_allowed(self, popen):
        controller = PcController(project_root="C:/nova-project")
        self.assertEqual(controller.open_folder("project"), "Opened the project folder.")
        self.assertEqual(popen.call_args.args[0][0], "explorer.exe")
        self.assertEqual(popen.call_args.args[0][1], str(controller.project_root))
        self.assertFalse(popen.call_args.kwargs["shell"])

    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_unapproved_app_is_rejected(self, popen):
        with self.assertRaises(ValueError):
            PcController().open_app("powershell -Command Remove-Item")
        popen.assert_not_called()

    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_vscode_launch_uses_fixed_project_path(self, popen):
        with tempfile.TemporaryDirectory() as temporary_directory:
            executable = Path(temporary_directory) / "Code.exe"
            executable.touch()
            controller = PcController(
                project_root="C:/nova-project",
                vscode_executable=executable,
            )

            self.assertEqual(
                controller.open_project_in_vscode(),
                "Opened the NOVA project in VS Code.",
            )
            popen.assert_called_once_with(
                [str(executable.resolve()), "--new-window", str(controller.project_root)],
                shell=False,
            )

    @patch("app.controllers.pc_controller.webbrowser.open", return_value=True)
    def test_open_website_adds_https_and_uses_default_browser(self, open_browser):
        self.assertEqual(
            PcController.open_website("example.com"),
            "Opened https://example.com in your browser.",
        )
        open_browser.assert_called_once_with("https://example.com", new=2)

    @patch("app.controllers.pc_controller.webbrowser.open")
    def test_open_website_rejects_non_web_schemes(self, open_browser):
        with self.assertRaises(ValueError):
            PcController.open_website("javascript:alert(1)")
        open_browser.assert_not_called()

    @patch("app.brain.brain.chat")
    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_explicit_open_request_uses_local_skill(self, popen, chat):
        brain = Brain(fallback_provider="none")
        reply = brain.think("open calculator")
        self.assertEqual(reply, "Opened calculator.")
        popen.assert_called_once_with(["calc.exe"], shell=False)
        chat.assert_not_called()

    @patch("app.brain.brain.chat")
    def test_project_in_vscode_request_routes_to_controller(self, chat):
        controller = Mock()
        controller.open_project_in_vscode.return_value = "Opened the NOVA project in VS Code."
        brain = Brain(fallback_provider="none", pc_controller=controller)

        self.assertEqual(
            brain.think("open my NOVA project in VS Code"),
            "Opened the NOVA project in VS Code.",
        )
        controller.open_project_in_vscode.assert_called_once()
        chat.assert_not_called()

    @patch("app.brain.brain.chat")
    @patch("app.controllers.pc_controller.webbrowser.open", return_value=True)
    def test_website_request_routes_locally_without_ai(self, open_browser, chat):
        brain = Brain(fallback_provider="none")
        reply = brain.think("open website example.com")
        self.assertEqual(reply, "Opened https://example.com in your browser.")
        open_browser.assert_called_once_with("https://example.com", new=2)
        chat.assert_not_called()

    @patch("app.controllers.pc_controller.webbrowser.open", return_value=True)
    def test_play_youtube_video_resolves_watch_id_and_falls_back_to_search(self, open_browser):
        controller = PcController()
        watch_reply = controller.play_youtube_video(
            "lofi beats",
            page_fetcher=lambda _url: '<html>"videoId":"abcDEF_1234"</html>',
        )
        self.assertIn("https://www.youtube.com/watch?v=abcDEF_1234", watch_reply)
        open_browser.assert_called_with("https://www.youtube.com/watch?v=abcDEF_1234", new=2)

        search_reply = controller.play_youtube_video(
            "lofi beats",
            page_fetcher=lambda _url: "",
        )
        self.assertIn("https://www.youtube.com/results?search_query=lofi+beats", search_reply)
        open_browser.assert_called_with("https://www.youtube.com/results?search_query=lofi+beats", new=2)

    @patch.object(PcController, "_fetch_youtube_search_html", return_value='"videoId":"xyz123_ABCD"')
    @patch("app.controllers.pc_controller.webbrowser.open", return_value=True)
    @patch("app.brain.brain.chat")
    def test_brain_plays_local_video_or_youtube_on_laptop(self, chat, open_browser, _fetch):
        import os
        from types import SimpleNamespace
        from app.skills.file_search_skill import FileSearchSkill
        from app.skills.skill_manager import SkillManager

        chat.return_value = SimpleNamespace(message=SimpleNamespace(content="Let's play!"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = root / "vacation_clip.mp4"
            clip.touch()
            (root / "notes.txt").write_text("unrelated", encoding="utf-8")

            skills = SkillManager()
            skills.register_skill("file_search", FileSearchSkill(search_roots=[root]))
            brain = Brain(skill_manager=skills, fallback_provider="none")

            with patch.object(os, "startfile", create=True) as startfile:
                local_reply = brain.think("play vacation clip")
                self.assertIn("Playing", local_reply)
                startfile.assert_called_once_with(str(clip.resolve()))
                open_browser.assert_not_called()

            yt_reply = brain.think("play lofi hip hop on youtube")
            self.assertIn("Playing 'lofi hip hop' on YouTube", yt_reply)
            open_browser.assert_called_with("https://www.youtube.com/watch?v=xyz123_ABCD", new=2)

            fallback_reply = brain.think("play a game with me")
            self.assertEqual(fallback_reply, "Let's play!")
            chat.assert_called_once()

    @patch("app.brain.brain.chat")
    @patch("app.controllers.pc_controller.webbrowser.open", return_value=True)
    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_open_browser_chrome_settings_and_sites_execute_without_llm(self, popen, open_browser, chat):
        controller = PcController()
        brain = Brain(fallback_provider="none", pc_controller=controller)

        with patch.object(PcController, "_find_browser", return_value=Path("C:/Browser/chrome.exe")):
            reply = brain.think("open browser please")
            self.assertEqual(reply, "Opened browser.")
            popen.assert_called_with([str(Path("C:/Browser/chrome.exe"))], shell=False)

        with patch.object(PcController, "_find_browser", return_value=None):
            reply_fallback = brain.think("can you open my web browser on my laptop")
            self.assertEqual(reply_fallback, "Opened your default browser.")
            open_browser.assert_called_with("https://www.google.com", new=2)

        yt_reply = brain.think("open youtube")
        self.assertEqual(yt_reply, "Opened https://www.youtube.com in your browser.")
        open_browser.assert_called_with("https://www.youtube.com", new=2)

        settings_reply = brain.think("open settings")
        self.assertEqual(settings_reply, "Opened settings.")
        chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
