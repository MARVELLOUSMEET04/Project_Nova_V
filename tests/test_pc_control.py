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

    @patch("app.brain.brain.chat")
    @patch("app.controllers.pc_controller.os.startfile", create=True)
    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_universal_app_open_and_close_folders_and_drives(self, popen, startfile, chat):
        from app.skills.file_search_skill import FileSearchSkill
        from app.skills.skill_manager import SkillManager
        from app.skills.system_control_skill import SystemControlSkill

        closed_apps = []
        closed_windows = []

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lnk = root / "Spotify.lnk"
            lnk.touch()

            controller = PcController(project_root=root, workspace_roots=[root])
            sys_ctrl = SystemControlSkill(
                app_closer=lambda target: (closed_apps.append(target) or f"Closed {target}."),
                window_closer=lambda: (closed_windows.append(True) or "Closed active window."),
            )
            skills = SkillManager()
            skills.register_skill("system_control", sys_ctrl)
            skills.register_skill("file_search", FileSearchSkill(search_roots=[root]))
            brain = Brain(skill_manager=skills, pc_controller=controller, fallback_provider="none")

            with patch.object(PcController, "_find_start_menu_shortcut", return_value=lnk):
                r_app = brain.think("open Spotify")
                self.assertEqual(r_app, "Opened Spotify.")
                startfile.assert_called_with(str(lnk))

            with (
                patch.object(PcController, "_find_start_menu_shortcut", return_value=None),
                patch.object(PcController, "_find_start_app_id", return_value=("whatsapp", "5319275A.WhatsAppDesktop!App")),
            ):
                r_uwp = brain.think("launch WhatsApp")
                self.assertEqual(r_uwp, "Opened whatsapp.")
                popen.assert_called_with(["explorer.exe", r"shell:AppsFolder\5319275A.WhatsAppDesktop!App"], shell=False)

            controller.allowed_folders["downloads"] = root
            self.assertEqual(brain.think("open downloads"), "Opened the downloads folder.")
            self.assertEqual(brain.think("close Chrome please"), "Closed chrome.")
            self.assertEqual(brain.think("quit spotify"), "Closed spotify.")
            self.assertEqual(brain.think("close active window"), "Closed active window.")
            self.assertEqual(closed_apps, ["chrome", "spotify"])
            self.assertEqual(len(closed_windows), 1)
            chat.assert_not_called()

            # Verify safety still blocks CLI flag injection on open_app
            with self.assertRaises(ValueError):
                controller.open_app("spotify --remote-debugging-port=9222")

            # Verify default FileSearchSkill exposes wider media/code types & Pictures/Music/drives
            default_fs = FileSearchSkill()
            self.assertIn(".mp3", default_fs.openable_extensions)
            self.assertIn(".zip", default_fs.openable_extensions)
            self.assertNotIn(".exe", default_fs.openable_extensions)


if __name__ == "__main__":
    unittest.main()
