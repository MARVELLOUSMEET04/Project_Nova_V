import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.brain.brain import Brain
from app.skills.skill_manager import SkillManager
from app.skills.file_search_skill import FileSearchSkill


class FileSearchSkillTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.skill = FileSearchSkill(search_roots=[self.root])

    def tearDown(self):
        self.temporary_directory.cleanup()

    @patch.object(os, "startfile", create=True)
    def test_open_unique_supported_document(self, startfile):
        document = self.root / "project-roadmap.txt"
        document.write_text("local content", encoding="utf-8")

        reply = self.skill.execute("roadmap", "open")

        resolved_document = document.resolve()
        self.assertEqual(reply, f"Opened {resolved_document}.")
        startfile.assert_called_once_with(str(resolved_document))

    @patch.object(os, "startfile", create=True)
    def test_open_refuses_ambiguous_matches(self, startfile):
        (self.root / "first-roadmap.txt").touch()
        (self.root / "second-roadmap.pdf").touch()

        reply = self.skill.execute("roadmap", "open")

        self.assertIn("several matches", reply)
        startfile.assert_not_called()

    @patch.object(os, "startfile", create=True)
    def test_open_refuses_executable_file_types(self, startfile):
        (self.root / "unsafe-tool.exe").touch()

        reply = self.skill.execute("unsafe-tool", "open")

        self.assertIn("opening this file type is not enabled", reply)
        startfile.assert_not_called()

    @patch("app.controllers.pc_controller.os.startfile", create=True)
    @patch("app.brain.brain.chat")
    def test_brain_routes_open_file_command_to_local_skill(self, chat, startfile):
        document = self.root / "roadmap.pdf"
        document.touch()
        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        reply = brain.think("open file named roadmap.pdf")

        self.assertIn("Opened", reply)
        startfile.assert_called_once_with(str(document.resolve()))
        chat.assert_not_called()

    @patch("app.controllers.pc_controller.os.startfile", create=True)
    @patch("app.brain.brain.chat")
    def test_brain_routes_pasted_path_to_local_skill(self, chat, startfile):
        document = self.root / "selected.pdf"
        document.touch()
        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        reply = brain.think(str(document.resolve()))

        self.assertIn("Opened", reply)
        startfile.assert_called_once_with(str(document.resolve()))
        chat.assert_not_called()

    @patch.object(os, "startfile", create=True)
    def test_pasted_path_outside_approved_roots_is_rejected(self, startfile):
        outside = Path(self.temporary_directory.name).parent / "outside.pdf"
        outside.touch()
        try:
            reply = self.skill.execute(str(outside.resolve()), "open_path")
            self.assertIn("approved search folders", reply)
            startfile.assert_not_called()
        finally:
            outside.unlink(missing_ok=True)

    def test_read_unique_text_file_returns_content_with_local_path(self):
        document = self.root / "meeting-notes.md"
        document.write_text("Budget review at 3 PM", encoding="utf-8")

        reply = self.skill.execute("meeting-notes.md", "read")

        self.assertIn("Contents of", reply)
        self.assertTrue(reply.endswith("Budget review at 3 PM"))

    def test_read_refuses_unapproved_file_types(self):
        secret = self.root / "secrets.json"
        secret.write_text('{"key":"value"}', encoding="utf-8")
        binary = self.root / "notes.sqlite3"
        binary.write_bytes(b"\x00\x01\x02")

        secret_reply = self.skill.execute(str(secret.resolve()), "read_path")
        binary_reply = self.skill.execute(str(binary.resolve()), "read_path")

        self.assertIn("privacy", secret_reply.lower())
        self.assertIn("secret", secret_reply.lower())
        self.assertIn("privacy", binary_reply.lower())

    @patch("app.brain.brain.chat")
    def test_brain_reads_code_files_from_natural_queries_without_path(self, chat):
        ai_dir = self.root / "AI Studio"
        ai_dir.mkdir()
        code_file = ai_dir / "studio_app.tsx"
        code_file.write_text("export function StudioApp() { return 'ok'; }", encoding="utf-8")
        py_file = self.root / "helper_engine.py"
        py_file.write_text("def run():\n    return 42\n", encoding="utf-8")

        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        reply = brain.think("read the ai studio code file on laptop")
        self.assertIn("StudioApp", reply)
        self.assertIn("```tsx", reply)

        reply2 = brain.think("read helper_engine.py on my laptop")
        self.assertIn("return 42", reply2)
        self.assertIn("```python", reply2)

        reply3 = brain.think("read the helper_engine python file")
        self.assertIn("return 42", reply3)
        chat.assert_not_called()

    @patch("app.brain.brain.chat")
    def test_brain_routes_read_file_request_locally(self, chat):
        document = self.root / "local-notes.txt"
        document.write_text("Private local content", encoding="utf-8")
        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        reply = brain.think("read file named local-notes.txt")

        self.assertIn("Private local content", reply)
        chat.assert_not_called()

    @patch("app.brain.brain.chat")
    def test_brain_routes_read_file_full_path_locally(self, chat):
        document = self.root / "full-path-notes.txt"
        document.write_text("Full path is handled locally", encoding="utf-8")
        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        reply = brain.think(f"read file {document.resolve()}")

        self.assertIn("Full path is handled locally", reply)
        chat.assert_not_called()

    @staticmethod
    def _minimal_pdf_bytes(text: str) -> bytes:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        objs = [
            b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
            b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >> endobj\n",
            f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        ]
        body = b"%PDF-1.4\n"
        offsets = []
        for obj in objs:
            offsets.append(len(body))
            body += obj
        xref_pos = len(body)
        xref = [f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii")]
        xref.extend(f"{off:010d} 00000 n \n".encode("ascii") for off in offsets)
        trailer = f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        return body + b"".join(xref) + trailer

    @patch("app.brain.brain.chat")
    def test_brain_reads_pdf_and_docx_from_natural_queries(self, chat):
        import zipfile

        stmt = self.root / "Account_Statement_(unlocked).pdf"
        stmt.write_bytes(self._minimal_pdf_bytes("Statement balance 4200 INR"))
        nova_pdf = self.root / "Project_Nova_Report.pdf"
        nova_pdf.write_bytes(self._minimal_pdf_bytes("NOVA Architecture Overview"))

        docx_path = self.root / "Project_Brief.docx"
        with zipfile.ZipFile(docx_path, "w") as archive:
            archive.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Hello from DOCX brief</w:t></w:r></w:p></w:body></w:document>",
            )

        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        r1 = brain.think("Read the Account Statement unlocked pdf file")
        self.assertIn("Statement balance 4200 INR", r1)

        r2 = brain.think("Read the project nova pdf")
        self.assertIn("NOVA Architecture Overview", r2)

        r3 = brain.think("Read the project brief docx")
        self.assertIn("Hello from DOCX brief", r3)
        chat.assert_not_called()

    @patch("app.brain.brain.chat")
    def test_brain_recognizes_files_without_extension_and_falls_back_on_non_files(self, chat):
        from types import SimpleNamespace

        chat.return_value = SimpleNamespace(message=SimpleNamespace(content="Here is a quick story."))
        # Put a subfolder with the same words as the PDF filename to confirm filename tokens outrank parent folders.
        proj_dir = self.root / "Project_Nova_V"
        proj_dir.mkdir()
        (proj_dir / "main.py").write_text("print('hi')", encoding="utf-8")
        nova_pdf = self.root / "Project_Nova_Report.pdf"
        nova_pdf.write_bytes(self._minimal_pdf_bytes("Report Summary Ready"))
        stmt = self.root / "Account_Statement_(unlocked).pdf"
        stmt.write_bytes(self._minimal_pdf_bytes("Statement 9900"))

        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        r1 = brain.think("read Account Statement unlocked")
        self.assertIn("Statement 9900", r1)

        r2 = brain.think("read the project nova")
        self.assertIn("Report Summary Ready", r2)
        chat.assert_not_called()

        r3 = brain.think("read me a short bedtime story")
        self.assertIn("story", r3)
        chat.assert_called_once()

    @patch.object(os, "startfile", create=True)
    @patch("app.brain.brain.chat")
    def test_brain_voice_open_never_asks_for_path_and_supports_selection(self, chat, startfile):
        report_pdf = self.root / "Project_Nova_Report.pdf"
        report_pdf.write_bytes(self._minimal_pdf_bytes("NOVA Report"))
        alpha = self.root / "alpha_notes.txt"
        alpha.write_text("alpha", encoding="utf-8")
        beta = self.root / "beta_notes.txt"
        beta.write_text("beta", encoding="utf-8")
        exact = self.root / "roadmap.txt"
        exact.write_text("main roadmap", encoding="utf-8")
        archive = self.root / "roadmap_archive.txt"
        archive.write_text("old roadmap", encoding="utf-8")

        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        r1 = brain.think("can you open a file named project nova pdf on my laptop please")
        self.assertEqual(r1, f"Opened {report_pdf.resolve()}.")
        startfile.assert_called_with(str(report_pdf.resolve()))

        r2 = brain.think("open roadmap on laptop")
        self.assertEqual(r2, f"Opened {exact.resolve()}.")
        startfile.assert_called_with(str(exact.resolve()))

        r3 = brain.think("open notes dot txt")
        self.assertIn("several matches", r3)
        self.assertIn("2.", r3)

        # Follow up by voice choice without typing or pasting a file path.
        r4 = brain.think("open 2")
        self.assertTrue(r4.startswith("Opened "))
        self.assertTrue(r4.endswith("notes.txt."))

        r5 = brain.think("open nonexistent quarterly summary on my laptop")
        self.assertIn("couldn't find", r5.lower())
        chat.assert_not_called()

    @patch.object(os, "startfile", create=True)
    @patch("app.brain.brain.chat")
    def test_brain_opens_and_plays_videos_on_natural_and_voice_commands(self, chat, startfile):
        v1 = self.root / "Kojagiri.mp4"
        v1.touch()
        v2 = self.root / "F1 Trailer.mp4"
        v2.touch()
        v3 = self.root / "Ghost.Rider.Spirit.of.Vengeance.2011.mkv"
        v3.touch()
        v4 = self.root / "Need.For.Speed.2014.mkv"
        v4.touch()
        v5 = self.root / "end slate.mp4"
        v5.touch()
        cache_dir = self.root / "CacheClip" / "audio"
        cache_dir.mkdir(parents=True)
        (cache_dir / "end slate0_0.mp4.pfl").touch()
        (cache_dir / "end slate0_1.mp4.pfl").touch()
        s1 = self.root / "clip_one_sample.mp4"
        s1.touch()
        s2 = self.root / "clip_two_sample.mp4"
        s2.touch()

        skills = SkillManager()
        skills.register_skill("file_search", self.skill)
        brain = Brain(skill_manager=skills, fallback_provider="none")

        self.assertEqual(brain.think("open kojagiri video"), f"Opened {v1.resolve()}.")
        self.assertEqual(
            brain.think("can you open the F1 trailer video on laptop please"),
            f"Opened {v2.resolve()}.",
        )
        self.assertEqual(brain.think("open video ghost rider"), f"Opened {v3.resolve()}.")
        self.assertEqual(
            brain.think("can you play need for speed on my laptop"),
            f"Playing {v4.resolve()}.",
        )
        self.assertEqual(brain.think("open end slate video"), f"Opened {v5.resolve()}.")

        multi = brain.think("play sample video")
        self.assertIn("several matches", multi)
        picked = brain.think("play 2")
        self.assertTrue(picked.startswith("Opened "))
        self.assertTrue(picked.endswith(".mp4."))
        chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
