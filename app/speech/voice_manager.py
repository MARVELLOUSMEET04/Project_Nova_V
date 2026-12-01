"""Local, opt-in speech input and output for NOVA."""

import json
import math
import os
from pathlib import Path
import re
import struct

from app.utils.paths import get_app_root


class VoiceUnavailableError(RuntimeError):
    """Raised when local voice support is not installed or configured."""


DEFAULT_WAKE_WORDS = ("hey nova", "ok nova", "nova")


def extract_wake_command(
    transcript: str,
    wake_words: tuple[str, ...] = DEFAULT_WAKE_WORDS,
) -> str | None:
    """Return the trailing command if transcript starts with a wake word, '' if wake-only, else None."""
    if not isinstance(transcript, str):
        return None
    cleaned = " ".join(transcript.strip().split())
    if not cleaned:
        return None
    lowered = cleaned.lower()
    for phrase in sorted(wake_words, key=len, reverse=True):
        pattern = rf"^(?:{re.escape(phrase)})(?:[\s,.:;!?]+(.*))?$"
        match = re.fullmatch(pattern, lowered, re.IGNORECASE)
        if match:
            if match.group(1) is None:
                return ""
            offset = len(cleaned) - len(match.group(1))
            return cleaned[offset:].strip(" ,.:;!?")
    return None


def pcm_rms(pcm_bytes: bytes) -> float:
    """Compute RMS amplitude for 16-bit signed mono PCM audio without external deps."""
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean_square = sum(sample * sample for sample in samples) / sample_count
    return math.sqrt(mean_square)


