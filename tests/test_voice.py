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
    extract_wake_command,
    pcm_rms,
)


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


if __name__ == "__main__":
    unittest.main()
