import importlib.util
import json
import os
import struct
import subprocess
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import urlopen

from app.brain.brain import Brain
from app.utils.runtime_commands import RuntimeSession
from app.ui.desktop import NovaDesktopApp
from app.utils.windows_app import (
    DEFAULT_ICON_PNG,
    DesktopPrefs,
    build_ico_from_png,
    install_nova_shortcuts,
    is_windows_startup_enabled,
    launch_ollama_background,
    load_desktop_prefs,
    open_nova_app_window,
    save_desktop_prefs,
    set_windows_startup,
    silent_subprocess_kwargs,
)


class WindowsAppHelpersTests(unittest.TestCase):
    def test_build_ico_from_png_wraps_png_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_ico = root / "nested" / "nova.ico"
            build_ico_from_png(DEFAULT_ICON_PNG, out_ico)
            data = out_ico.read_bytes()
            reserved, ico_type, count, w, h = struct.unpack("<HHHBB", data[:8])
            self.assertEqual((reserved, ico_type, count), (0, 1, 1))
            self.assertEqual((w, h), (192, 192))
            self.assertEqual(data[22:30], b"\x89PNG\r\n\x1a\n")

            bad_png = root / "bad.png"
            bad_png.write_bytes(b"not-a-png")
            with self.assertRaises(ValueError):
                build_ico_from_png(bad_png, root / "bad.ico")

    def test_desktop_prefs_and_startup_shortcut_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            (root / ".venv" / "Scripts").mkdir(parents=True)
            (root / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
            (root / "nova_app.pyw").write_text("print('ok')\n", encoding="utf-8")

            prefs_file = Path(tmp) / "prefs.json"
            defaults = load_desktop_prefs(prefs_file)
            self.assertTrue(defaults.auto_start_web)
            self.assertTrue(defaults.auto_start_windows)
            self.assertTrue(defaults.auto_start_ollama)
            self.assertTrue(defaults.auto_start_hands_free)
            self.assertFalse(defaults.lan_mode)

            save_desktop_prefs(
                DesktopPrefs(
                    auto_start_web=False,
                    lan_mode=True,
                    auto_start_windows=False,
                    auto_start_ollama=False,
                    auto_start_hands_free=False,
                ),
                prefs_file,
            )
            loaded = load_desktop_prefs(prefs_file)
            self.assertFalse(loaded.auto_start_web)
            self.assertTrue(loaded.lan_mode)
            self.assertFalse(loaded.auto_start_windows)
            self.assertFalse(loaded.auto_start_ollama)
            self.assertFalse(loaded.auto_start_hands_free)

            startup_dir = Path(tmp) / "Startup"
            self.assertFalse(is_windows_startup_enabled(startup_dir))
            created = set_windows_startup(True, project_root=root, startup_dir=startup_dir)
            self.assertIsNotNone(created)
            self.assertTrue(is_windows_startup_enabled(startup_dir))
            set_windows_startup(False, project_root=root, startup_dir=startup_dir)
            self.assertFalse(is_windows_startup_enabled(startup_dir))

    def test_install_nova_shortcuts_creates_ico_and_lnk_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            (root / ".venv" / "Scripts").mkdir(parents=True)
            (root / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
            (root / "nova_app.pyw").write_text("print('ok')\n", encoding="utf-8")
            (root / "app" / "api" / "web").mkdir(parents=True)
            (root / "app" / "api" / "web" / "icon-192.png").write_bytes(DEFAULT_ICON_PNG.read_bytes())

            desktop = Path(tmp) / "Desktop"
            start_menu = Path(tmp) / "Programs"
            startup = Path(tmp) / "Startup"
            paths = install_nova_shortcuts(
                project_root=root,
                desktop_dir=desktop,
                start_menu_dir=start_menu,
                startup_dir=startup,
                install_startup=True,
            )
            self.assertTrue(paths["icon"].is_file())
            self.assertTrue(paths["desktop_shortcut"].is_file())
            self.assertTrue(paths["start_menu_shortcut"].is_file())
            self.assertTrue(paths["startup_shortcut"].is_file())

    def test_open_nova_app_window_prefers_chromeless_app_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_edge = Path(tmp) / "msedge.exe"
            with (
                patch("app.utils.windows_app.find_app_browser_executable", return_value=fake_edge),
                patch("app.utils.windows_app.subprocess.Popen") as popen,
            ):
                launched = open_nova_app_window("http://127.0.0.1:8000/#pair=abc", project_root=Path(tmp))
                self.assertEqual(launched, "msedge.exe")
                args = popen.call_args.args[0]
                self.assertIn("--app=http://127.0.0.1:8000/#pair=abc", args)

    def test_launch_ollama_background_states(self):
        with patch("app.utils.windows_app.is_ollama_running", return_value=True):
            self.assertIn("already running", launch_ollama_background())

        with (
            patch("app.utils.windows_app.is_ollama_running", side_effect=[False, True]),
            patch("app.utils.windows_app.find_ollama_executable", return_value="C:/Ollama/ollama.exe"),
            patch("app.utils.windows_app.subprocess.Popen") as popen,
        ):
            msg = launch_ollama_background()
            self.assertIn("started", msg.lower())
            popen.assert_called_once()
            if os.name == "nt":
                flags = popen.call_args.kwargs.get("creationflags", 0)
                self.assertEqual(flags, getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.assertEqual(flags & getattr(subprocess, "DETACHED_PROCESS", 0), 0)
                si = popen.call_args.kwargs.get("startupinfo")
                self.assertIsNotNone(si)
                self.assertEqual(si.wShowWindow, getattr(subprocess, "SW_HIDE", 0))

        silent = silent_subprocess_kwargs()
        if os.name == "nt":
            self.assertEqual(silent["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))


@unittest.skipUnless(importlib.util.find_spec("fastapi"), "FastAPI dependency is not installed")
class WebBridgeAndDesktopControlsTests(unittest.TestCase):
    def test_web_bridge_validates_token_and_lan_tls_and_serves_loopback(self):
        from app.api import fastapi_app
        from app.api.web_bridge_server import WebBridgeServer, find_available_port
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            busy_port = blocker.getsockname()[1]
            picked = find_available_port("127.0.0.1", busy_port, attempts=5)
            self.assertGreater(picked, busy_port)

        brain = Brain(fallback_provider="none")
        old_brain = fastapi_app._brain
        old_token = fastapi_app._token
        try:
            with patch.dict(os.environ, {"NOVA_REMOTE_TOKEN": "short", "FIREBASE_PROJECT_ID": ""}, clear=False):
                with patch("app.api.web_bridge_server.load_local_environment"):
                    bridge = WebBridgeServer(brain=brain, port=0, lan_mode=False)
                    with self.assertRaises(RuntimeError):
                        bridge.start()

            with patch.dict(
                os.environ,
                {
                    "NOVA_REMOTE_TOKEN": "x" * 40,
                    "NOVA_REMOTE_TLS_CERT": "Z:/does-not-exist/cert.pem",
                    "NOVA_REMOTE_TLS_KEY": "Z:/does-not-exist/key.pem",
                    "FIREBASE_PROJECT_ID": "",
                },
                clear=False,
            ):
                with patch("app.api.web_bridge_server.load_local_environment"):
                    bridge = WebBridgeServer(brain=brain, port=0, lan_mode=True)
                    with self.assertRaises(RuntimeError):
                        bridge.start()

            with patch.dict(
                os.environ,
                {"NOVA_REMOTE_TOKEN": "x" * 40, "FIREBASE_PROJECT_ID": ""},
                clear=False,
            ):
                with patch("app.api.web_bridge_server.load_local_environment"):
                    bridge = WebBridgeServer(brain=brain, host="127.0.0.1", port=0, lan_mode=False)
                    summary = bridge.start()
                    try:
                        self.assertTrue(bridge.is_running)
                        self.assertIs(fastapi_app._brain, brain)
                        self.assertIn("http://127.0.0.1:", summary)
                        with urlopen(f"{bridge.base_url}/auth-mode", timeout=3) as resp:
                            payload = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(payload, {"auth_mode": "token"})
                    finally:
                        bridge.stop()
                    self.assertFalse(bridge.is_running)

            from app.api.web_bridge_server import ensure_lan_tls_certs
            from app.utils.windows_app import resolve_launcher_command

            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                with patch.dict(
                    os.environ,
                    {"NOVA_REMOTE_TLS_CERT": "", "NOVA_REMOTE_TLS_KEY": ""},
                    clear=False,
                ):
                    cert_p, key_p = ensure_lan_tls_certs(app_root=root)
                    self.assertTrue(Path(cert_p).is_file())
                    self.assertTrue(Path(key_p).is_file())

                compiled = root / "dist" / "NOVA" / "NOVA.exe"
                compiled.parent.mkdir(parents=True)
                compiled.write_bytes(b"")
                target, args = resolve_launcher_command(root, tray=True)
                self.assertEqual(target, compiled.resolve())
                self.assertEqual(args, "--tray")
        finally:
            fastapi_app._brain = old_brain
            fastapi_app._token = old_token

    def test_zero_click_runtime_manages_settings_and_paired_url(self):
        from app.api import fastapi_app
        from app.utils.tray_app import NovaZeroClickRuntime

        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "prefs.json"
            startup_dir = Path(tmp) / "Startup"
            save_desktop_prefs(
                DesktopPrefs(
                    auto_start_web=True,
                    lan_mode=False,
                    auto_start_windows=True,
                    auto_start_ollama=False,
                    auto_start_hands_free=False,
                ),
                prefs_path,
            )

            mock_bridge = Mock()
            mock_bridge.is_running = True
            mock_bridge.base_url = "http://127.0.0.1:8000"
            mock_bridge.bound_port = 8000
            mock_bridge.lan_url = None

            brain = Brain(fallback_provider="none")
            voice = Mock()
            old_hooks = fastapi_app._desktop_hooks
            runtime = NovaZeroClickRuntime(
                brain=brain,
                voice=voice,
                prefs_path=prefs_path,
                startup_dir=startup_dir,
                web_bridge=mock_bridge,
            )
            try:
                with patch("app.utils.tray_app.is_ollama_running", return_value=True):
                    runtime.start()
                    url = runtime.build_paired_url()
                    self.assertTrue(url.startswith("http://127.0.0.1:8000/#pair="))

                    updated = runtime.update_settings({"auto_start_windows": False})
                    self.assertFalse(updated["auto_start_windows"])
                    self.assertFalse(load_desktop_prefs(prefs_path).auto_start_windows)
            finally:
                runtime.shutdown()
                fastapi_app.set_desktop_hooks(old_hooks)

    def test_desktop_app_web_controls_copy_token_and_shutdown(self):
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        root.withdraw()

        brain = Brain(fallback_provider="none")
        voice = Mock()
        voice.duration = 8
        session = RuntimeSession(brain=brain, voice=voice)
        mock_bridge = Mock()
        mock_bridge.is_running = False
        mock_bridge.lan_mode = False
        mock_bridge.base_url = "http://127.0.0.1:8000"
        mock_bridge.lan_url = None

        with tempfile.TemporaryDirectory() as tmp:
            app = NovaDesktopApp(
                root=root,
                brain=brain,
                reminder_interval_ms=60_000,
                session=session,
                web_bridge=mock_bridge,
                prefs_path=Path(tmp) / "prefs.json",
                auto_start_web=False,
            )
            try:
                self.assertEqual(app.web_button.cget("text"), "Web App: Off")
                self.assertEqual(app.open_web_button.cget("text"), "Open Web UI")
                self.assertEqual(app.ollama_button.cget("text"), "Start Ollama")
                self.assertEqual(app.shortcut_button.cget("text"), "Install Icon")

                secret = "super-secret-remote-token-1234567890"
                with (
                    patch("app.ui.desktop.load_local_environment"),
                    patch.dict(os.environ, {"NOVA_REMOTE_TOKEN": secret}, clear=False),
                ):
                    app._copy_remote_token()
                    self.assertEqual(app.root.clipboard_get(), secret)
                    transcript_text = app.transcript.get("1.0", "end")
                    self.assertIn("Copied NOVA_REMOTE_TOKEN", transcript_text)
                    self.assertNotIn(secret, transcript_text)
            finally:
                app.close()
                mock_bridge.stop.assert_called()
                import gc

                del app
                del root
                gc.collect()


if __name__ == "__main__":
    unittest.main()