class VoiceManager:
    """Capture speech utterances and speak replies with local libraries."""

    sample_rate = 16_000

    def __init__(
        self,
        model_path: str | Path | None = None,
        duration: int | None = None,
        input_device: int | None = None,
        engine: str | None = None,
    ):
        project_root = get_app_root()
        configured_path = model_path or os.getenv("NOVA_VOSK_MODEL_PATH")
        self.model_path = Path(configured_path) if configured_path else (
            project_root / "models" / "vosk-model-small-en-us-0.15"
        )
        self.duration = duration if duration is not None else int(
            os.getenv("NOVA_VOICE_RECORD_SECONDS", "8")
        )
        configured_device = os.getenv("NOVA_AUDIO_INPUT_DEVICE", "").strip()
        self.input_device = input_device if input_device is not None else (
            int(configured_device) if configured_device.isdigit() else None
        )
        self.engine = (engine or os.getenv("NOVA_STT_ENGINE", "vosk")).strip().lower()
        self.whisper_model_name = os.getenv("NOVA_WHISPER_MODEL", "base.en").strip()
        self._whisper_model = None
        self._vosk_model = None
        if not 1 <= self.duration <= 30:
            raise ValueError("NOVA_VOICE_RECORD_SECONDS must be between 1 and 30.")

    @staticmethod
    def list_input_devices() -> list[tuple[int, str]]:
        """Return available microphone IDs and names from sounddevice."""
        try:
            import sounddevice as audio
        except ImportError as error:
            raise VoiceUnavailableError("Microphone support is not installed.") from error
        return [
            (index, str(device["name"]))
            for index, device in enumerate(audio.query_devices())
            if int(device["max_input_channels"]) > 0
        ]

    def select_input_device(self, device_id: int | None) -> str:
        """Select an available microphone for subsequent /listen requests."""
        if device_id is None:
            self.input_device = None
            return "Windows default microphone"
        devices = dict(self.list_input_devices())
        if device_id not in devices:
            raise ValueError(f"Microphone ID {device_id} is not available.")
        self.input_device = device_id
        return devices[device_id]

    def listen_once(self) -> str:
        """Record one bounded clip and transcribe it locally."""
        if self.engine == "whisper":
            return self._listen_with_whisper()
        if self.engine != "vosk":
            raise VoiceUnavailableError("NOVA_STT_ENGINE must be 'whisper' or 'vosk'.")
        return self._listen_with_vosk()

    def listen_vad(
        self,
        max_seconds: int | None = None,
        silence_seconds: float = 1.2,
        energy_threshold: float = 350.0,
    ) -> str:
        """Capture one speech utterance, stopping early after trailing silence."""
        limit = max_seconds if max_seconds is not None else self.duration
        pcm_data = self._capture_pcm_vad(
            max_seconds=limit,
            silence_seconds=silence_seconds,
            energy_threshold=energy_threshold,
        )
        if not pcm_data:
            raise VoiceUnavailableError("I didn't hear clear speech. Try again.")
        return self.transcribe_pcm(pcm_data)

    def transcribe_pcm(self, pcm_data: bytes) -> str:
        """Transcribe raw 16 kHz mono 16-bit PCM bytes using the configured local engine."""
        if self.engine == "whisper":
            transcript = self._transcribe_pcm_whisper(pcm_data)
        elif self.engine == "vosk":
            transcript = self._transcribe_pcm_vosk(pcm_data)
        else:
            raise VoiceUnavailableError("NOVA_STT_ENGINE must be 'whisper' or 'vosk'.")
        if not transcript:
            raise VoiceUnavailableError("I didn't hear clear speech. Try `/listen` again.")
        return transcript

    def _listen_with_vosk(self) -> str:
        if not self.model_path.is_dir():
            raise VoiceUnavailableError(
                "The local Vosk model is missing. Download a small model from "
                "https://alphacephei.com/vosk/models and extract it to "
                f"{self.model_path}."
            )
        pcm_data = self._capture_pcm()
        transcript = self._transcribe_pcm_vosk(pcm_data)
        if not transcript:
            raise VoiceUnavailableError("I didn't hear clear speech. Try `/listen` again.")
        return transcript

    def _transcribe_pcm_vosk(self, pcm_data: bytes) -> str:
        if not self.model_path.is_dir():
            raise VoiceUnavailableError(
                "The local Vosk model is missing. Download a small model from "
                "https://alphacephei.com/vosk/models and extract it to "
                f"{self.model_path}."
            )
        try:
            from vosk import KaldiRecognizer, Model
            from vosk.vosk_cffi import ffi as vosk_ffi
        except ImportError as error:
            raise VoiceUnavailableError(
                "Voice packages aren't available to the Python running NOVA. "
                "Launch from the project folder with "
                "`.venv\\Scripts\\python.exe main.py`. If needed, install them with "
                "`.venv\\Scripts\\python.exe -m pip install -r requirements-voice.txt`."
            ) from error

        try:
            if self._vosk_model is None:
                self._vosk_model = Model(str(self.model_path))
            recognizer = KaldiRecognizer(self._vosk_model, self.sample_rate)
            pcm_pointer = vosk_ffi.from_buffer("char[]", pcm_data)
            recognizer.AcceptWaveform(pcm_pointer)
            return json.loads(recognizer.FinalResult()).get("text", "").strip()
        except Exception as error:
            raise VoiceUnavailableError(f"Microphone capture failed: {error}") from error

    def _listen_with_whisper(self) -> str:
        pcm_data = self._capture_pcm()
        transcript = self._transcribe_pcm_whisper(pcm_data)
        if not transcript:
            raise VoiceUnavailableError("I didn't hear clear speech. Try `/listen` again.")
        return transcript

    def _transcribe_pcm_whisper(self, pcm_data: bytes) -> str:
        try:
            import numpy as np
            from faster_whisper import WhisperModel
        except ImportError as error:
            raise VoiceUnavailableError(
                "Whisper voice support isn't installed. From the project folder, run "
                "`.\\scripts\\setup_voice.ps1 -Engine whisper`."
            ) from error

        try:
            if self._whisper_model is None:
                project_root = get_app_root()
                cache_directory = project_root / "models" / "whisper-cache"
                self._whisper_model = WhisperModel(
                    self.whisper_model_name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=max(1, min(os.cpu_count() or 4, 8)),
                    download_root=str(cache_directory),
                )
            audio_samples = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32)
            audio_samples /= 32768.0
            segments, _info = self._whisper_model.transcribe(
                audio_samples,
                language="en",
                beam_size=3,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            return " ".join(segment.text.strip() for segment in segments).strip()
        except Exception as error:
            raise VoiceUnavailableError(f"Whisper transcription failed: {error}") from error

    def _capture_pcm(self) -> bytes:
        """Capture a bounded mono PCM clip from the selected microphone."""
        try:
            import sounddevice as audio
        except ImportError as error:
            raise VoiceUnavailableError(
                "Voice packages aren't available to this Python. Install them with "
                "`.\\.venv\\Scripts\\python.exe -m pip install -r requirements-voice.txt`."
            ) from error
        try:
            chunks = []
            with audio.RawInputStream(
                samplerate=self.sample_rate,
                blocksize=self.sample_rate,
                channels=1,
                dtype="int16",
                device=self.input_device,
            ) as stream:
                for _ in range(self.duration):
                    audio_bytes, _overflowed = stream.read(self.sample_rate)
                    chunks.append(bytes(audio_bytes))
            return b"".join(chunks)
        except Exception as error:
            raise VoiceUnavailableError(f"Microphone capture failed: {error}") from error

    def _capture_pcm_vad(
        self,
        max_seconds: int = 8,
        silence_seconds: float = 1.2,
        energy_threshold: float = 350.0,
    ) -> bytes:
        """Capture mono PCM using 0.25s blocks, stopping after trailing silence."""
        try:
            import sounddevice as audio
        except ImportError as error:
            raise VoiceUnavailableError(
                "Voice packages aren't available to this Python. Install them with "
                "`.\\.venv\\Scripts\\python.exe -m pip install -r requirements-voice.txt`."
            ) from error

        block_frames = self.sample_rate // 4
        max_blocks = max(1, int(max_seconds * 4))
        silence_limit = max(2, int(round(silence_seconds * 4)))
        chunks: list[bytes] = []
        heard_speech = False
        silent_blocks = 0
        try:
            with audio.RawInputStream(
                samplerate=self.sample_rate,
                blocksize=block_frames,
                channels=1,
                dtype="int16",
                device=self.input_device,
            ) as stream:
                for _ in range(max_blocks):
                    raw_bytes, _overflowed = stream.read(block_frames)
                    block = bytes(raw_bytes)
                    chunks.append(block)
                    if pcm_rms(block) >= energy_threshold:
                        heard_speech = True
                        silent_blocks = 0
                    elif heard_speech:
                        silent_blocks += 1
                        if silent_blocks >= silence_limit:
                            break
        except Exception as error:
            raise VoiceUnavailableError(f"Microphone capture failed: {error}") from error
        return b"".join(chunks) if heard_speech else b""

    @staticmethod
    def speak(text: str) -> None:
        """Speak a reply with the operating system's locally installed voice."""
        if not text.strip():
            return
        try:
            import pyttsx3
        except ImportError as error:
            raise VoiceUnavailableError(
                "Text-to-speech is missing. Install it with "
                "`python -m pip install -r requirements-voice.txt`."
            ) from error

        try:
            engine = pyttsx3.init()
            engine.say(text)
            engine.runAndWait()
            engine.stop()
        except Exception as error:
            raise VoiceUnavailableError(f"Text-to-speech failed: {error}") from error
