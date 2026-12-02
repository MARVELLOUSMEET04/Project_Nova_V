from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

import app.api.fastapi_app as fastapi_app
from app.agents.executor import TaskExecutor
from app.brain.brain import Brain
from app.brain.tool_router import extract_tool_calls, should_enable_tools
from app.memory.conversation_store import ConversationStore
from app.memory.knowledge_base import KnowledgeBase
from app.memory.long_term import LongTermMemory
from app.notes.notes_skill import NoteStore, NotesSkill
from app.skills.briefing_skill import BriefingSkill
from app.skills.calendar_skill import CalendarSkill, parse_ics_events
from app.skills.email_skill import EmailSkill, validate_recipient_email
from app.skills.google_workspace import GoogleWorkspaceAuth
from app.skills.skill_manager import SkillManager
from app.skills.system_control_skill import SystemControlSkill
from app.skills.system_info_skill import SystemInfoSkill
from app.utils.windows_app import DesktopPrefs, load_desktop_prefs, save_desktop_prefs


class DummyWeatherSkill:
    def execute(self, city: str) -> str:
        return f"Current weather in {city}: 26°C, clear sky."


class DummyRemindersSkill:
    def execute(self, action: str, value=None) -> str:
        return "Due reminders:\n[1] 2026-12-01 09:00 — Submit report"


