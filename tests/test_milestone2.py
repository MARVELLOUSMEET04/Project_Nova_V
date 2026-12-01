import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

from app.api.file_share import FileShareManager
from app.api.server import NovaApiServer
from app.brain.brain import Brain
from app.controllers.pc_controller import PcController


class FileShareAndUploadTests(unittest.TestCase):
    def test_share_validates_roots_and_blocks_secrets_and_executables(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            docs = root / "docs"
            docs.mkdir()
            roadmap = docs / "roadmap.pdf"
            roadmap.write_bytes(b"%PDF-1.4 demo")
            secret_env = root / ".env"
            secret_env.write_text("SECRET=123", encoding="utf-8")
            tool_exe = docs / "tool.exe"
            tool_exe.write_bytes(b"MZ")
            outside = root.parent / "outside_share_test.txt"
            outside.write_text("outside", encoding="utf-8")

            try:
                manager = FileShareManager(
                    database_path=root / "shares.sqlite3",
                    search_roots=[docs],
                    inbox_dir=root / "inbox",
                )
                brain = Brain(file_share_manager=manager, fallback_provider="none")

                with patch("app.brain.brain.chat") as chat:
                    reply = brain.think("share file roadmap.pdf to my phone")
                    chat.assert_not_called()

                self.assertIn("Shared 'roadmap.pdf'", reply)
                shares = manager.list_shares()
                self.assertEqual(len(shares), 1)
                self.assertEqual(shares[0]["filename"], "roadmap.pdf")
                self.assertIn("roadmap.pdf", brain.think("/shares"))

                with self.assertRaises(ValueError):
                    manager.share_file(str(outside))
                with self.assertRaises(ValueError):
                    manager.share_file(str(secret_env))
                with self.assertRaises(ValueError):
                    manager.share_file(str(tool_exe))

                self.assertIn("Cleared 1", brain.think("/shares clear"))
                self.assertEqual(manager.list_shares(), [])
            finally:
                outside.unlink(missing_ok=True)

    def test_upload_sanitizes_avoids_overwrite_and_blocks_executables(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manager = FileShareManager(
                database_path=root / "shares.sqlite3",
                search_roots=[root],
                inbox_dir=root / "inbox",
            )
            first = manager.save_upload("../notes?.txt", b"hello")
            second = manager.save_upload("../notes?.txt", b"world")
            self.assertEqual(Path(first["path"]).name, "notes_.txt")
            self.assertEqual(Path(second["path"]).name, "notes__1.txt")
            self.assertEqual(Path(first["path"]).read_bytes(), b"hello")
            self.assertEqual(Path(second["path"]).read_bytes(), b"world")

            with self.assertRaises(ValueError):
                manager.save_upload("malware.exe", b"MZ")
            with self.assertRaises(ValueError):
                manager.save_upload(".env", b"KEY=1")

    def test_stdlib_companion_server_shares_and_receives_uploads(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sample = root / "brief.txt"
            sample.write_text("hello pixel", encoding="utf-8")
            manager = FileShareManager(
                database_path=root / "shares.sqlite3",
                search_roots=[root],
                inbox_dir=root / "inbox",
            )
            brain = Brain(file_share_manager=manager, fallback_provider="none")
            token = "test-token-with-more-than-32-characters"
            server = NovaApiServer(
                brain=brain,
                host="127.0.0.1",
                port=0,
                token=token,
                tls_certfile="",
                tls_keyfile="",
            )
            base_url = server.start()
            try:
                brain.think("share file brief.txt to my phone")

                req = Request(f"{base_url}/v1/shares", headers={"Authorization": f"Bearer {token}"})
                with urlopen(req, timeout=5) as resp:
                    listing = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(listing["shares"]), 1)
                share_id = listing["shares"][0]["share_id"]

                dl_req = Request(
                    f"{base_url}/v1/shares/{share_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with urlopen(dl_req, timeout=5) as resp:
                    self.assertEqual(resp.read(), b"hello pixel")

                upload_payload = json.dumps(
                    {
                        "filename": "photo_note.txt",
                        "content_base64": base64.b64encode(b"from phone").decode("ascii"),
                    }
                ).encode("utf-8")
                up_req = Request(
                    f"{base_url}/v1/upload",
                    data=upload_payload,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urlopen(up_req, timeout=5) as resp:
                    saved = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(saved["filename"], "photo_note.txt")
                self.assertEqual((root / "inbox" / "photo_note.txt").read_bytes(), b"from phone")
            finally:
                server.stop()


class ProjectLauncherTests(unittest.TestCase):
    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_project_discovery_bookmark_and_remote_desktop_launch(self, popen):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            vscode = root / "Code.exe"
            vscode.touch()
            nova_dir = root / "Project_Nova_V"
            nova_dir.mkdir()
            (nova_dir / "main.py").write_text("print('nova')", encoding="utf-8")

            demo_dir = root / "PortfolioSite"
            demo_dir.mkdir()
            (demo_dir / "package.json").write_text("{}", encoding="utf-8")

            outside = root.parent / "outside_proj_dir"
            outside.mkdir(exist_ok=True)
            try:
                controller = PcController(
                    project_root=nova_dir,
                    vscode_executable=vscode,
                    workspace_roots=[root],
                )
                brain = Brain(
                    pc_controller=controller,
                    project_store_path=root / "projects.sqlite3",
                    fallback_provider="none",
                )

                listed = brain.think("list projects")
                self.assertIn("PortfolioSite", listed)

                with patch("app.brain.brain.chat") as chat:
                    reply = brain.think("start working on PortfolioSite on my desktop")
                    chat.assert_not_called()

                self.assertIn("Started working on 'PortfolioSite' on your desktop", reply)
                popen.assert_called_once_with(
                    [str(vscode.resolve()), "--new-window", str(demo_dir.resolve())],
                    shell=False,
                )

                # Bookmark alias and current project handling
                saved = brain.think(f"save project web at {demo_dir}")
                self.assertIn("Saved project 'web'", saved)
                self.assertIn("Started working on 'Project_Nova_V'", brain.think("start working on this project on my desktop"))

                # Reject outside workspace roots
                with self.assertRaises(ValueError):
                    controller.open_folder_in_vscode(outside)
            finally:
                outside.rmdir()

    @patch("app.brain.brain.chat")
    @patch("app.controllers.pc_controller.subprocess.Popen")
    def test_agent_can_stage_and_launch_project(self, popen, chat):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            vscode = root / "Code.exe"
            vscode.touch()
            app_dir = root / "AlphaApp"
            app_dir.mkdir()
            (app_dir / "README.md").write_text("# Alpha", encoding="utf-8")

            controller = PcController(
                project_root=app_dir,
                vscode_executable=vscode,
                workspace_roots=[root],
            )
            brain = Brain(
                pc_controller=controller,
                project_store_path=root / "projects.sqlite3",
                fallback_provider="none",
            )
            chat.return_value = SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps(
                        {
                            "steps": [
                                {
                                    "action": "projects.start",
                                    "args": {"name": "AlphaApp"},
                                    "reason": "Open AlphaApp in VS Code",
                                }
                            ]
                        }
                    )
                )
            )
            review = brain.think("/agent start working on AlphaApp")
            self.assertIn("projects.start", review)
            popen.assert_not_called()

            outcome = brain.think("/approve")
            self.assertIn("Started working on 'AlphaApp'", outcome)
            popen.assert_called_once()


if __name__ == "__main__":
    unittest.main()
