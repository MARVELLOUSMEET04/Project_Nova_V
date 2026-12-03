import json
import struct
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, Mock, patch

from app.speech.hands_free import HandsFreeListener
from app.speech.voice_manager import (
    VoiceManager,
    VoiceUnavailableError,
    clean_speech_text,
    extract_wake_command,
    find_wake_in_stream,
    is_sleep_command,
    pcm_rms,
    split_speakable_sentences,
)
from app.ui.orb_overlay import NovaOrbOverlay, render_orb_frame_pil


class VoiceManagerTests(unittest.TestCase):
    def test_missing_model_gives_setup_instructions(self):
        with tempfile.TemporaryDirectory() as directory:
            missing_model = Path(directory) / "missing-model"
            voice = VoiceManager(model_path=missing_model)

            with self.assertRaisesRegex(VoiceUnavailableError, "Vosk model is missing"):
                voice.listen_once()

    def test_listen_once_records_a_bounded_clip_and_transcribes_locally(self):
        with tempfile.TemporaryDirectory() as directory:
            model_path = Path(directory) / "model"
            model_path.mkdir()
            audio = ModuleType("sounddevice")
            stream = MagicMock()
            stream.__enter__.return_value = stream
            stream.read.return_value = (bytearray(b"audio"), False)
            audio.RawInputStream = Mock(return_value=stream)
            vosk = ModuleType("vosk")
            model = Mock()
            recognizer = Mock()
            recognizer.FinalResult.return_value = json.dumps({"text": "hello NOVA"})
            vosk.Model = Mock(return_value=model)
            vosk.KaldiRecognizer = Mock(return_value=recognizer)
            vosk_cffi = ModuleType("vosk.vosk_cffi")
            pcm_pointer = object()
            vosk_cffi.ffi = Mock()
            vosk_cffi.ffi.from_buffer = Mock(return_value=pcm_pointer)

            with patch.dict(
                "sys.modules",
                {"sounddevice": audio, "vosk": vosk, "vosk.vosk_cffi": vosk_cffi},
            ):
                voice = VoiceManager(model_path=model_path, duration=4)
                self.assertEqual(voice.listen_once(), "hello NOVA")

            audio.RawInputStream.assert_called_once_with(
                samplerate=16_000, blocksize=16_000, channels=1,
                dtype="int16", device=None
            )
            self.assertEqual(stream.read.call_count, 4)
            self.assertEqual(vosk_cffi.ffi.from_buffer.call_count, 1)
            vosk_cffi.ffi.from_buffer.assert_called_with("char[]", b"audio" * 4)
            self.assertEqual(recognizer.AcceptWaveform.call_count, 1)
            recognizer.AcceptWaveform.assert_called_with(pcm_pointer)

    def test_whisper_engine_transcribes_recorded_audio_on_cpu(self):
        from types import SimpleNamespace

        class FakeSamples:
            def astype(self, _dtype):
                return self

            def __itruediv__(self, _scale):
                return self

        samples = FakeSamples()
        numpy = ModuleType("numpy")
        numpy.int16 = "int16"
        numpy.float32 = "float32"
        numpy.frombuffer = Mock(return_value=samples)

        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(text=" Hello from Whisper. ")], Mock())
        faster_whisper = ModuleType("faster_whisper")
        faster_whisper.WhisperModel = Mock(return_value=model)

        voice = VoiceManager(engine="whisper", duration=2)
        with patch.dict("sys.modules", {"numpy": numpy, "faster_whisper": faster_whisper}):
            with patch.object(voice, "_capture_pcm", return_value=b"audio"):
                self.assertEqual(voice.listen_once(), "Hello from Whisper.")

        faster_whisper.WhisperModel.assert_called_once()
        constructor = faster_whisper.WhisperModel.call_args.kwargs
        self.assertEqual(constructor["device"], "cpu")
        self.assertEqual(constructor["compute_type"], "int8")
        args, kwargs = model.transcribe.call_args
        self.assertIs(args[0], samples)
        self.assertEqual(kwargs, {
            "language": "en",
            "beam_size": 3,
            "vad_filter": True,
            "condition_on_previous_text": False,
        })

    def test_empty_transcript_reports_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            model_path = Path(directory) / "model"
            model_path.mkdir()
            audio = ModuleType("sounddevice")
            stream = MagicMock()
            stream.__enter__.return_value = stream
            stream.read.return_value = (b"silence", False)
            audio.RawInputStream = Mock(return_value=stream)
            vosk = ModuleType("vosk")
            vosk.Model = Mock()
            recognizer = Mock()
            recognizer.FinalResult.return_value = json.dumps({"text": "  "})
            vosk.KaldiRecognizer = Mock(return_value=recognizer)
            vosk_cffi = ModuleType("vosk.vosk_cffi")
            vosk_cffi.ffi = Mock()
            vosk_cffi.ffi.from_buffer = Mock(side_effect=lambda _kind, data: data)

            with patch.dict(
                "sys.modules",
                {"sounddevice": audio, "vosk": vosk, "vosk.vosk_cffi": vosk_cffi},
            ):
                with self.assertRaisesRegex(VoiceUnavailableError, "didn't hear clear speech"):
                    VoiceManager(model_path=model_path, duration=1).listen_once()

    def test_speak_uses_local_speech_engine(self):
        engine = Mock()
        pyttsx3 = ModuleType("pyttsx3")
        pyttsx3.init = Mock(return_value=engine)
        with patch.dict("sys.modules", {"pyttsx3": pyttsx3}):
            VoiceManager.speak("Hello from NOVA")

        engine.say.assert_called_once_with("Hello from NOVA")
        engine.runAndWait.assert_called_once_with()
        engine.stop.assert_called_once_with()

    def test_record_duration_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "between 1 and 30"):
            VoiceManager(duration=31)

    def test_extract_wake_command_parses_wake_phrases(self):
        self.assertEqual(extract_wake_command("Hey NOVA what time is it"), "what time is it")
        self.assertEqual(extract_wake_command("nova, check my reminders!"), "check my reminders")
        self.assertEqual(extract_wake_command("Ok Nova"), "")
        self.assertIsNone(extract_wake_command("regular sentence without wake word"))

    def test_pcm_rms_and_vad_stops_early_after_silence(self):
        loud = struct.pack("<4000h", *([1500] * 4000))
        quiet = b"\x00" * 8000
        self.assertGreater(pcm_rms(loud), 1000.0)
        self.assertEqual(pcm_rms(quiet), 0.0)

        audio = ModuleType("sounddevice")
        stream = MagicMock()
        stream.__enter__.return_value = stream
        stream.read.side_effect = [
            (loud, False),
            (quiet, False),
            (quiet, False),
            (quiet, False),
            (quiet, False),
        ]
        audio.RawInputStream = Mock(return_value=stream)
        voice = VoiceManager(duration=5)
        with patch.dict("sys.modules", {"sounddevice": audio}):
            with patch.object(voice, "transcribe_pcm", return_value="hello nova") as transcribe:
                self.assertEqual(voice.listen_vad(max_seconds=5, silence_seconds=0.5), "hello nova")
        self.assertEqual(stream.read.call_count, 3)
        transcribe.assert_called_once()

    def test_hands_free_listener_handles_inline_and_two_step_wake_commands(self):
        voice = Mock()
        commands: list[str] = []
        wakes: list[bool] = []
        listener = HandsFreeListener(
            voice=voice,
            on_command=commands.append,
            on_wake=lambda: wakes.append(True),
        )

        # Non-wake speech is ignored.
        voice.listen_vad.return_value = "just talking in the room"
        self.assertIsNone(listener.process_once())
        self.assertEqual(commands, [])

        # Inline wake command dispatches immediately.
        voice.listen_vad.return_value = "Hey NOVA, what time is it"
        self.assertEqual(listener.process_once(), "what time is it")
        self.assertEqual(commands, ["what time is it"])

        # Wake word alone triggers on_wake and listens for follow-up command.
        voice.listen_vad.side_effect = ["Hey NOVA", "open calculator"]
        self.assertEqual(listener.process_once(), "open calculator")
        self.assertEqual(wakes, [True])
        self.assertEqual(commands, ["what time is it", "open calculator"])

        # Speaking state pauses wake detection.
        listener.set_speaking(True)
        self.assertIsNone(listener.process_once())

    def test_clean_speech_and_streamed_sentence_tts_and_barge_in(self):
        cleaned = clean_speech_text("### Header\nUse `nova` **now**.\n```python\nx=1\n```\nCheck [docs](https://a.test).")
        self.assertEqual(cleaned, "Header Use nova now. code snippet omitted. Check docs.")

        s1, rem1 = split_speakable_sentences("All local systems are online now. Checking ")
        self.assertEqual(s1, ["All local systems are online now."])
        self.assertEqual(rem1, "Checking ")
        s2, rem2 = split_speakable_sentences(rem1 + "calendar!", flush=True)
        self.assertEqual(s2, ["Checking calendar!"])
        self.assertEqual(rem2, "")

        voice = VoiceManager()
        spoken_sentences: list[str] = []
        with patch.object(voice, "synthesize_speech_bytes", side_effect=VoiceUnavailableError("offline")):
            with patch.object(VoiceManager, "speak", side_effect=lambda msg: spoken_sentences.append(msg)):
                full_reply = voice.speak_stream(
                    iter([
                        {"type": "token", "text": "Good morning, Sir. "},
                        {"type": "token", "text": "Battery is full."},
                        {"type": "done", "reply": "Good morning, Sir. Battery is full."},
                    ])
                )
        self.assertEqual(full_reply, "Good morning, Sir. Battery is full.")
        self.assertEqual(spoken_sentences, ["Good morning, Sir.", "Battery is full."])

        # Verify interruptible barge-in stops speaking & triggers callback
        barge_calls: list[bool] = []
        mock_voice = Mock()
        mock_voice.detect_speech_burst.return_value = True
        barge_listener = HandsFreeListener(
            voice=mock_voice,
            on_command=lambda _c: None,
            on_barge_in=lambda: barge_calls.append(True),
        )
        barge_listener.set_speaking(True)
        self.assertTrue(barge_listener._monitor_barge_in())
        mock_voice.stop_speaking.assert_called_once_with()
        self.assertEqual(barge_calls, [True])

    def test_wake_aliases_sleep_commands_and_floating_orb_overlay_states(self):
        self.assertEqual(extract_wake_command("hey noah what is the time", include_aliases=True), "what is the time")
        self.assertEqual(find_wake_in_stream("um hey nova open notepad"), "open notepad")
        self.assertTrue(is_sleep_command("go to sleep"))
        self.assertTrue(is_sleep_command("Hey NOVA sleep"))
        self.assertFalse(is_sleep_command("what time is it"))

        frame = render_orb_frame_pil(144, phase=0.8, level=0.45, state="listening")
        self.assertEqual(frame.size, (144, 144))
        self.assertEqual(frame.mode, "RGBA")

        overlay = NovaOrbOverlay(headless=True)
        self.assertFalse(overlay.visible)
        overlay.wake()
        self.assertTrue(overlay.visible)
        self.assertEqual(overlay.state, "listening")
        overlay.set_transcript("check battery")
        self.assertIn("check battery", overlay.subtitle)
        overlay.set_thinking("check battery")
        self.assertEqual(overlay.state, "thinking")
        overlay.set_speaking("Battery is 90%.")
        self.assertEqual(overlay.state, "speaking")
        overlay.sleep(announce=False)
        self.assertFalse(overlay.visible)
        self.assertEqual(overlay.state, "sleeping")

        # Streaming state machine handles wake -> follow-up -> spoken sleep
        dispatched: list[str] = []
        wakes: list[bool] = []
        sleeps: list[bool] = []
        hl = HandsFreeListener(
            voice=Mock(),
            on_command=dispatched.append,
            on_wake=lambda: wakes.append(True),
            on_sleep=lambda: sleeps.append(True),
        )
        hl._dispatch_recognized_text("hey noah", True)
        self.assertTrue(hl.is_awake)
        self.assertEqual(len(wakes), 1)
        hl._dispatch_recognized_text("check my battery", False)
        self.assertEqual(dispatched, ["check my battery"])
        hl._dispatch_recognized_text("go to sleep", False)
        self.assertFalse(hl.is_awake)
        self.assertEqual(len(sleeps), 1)

    def test_wake_grammar_and_unk_stripping(self):
        import json
        from app.speech.voice_manager import (
            WAKE_GRAMMAR_JSON,
            WAKE_GRAMMAR_PHRASES,
            extract_wake_command,
            find_wake_in_stream,
            is_sleep_command,
        )

        phrases = json.loads(WAKE_GRAMMAR_JSON)
        self.assertEqual(phrases, list(WAKE_GRAMMAR_PHRASES))
        self.assertIn("hey nova", phrases)
        self.assertIn("[unk]", phrases)

        self.assertEqual(
            extract_wake_command("[unk] hey nova open youtube [unk]", include_aliases=True),
            "open youtube",
        )
        self.assertEqual(find_wake_in_stream("[unk] ok nova [unk]"), "")
        self.assertIsNone(find_wake_in_stream("[unk]"))
        self.assertTrue(is_sleep_command("[unk] go to sleep [unk]"))
        self.assertFalse(is_sleep_command("[unk]"))

    def test_hands_free_wake_now_and_force_sleep(self):
        wakes = []
        sleeps = []
        hl = HandsFreeListener(
            voice=Mock(),
            on_command=lambda _: None,
            on_wake=lambda: wakes.append(True),
            on_sleep=lambda: sleeps.append(True),
        )
        self.assertFalse(hl.is_awake)
        hl.wake_now()
        self.assertTrue(hl.is_awake)
        self.assertEqual(len(wakes), 1)
        hl.force_sleep()
        self.assertFalse(hl.is_awake)
        self.assertEqual(len(sleeps), 1)

    def test_desktop_prefs_persists_audio_input_device(self):
        import tempfile
        from pathlib import Path
        from app.utils.windows_app import DesktopPrefs, load_desktop_prefs, save_desktop_prefs

        with tempfile.TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "desktop_prefs.json"
            prefs = DesktopPrefs(audio_input_device=3)
            save_desktop_prefs(prefs, prefs_path)
            loaded = load_desktop_prefs(prefs_path)
            self.assertEqual(loaded.audio_input_device, 3)

    def test_fastapi_desktop_mics_and_wake_orb_endpoints(self):
        import os
        from unittest.mock import patch
        from fastapi import HTTPException
        from fastapi.testclient import TestClient
        from starlette.requests import Request
        import app.api.fastapi_app as fastapi_app

        token = "t" * 40
        headers = {"Authorization": f"Bearer {token}"}
        selected = {"id": 1}
        woke = []

        hooks = {
            "list_mics": lambda: {
                "devices": [{"id": 1, "name": "C-Media"}, {"id": 3, "name": "ASUS AI Mic"}],
                "selected_device": selected["id"],
                "live_level": 42,
                "last_heard": "hey nova",
                "hands_free_running": True,
                "orb_awake": bool(woke),
            },
            "set_mic": lambda dev_id: (
                selected.__setitem__("id", dev_id)
                or {
                    "devices": [{"id": 1, "name": "C-Media"}, {"id": 3, "name": "ASUS AI Mic"}],
                    "selected_device": selected["id"],
                    "live_level": 12,
                    "last_heard": "",
                    "hands_free_running": True,
                    "orb_awake": False,
                }
            ),
            "wake_orb": lambda: (
                woke.append(True) or {"awake": True, "hands_free_running": True}
            ),
        }

        prev_hooks = dict(fastapi_app._desktop_hooks)
        client = TestClient(fastapi_app.app, base_url="https://127.0.0.1")
        loopback_req = Request({"type": "http", "scheme": "http", "headers": [], "client": ("127.0.0.1", 55000)})
        try:
            fastapi_app.set_desktop_hooks(hooks)
            with patch.object(fastapi_app, "_token", token), patch.object(fastapi_app, "_firebase_project_id", ""), patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NOVA_PRESENTATION_MODE", None)
                r1 = client.get("/desktop/mics", headers=headers)
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.json()["selected_device"], 1)
                self.assertEqual(len(r1.json()["devices"]), 2)

                self.assertEqual(client.post("/desktop/mics", json={"device_id": 3}, headers=headers).status_code, 403)
                self.assertEqual(client.post("/desktop/orb/wake", headers=headers).status_code, 403)

                r2 = fastapi_app.desktop_set_mic(
                    fastapi_app.DesktopMicRequest(device_id=3),
                    loopback_req,
                    headers["Authorization"],
                )
                self.assertEqual(r2["selected_device"], 3)

                r3 = fastapi_app.desktop_wake_orb(loopback_req, headers["Authorization"])
                self.assertTrue(r3["awake"])
                self.assertEqual(len(woke), 1)

                with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "1"}):
                    self.assertEqual(client.get("/desktop/mics", headers=headers).status_code, 403)
                    with self.assertRaises(HTTPException) as ctx1:
                        fastapi_app.desktop_set_mic(
                            fastapi_app.DesktopMicRequest(device_id=1),
                            loopback_req,
                            headers["Authorization"],
                        )
                    self.assertEqual(ctx1.exception.status_code, 403)
                    with self.assertRaises(HTTPException) as ctx2:
                        fastapi_app.desktop_wake_orb(loopback_req, headers["Authorization"])
                    self.assertEqual(ctx2.exception.status_code, 403)
        finally:
            fastapi_app.set_desktop_hooks(prev_hooks)

    def test_audio_resampling_dc_removal_boost_and_clean_mic_selection(self):
        import struct
        from unittest.mock import patch
        from app.speech.voice_manager import (
            VoiceManager,
            ac_rms,
            boost_speech_pcm,
            downsample_pcm_16k,
            pcm_has_signal,
        )

        # Dead zero buffer vs live signal
        silent_pcm = b"\x00\x00" * 1600
        self.assertFalse(pcm_has_signal(silent_pcm))
        # DC offset + small sine-like wave should strip DC and boost safely without clipping
        samples = [int(400 + (80 if (i % 4 < 2) else -80)) for i in range(1600)]
        biased_pcm = struct.pack(f"<{len(samples)}h", *samples)
        self.assertTrue(pcm_has_signal(biased_pcm))
        self.assertAlmostEqual(ac_rms(biased_pcm), 80.0, delta=2.0)
        boosted = boost_speech_pcm(biased_pcm)
        self.assertGreater(ac_rms(boosted), ac_rms(biased_pcm) * 2.0)

        # 48 kHz stereo -> 16 kHz mono (~1/6 byte size: 1/2 channels * 1/3 rate)
        stereo_48k = struct.pack("<" + "1200h", *([200, -100] * 600))
        mono_16k, _ = downsample_pcm_16k(stereo_48k, 48_000, channels=2)
        self.assertEqual(len(mono_16k), 400)  # 600 stereo frames / 3 = 200 mono samples = 400 bytes

        fake_detailed = [
            {"id": 0, "name": "Microsoft Sound Mapper - Input", "hostapi": "MME", "channels": 2, "default_samplerate": 44100},
            {"id": 1, "name": "Microphone (C-Media(R) Audio)", "hostapi": "MME", "channels": 2, "default_samplerate": 44100},
            {"id": 2, "name": "AI Noise-cancelling Input (ASUS", "hostapi": "MME", "channels": 2, "default_samplerate": 44100},
            {"id": 8, "name": "AI Noise-cancelling Input (ASUS Utility)", "hostapi": "Windows DirectSound", "channels": 2, "default_samplerate": 44100},
            {"id": 15, "name": "AI Noise-cancelling Input (ASUS Utility)", "hostapi": "Windows WASAPI", "channels": 2, "default_samplerate": 48000},
            {"id": 40, "name": "Headset (Hammer Bash Max)", "hostapi": "Windows WDM-KS", "channels": 1, "default_samplerate": 16000},
        ]
        with patch.object(VoiceManager, "list_input_devices_detailed", return_value=fake_detailed):
            clean = VoiceManager.list_clean_input_devices()
            self.assertEqual([d["id"] for d in clean], [1, 15])
            self.assertEqual(clean[1]["name"], "AI Noise-cancelling Input (ASUS Utility)")

            vm = VoiceManager(input_device=8)
            with patch.object(
                vm,
                "probe_device_signal",
                side_effect=lambda dev_id, **_: (True, 55.0) if dev_id == 15 else (True, 600.0),
            ):
                chosen_id, chosen_name = vm.pick_best_working_device(8)
                self.assertEqual(chosen_id, 15)
                self.assertIn("ASUS", chosen_name)
                self.assertEqual(vm.input_device, 15)

        # Verify Bluetooth/USB ID shifts still match stored preferred_name reliably
        shifted_detailed = [
            {"id": 19, "name": "Microphone (C-Media(R) Audio)", "hostapi": "Windows WASAPI", "channels": 2, "default_samplerate": 48000},
            {"id": 20, "name": "Headset (SHKOD AirLits5 Pro)", "hostapi": "Windows WASAPI", "channels": 1, "default_samplerate": 16000},
            {"id": 21, "name": "AI Noise-cancelling Input (ASUS Utility)", "hostapi": "Windows WASAPI", "channels": 2, "default_samplerate": 48000},
        ]
        with patch.object(VoiceManager, "list_input_devices_detailed", return_value=shifted_detailed):
            vm2 = VoiceManager(input_device=15)
            with patch.object(vm2, "probe_device_signal", return_value=(True, 18.0)):
                cid, cname = vm2.pick_best_working_device(
                    15,
                    preferred_name="AI Noise-cancelling Input (ASUS Utility)",
                )
                self.assertEqual(cid, 21)
                self.assertEqual(cname, "AI Noise-cancelling Input (ASUS Utility)")

    def test_voice_listen_endpoint_and_audio_input_name_persistence(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from fastapi import HTTPException
        from fastapi.testclient import TestClient
        from starlette.requests import Request
        import app.api.fastapi_app as fastapi_app
        from app.speech.voice_manager import VoiceUnavailableError
        from app.utils.windows_app import DesktopPrefs, load_desktop_prefs, save_desktop_prefs

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "desktop_prefs.json"
            save_desktop_prefs(
                DesktopPrefs(audio_input_device=21, audio_input_name="AI Noise-cancelling Input (ASUS Utility)"),
                p,
            )
            loaded = load_desktop_prefs(p)
            self.assertEqual(loaded.audio_input_device, 21)
            self.assertEqual(loaded.audio_input_name, "AI Noise-cancelling Input (ASUS Utility)")

        token = "t" * 40
        headers = {"Authorization": f"Bearer {token}"}
        loopback_req = Request({"type": "http", "scheme": "http", "headers": [], "client": ("127.0.0.1", 55000)})
        client = TestClient(fastapi_app.app, base_url="https://127.0.0.1")
        prev_hooks = dict(fastapi_app._desktop_hooks)
        try:
            with patch.object(fastapi_app, "_token", token), patch.object(fastapi_app, "_firebase_project_id", ""), patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NOVA_PRESENTATION_MODE", None)
                self.assertEqual(client.post("/voice/listen", json={}, headers=headers).status_code, 403)

                fastapi_app.set_desktop_hooks({"listen_once": lambda **_: "check my battery"})
                res = fastapi_app.listen_voice_once(
                    fastapi_app.VoiceListenRequest(max_seconds=6, silence_seconds=1.0),
                    loopback_req,
                    headers["Authorization"],
                )
                self.assertEqual(res, {"transcript": "check my battery"})

                def _fail(**_):
                    raise VoiceUnavailableError("I didn't hear clear speech.")

                fastapi_app.set_desktop_hooks({"listen_once": _fail})
                with self.assertRaises(HTTPException) as ctx_quiet:
                    fastapi_app.listen_voice_once(
                        fastapi_app.VoiceListenRequest(),
                        loopback_req,
                        headers["Authorization"],
                    )
                self.assertEqual(ctx_quiet.exception.status_code, 422)

                with patch.dict(os.environ, {"NOVA_PRESENTATION_MODE": "1"}):
                    with self.assertRaises(HTTPException) as ctx_pres:
                        fastapi_app.listen_voice_once(
                            fastapi_app.VoiceListenRequest(),
                            loopback_req,
                            headers["Authorization"],
                        )
                    self.assertEqual(ctx_pres.exception.status_code, 403)
        finally:
            fastapi_app.set_desktop_hooks(prev_hooks)

    def test_sleep_prevents_rewake_loop_and_smooth_agc_tracks_gain(self):
        import struct
        import time
        from app.speech.voice_manager import (
            WAKE_GRAMMAR_PHRASES,
            ac_rms,
            apply_envelope_agc,
            find_wake_in_stream,
            is_sleep_command,
        )

        # Bare "nova" and "nova sleep" must not sit in standby Vosk grammar
        self.assertIn("hey nova", WAKE_GRAMMAR_PHRASES)
        self.assertNotIn("nova", WAKE_GRAMMAR_PHRASES)
        self.assertNotIn("nova sleep", WAKE_GRAMMAR_PHRASES)
        self.assertNotIn("sleep nova", WAKE_GRAMMAR_PHRASES)

        self.assertIsNone(find_wake_in_stream("nova", allow_bare_nova=False))
        self.assertIsNone(find_wake_in_stream("nova sleep"))
        self.assertIsNone(find_wake_in_stream("hey nova go to sleep"))
        self.assertEqual(find_wake_in_stream("hey nova", allow_bare_nova=False), "")

        for phrase in ("sleep", "slept", "slip", "go sleep", "go to sleep", "close orb", "hide orb", "goodnight"):
            self.assertTrue(is_sleep_command(phrase), phrase)
        self.assertFalse(is_sleep_command("open clock"))

        hl = HandsFreeListener(voice=Mock(), on_command=lambda _c: None)
        hl.wake_now()
        self.assertTrue(hl.is_awake)
        self.assertEqual(hl._sleep_cooldown_until, 0.0)
        hl.force_sleep()
        self.assertFalse(hl.is_awake)
        self.assertGreater(hl._sleep_cooldown_until, time.monotonic())
        hl.wake_now()
        self.assertTrue(hl.is_awake)
        self.assertEqual(hl._sleep_cooldown_until, 0.0)

        samples = [int(220 if (i % 4 < 2) else -220) for i in range(1600)]
        pcm = struct.pack(f"<{len(samples)}h", *samples)
        out1, g1 = apply_envelope_agc(pcm, current_gain=1.0)
        out2, g2 = apply_envelope_agc(pcm, current_gain=g1)
        self.assertGreater(g2, g1)
        self.assertGreater(ac_rms(out2), ac_rms(pcm))

    def test_hybrid_whisper_command_decode_path(self):
        from types import SimpleNamespace

        vm = VoiceManager()
        mock_model = Mock()
        mock_model.transcribe.return_value = ([SimpleNamespace(text=" Open browser. ")], Mock())
        vm._whisper_model = mock_model
        self.assertTrue(vm.has_whisper())

        pcm = struct.pack("<3200h", *([400 if (i % 4 < 2) else -400 for i in range(3200)]))
        decoded = vm.transcribe_pcm(pcm, use_whisper_if_ready=True)
        self.assertEqual(decoded, "Open browser.")
        mock_model.transcribe.assert_called_once()

    def test_wake_punctuation_and_awake_orb_decodes_when_vosk_empty(self):
        import threading
        import time
        from types import ModuleType, SimpleNamespace

        # Whisper routinely adds punctuation after greeting words
        self.assertEqual(extract_wake_command("Hey, Nova.", include_aliases=True), "")
        self.assertEqual(extract_wake_command("Hey, Nova, open Chrome!", include_aliases=True), "open Chrome")
        self.assertEqual(find_wake_in_stream("Hey, Nova.", allow_bare_nova=False), "")
        self.assertEqual(find_wake_in_stream("Hey, Nova, open Chrome.", allow_bare_nova=False), "open Chrome")

        with tempfile.TemporaryDirectory() as directory:
            model_path = Path(directory) / "vosk"
            model_path.mkdir()
            vm = VoiceManager(model_path=model_path)
            mock_whisper = Mock()
            mock_whisper.transcribe.return_value = ([SimpleNamespace(text=" Open Chrome. ")], Mock())
            vm._whisper_model = mock_whisper

            loud_block = struct.pack("<1600h", *([900 if (i % 4 < 2) else -900 for i in range(1600)]))
            quiet_block = b"\x00\x00" * 1600

            audio = ModuleType("sounddevice")
            stream = MagicMock()
            stream.__enter__.return_value = stream
            stream.read.side_effect = [
                (quiet_block, False),
                (quiet_block, False),
                (quiet_block, False),
                (quiet_block, False),
            ] + [(loud_block, False)] * 6 + [(quiet_block, False)] * 12

            def _timed_read(_frames):
                time.sleep(0.05)
                if _timed_read.idx < len(_timed_read.items):
                    val = _timed_read.items[_timed_read.idx]
                    _timed_read.idx += 1
                    return val
                return (quiet_block, False)

            _timed_read.items = list(stream.read.side_effect)
            _timed_read.idx = 0
            stream.read.side_effect = _timed_read
            audio.RawInputStream = Mock(return_value=stream)

            vosk = ModuleType("vosk")
            vosk.Model = Mock(return_value=Mock())
            rec = Mock()
            rec.AcceptWaveform.return_value = False
            rec.PartialResult.return_value = json.dumps({"partial": ""})
            rec.FinalResult.return_value = json.dumps({"text": ""})
            rec.Result.return_value = json.dumps({"text": ""})
            vosk.KaldiRecognizer = Mock(return_value=rec)
            vosk_cffi = ModuleType("vosk.vosk_cffi")
            vosk_cffi.ffi = Mock()
            vosk_cffi.ffi.from_buffer = Mock(side_effect=lambda _k, b: b)

            dispatched: list[str] = []
            done_event = threading.Event()

            def _on_cmd(cmd: str) -> None:
                dispatched.append(cmd)
                done_event.set()

            hl = HandsFreeListener(voice=vm, on_command=_on_cmd)
            hl.wake_now()

            with patch.dict("sys.modules", {"sounddevice": audio, "vosk": vosk, "vosk.vosk_cffi": vosk_cffi}):
                with patch.object(vm, "has_whisper", return_value=True):
                    with patch.object(vm, "resolve_stream_config", return_value=(None, 16_000, 1)):
                        with patch.object(vm, "calibrate_noise_floor", return_value=140.0):
                            hl.start()
                            try:
                                self.assertTrue(done_event.wait(timeout=3.0))
                            finally:
                                hl.stop(timeout=2.0)

            self.assertEqual(dispatched, ["Open Chrome"])


if __name__ == "__main__":
    unittest.main()