class JarvisWorkspaceTests(unittest.TestCase):
    def test_email_skill_validation_draft_and_confirmation_gate(self):
        sent_calls = []

        def fake_fetch(query: str, limit: int):
            return [
                {"from": "boss@example.com", "subject": "Q4 Launch", "snippet": f"Matched {query}"}
            ]

        def fake_send(to_addr: str, subject: str, body: str) -> str:
            sent_calls.append((to_addr, subject, body))
            return f"Email sent to {to_addr} with subject '{subject}'."

        with TemporaryDirectory() as tmp:
            auth = GoogleWorkspaceAuth(data_dir=Path(tmp))
            skill = EmailSkill(auth=auth, fetch_messages_fn=fake_fetch, send_message_fn=fake_send)

            unread = skill.execute("unread")
            self.assertIn("Q4 Launch", unread)

            search = skill.execute("search", "launch")
            self.assertIn("Matched launch", search)

            with self.assertRaises(ValueError):
                validate_recipient_email("bad\r\nheader@example.com")
            with self.assertRaises(ValueError):
                validate_recipient_email("not-an-email")

            staged = skill.execute("draft", ("Alice <alice@example.com>", "Hello\nWorld", "See you at 5pm."))
            self.assertIn("Staged email draft (not sent yet)", staged)
            self.assertEqual(sent_calls, [])

            cancelled = skill.execute("cancel")
            self.assertIn("Discarded", cancelled)
            self.assertIsNone(skill.pending_draft)

            skill.execute("draft", ("bob@example.com", "Update", "Build is green."))
            confirmed = skill.execute("confirm_send")
            self.assertIn("Email sent to bob@example.com", confirmed)
            self.assertEqual(sent_calls, [("bob@example.com", "Update", "Build is green.")])
            self.assertIsNone(skill.pending_draft)

    def test_calendar_skill_ics_parse_local_create_and_free_slots(self):
        today_ymd = datetime.now().strftime("%Y%m%d")
        ics_payload = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Morning Standup\r\n"
            f"DTSTART:{today_ymd}T100000\r\n"
            f"DTEND:{today_ymd}T103000\r\n"
            "LOCATION:Zoom\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        parsed = parse_ics_events(ics_payload)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["summary"], "Morning Standup")

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            auth = GoogleWorkspaceAuth(data_dir=tmp_path)
            with patch.dict("os.environ", {"NOVA_GOOGLE_CALENDAR_ICS_URL": "https://calendar.google.com/test.ics"}):
                cal = CalendarSkill(
                    database_path=tmp_path / "calendar.sqlite3",
                    auth=auth,
                    fetch_ics_fn=lambda: ics_payload,
                )
                created = cal.execute(
                    "create",
                    f"Design Review | {datetime.now().strftime('%Y-%m-%d')} 14:00 | 45m | Studio",
                )
                self.assertIn("Scheduled 'Design Review'", created)

                today_view = cal.execute("today")
                self.assertIn("Morning Standup", today_view)
                self.assertIn("Design Review", today_view)
                fixed_morning = datetime.now().astimezone().replace(hour=9, minute=30, second=0, microsecond=0)
                with patch("app.skills.calendar_skill.datetime") as mock_dt:
                    mock_dt.now.return_value = fixed_morning
                    mock_dt.strptime.side_effect = datetime.strptime
                    mock_dt.fromisoformat.side_effect = datetime.fromisoformat
                    free_out = cal.execute("free")
                self.assertIn("Open windows", free_out)
                self.assertIn("10:30 to 14:00", free_out)

    def test_briefing_skill_combines_weather_calendar_reminders_and_inbox(self):
        today_str = datetime.now().strftime("%Y-%m-%d")
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            auth = GoogleWorkspaceAuth(data_dir=tmp_path)
            cal = CalendarSkill(database_path=tmp_path / "calendar.sqlite3", auth=auth)
            cal.create_event("Board Prep", f"{today_str} 11:00", "30m")
            email = EmailSkill(
                auth=auth,
                fetch_messages_fn=lambda _q, _l: [{"from": "team@nova.ai", "subject": "Sprint Notes", "snippet": "Ready"}],
            )
            briefing = BriefingSkill(
                calendar_skill=cal,
                email_skill=email,
                weather_skill=DummyWeatherSkill(),
                reminders_skill=DummyRemindersSkill(),
            )
            out = briefing.execute("daily", "Pune")
            self.assertIn("Weather (Pune)", out)
            self.assertIn("Board Prep", out)
            self.assertIn("Submit report", out)
            self.assertIn("Sprint Notes", out)

    def test_brain_routes_workspace_commands_without_llm_and_requires_confirm_to_send(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            auth = GoogleWorkspaceAuth(data_dir=tmp_path)
            sent = []
            sm = SkillManager()
            sm.register_skill("weather", DummyWeatherSkill())
            sm.register_skill(
                "email",
                EmailSkill(
                    auth=auth,
                    fetch_messages_fn=lambda _q, _l: [{"from": "hr@example.com", "subject": "Offer", "snippet": "Check"}],
                    send_message_fn=lambda to, s, b: (sent.append((to, s, b)) or f"Email sent to {to}"),
                ),
            )
            cal = CalendarSkill(database_path=tmp_path / "calendar.sqlite3", auth=auth)
            sm.register_skill("calendar", cal)
            sm.register_skill(
                "briefing",
                BriefingSkill(calendar_skill=cal, email_skill=sm.get_skill("email"), weather_skill=DummyWeatherSkill()),
            )
            brain = Brain(
                skill_manager=sm,
                memory_store=LongTermMemory(tmp_path / "mem.sqlite3"),
                knowledge_base=KnowledgeBase(tmp_path / "kb.sqlite3"),
                conversation_store=ConversationStore(tmp_path / "conv.sqlite3"),
                project_store_path=tmp_path / "projects.sqlite3",
                calendar_db_path=tmp_path / "calendar.sqlite3",
                google_data_dir=tmp_path,
            )
            brain.think("/email draft bob@example.com | Hello | Just testing")
            self.assertEqual(sent, [])
            no_confirm = brain.think("/email send")
            self.assertIn("confirm", no_confirm.lower())
            self.assertEqual(sent, [])
            confirmed = brain.think("/email send confirm")
            self.assertIn("Email sent to bob@example.com", confirmed)
            self.assertEqual(len(sent), 1)
            self.assertIn("Offer", brain.think("check my unread emails"))
            self.assertIn("Briefing", brain.think("/briefing Mumbai"))

    def test_executor_supports_email_calendar_and_briefing_actions(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sent = []
            auth = GoogleWorkspaceAuth(data_dir=tmp_path)
            sm = SkillManager()
            sm.register_skill(
                "email",
                EmailSkill(
                    auth=auth,
                    fetch_messages_fn=lambda _q, _l: [{"from": "a@b.com", "subject": "Ping", "snippet": "Hi"}],
                    send_message_fn=lambda to, s, b: (sent.append((to, s, b)) or f"Email sent to {to}"),
                ),
            )
            cal = CalendarSkill(database_path=tmp_path / "calendar.sqlite3", auth=auth)
            sm.register_skill("calendar", cal)
            sm.register_skill("briefing", BriefingSkill(calendar_skill=cal, email_skill=sm.get_skill("email")))

            executor = TaskExecutor()
            plan_json = (
                '{"steps": ['
                '{"action": "briefing.daily", "args": {}, "reason": "Summary"}, '
                '{"action": "calendar.create", "args": {"spec": "Sync | 2026-12-06 10:00 | 30m"}, "reason": "Add"}, '
                '{"action": "email.send", "args": {"to": "alex@example.com", "subject": "Hi", "body": "Notes attached"}, "reason": "Reply"}'
                ']}'
            )
            review = executor.propose("Morning workflow", lambda _msgs, _sys: plan_json, sm)
            self.assertIn("briefing.daily", review)
            first = executor.approve_next(sm)
            self.assertIn("Briefing", first)
            second = executor.approve_next(sm)
            self.assertIn("Scheduled 'Sync'", second)
            third = executor.approve_next(sm)
            self.assertIn("Email sent to alex@example.com", third)
            self.assertEqual(sent, [("alex@example.com", "Hi", "Notes attached")])

    def test_desktop_prefs_briefing_fields_and_fastapi_endpoints(self):
        with TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "desktop_prefs.json"
            prefs = DesktopPrefs(auto_morning_briefing=True, briefing_hour=9, last_briefing_date="2026-12-01")
            save_desktop_prefs(prefs, prefs_path)
            loaded = load_desktop_prefs(prefs_path)
            self.assertTrue(loaded.auto_morning_briefing)
            self.assertEqual(loaded.briefing_hour, 9)
            self.assertEqual(loaded.last_briefing_date, "2026-12-01")

        client = TestClient(fastapi_app.app, base_url="https://127.0.0.1")
        token = "z" * 40
        headers = {"Authorization": f"Bearer {token}"}
        with patch.object(fastapi_app, "_token", token), patch.object(fastapi_app, "_firebase_project_id", ""):
            r_int = client.get("/desktop/integrations", headers=headers)
            self.assertEqual(r_int.status_code, 200)
            self.assertIn("calendar_ready", r_int.json())

            r_brief = client.get("/desktop/briefing", headers=headers)
            self.assertEqual(r_brief.status_code, 200)
            self.assertIn("briefing", r_brief.json())

            loopback_req = Request({"type": "http", "scheme": "http", "headers": [], "client": ("127.0.0.1", 55000)})
            with self.assertRaises(HTTPException) as ctx:
                fastapi_app.desktop_connect_google(loopback_req, headers["Authorization"])
            self.assertEqual(ctx.exception.status_code, 400)

        with (
            patch.object(fastapi_app, "_token", token),
            patch.object(fastapi_app, "_firebase_project_id", ""),
            patch.dict("os.environ", {"NOVA_PRESENTATION_MODE": "1"}),
        ):
            r_pres = client.get("/desktop/integrations", headers=headers)
            self.assertEqual(r_pres.status_code, 403)
            r_pres_brief = client.get("/desktop/briefing", headers=headers)
            self.assertEqual(r_pres_brief.status_code, 403)


class JarvisPoint3ToolAndOsTests(unittest.TestCase):
    def test_system_info_battery_windows_and_network_telemetry(self):
        info = SystemInfoSkill(
            battery_fn=lambda: "Battery: 78% (Charging / plugged in)",
            windows_fn=lambda: "Active window: Visual Studio Code\nOpen windows:\n- Visual Studio Code\n- Chrome",
            network_fn=lambda: "Wi-Fi: Studio5G (connected, signal 94%)",
        )
        self.assertIn("Battery: 78%", info.execute("summary"))
        self.assertEqual(info.execute("battery"), "Battery: 78% (Charging / plugged in)")
        self.assertIn("Visual Studio Code", info.execute("windows"))
        self.assertIn("Studio5G", info.execute("network"))

    def test_system_control_brightness_minimize_focus_and_settings(self):
        calls = []
        ctrl = SystemControlSkill(
            key_sender=lambda vk, rep: calls.append(("vk", vk, rep)),
            brightness_setter=lambda mode, val: (calls.append(("bright", mode, val)) or f"Brightness {mode} {val}%"),
            minimizer=lambda: calls.append(("min",)),
            window_focuser=lambda q: f"Focused window '{q}'",
            settings_opener=lambda page: f"Opened Windows {page} settings",
        )
        self.assertEqual(ctrl.execute("brightness_set", 200), "Brightness set 100%")
        self.assertEqual(ctrl.execute("brightness_set", 0), "Brightness set 5%")
        self.assertEqual(ctrl.execute("brightness_up", 10), "Brightness delta 10%")
        self.assertEqual(ctrl.execute("brightness_down", 10), "Brightness delta -10%")
        self.assertEqual(ctrl.execute("minimize_all"), "Minimized open desktop windows.")
        self.assertEqual(ctrl.execute("focus_window", "Code"), "Focused window 'Code'")
        self.assertEqual(ctrl.execute("open_settings", "wifi"), "Opened Windows wifi settings")
        with self.assertRaises(ValueError):
            ctrl.execute("focus_window", "")

    def test_brain_routes_os_controls_and_telemetry_without_llm(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sm = SkillManager()
            sm.register_skill(
                "system_info",
                SystemInfoSkill(
                    battery_fn=lambda: "Battery: 84% (On battery)",
                    windows_fn=lambda: "Active window: NOVA Studio\nOpen windows:\n- NOVA Studio",
                    network_fn=lambda: "Wi-Fi: HomeNet (connected)",
                ),
            )
            sm.register_skill(
                "system_control",
                SystemControlSkill(
                    brightness_setter=lambda mode, val: f"Set brightness ({mode}) {val}%",
                    minimizer=lambda: None,
                    window_focuser=lambda q: f"Focused '{q}'",
                    settings_opener=lambda page: f"Opened {page}",
                ),
            )
            brain = Brain(
                skill_manager=sm,
                memory_store=LongTermMemory(tmp_path / "mem.sqlite3"),
                knowledge_base=KnowledgeBase(tmp_path / "kb.sqlite3"),
                conversation_store=ConversationStore(tmp_path / "conv.sqlite3"),
                project_store_path=tmp_path / "projects.sqlite3",
                calendar_db_path=tmp_path / "calendar.sqlite3",
                google_data_dir=tmp_path,
            )
            self.assertIn("65%", brain.think("set brightness to 65"))
            self.assertIn("Battery: 84%", brain.think("check my battery"))
            self.assertIn("NOVA Studio", brain.think("what windows are open"))
            self.assertEqual(brain.think("open bluetooth settings"), "Opened bluetooth")
            self.assertEqual(brain.think("switch to Chrome"), "Focused 'Chrome'")
            self.assertNotIn("Focused", str(Brain._get_system_control_action("switch to local")))

    def test_tool_router_executes_read_tools_and_stages_mutations(self):
        self.assertFalse(should_enable_tools("Hello!"))
        self.assertTrue(should_enable_tools("Check my battery and today's calendar, then save a note."))

        calls_parsed, _ = extract_tool_calls('{"tool_calls": [{"name": "get_time", "arguments": {}}]}')
        self.assertEqual([c.name for c in calls_parsed], ["get_time"])

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sm = SkillManager()
            note_store = NoteStore(tmp_path / "notes.sqlite3")
            sm.register_skill("notes", NotesSkill(note_store))
            sm.register_skill("system_info", SystemInfoSkill(battery_fn=lambda: "Battery: 91% (Plugged in)"))
            cal = CalendarSkill(database_path=tmp_path / "calendar.sqlite3", auth=GoogleWorkspaceAuth(data_dir=tmp_path))
            cal.create_event("Demo Sync", f"{datetime.now().strftime('%Y-%m-%d')} 16:00", "30m")
            sm.register_skill("calendar", cal)

            tool_round = SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    tool_calls=[
                        SimpleNamespace(function=SimpleNamespace(name="get_system_info", arguments={"scope": "battery"})),
                        SimpleNamespace(function=SimpleNamespace(name="get_calendar", arguments={"mode": "today"})),
                        SimpleNamespace(
                            function=SimpleNamespace(
                                name="stage_action",
                                arguments={
                                    "action": "notes.create",
                                    "args": {"title": "Battery check", "content": "Battery at 91% before Demo Sync"},
                                    "reason": "Save battery note",
                                },
                            )
                        ),
                    ],
                )
            )
            final_round = SimpleNamespace(
                message=SimpleNamespace(
                    content="Battery is at 91% and you have Demo Sync today at 16:00. Confirm with /approve to save your note.",
                    tool_calls=None,
                )
            )

            with patch("app.brain.brain.chat", side_effect=[tool_round, final_round]) as mock_chat:
                brain = Brain(
                    primary_provider="ollama",
                    fallback_provider="none",
                    skill_manager=sm,
                    memory_store=LongTermMemory(tmp_path / "mem.sqlite3"),
                    knowledge_base=KnowledgeBase(tmp_path / "kb.sqlite3"),
                    conversation_store=ConversationStore(tmp_path / "conv.sqlite3"),
                    project_store_path=tmp_path / "projects.sqlite3",
                    calendar_db_path=tmp_path / "calendar.sqlite3",
                    google_data_dir=tmp_path,
                )
                reply = brain.think("Check my battery and today's calendar, then save a note.")
                self.assertIn("91%", reply)
                self.assertIn("Demo Sync", reply)
                self.assertEqual(mock_chat.call_count, 2)
                # Note must NOT be written until explicit user approval!
                self.assertNotIn("Battery check", sm.execute_skill("notes", "list"))
                self.assertIsNotNone(brain.executor.active_plan)
                brain.executor.approve_next(sm)
                self.assertIn("Battery check", sm.execute_skill("notes", "list"))
                self.assertIn("Battery at 91%", sm.execute_skill("notes", "read", 1))

                # JSON fallback path via Gemini provider
                gemini = Mock()
                gemini.generate.side_effect = [
                    '{"tool_calls": [{"name": "get_system_info", "arguments": {"scope": "battery"}}]}',
                    "Your battery is currently at 91%.",
                ]
                brain.gemini_provider = gemini
                brain.set_provider("gemini")
                gemini_reply = brain.think("/tools what is my battery status right now?")
                self.assertIn("91%", gemini_reply)
                self.assertEqual(gemini.generate.call_count, 2)

    def test_executor_allows_point3_system_actions(self):
        sm = SkillManager()
        sm.register_skill("system_info", SystemInfoSkill(battery_fn=lambda: "Battery: 55%"))
        sm.register_skill(
            "system_control",
            SystemControlSkill(
                brightness_setter=lambda m, v: f"Brightness {m} {v}%",
                window_focuser=lambda q: f"Focused {q}",
            ),
        )
        ex = TaskExecutor()
        plan_json = (
            '{"steps": ['
            '{"action": "system_info.battery", "args": {}, "reason": "Check power"}, '
            '{"action": "system_control.brightness", "args": {"level": 60}, "reason": "Set level"}, '
            '{"action": "system_control.focus_window", "args": {"title": "Terminal"}, "reason": "Switch"}'
            ']}'
        )
        ex.propose("Check battery and focus terminal", lambda _m, _s: plan_json, sm)
        self.assertIn("55%", ex.approve_next(sm))
        self.assertIn("60%", ex.approve_next(sm))
        self.assertIn("Terminal", ex.approve_next(sm))

    def test_web_index_disables_caching_and_webview_purges_stale_http_cache(self):
        from app.ui.native_window import _invalidate_stale_http_cache

        client = TestClient(fastapi_app.app, base_url="https://127.0.0.1")
        with TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            dist.mkdir()
            index_file = dist / "index.html"
            index_file.write_text("<html>v1</html>", encoding="utf-8")
            with patch.object(fastapi_app, "_WEB_DIST_DIR", dist), patch.object(fastapi_app, "_firebase_project_id", ""):
                resp = client.get("/")
                self.assertEqual(resp.status_code, 200)
                self.assertIn("no-store", resp.headers.get("cache-control", ""))

            profile = Path(tmp) / "wv_profile"
            cache_dir = profile / "EBWebView" / "Default" / "Cache" / "Cache_Data"
            local_storage = profile / "EBWebView" / "Default" / "Local Storage"
            cache_dir.mkdir(parents=True)
            local_storage.mkdir(parents=True)
            (cache_dir / "f_00001e").write_text("stale js", encoding="utf-8")
            (local_storage / "keep.txt").write_text("preserve", encoding="utf-8")

            self.assertTrue(_invalidate_stale_http_cache(profile, index_file))
            self.assertFalse(cache_dir.exists())
            self.assertTrue((local_storage / "keep.txt").is_file())
            self.assertFalse(_invalidate_stale_http_cache(profile, index_file))


if __name__ == "__main__":
    unittest.main()
