from io import BytesIO
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
import zipfile

from PIL import Image
from starlette.requests import Request

from app.agents.executor import ACTION_SPECS
from app.api import fastapi_app
from app.api.web_bridge_server import WebBridgeServer, ensure_lan_tls_certs
from app.brain.brain import Brain
from app.brain.prompts import SYSTEM_PROMPT
from app.controllers.pc_controller import PcController
from app.memory.conversation_store import ConversationStore
from app.memory.knowledge_base import KnowledgeBase
from app.memory.long_term import LongTermMemory
from app.skills.coding_skill import CodingSkill
from app.skills.web_reader_skill import WebReaderSkill, validate_public_url
from app.utils.tray_app import NovaZeroClickRuntime


def _make_request(
    host: str = "127.0.0.1",
    scheme: str = "http",
    path: str = "/chat/stream",
) -> Request:
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": scheme,
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [],
        "client": (host, 51234),
        "server": (host, 8000),
    }
    return Request(scope, receive)


def _write_minimal_docx(target: Path, paragraphs: list[str]) -> None:
    body_xml = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", doc_xml)


def _write_minimal_pdf(target: Path, text_line: str) -> None:
    safe_text = text_line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content_stream = f"BT /F1 12 Tf 72 720 Td ({safe_text}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
        ),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(content_stream)} >> stream\n".encode("ascii")
            + content_stream
            + b"\nendstream endobj\n"
        ),
    ]
    buffer = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buffer))
        buffer.extend(obj)
    xref_pos = len(buffer)
    buffer.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buffer.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buffer.extend(
        (
            f"trailer << /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    target.write_bytes(bytes(buffer))


class StreamingAndMemoryUpgradeTests(unittest.TestCase):
    @patch("app.brain.brain.chat")
    def test_brain_think_stream_emits_tokens_and_records_history(self, mock_chat):
        mock_chat.return_value = iter(
            [
                SimpleNamespace(message=SimpleNamespace(content="Hello ")),
                SimpleNamespace(message=SimpleNamespace(content="from ")),
                SimpleNamespace(message=SimpleNamespace(content="NOVA")),
            ]
        )
        brain = Brain(model="qwen2.5:3b", fallback_provider="none")
        events = list(brain.think_stream("Say hi cleanly"))

        tokens = [e["text"] for e in events if e.get("type") == "token"]
        done = [e for e in events if e.get("type") == "done"]
        self.assertEqual(tokens, ["Hello ", "from ", "NOVA"])
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["reply"], "Hello from NOVA")
        self.assertFalse(done[0]["stopped"])
        self.assertEqual(mock_chat.call_args.kwargs.get("stream"), True)
        self.assertEqual(brain.messages[-1]["content"], "Hello from NOVA")

    @patch("app.brain.brain.chat")
    def test_brain_think_stream_halts_on_request_stop(self, mock_chat):
        gemini = Mock()
        brain = Brain(primary_provider="ollama", fallback_provider="gemini", gemini_provider=gemini)

        def slow_stream(**_kwargs):
            yield SimpleNamespace(message=SimpleNamespace(content="Partial "))
            brain.request_stop()
            yield SimpleNamespace(message=SimpleNamespace(content="should not continue"))

        mock_chat.side_effect = slow_stream
        events = list(brain.think_stream("Write a long essay"))
        done = events[-1]
        self.assertEqual(done["type"], "done")
        self.assertTrue(done["stopped"])
        self.assertIn("Partial", done["reply"])
        gemini.generate.assert_not_called()
        self.assertEqual(len(brain.messages), 1)

    @patch("app.brain.brain.chat")
    def test_semantic_memory_and_past_sessions_auto_recall_in_llm_prompt(self, mock_chat):
        mock_chat.return_value = SimpleNamespace(message=SimpleNamespace(content="Port 5433"))
        with tempfile.TemporaryDirectory() as tmp:
            mem = LongTermMemory(Path(tmp) / "mem.sqlite3")
            mem.remember("The analytics database uses PostgreSQL on TCP port 5433.")
            mem.remember("My golden retriever is named Rocket.")
            convo = ConversationStore(Path(tmp) / "chats.sqlite3")
            convo.upsert_thread(
                "db-setup",
                [{"role": "user", "content": "Deploying FastAPI with nginx reverse proxy"}],
                title="Deployment",
            )

            ranked = mem.recall_relevant("Which Postgres SQL port does our analytics server use?")
            self.assertTrue(ranked)
            self.assertIn("5433", str(ranked[0]["content"]))

            brain = Brain(
                memory_store=mem,
                conversation_store=convo,
                fallback_provider="none",
            )
            reply = brain.think("Remind me what Postgres port we chose")
            self.assertEqual(reply, "Port 5433")
            sent_sys = mock_chat.call_args.kwargs["messages"][0]["content"]
            self.assertIn("5433", sent_sys)
            self.assertEqual(brain.messages[0]["content"], SYSTEM_PROMPT)

            # Presentation mode disables automatic memory injection
            brain._sessions_disabled = True
            brain.think("What Postgres port?")
            pres_sys = mock_chat.call_args.kwargs["messages"][0]["content"]
            self.assertNotIn("5433", pres_sys)


class DocumentRagAndWebReaderTests(unittest.TestCase):
    def test_knowledge_base_indexes_pdf_and_docx_and_ranks_semantically(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / "docs"
            docs.mkdir()
            docx_file = docs / "handbook.docx"
            pdf_file = docs / "security_guide.pdf"
            _write_minimal_docx(docx_file, ["Onboarding checklist uses Tailscale VPN and pairing codes."])
            _write_minimal_pdf(pdf_file, "Rotating bearer tokens keeps local bridges authenticated.")

            kb = KnowledgeBase(
                database_path=root / "kb.sqlite3",
                allowed_roots=[root],
            )
            files_count, chunks_count = kb.index_path(docs)
            self.assertEqual(files_count, 2)
            self.assertGreaterEqual(chunks_count, 2)

            docx_hits = kb.search("Tailscale pairing checklist")
            self.assertTrue(any("handbook.docx" in str(item["source"]) for item in docx_hits))

            # Semantic/morphological fallback query without exact FTS stem match
            pdf_hits = kb.search("authenticating token rotation")
            self.assertTrue(any("security_guide.pdf" in str(item["source"]) for item in pdf_hits))

    def test_web_reader_blocks_ssrf_and_extracts_public_pages(self):
        for unsafe_url in (
            "http://127.0.0.1:8000/",
            "http://localhost/health",
            "http://169.254.169.254/latest/meta-data",
            "http://192.168.1.1/",
            "file:///C:/Windows/System32/drivers/etc/hosts",
            "https://user:pass@example.com/",
        ):
            with self.assertRaises(ValueError):
                validate_public_url(unsafe_url)

        def fake_fetch(url: str):
            return {
                "url": url,
                "content_type": "text/html",
                "body": (
                    "<html><head><title>NOVA Guide</title>"
                    "<script>alert(1)</script></head>"
                    "<body><p>Streaming responses arrive live.</p></body></html>"
                ),
            }

        with patch("app.skills.web_reader_skill.socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [(2, 1, 6, "", ("93.184.216.34", 443))]
            skill = WebReaderSkill(fetch_url=fake_fetch)
            text = skill.execute("read", "https://example.com/guide")
            self.assertIn("NOVA Guide", text)
            self.assertIn("Streaming responses arrive live.", text)
            self.assertNotIn("alert(1)", text)

            verified = skill.execute("verify", ["https://example.com/a", "https://example.com/b"])
            self.assertIn("[1] Title: NOVA Guide", verified)
            self.assertIn("[2] Title: NOVA Guide", verified)


class CodingSelfRepairHealthAndTailscaleTests(unittest.TestCase):
    def test_coding_diagnose_extracts_project_tracebacks_and_code_fix_stages_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_dir = root / "app"
            app_dir.mkdir()
            (root / "tests").mkdir()
            buggy = app_dir / "math_mod.py"
            buggy.write_text("def add_one(x):\n    return x\n", encoding="utf-8")

            def fake_runner(_cmd, _cwd, _timeout):
                return 1, f'Traceback:\n  File "{buggy}", line 2, in add_one\nAssertionError: 2 != 3'

            controller = PcController(project_root=root)
            coding = CodingSkill(controller=controller, runner=fake_runner)
            diagnostic = coding.execute("diagnose", "")
            self.assertIn("FAILED (exit code 1)", diagnostic)
            self.assertIn("[app/math_mod.py:", diagnostic)
            self.assertIn("return x", diagnostic)

            self.assertIn("coding.diagnose", ACTION_SPECS)
            self.assertIn("web.read", ACTION_SPECS)
            self.assertIn("web.verify", ACTION_SPECS)

            plan_json = json.dumps(
                {
                    "steps": [
                        {
                            "action": "file_edit.replace",
                            "args": {"path": "app/math_mod.py", "old": "return x", "new": "return x + 1"},
                            "reason": "Fix add_one return value",
                        },
                        {
                            "action": "coding.test",
                            "args": {"project": ""},
                            "reason": "Verify tests pass",
                        },
                    ]
                }
            )
            brain = Brain(fallback_provider="none")
            brain.skill_manager.register_skill("coding", coding)
            with patch.object(brain, "_generate_with_fallback", return_value=plan_json):
                staged = brain.think("/code fix add_one returns x instead of x + 1")

            self.assertIn("Staged plan (nothing executed yet)", staged)
            self.assertIn("file_edit.replace", staged)
            self.assertIn("return x", buggy.read_text(encoding="utf-8"))

    def test_tailscale_bridge_san_and_health_and_stream_endpoints(self):
        prev_token = fastapi_app._token
        prev_brain = fastapi_app._brain
        prev_hooks = dict(fastapi_app._desktop_hooks)
        prev_firebase = fastapi_app._firebase_project_id
        prev_mode = fastapi_app.os.environ.get("NOVA_PRESENTATION_MODE")
        try:
            token = "test-secret-token-value-1234567890"
            fastapi_app._token = token
            fastapi_app._firebase_project_id = ""
            fastapi_app.os.environ.pop("NOVA_PRESENTATION_MODE", None)

            fake_ts = {
                "installed": True,
                "running": True,
                "backend_state": "Running",
                "ip": "100.101.102.103",
                "dns_name": "laptop.tailnet.ts.net",
                "binary": "C:\\Program Files\\Tailscale\\tailscale.exe",
            }
            with tempfile.TemporaryDirectory() as tmp:
                with patch.dict(
                    "os.environ",
                    {"NOVA_REMOTE_TLS_CERT": "", "NOVA_REMOTE_TLS_KEY": ""},
                ), patch("app.api.web_bridge_server.detect_tailscale_info", return_value=fake_ts):
                    cert_p, _key_p = ensure_lan_tls_certs(Path(tmp))
                    from cryptography import x509

                    cert = x509.load_pem_x509_certificate(Path(cert_p).read_bytes())
                    ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                    ips = {str(ip) for ip in ext.get_values_for_type(x509.IPAddress)}
                    dns = {str(name) for name in ext.get_values_for_type(x509.DNSName)}
                    self.assertIn("100.101.102.103", ips)
                    self.assertIn("laptop.tailnet.ts.net", dns)

                    bridge = WebBridgeServer(Brain(fallback_provider="none"), lan_mode=True, lan_port=8443)
                    self.assertEqual(bridge.tailscale_url, "https://100.101.102.103:8443")

            fake_brain = Brain(fallback_provider="none")
            fastapi_app._brain = fake_brain
            fastapi_app.set_desktop_hooks(
                {
                    "enable_phone_connect": lambda: "https://192.168.1.25:8443",
                    "get_health": lambda: {
                        "status": "ok",
                        "ollama_running": True,
                        "vision_model": "qwen2.5vl",
                        "vision_model_ready": True,
                        "tailscale": fake_ts,
                    },
                }
            )

            with patch("app.api.web_bridge_server.detect_tailscale_info", return_value=fake_ts):
                phone_payload = fastapi_app.desktop_phone_connect(
                    _make_request(host="127.0.0.1", path="/desktop/phone-connect"),
                    authorization=f"Bearer {token}",
                )
            self.assertEqual(phone_payload["lan_url"], "https://192.168.1.25:8443")
            self.assertEqual(phone_payload["tailscale_url"], "https://100.101.102.103:8443")
            self.assertTrue(phone_payload["tailscale_qr_rows"])

            health_payload = fastapi_app.desktop_health(
                _make_request(host="127.0.0.1", path="/desktop/health"),
                authorization=f"Bearer {token}",
            )
            self.assertEqual(health_payload["status"], "ok")
            self.assertTrue(health_payload["vision_model_ready"])

            with patch("app.brain.brain.chat") as mock_chat:
                mock_chat.return_value = iter(
                    [SimpleNamespace(message=SimpleNamespace(content="Hi ")), SimpleNamespace(message=SimpleNamespace(content="streamed!"))]
                )
                stream_resp = fastapi_app.chat_stream(
                    fastapi_app.ChatRequest(message="Say hi", session_id="s1"),
                    _make_request(host="127.0.0.1", path="/chat/stream"),
                    authorization=f"Bearer {token}",
                )

                async def _collect():
                    chunks = []
                    async for chunk in stream_resp.body_iterator:
                        chunks.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk))
                    return "".join(chunks)

                raw_ndjson = asyncio.run(_collect())
                events = [json.loads(line) for line in raw_ndjson.strip().splitlines()]
                self.assertEqual(events[0]["text"], "Hi ")
                self.assertEqual(events[-1]["reply"], "Hi streamed!")

            # Also verify POST /vision/stream NDJSON endpoint with prefer_local=False
            fake_brain.gemini_provider = Mock()
            fake_brain.gemini_provider.model = "gemini-flash-lite-latest"
            fake_brain.gemini_provider.analyze_image.return_value = "A desk lamp."
            v_skill = fake_brain.skill_manager.get_skill("vision")
            v_skill.gemini_provider = fake_brain.gemini_provider
            import base64
            vision_resp = fastapi_app.vision_stream(
                fastapi_app.VisionRequest(
                    filename="cam.jpg",
                    content_base64=base64.b64encode(b"\xff\xd8\xff\xe0test").decode("ascii"),
                    prompt="What is here?",
                    session_id="s1",
                    prefer_local=False,
                ),
                _make_request(host="127.0.0.1", path="/vision/stream"),
                authorization=f"Bearer {token}",
            )

            async def _collect_vis():
                chunks = []
                async for chunk in vision_resp.body_iterator:
                    chunks.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk))
                return "".join(chunks)

            vis_events = [json.loads(line) for line in asyncio.run(_collect_vis()).strip().splitlines()]
            self.assertEqual(vis_events[0]["text"], "A desk lamp.")
            self.assertEqual(vis_events[-1]["reply"], "A desk lamp.")
        finally:
            fastapi_app._token = prev_token
            fastapi_app._brain = prev_brain
            fastapi_app.set_desktop_hooks(prev_hooks)
            fastapi_app._firebase_project_id = prev_firebase
            if prev_mode is None:
                fastapi_app.os.environ.pop("NOVA_PRESENTATION_MODE", None)
            else:
                fastapi_app.os.environ["NOVA_PRESENTATION_MODE"] = prev_mode


