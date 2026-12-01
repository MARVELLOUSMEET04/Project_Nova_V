import importlib.util
import os
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(importlib.util.find_spec("fastapi"), "FastAPI dependency is not installed")
class FastApiBridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.api import fastapi_app

        cls.api = fastapi_app

    def setUp(self):
        self.old_token = self.api._token
        self.old_brain = self.api._brain
        self.old_firebase_project = self.api._firebase_project_id
        self.old_allowed_emails = self.api._allowed_emails
        self.old_public_presentation = self.api._public_presentation
        self.old_sessions = self.api._user_sessions.copy()
        self.api._token = "test-token-with-more-than-32-characters"
        self.api._firebase_project_id = ""
        self.api._allowed_emails = set()
        self.api._public_presentation = False
        self.api._user_sessions.clear()
        self.api._brain = Mock()
        self.api._brain.model = "qwen2.5:3b"
        self.api._brain.primary_provider = "ollama"
        self.api._brain.think.return_value = "Hello from NOVA"

    def tearDown(self):
        self.api._token = self.old_token
        self.api._brain = self.old_brain
        self.api._firebase_project_id = self.old_firebase_project
        self.api._allowed_emails = self.old_allowed_emails
        self.api._public_presentation = self.old_public_presentation
        self.api._user_sessions.clear()
        self.api._user_sessions.update(self.old_sessions)

    def test_health_requires_token_and_returns_service(self):
        from fastapi import HTTPException

        request = self._request("http", "127.0.0.1")
        with self.assertRaises(HTTPException) as denied:
            self.api.health(request, None)
        self.assertEqual(denied.exception.status_code, 401)
        self.assertEqual(
            self.api.health(request, "Bearer test-token-with-more-than-32-characters"),
            {"status": "ok", "service": "NOVA"},
        )

    def test_chat_requires_token_and_returns_reply_and_model(self):
        from fastapi import HTTPException

        body = self.api.ChatRequest(message="Hello")
        request = self._request("http", "127.0.0.1")
        with self.assertRaises(HTTPException):
            self.api.chat(body, request, "Bearer wrong")
        self.assertEqual(
            self.api.chat(body, request, "Bearer test-token-with-more-than-32-characters"),
            {"reply": "Hello from NOVA", "model": "qwen2.5:3b"},
        )

    def test_remote_http_is_rejected_before_route_handling(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as denied:
            self.api.health(self._request("http", "192.168.1.10"),
                            "Bearer test-token-with-more-than-32-characters")
        self.assertEqual(denied.exception.status_code, 426)
        self.assertEqual(
            self.api.health(self._request("https", "192.168.1.10"),
                            "Bearer test-token-with-more-than-32-characters"),
            {"status": "ok", "service": "NOVA"},
        )
        forwarded = self._request(
            "http", "192.168.1.10", [(b"x-forwarded-proto", b"https")]
        )
        with patch.dict(os.environ, {"K_SERVICE": "nova-api"}):
            self.api._require_secure_transport(forwarded)

    def test_firebase_auth_requires_verified_allowlisted_account(self):
        from fastapi import HTTPException

        claims = {
            "uid": "superior-123", "email": "boss@example.com", "email_verified": True
        }
        self.api._firebase_project_id = "nova-demo"
        self.api._allowed_emails = {"boss@example.com"}
        with patch("app.api.fastapi_app.verify_firebase_token", return_value=claims) as verify:
            self.assertEqual(
                self.api._authorize("Bearer firebase-id-token"), "superior-123"
            )
        verify.assert_called_once()
        claims["email"] = "other@example.com"
        with patch("app.api.fastapi_app.verify_firebase_token", return_value=claims):
            with self.assertRaises(HTTPException) as denied:
                self.api._authorize("Bearer firebase-id-token")
        self.assertEqual(denied.exception.status_code, 403)

    def test_public_presentation_accepts_any_verified_firebase_account(self):
        claims = {
            "uid": "guest-456", "email": "guest@example.com", "email_verified": True
        }
        self.api._firebase_project_id = "nova-demo"
        self.api._public_presentation = True
        self.api._allowed_emails = set()
        with patch("app.api.fastapi_app.verify_firebase_token", return_value=claims):
            self.assertEqual(self.api._authorize("Bearer firebase-id-token"), "guest-456")

    def test_public_presentation_accepts_firebase_anonymous_session(self):
        claims = {
            "uid": "guest-789",
            "firebase": {"sign_in_provider": "anonymous"},
        }
        self.api._firebase_project_id = "nova-demo"
        self.api._public_presentation = True
        self.api._allowed_emails = set()
        with patch("app.api.fastapi_app.verify_firebase_token", return_value=claims):
            self.assertEqual(self.api._authorize("Bearer firebase-id-token"), "guest-789")

    def test_public_presentation_still_rejects_unverified_firebase_accounts(self):
        from fastapi import HTTPException

        claims = {"uid": "guest-456", "email": "guest@example.com", "email_verified": False}
        self.api._firebase_project_id = "nova-demo"
        self.api._public_presentation = True
        with patch("app.api.fastapi_app.verify_firebase_token", return_value=claims):
            with self.assertRaises(HTTPException) as denied:
                self.api._authorize("Bearer firebase-id-token")
        self.assertEqual(denied.exception.status_code, 403)

    def test_firebase_conversation_brains_are_separated_by_user_and_session(self):
        self.api._firebase_project_id = "nova-demo"
        with unittest.mock.patch("app.api.fastapi_app.Brain") as brain_factory:
            brain_factory.side_effect = [Mock(), Mock()]
            first = self.api._brain_for_session("user-a", "phone-session")
            again = self.api._brain_for_session("user-a", "phone-session")
            other = self.api._brain_for_session("user-b", "phone-session")
        self.assertIs(first, again)
        self.assertIsNot(first, other)
        self.assertEqual(brain_factory.call_count, 2)

    def test_presentation_brain_disables_local_pc_and_data_skills(self):
        with patch.dict(os.environ, {
            "NOVA_PRESENTATION_MODE": "true",
            "NOVA_PRIMARY_PROVIDER": "ollama",
            "NOVA_FALLBACK_PROVIDER": "none",
        }):
            brain = self.api._new_brain()
        for name in ("computer", "file_search", "system_info", "memory", "notes", "reminders", "clipboard", "knowledge", "file_share", "projects", "file_editor", "system_control", "vision", "coding"):
            self.assertEqual(
                brain.skill_manager.execute_skill(name),
                "That local NOVA feature is disabled in this shared presentation demo.",
            )
        self.assertIn("disabled", brain.think("/session list"))

    def test_routes_and_local_origin_cors_are_configured(self):
        paths = {route.path for route in self.api.app.routes}
        self.assertIn("/health", paths)
        self.assertIn("/session", paths)
        self.assertIn("/control", paths)
        self.assertIn("/shares", paths)
        self.assertIn("/shares/{share_id}/download", paths)
        self.assertIn("/files/upload", paths)
        self.assertIn("/vision", paths)
        self.assertIn("/chat", paths)
        cors = self.api.app.user_middleware[0].kwargs
        self.assertIn("http://localhost:5173", cors["allow_origins"])
        self.assertIn("http://127.0.0.1:5173", cors["allow_origins"])
        self.assertRegex("http://192.168.1.10:5173", cors["allow_origin_regex"])
        self.assertNotRegex("https://example.com", cors["allow_origin_regex"])

    def test_session_and_control_endpoints_manage_provider_model_and_reset(self):
        from fastapi import HTTPException
        from app.brain.brain import Brain

        self.api._brain = Brain(primary_provider="ollama", fallback_provider="none", gemini_provider=Mock())
        request = self._request("http", "127.0.0.1")
        token = "Bearer test-token-with-more-than-32-characters"

        info = self.api.session_info(request, "default", token)
        self.assertEqual(info["primary_provider"], "ollama")
        self.assertIn("time", info["skills"])

        updated = self.api.control(
            self.api.ControlRequest(action="set_model", value="llama3.2:3b"),
            request,
            token,
        )
        self.assertEqual(updated["model"], "llama3.2:3b")

        self.api._brain.messages.append({"role": "user", "content": "hello"})
        reset = self.api.control(
            self.api.ControlRequest(action="reset_chat"),
            request,
            token,
        )
        self.assertEqual(len(self.api._brain.messages), 1)
        self.assertEqual(reset["model"], "llama3.2:3b")

        with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "true"}):
            with self.assertRaises(HTTPException) as denied:
                self.api.control(
                    self.api.ControlRequest(action="set_provider", value="gemini"),
                    request,
                    token,
                )
            self.assertEqual(denied.exception.status_code, 403)

    def test_fastapi_file_share_and_upload_endpoints(self):
        import base64
        import tempfile
        from pathlib import Path
        from fastapi import HTTPException
        from app.api.file_share import FileShareManager
        from app.brain.brain import Brain

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            doc = root / "report.txt"
            doc.write_text("report body", encoding="utf-8")
            manager = FileShareManager(
                database_path=root / "shares.sqlite3",
                search_roots=[root],
                inbox_dir=root / "inbox",
            )
            self.api._brain = Brain(file_share_manager=manager, fallback_provider="none")
            request = self._request("http", "127.0.0.1")
            token = "Bearer test-token-with-more-than-32-characters"

            self.api._brain.think("share file report.txt to my phone")
            listed = self.api.list_shared_files(request, "default", token)
            self.assertEqual(len(listed["shares"]), 1)
            share_id = listed["shares"][0]["share_id"]

            resp = self.api.download_shared_file(share_id, request, "default", token)
            self.assertEqual(Path(resp.path), doc.resolve())

            uploaded = self.api.upload_file_to_laptop(
                self.api.FileUploadRequest(
                    filename="phone_memo.txt",
                    content_base64=base64.b64encode(b"uploaded from phone").decode("ascii"),
                ),
                request,
                "default",
                token,
            )
            self.assertEqual(uploaded["filename"], "phone_memo.txt")
            self.assertEqual((root / "inbox" / "phone_memo.txt").read_bytes(), b"uploaded from phone")

            removed = self.api.delete_shared_file(share_id, request, "default", token)
            self.assertTrue(removed["removed"])

            with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "true"}):
                with self.assertRaises(HTTPException) as denied:
                    self.api.list_shared_files(request, "default", token)
                self.assertEqual(denied.exception.status_code, 403)

    def test_fastapi_vision_endpoint_analyzes_image_and_blocks_presentation_mode(self):
        import base64
        from fastapi import HTTPException
        from app.brain.brain import Brain

        gemini = Mock()
        gemini.model = "gemini-3.8-flash"
        gemini.analyze_image.return_value = "A screenshot of NOVA."
        brain = Brain(primary_provider="ollama", fallback_provider="none", gemini_provider=gemini)
        self.api._brain = brain
        request = self._request("http", "127.0.0.1")
        token = "Bearer test-token-with-more-than-32-characters"

        res = self.api.vision_query(
            self.api.VisionRequest(
                filename="screen.png",
                content_base64=base64.b64encode(b"\x89PNG\r\n").decode("ascii"),
                prompt="What is shown?",
            ),
            request,
            token,
        )
        self.assertEqual(res["reply"], "A screenshot of NOVA.")
        self.assertIn("[Image: screen.png]", brain.messages[-2]["content"])

        with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "true"}):
            with self.assertRaises(HTTPException) as denied:
                self.api.vision_query(
                    self.api.VisionRequest(
                        filename="screen.png",
                        content_base64=base64.b64encode(b"\x89PNG").decode("ascii"),
                    ),
                    request,
                    token,
                )
            self.assertEqual(denied.exception.status_code, 403)

    def test_auth_mode_and_static_web_serving_routes(self):
        import tempfile
        from pathlib import Path
        from fastapi import HTTPException
        from fastapi.responses import FileResponse

        request = self._request("http", "127.0.0.1")
        self.assertEqual(self.api.auth_mode(request), {"auth_mode": "token"})
        self.api._firebase_project_id = "demo-proj"
        self.assertEqual(self.api.auth_mode(request), {"auth_mode": "firebase"})
        self.api._firebase_project_id = ""

        with self.assertRaises(HTTPException) as denied:
            self.api.auth_mode(self._request("http", "192.168.1.25"))
        self.assertEqual(denied.exception.status_code, 426)

        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            (dist / "assets").mkdir(parents=True)
            (dist / "index.html").write_text("<html>NOVA</html>", encoding="utf-8")
            (dist / "assets" / "app.js").write_text("console.log('nova');", encoding="utf-8")
            (Path(tmp) / "secret.txt").write_text("secret", encoding="utf-8")

            with patch.object(self.api, "_WEB_DIST_DIR", dist):
                index_resp = self.api.serve_web_app(request)
                self.assertIsInstance(index_resp, FileResponse)
                self.assertEqual(Path(index_resp.path).name, "index.html")

                asset_resp = self.api.serve_web_asset("app.js", request)
                self.assertIsInstance(asset_resp, FileResponse)
                self.assertEqual(Path(asset_resp.path).name, "app.js")

                with self.assertRaises(HTTPException) as traversal:
                    self.api.serve_web_asset("../../secret.txt", request)
                self.assertEqual(traversal.exception.status_code, 404)

                self.api._firebase_project_id = "demo-proj"
                with self.assertRaises(HTTPException) as disabled:
                    self.api.serve_web_app(request)
                self.assertEqual(disabled.exception.status_code, 404)

    def test_loopback_pairing_code_is_single_use_and_localhost_only(self):
        from fastapi import HTTPException

        local_req = self._request("http", "127.0.0.1")
        remote_req = self._request("https", "192.168.1.30")
        code = self.api.issue_launch_code(ttl_seconds=30)

        with self.assertRaises(HTTPException) as remote_denied:
            self.api.pair_local_session(self.api.PairRequest(code=code), remote_req)
        self.assertEqual(remote_denied.exception.status_code, 403)

        paired = self.api.pair_local_session(self.api.PairRequest(code=code), local_req)
        self.assertEqual(paired["token"], self.api._token)
        self.assertTrue(paired["remember"])

        # Reusing the same one-time code must fail.
        with self.assertRaises(HTTPException) as reuse_denied:
            self.api.pair_local_session(self.api.PairRequest(code=code), local_req)
        self.assertEqual(reuse_denied.exception.status_code, 401)

    def test_desktop_status_and_settings_require_auth_and_block_presentation_mode(self):
        from fastapi import HTTPException

        local_req = self._request("http", "127.0.0.1")
        token = "Bearer test-token-with-more-than-32-characters"

        with self.assertRaises(HTTPException) as no_auth:
            self.api.desktop_status(local_req, None)
        self.assertEqual(no_auth.exception.status_code, 401)

        old_hooks = self.api._desktop_hooks
        try:
            self.api.set_desktop_hooks({
                "get_status": lambda: {"desktop_runtime": True, "ollama_running": False, "lan_mode": False},
                "update_settings": lambda patch: {"desktop_runtime": True, "lan_mode": bool(patch.get("lan_mode"))},
                "start_ollama": lambda: "Ollama started.",
            })
            self.api.push_ui_alert("Reminder: Stand up")
            status = self.api.desktop_status(local_req, token)
            self.assertTrue(status["desktop_runtime"])
            self.assertEqual(status["alerts"], ["Reminder: Stand up"])

            updated = self.api.update_desktop_settings(
                self.api.DesktopSettingsRequest(lan_mode=True),
                local_req,
                token,
            )
            self.assertTrue(updated["lan_mode"])

            started = self.api.desktop_start_ollama(local_req, token)
            self.assertEqual(started["message"], "Ollama started.")

            with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "true"}):
                with self.assertRaises(HTTPException) as denied:
                    self.api.desktop_status(local_req, token)
                self.assertEqual(denied.exception.status_code, 403)
        finally:
            self.api.set_desktop_hooks(old_hooks)

    def test_phone_qr_connect_and_pair_enforce_lan_https_and_single_use(self):
        from fastapi import HTTPException

        local_req = self._request("http", "127.0.0.1")
        lan_https = self._request("https", "192.168.1.44")
        lan_http = self._request("http", "192.168.1.44")
        public_https = self._request("https", "8.8.8.8")
        token = "Bearer test-token-with-more-than-32-characters"

        old_hooks = self.api._desktop_hooks
        try:
            self.api.set_desktop_hooks({"enable_phone_connect": lambda: "https://192.168.1.14:8443"})
            with self.assertRaises(HTTPException) as remote_connect_denied:
                self.api.desktop_phone_connect(lan_https, token)
            self.assertEqual(remote_connect_denied.exception.status_code, 403)

            qr_payload = self.api.desktop_phone_connect(local_req, token)
            self.assertEqual(qr_payload["lan_url"], "https://192.168.1.14:8443")
            self.assertIn("#phone_pair=", qr_payload["pair_url"])
            self.assertGreater(len(qr_payload["qr_rows"]), 15)

            code = qr_payload["pair_url"].split("#phone_pair=", 1)[1]
            with self.assertRaises(HTTPException) as http_denied:
                self.api.pair_phone_session(self.api.PairRequest(code=code), lan_http)
            self.assertEqual(http_denied.exception.status_code, 426)

            with self.assertRaises(HTTPException) as public_denied:
                self.api.pair_phone_session(self.api.PairRequest(code=code), public_https)
            self.assertEqual(public_denied.exception.status_code, 403)

            paired = self.api.pair_phone_session(self.api.PairRequest(code=code), lan_https)
            self.assertEqual(paired["token"], self.api._token)

            with self.assertRaises(HTTPException) as reuse_denied:
                self.api.pair_phone_session(self.api.PairRequest(code=code), lan_https)
            self.assertEqual(reuse_denied.exception.status_code, 401)
        finally:
            self.api.set_desktop_hooks(old_hooks)

    def test_chat_auto_saves_history_and_loads_and_deletes_threads(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from fastapi import HTTPException
        from app.brain.brain import Brain
        from app.memory.conversation_store import ConversationStore

        with tempfile.TemporaryDirectory() as tmp:
            store = ConversationStore(Path(tmp) / "history.sqlite3")
            self.api._brain = Brain(
                primary_provider="ollama",
                fallback_provider="none",
                gemini_provider=Mock(),
                conversation_store=store,
            )
            req = self._request("http", "127.0.0.1")
            tok = "Bearer test-token-with-more-than-32-characters"

            with patch(
                "app.brain.brain.chat",
                return_value=SimpleNamespace(message=SimpleNamespace(content="First thread reply")),
            ):
                self.api.chat(
                    self.api.ChatRequest(message="Summarize my project goals", session_id="t1"),
                    req,
                    tok,
                )

            listing = self.api.list_history(req, "t1", tok)
            self.assertEqual(len(listing["sessions"]), 1)
            session_row = listing["sessions"][0]
            self.assertEqual(session_row["thread_key"], "t1")

            self.api.control(self.api.ControlRequest(action="reset_chat", session_id="t1"), req, tok)
            self.assertEqual(len(self.api._brain.messages), 1)

            loaded = self.api.load_history_session("t1", req, "t2", tok)
            self.assertEqual(len(loaded["messages"]), 2)
            self.assertTrue(any(m["content"] == "First thread reply" for m in self.api._brain.messages))

            with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "true"}):
                self.assertEqual(self.api.list_history(req, "t1", tok), {"sessions": []})
                with self.assertRaises(HTTPException) as denied:
                    self.api.load_history_session("t1", req, "t1", tok)
                self.assertEqual(denied.exception.status_code, 403)

            deleted = self.api.delete_history_session("t1", req, "t1", tok)
            self.assertTrue(deleted["deleted"])
            self.assertEqual(self.api.list_history(req, "t1", tok)["sessions"], [])

    def test_set_model_updates_active_gemini_or_ollama_model(self):
        from app.brain.brain import Brain

        gemini = Mock()
        gemini.model = "gemini-3.8-flash"
        self.api._brain = Brain(
            primary_provider="gemini",
            fallback_provider="ollama",
            gemini_provider=gemini,
        )
        req = self._request("http", "127.0.0.1")
        tok = "Bearer test-token-with-more-than-32-characters"

        updated = self.api.control(
            self.api.ControlRequest(action="set_model", value="gemini-2.5-flash"),
            req,
            tok,
        )
        self.assertEqual(updated["model"], "gemini-2.5-flash")
        self.assertEqual(updated["gemini_model"], "gemini-2.5-flash")

    def test_control_stop_action_signals_brain_even_in_presentation_mode(self):
        from app.brain.brain import Brain

        real_brain = Brain(fallback_provider="none")
        stop_spy = Mock(wraps=real_brain.request_stop)
        real_brain.request_stop = stop_spy
        self.api._brain = real_brain
        req = self._request("http", "127.0.0.1")
        tok = "Bearer test-token-with-more-than-32-characters"

        with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "true"}):
            res = self.api.control(
                self.api.ControlRequest(action="stop", value=""),
                req,
                tok,
            )
        stop_spy.assert_called_once()
        self.assertIn("skills", res)

    @staticmethod
    def _request(scheme, address, headers=None):
        from starlette.requests import Request

        return Request({
            "type": "http", "method": "GET", "path": "/health", "headers": headers or [],
            "scheme": scheme, "client": (address, 40000), "server": (address, 8000),
        })


if __name__ == "__main__":
    unittest.main()
