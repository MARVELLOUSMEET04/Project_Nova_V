import json
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.brain.brain import Brain
from app.speech.voice_manager import VoiceUnavailableError
from app.ui.desktop import NovaDesktopApp
from app.utils.runtime_commands import RuntimeSession


class RuntimeSessionTests(unittest.TestCase):
    def test_model_and_provider_commands(self):
        brain = Brain(primary_provider="ollama", fallback_provider="gemini", gemini_provider=Mock())
        session = RuntimeSession(brain=brain, voice=Mock())

        self.assertIn("Active model:", session.handle_input("/model").reply)
        switched = session.handle_input("/model qwen2.5:7b")
        self.assertTrue(switched.refresh_ui)
        self.assertEqual(brain.model, "qwen2.5:7b")

        provider_info = session.handle_input("/provider")
        self.assertIn("Primary: ollama; fallback: gemini", provider_info.reply)
        provider_switch = session.handle_input("/provider gemini")
        self.assertTrue(provider_switch.refresh_ui)
        self.assertEqual(brain.primary_provider, "gemini")

    def test_voice_and_listen_commands(self):
        brain = Brain(fallback_provider="none")
        voice = Mock()
        voice.duration = 8
        voice.listen_once.return_value = "What time is it?"
        session = RuntimeSession(brain=brain, voice=voice)

        on_res = session.handle_input("/voice on")
        self.assertTrue(session.voice_replies_enabled)
        self.assertIn("Spoken replies are on", on_res.reply)

        listen_res = session.handle_input("/listen")
        self.assertEqual(listen_res.transcript, "What time is it?")
        self.assertTrue(listen_res.reply.startswith("The current time is "))
        self.assertTrue(listen_res.speak)

        voice.speak.side_effect = VoiceUnavailableError("TTS unavailable")
        err = session.speak_if_enabled("Hello")
        self.assertEqual(err, "TTS unavailable")
        self.assertFalse(session.voice_replies_enabled)

    def test_server_lifecycle_and_exit(self):
        brain = Brain(fallback_provider="none")
        fake_server = Mock()
        fake_server.is_running = True
        fake_server.start.return_value = "https://127.0.0.1:8765"
        factory = Mock(return_value=fake_server)

        session = RuntimeSession(brain=brain, voice=Mock(), api_server_factory=factory)
        started = session.handle_input("/server start")
        self.assertIn("https://127.0.0.1:8765", started.reply)
        self.assertIn("running", session.handle_input("/server").reply)

        status = session.handle_input("/status")
        self.assertIn("NOVA status", status.reply)

        bye = session.handle_input("exit")
        self.assertTrue(bye.exit_requested)
        fake_server.stop.assert_called_once()

    def test_hands_free_toggle_pauses_during_tts_and_stops_on_shutdown(self):
        brain = Brain(fallback_provider="none")
        voice = Mock()
        fake_listener = Mock()
        fake_listener.is_running = False

        def mark_started():
            fake_listener.is_running = True

        def mark_stopped():
            fake_listener.is_running = False

        fake_listener.start.side_effect = mark_started
        fake_listener.stop.side_effect = mark_stopped
        factory = Mock(return_value=fake_listener)

        session = RuntimeSession(brain=brain, voice=voice, hands_free_factory=factory)
        session.configure_hands_free(on_command=lambda _cmd: None)

        res_on = session.handle_input("/handsfree on")
        self.assertIn("Hands-free mode is on", res_on.reply)
        self.assertTrue(session.hands_free_enabled)

        session.handle_input("/voice on")
        session.speak_if_enabled("Hi there")
        fake_listener.set_speaking.assert_any_call(True)
        fake_listener.set_speaking.assert_any_call(False)

        self.assertIn("Hands-free wake listener", session.handle_input("/status").reply)

        res_off = session.handle_input("/handsfree off")
        self.assertIn("Hands-free mode is off", res_off.reply)
        self.assertFalse(session.hands_free_enabled)

        session.handle_input("/handsfree on")
        session.shutdown()
        self.assertFalse(session.hands_free_enabled)


class DesktopUiTests(unittest.TestCase):
    def _create_hidden_app(self, brain: Brain, session: RuntimeSession) -> NovaDesktopApp:
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        root.withdraw()
        return NovaDesktopApp(root=root, brain=brain, reminder_interval_ms=60_000, session=session)

    @patch("app.brain.brain.chat")
    def test_desktop_controls_and_agent_bar_update_from_session(self, chat):
        chat.return_value = SimpleNamespace(
            message=SimpleNamespace(
                content=json.dumps(
                    {"steps": [{"action": "date.today", "args": {}, "reason": "Check date"}]}
                )
            )
        )
        brain = Brain(fallback_provider="none")
        voice = Mock()
        voice.duration = 8
        session = RuntimeSession(brain=brain, voice=voice)
        app = self._create_hidden_app(brain, session)
        try:
            # Initially no pending agent plan
            self.assertEqual(app.agent_bar.winfo_manager(), "")

            # Run /model via worker helper and poll result
            result, voice_err = app._run_turn("/model llama3.2:3b")
            self.assertIsNone(voice_err)
            self.assertIn("llama3.2:3b", result.reply)
            app._refresh_controls()
            self.assertEqual(app.model_var.get(), "llama3.2:3b")
            self.assertIn("llama3.2:3b", app.subtitle_var.get())

            # Toggle voice on
            app._run_turn("/voice on")
            app._refresh_controls()
            self.assertEqual(app.voice_button.cget("text"), "Voice: On")

            # Stage an agent plan and confirm the agent action bar appears
            app._run_turn("/agent check today's date")
            app._refresh_controls()
            self.assertEqual(app.agent_bar.winfo_manager(), "pack")
            self.assertIn("1 step(s) left", app.agent_label_var.get())

            # Cancel plan and confirm the bar hides again
            app._run_turn("/cancel")
            app._refresh_controls()
            self.assertEqual(app.agent_bar.winfo_manager(), "")
        finally:
            app.close()


if __name__ == "__main__":
    unittest.main()