class VisionAndProviderLatencyTests(unittest.TestCase):
    def test_vision_resizes_oversized_dimensions_and_supports_fast_cloud_with_local_fallback(self):
        from app.skills.vision_skill import VisionSkill

        large = Image.new("RGB", (1920, 1080), (10, 90, 180))
        raw_buf = BytesIO()
        large.save(raw_buf, format="JPEG", quality=92)
        resized_bytes, mime = VisionSkill._prepare_image_bytes(raw_buf.getvalue(), "image/jpeg")
        self.assertEqual(mime, "image/jpeg")
        with Image.open(BytesIO(resized_bytes)) as checked:
            self.assertLessEqual(max(checked.size), 896)

        gemini = Mock()
        gemini.analyze_image.return_value = "Cloud fast answer"
        local_calls = []

        def fake_ollama_chat(model, messages, **_kw):
            local_calls.append(model)
            return SimpleNamespace(message=SimpleNamespace(content="Offline local answer"))

        skill = VisionSkill(gemini_provider=gemini, ollama_chat=fake_ollama_chat, vision_model="qwen2.5vl")
        fast_reply = skill.analyze_bytes(resized_bytes, "image/jpeg", "Describe", prefer_local=False)
        self.assertEqual(fast_reply, "Cloud fast answer")
        self.assertEqual(local_calls, [])

        from app.brain.providers import GeminiProviderError
        gemini.analyze_image.side_effect = GeminiProviderError("offline")
        fallback_reply = skill.analyze_bytes(resized_bytes, "image/jpeg", "Describe", prefer_local=False)
        self.assertEqual(fallback_reply, "Offline local answer")
        self.assertEqual(local_calls, ["qwen2.5vl"])

    @patch("app.brain.providers.urlopen")
    def test_gemini_provider_promotes_fast_working_model_after_503(self, mock_urlopen):
        from app.brain.providers import GeminiProvider

        err_503 = HTTPError(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
            503,
            "Service Unavailable",
            hdrs=None,
            fp=BytesIO(b'{"error":{"message":"busy"}}'),
        )
        ok_resp = MagicMock()
        ok_resp.__enter__.return_value.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "Fast OK"}]}}]}
        ).encode("utf-8")
        mock_urlopen.side_effect = [err_503, ok_resp, ok_resp]

        provider = GeminiProvider(api_key="test-key", model="gemini-3.8-flash")
        self.assertEqual(provider.generate([{"role": "user", "content": "hi"}], "sys"), "Fast OK")
        self.assertEqual(provider.generate([{"role": "user", "content": "hi2"}], "sys"), "Fast OK")
        # Second call skips the cooled-down 503 model and hits working fallback directly
        self.assertEqual(mock_urlopen.call_count, 3)
        self.assertIn("gemini-3.5-flash", mock_urlopen.call_args_list[2].args[0].full_url)


if __name__ == "__main__":
    unittest.main()
