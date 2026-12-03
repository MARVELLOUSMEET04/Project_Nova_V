"""Local, opt-in speech input and natural neural/offline voice output for NOVA."""

import asyncio
from collections.abc import Iterator
import ctypes
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
import threading
import time
import wave

from app.utils.paths import get_app_root


class VoiceUnavailableError(RuntimeError):
    """Raised when local voice support is not installed or configured."""


DEFAULT_WAKE_WORDS = ("hey nova", "ok nova", "nova")
WAKE_PHONETIC_ALIASES = (
    "hey noah",
    "ok noah",
    "okay nova",
    "okay noah",
    "hi nova",
    "hello nova",
    "a nova",
    "hey no var",
    "hey know",
)
DEFAULT_SLEEP_PHRASES = (
    "go to sleep",
    "go sleep",
    "going to sleep",
    "sleep",
    "sleep now",
    "slept",
    "slip",
    "sleep nova",
    "nova sleep",
    "hey nova sleep",
    "hey nova go to sleep",
    "ok nova go to sleep",
    "nova go to sleep",
    "stop listening",
    "dismiss",
    "close orb",
    "hide orb",
    "that's all",
    "thats all",
    "never mind",
    "nevermind",
    "goodnight",
    "goodnight nova",
    "bye nova",
)
WAKE_GRAMMAR_PHRASES = (
    "hey nova",
    "ok nova",
    "okay nova",
    "hi nova",
    "hello nova",
    "go to sleep",
    "stop listening",
    "goodnight nova",
    "[unk]",
)
WAKE_GRAMMAR_JSON = json.dumps(list(WAKE_GRAMMAR_PHRASES))
DEFAULT_NEURAL_VOICE = "en-GB-RyanNeural"
NEURAL_VOICE_ALIASES = {
    "jarvis": "en-GB-RyanNeural",
    "ryan": "en-GB-RyanNeural",
    "andrew": "en-US-AndrewNeural",
    "aria": "en-US-AriaNeural",
    "guy": "en-US-GuyNeural",
    "prabhat": "en-IN-PrabhatNeural",
    "neerja": "en-IN-NeerjaNeural",
}
ALLOWED_NEURAL_VOICES = frozenset(
    {
        "en-GB-RyanNeural",
        "en-GB-SoniaNeural",
        "en-US-AndrewNeural",
        "en-US-AriaNeural",
        "en-US-GuyNeural",
        "en-US-JennyNeural",
        "en-IN-PrabhatNeural",
        "en-IN-NeerjaNeural",
    }
)


def clean_speech_text(text: str) -> str:
    """Convert markdown/code-formatted replies into clean conversational prose for TTS."""
    if not isinstance(text, str):
        return ""
    cleaned = re.sub(r"```[\s\S]*?```", " code snippet omitted. ", text)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"^#{1,6}\s*", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^\s*[-*•]\s+", "", cleaned, flags=re.MULTILINE)
    cleaned = cleaned.replace("**", "").replace("__", "")
    return " ".join(cleaned.split()).strip()


def split_speakable_sentences(buffer: str, *, flush: bool = False) -> tuple[list[str], str]:
    """Split accumulated streamed text into complete natural sentences for low-latency TTS."""
    if not buffer:
        return [], ""
    sentences: list[str] = []
    remaining = buffer
    pattern = re.compile(r"(.{12,}?(?:[.!?]+(?:\s+|$)|(?:\r?\n)+))", re.DOTALL)
    while True:
        match = pattern.match(remaining)
        if not match:
            break
        piece = clean_speech_text(match.group(1))
        if piece:
            sentences.append(piece)
        remaining = remaining[match.end():]
    if flush:
        tail = clean_speech_text(remaining)
        if tail:
            sentences.append(tail)
        remaining = ""
    return sentences, remaining


def _phrase_to_regex(phrase: str) -> str:
    """Build a regex for a wake phrase tolerant of Whisper punctuation between words."""
    tokens = [re.escape(tok) for tok in phrase.split()]
    return r"[\s,.:;!?]+".join(tokens)


def extract_wake_command(
    transcript: str,
    wake_words: tuple[str, ...] = DEFAULT_WAKE_WORDS,
    *,
    include_aliases: bool = False,
) -> str | None:
    """Return the trailing command if transcript starts with a wake word, '' if wake-only, else None."""
    if not isinstance(transcript, str):
        return None
    stripped_unk = re.sub(r"\[unk\]", " ", transcript, flags=re.IGNORECASE)
    cleaned = " ".join(stripped_unk.strip().split()).strip(" ,.:;!?")
    if not cleaned:
        return None
    candidates = tuple(wake_words) + (WAKE_PHONETIC_ALIASES if include_aliases else ())
    for phrase in sorted(candidates, key=len, reverse=True):
        pattern = rf"^(?:{_phrase_to_regex(phrase)})(?:[\s,.:;!?]+(.*))?$"
        match = re.fullmatch(pattern, cleaned, re.IGNORECASE)
        if match:
            if match.group(1) is None:
                return ""
            return match.group(1).strip(" ,.:;!?")
    return None


def find_wake_in_stream(transcript: str, *, allow_bare_nova: bool = True) -> str | None:
    """Detect a wake phrase at start OR after filler words inside streaming speech."""
    if not isinstance(transcript, str):
        return None
    stripped_unk = re.sub(r"\[unk\]", " ", transcript, flags=re.IGNORECASE)
    cleaned = " ".join(stripped_unk.strip().split()).strip(" ,.:;!?")
    if not cleaned or is_sleep_command(cleaned):
        return None
    direct = extract_wake_command(cleaned, include_aliases=True)
    if direct is not None:
        if not allow_bare_nova and direct == "" and re.fullmatch(r"(?:a[\s,.:;!?]+)?nova", cleaned, re.IGNORECASE):
            return None
        if is_sleep_command(direct):
            return None
        return direct
    multi_phrases = (
        "hey nova",
        "ok nova",
        "okay nova",
        "hi nova",
        "hello nova",
        "hey noah",
        "ok noah",
        "okay noah",
        "hey know",
    )
    phrase_alternation = "|".join(_phrase_to_regex(p) for p in multi_phrases)
    pattern = rf"\b(?:{phrase_alternation})(?:[\s,.:;!?]+(.*))?$"
    match = re.search(pattern, cleaned, re.IGNORECASE)
    if match:
        tail = (match.group(1) or "").strip(" ,.:;!?")
        if is_sleep_command(tail):
            return None
        return tail
    return None


def is_sleep_command(transcript: str) -> bool:
    """Return True if transcript asks NOVA's voice wake session to go back to sleep."""
    if not isinstance(transcript, str):
        return False
    without_unk = re.sub(r"\[unk\]", " ", transcript, flags=re.IGNORECASE)
    norm = re.sub(r"[^a-z\s']", " ", without_unk.lower()).strip()
    norm = " ".join(norm.split())
    if not norm:
        return False
    return norm in DEFAULT_SLEEP_PHRASES or any(
        norm.endswith(f" {phrase}")
        for phrase in ("go to sleep", "go sleep", "sleep now", "sleep nova", "stop listening", "goodnight nova")
    )


def play_chime(kind: str = "wake") -> None:
    """Play a soft, non-blocking audio chime cue on Windows for wake or sleep feedback."""
    if os.name != "nt":
        return
    try:
        import winsound

        sample_rate = 16_000
        notes = ((523.25, 0.08), (783.99, 0.12)) if kind == "wake" else ((659.25, 0.08), (440.0, 0.12))
        frames: list[bytes] = []
        for freq, secs in notes:
            total = int(sample_rate * secs)
            for idx in range(total):
                env = math.sin(math.pi * (idx / max(1, total - 1)))
                val = int(4200 * env * math.sin(2.0 * math.pi * freq * (idx / sample_rate)))
                frames.append(struct.pack("<h", val))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(b"".join(frames))
        winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass


def pcm_rms(pcm_bytes: bytes) -> float:
    """Compute RMS amplitude for 16-bit signed mono PCM audio without external deps."""
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean_square = sum(sample * sample for sample in samples) / sample_count
    return math.sqrt(mean_square)


def ac_rms(pcm_bytes: bytes) -> float:
    """Compute DC-offset-removed AC RMS amplitude for 16-bit signed mono PCM audio."""
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean = sum(samples) / sample_count
    mean_square = sum((sample - mean) ** 2 for sample in samples) / sample_count
    return math.sqrt(mean_square)


def pcm_has_signal(pcm_bytes: bytes) -> bool:
    """Return True if 16-bit PCM block contains any non-zero sample values."""
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return False
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    return any(sample != 0 for sample in samples)


def apply_envelope_agc(
    pcm_bytes: bytes,
    current_gain: float = 1.0,
    *,
    target_rms: float = 1600.0,
    max_gain: float = 3.2,
    min_active_rms: float = 40.0,
) -> tuple[bytes, float]:
    """Smoothly track microphone gain across chunks without syllable-edge volume pumping."""
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return pcm_bytes, current_gain
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean = sum(samples) / sample_count
    centered = [sample - mean for sample in samples]
    rms = math.sqrt(sum(val * val for val in centered) / sample_count)
    peak = max(abs(val) for val in centered)
    if peak < 1.0:
        return pcm_bytes, max(1.0, current_gain * 0.9 + 0.1)
    if rms >= min_active_rms:
        desired = min(max_gain, max(1.0, target_rms / rms))
        next_gain = current_gain * 0.78 + desired * 0.22
    else:
        next_gain = current_gain * 0.92 + 1.0 * 0.08
    safe_gain = min(next_gain, 28000.0 / peak)
    if safe_gain <= 1.03 and abs(mean) < 8.0:
        return pcm_bytes, next_gain
    scaled = struct.pack(
        f"<{sample_count}h",
        *[max(-32767, min(32767, int(round(val * safe_gain)))) for val in centered],
    )
    return scaled, next_gain


def boost_speech_pcm(
    pcm_bytes: bytes,
    *,
    target_rms: float = 1800.0,
    max_gain: float = 5.0,
    min_active_rms: float = 35.0,
) -> bytes:
    """Strip DC bias and gently amplify quiet speech without clipping before Vosk decoding."""
    sample_count = len(pcm_bytes) // 2
    if sample_count == 0:
        return pcm_bytes
    samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])
    mean = sum(samples) / sample_count
    centered = [sample - mean for sample in samples]
    rms = math.sqrt(sum(val * val for val in centered) / sample_count)
    peak = max(abs(val) for val in centered)
    if peak < 1.0:
        return pcm_bytes
    if rms < min_active_rms:
        if abs(mean) < 8.0:
            return pcm_bytes
        return struct.pack(
            f"<{sample_count}h",
            *[max(-32767, min(32767, int(round(val)))) for val in centered],
        )
    gain = min(max_gain, target_rms / rms, 28000.0 / peak)
    if gain <= 1.05 and abs(mean) < 8.0:
        return pcm_bytes
    gain = max(1.0, gain)
    return struct.pack(
        f"<{sample_count}h",
        *[max(-32767, min(32767, int(round(val * gain)))) for val in centered],
    )


def downsample_pcm_16k(
    pcm_bytes: bytes,
    src_rate: int,
    *,
    channels: int = 1,
    state: object = None,
) -> tuple[bytes, object]:
    """Convert mono/stereo PCM from a hardware capture rate (e.g. 48 kHz WASAPI) to 16 kHz mono."""
    if not pcm_bytes:
        return b"", state
    ch = max(1, int(channels or 1))
    mono_bytes = pcm_bytes
    if ch > 1:
        frame_bytes = 2 * ch
        frames = len(pcm_bytes) // frame_bytes
        if frames == 0:
            return b"", state
        unpacked = struct.unpack(f"<{frames * ch}h", pcm_bytes[: frames * frame_bytes])
        mono_samples = [
            int(sum(unpacked[idx * ch : (idx + 1) * ch]) / ch)
            for idx in range(frames)
        ]
        mono_bytes = struct.pack(f"<{frames}h", *mono_samples)

    rate = int(src_rate or 16_000)
    if rate <= 0 or rate == 16_000:
        return mono_bytes, state

    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            import audioop

        converted, next_state = audioop.ratecv(mono_bytes, 2, 1, rate, 16_000, state)
        return converted, next_state
    except Exception:
        sample_count = len(mono_bytes) // 2
        if sample_count <= 1:
            return mono_bytes, state
        samples = struct.unpack(f"<{sample_count}h", mono_bytes[: sample_count * 2])
        out_count = max(1, int(round(sample_count * 16_000 / rate)))
        step = (sample_count - 1) / max(1, out_count - 1) if out_count > 1 else 0.0
        resampled: list[int] = []
        for idx in range(out_count):
            pos = idx * step
            lo = int(pos)
            hi = min(sample_count - 1, lo + 1)
            frac = pos - lo
            val = samples[lo] + (samples[hi] - samples[lo]) * frac
            resampled.append(max(-32767, min(32767, int(round(val)))))
        return struct.pack(f"<{out_count}h", *resampled), state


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
        self.tts_voice = self.resolve_voice_name(os.getenv("NOVA_TTS_VOICE", DEFAULT_NEURAL_VOICE))
        self.tts_engine = os.getenv("NOVA_TTS_ENGINE", "auto").strip().lower() or "auto"
        self._whisper_model = None
        self._whisper_lock = threading.Lock()
        self._vosk_model = None
        self._speak_stop_event = threading.Event()
        self._speak_lock = threading.Lock()
        self.calibrated_threshold: float | None = None
        if not 1 <= self.duration <= 30:
            raise ValueError("NOVA_VOICE_RECORD_SECONDS must be between 1 and 30.")

    @staticmethod
    def resolve_voice_name(voice: str | None) -> str:
        raw = str(voice or DEFAULT_NEURAL_VOICE).strip()
        if not raw:
            return DEFAULT_NEURAL_VOICE
        mapped = NEURAL_VOICE_ALIASES.get(raw.lower(), raw)
        return mapped if mapped in ALLOWED_NEURAL_VOICES else DEFAULT_NEURAL_VOICE

    def stop_speaking(self) -> None:
        """Interrupt active speech synthesis/playback cleanly."""
        self._speak_stop_event.set()

    def is_speaking_stopped(self) -> bool:
        return self._speak_stop_event.is_set()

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

    @staticmethod
    def list_input_devices_detailed() -> list[dict[str, object]]:
        """Return input devices annotated with Windows host API and default sample rate."""
        try:
            import sounddevice as audio
        except ImportError as error:
            raise VoiceUnavailableError("Microphone support is not installed.") from error
        hostapis = audio.query_hostapis()
        items: list[dict[str, object]] = []
        for index, device in enumerate(audio.query_devices()):
            channels = int(device.get("max_input_channels") or 0)
            if channels <= 0:
                continue
            api_idx = int(device.get("hostapi") or 0)
            api_name = (
                str(hostapis[api_idx].get("name", ""))
                if 0 <= api_idx < len(hostapis)
                else ""
            )
            items.append(
                {
                    "id": index,
                    "name": str(device["name"]),
                    "hostapi": api_name,
                    "channels": channels,
                    "default_samplerate": int(round(float(device.get("default_samplerate") or 16_000))),
                }
            )
        return items

    @classmethod
    def list_clean_input_devices(cls) -> list[dict[str, object]]:
        """Filter out dead DirectSound / unsupported WDM-KS endpoints and prefer WASAPI over MME."""
        detailed = cls.list_input_devices_detailed()
        if not detailed:
            return []

        def _is_usable_hostapi(api: str) -> bool:
            low = api.lower()
            return "wdm-ks" not in low and "directsound" not in low

        filtered = [item for item in detailed if _is_usable_hostapi(str(item["hostapi"]))]
        if not filtered:
            filtered = [item for item in detailed if "wdm-ks" not in str(item["hostapi"]).lower()]
        if not filtered:
            filtered = list(detailed)

        cleaned: list[dict[str, object]] = []
        by_prefix: dict[str, int] = {}
        for item in filtered:
            raw_name = str(item["name"])
            norm = " ".join(raw_name.lower().split())
            if not norm or norm == "input ()":
                continue
            if any(skip in norm for skip in ("sound mapper", "primary sound capture")):
                continue
            prefix = norm[:28]
            is_wasapi = "wasapi" in str(item["hostapi"]).lower()
            if prefix in by_prefix:
                existing_idx = by_prefix[prefix]
                existing_wasapi = "wasapi" in str(cleaned[existing_idx]["hostapi"]).lower()
                if is_wasapi and not existing_wasapi:
                    cleaned[existing_idx] = {
                        "id": int(item["id"]),
                        "name": raw_name,
                        "hostapi": str(item["hostapi"]),
                    }
                continue
            by_prefix[prefix] = len(cleaned)
            cleaned.append(
                {
                    "id": int(item["id"]),
                    "name": raw_name,
                    "hostapi": str(item["hostapi"]),
                }
            )
        return cleaned

    def resolve_stream_config(self, device_id: int | None = None) -> tuple[int | None, int, int]:
        """Resolve a working (device_id, sample_rate, channels) tuple for PortAudio capture."""
        target = self.input_device if device_id is None else device_id
        try:
            import sounddevice as audio
        except ImportError:
            return target, self.sample_rate, 1

        try:
            audio.check_input_settings(
                device=target,
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
            )
            return target, self.sample_rate, 1
        except Exception:
            pass

        try:
            info = audio.query_devices(target, "input") if target is not None else audio.query_devices(kind="input")
            native_rate = int(round(float(info.get("default_samplerate") or 48_000)))
            max_ch = max(1, int(info.get("max_input_channels") or 1))
            for ch in (1, min(2, max_ch)):
                try:
                    audio.check_input_settings(
                        device=target,
                        samplerate=native_rate,
                        channels=ch,
                        dtype="int16",
                    )
                    return target, native_rate, ch
                except Exception:
                    continue
        except Exception:
            pass
        return target, self.sample_rate, 1

    def probe_device_signal(self, device_id: int | None, duration_s: float = 0.25) -> tuple[bool, float]:
        """Open an input device briefly, skip WASAPI warmup block, and return (usable, ac_rms)."""
        try:
            import sounddevice as audio
        except ImportError:
            return False, 0.0
        target, sr, ch = self.resolve_stream_config(device_id)
        block_frames = max(256, int(sr * min(0.12, max(0.08, duration_s / 2.0))))
        best_rms = 0.0
        had_signal = False
        rate_state = None
        try:
            with audio.RawInputStream(
                samplerate=sr,
                blocksize=block_frames,
                channels=ch,
                dtype="int16",
                device=target,
            ) as stream:
                for _ in range(3):
                    raw_bytes, _overflow = stream.read(block_frames)
                    pcm, rate_state = downsample_pcm_16k(bytes(raw_bytes), sr, channels=ch, state=rate_state)
                    if pcm_has_signal(pcm):
                        had_signal = True
                        best_rms = max(best_rms, ac_rms(pcm))
            # Non-DirectSound WASAPI/MME streams that open cleanly may read 0.0 only during DSP silence gating
            return True, (best_rms if had_signal else 0.0)
        except Exception:
            return False, 0.0

    def pick_best_working_device(
        self,
        preferred_id: int | None = None,
        *,
        preferred_name: str = "",
        exclude_ids: set[int] | None = None,
    ) -> tuple[int | None, str]:
        """Select a working input device, preserving name match across Bluetooth/USB ID shifts."""
        excluded = set(exclude_ids or ())
        try:
            detailed = {int(item["id"]): item for item in self.list_input_devices_detailed()}
            clean = [item for item in self.list_clean_input_devices() if int(item["id"]) not in excluded]
        except VoiceUnavailableError:
            return self.input_device, "Windows default microphone"

        target_name = " ".join(str(preferred_name or "").lower().split())
        if target_name:
            prefix = target_name[:24]
            for item in clean:
                cand_id = int(item["id"])
                cand_name = str(item["name"])
                cand_norm = " ".join(cand_name.lower().split())
                if cand_norm == target_name or (prefix and cand_norm.startswith(prefix)):
                    ok, _rms = self.probe_device_signal(cand_id)
                    if ok:
                        self.input_device = cand_id
                        return cand_id, cand_name

        clean_ids = {int(item["id"]) for item in clean}
        if preferred_id is not None and preferred_id not in excluded and preferred_id in detailed:
            pref_api = str(detailed[preferred_id]["hostapi"]).lower()
            pref_name = str(detailed[preferred_id]["name"])
            if "directsound" not in pref_api and "wdm-ks" not in pref_api:
                ok, _rms = self.probe_device_signal(preferred_id)
                if ok:
                    self.input_device = preferred_id
                    return preferred_id, pref_name
            # Migrate clean equivalent by name (e.g. DirectSound -> WASAPI/MME)
            pref_prefix = " ".join(pref_name.lower().split())[:24]
            for item in clean:
                cand_id = int(item["id"])
                cand_name = str(item["name"])
                if pref_prefix and " ".join(cand_name.lower().split()).startswith(pref_prefix):
                    ok, _rms = self.probe_device_signal(cand_id)
                    if ok:
                        self.input_device = cand_id
                        return cand_id, cand_name

        def _rank(item: dict[str, object]) -> tuple[int, int]:
            low = str(item["name"]).lower()
            is_wasapi = 0 if "wasapi" in str(item["hostapi"]).lower() else 1
            if "system virtual line" in low:
                return (4, is_wasapi)
            if "ai noise-cancelling" in low or "intelligo" in low or "array" in low:
                return (0, is_wasapi)
            if any(tag in low for tag in ("headset", "usb", "mic", "pod", "buds", "air", "jbl", "cmf", "hammer")):
                return (1, is_wasapi)
            if "c-media" in low:
                return (3, is_wasapi)
            return (2, is_wasapi)

        for item in sorted(clean, key=_rank):
            cand_id = int(item["id"])
            ok, rms_val = self.probe_device_signal(cand_id)
            if ok and (rms_val < 380.0 or cand_id in clean_ids):
                if rms_val < 380.0:
                    self.input_device = cand_id
                    return cand_id, str(item["name"])

        for item in sorted(clean, key=_rank):
            cand_id = int(item["id"])
            ok, _rms = self.probe_device_signal(cand_id)
            if ok:
                self.input_device = cand_id
                return cand_id, str(item["name"])

        return self.input_device, "Windows default microphone"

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

    def ensure_vosk_model(self):
        """Load and cache the offline Vosk speech model and return (model, KaldiRecognizer, ffi)."""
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
                "Voice packages aren't available to the Python running NOVA."
            ) from error
        if self._vosk_model is None:
            self._vosk_model = Model(str(self.model_path))
        return self._vosk_model, KaldiRecognizer, vosk_ffi

    def calibrate_noise_floor(self, sample_seconds: float = 0.4) -> float:
        """Measure ambient microphone RMS briefly to set a reliable speech threshold."""
        try:
            import sounddevice as audio

            target, sr, ch = self.resolve_stream_config(self.input_device)
            block_frames = max(256, sr // 10)
            blocks = max(2, int(round(sample_seconds * 10)))
            levels: list[float] = []
            rate_state = None
            with audio.RawInputStream(
                samplerate=sr,
                blocksize=block_frames,
                channels=ch,
                dtype="int16",
                device=target,
            ) as stream:
                for _ in range(blocks):
                    raw_bytes, _overflowed = stream.read(block_frames)
                    pcm_16k, rate_state = downsample_pcm_16k(bytes(raw_bytes), sr, channels=ch, state=rate_state)
                    levels.append(ac_rms(pcm_16k))
            levels.sort()
            median_rms = levels[len(levels) // 2] if levels else 0.0
            threshold = max(120.0, min(median_rms * 1.65, 2200.0))
        except Exception:
            threshold = 220.0
        self.calibrated_threshold = threshold
        return threshold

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
        eff_threshold = (
            self.calibrated_threshold
            if (energy_threshold == 350.0 and self.calibrated_threshold is not None)
            else energy_threshold
        )
        pcm_data = self._capture_pcm_vad(
            max_seconds=limit,
            silence_seconds=silence_seconds,
            energy_threshold=eff_threshold,
        )
        if not pcm_data:
            raise VoiceUnavailableError("I didn't hear clear speech. Try again.")
        return self.transcribe_pcm(boost_speech_pcm(pcm_data), use_whisper_if_ready=True)

    def transcribe_pcm(self, pcm_data: bytes, *, use_whisper_if_ready: bool = False) -> str:
        """Transcribe raw 16 kHz mono 16-bit PCM bytes using Whisper (when cached) or Vosk."""
        if self.engine == "whisper":
            transcript = self._transcribe_pcm_whisper(pcm_data)
        elif self.engine == "vosk":
            transcript = ""
            if use_whisper_if_ready and self.has_whisper():
                try:
                    transcript = self.transcribe_command_whisper(pcm_data)
                except VoiceUnavailableError:
                    transcript = ""
            if not transcript:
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

    def has_whisper(self) -> bool:
        """Return True when faster-whisper is installed and its local model cache is ready."""
        import importlib.util

        if self._whisper_model is not None:
            return True
        if importlib.util.find_spec("faster_whisper") is None:
            return False
        cache_directory = get_app_root() / "models" / "whisper-cache"
        return cache_directory.is_dir() and any(cache_directory.iterdir())

    def preload_whisper(self) -> bool:
        """Preload cached faster-whisper model on CPU in a thread-safe way."""
        if self._whisper_model is not None:
            return True
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            return False
        cache_directory = get_app_root() / "models" / "whisper-cache"
        cache_directory.mkdir(parents=True, exist_ok=True)
        threads = max(1, min(os.cpu_count() or 4, 8))
        with self._whisper_lock:
            if self._whisper_model is not None:
                return True
            try:
                self._whisper_model = WhisperModel(
                    self.whisper_model_name,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=threads,
                    download_root=str(cache_directory),
                    local_files_only=True,
                )
            except Exception:
                try:
                    self._whisper_model = WhisperModel(
                        self.whisper_model_name,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=threads,
                        download_root=str(cache_directory),
                    )
                except Exception:
                    return False
        return self._whisper_model is not None

    def transcribe_command_whisper(self, pcm_data: bytes) -> str:
        """High-accuracy low-latency Whisper decode for awake voice commands & Studio Mic."""
        if not pcm_data:
            return ""
        try:
            import numpy as np
        except ImportError as error:
            raise VoiceUnavailableError("Whisper requires numpy.") from error
        if self._whisper_model is None and not self.preload_whisper():
            raise VoiceUnavailableError("Cached Whisper speech model could not be loaded.")
        raw_rms = ac_rms(pcm_data)
        prepared = boost_speech_pcm(pcm_data, min_active_rms=30.0) if raw_rms < 600.0 else pcm_data
        audio_samples = np.frombuffer(prepared, dtype=np.int16).astype(np.float32)
        audio_samples /= 32768.0
        with self._whisper_lock:
            segments, _info = self._whisper_model.transcribe(
                audio_samples,
                language="en",
                beam_size=2,
                vad_filter=False,
                condition_on_previous_text=False,
                repetition_penalty=1.15,
                no_speech_threshold=0.6,
                compression_ratio_threshold=2.4,
                initial_prompt="Hey NOVA.",
            )
            text = " ".join(segment.text.strip() for segment in segments).strip()
        lowered = re.sub(r"[^a-z\s]", "", text.lower()).strip()
        if lowered in {
            "thanks for watching",
            "thank you for watching",
            "please subscribe",
            "like and subscribe",
        }:
            return ""
        return text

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
            target, sr, ch = self.resolve_stream_config(self.input_device)
            rate_state = None
            with audio.RawInputStream(
                samplerate=sr,
                blocksize=sr,
                channels=ch,
                dtype="int16",
                device=target,
            ) as stream:
                for _ in range(self.duration):
                    audio_bytes, _overflowed = stream.read(sr)
                    pcm_16k, rate_state = downsample_pcm_16k(bytes(audio_bytes), sr, channels=ch, state=rate_state)
                    chunks.append(pcm_16k)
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

        target, sr, ch = self.resolve_stream_config(self.input_device)
        block_frames = max(256, sr // 4)
        max_blocks = max(1, int(max_seconds * 4))
        silence_limit = max(2, int(round(silence_seconds * 4)))
        chunks: list[bytes] = []
        heard_speech = False
        silent_blocks = 0
        rate_state = None
        try:
            with audio.RawInputStream(
                samplerate=sr,
                blocksize=block_frames,
                channels=ch,
                dtype="int16",
                device=target,
            ) as stream:
                for _ in range(max_blocks):
                    raw_bytes, _overflowed = stream.read(block_frames)
                    block, rate_state = downsample_pcm_16k(bytes(raw_bytes), sr, channels=ch, state=rate_state)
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

    def detect_speech_burst(
        self,
        threshold: float = 1600.0,
        max_seconds: float = 0.5,
        consecutive_blocks: int = 2,
        stop_event: threading.Event | None = None,
    ) -> bool:
        """Sample short mic blocks to detect user speech interruption (barge-in)."""
        try:
            import sounddevice as audio
        except ImportError:
            return False

        target, sr, ch = self.resolve_stream_config(self.input_device)
        block_frames = max(256, sr // 10)  # 100 ms blocks
        max_blocks = max(1, int(round(max_seconds * 10)))
        hits = 0
        rate_state = None
        try:
            with audio.RawInputStream(
                samplerate=sr,
                blocksize=block_frames,
                channels=ch,
                dtype="int16",
                device=target,
            ) as stream:
                for _ in range(max_blocks):
                    if stop_event is not None and stop_event.is_set():
                        return False
                    raw_bytes, _overflowed = stream.read(block_frames)
                    pcm_16k, rate_state = downsample_pcm_16k(bytes(raw_bytes), sr, channels=ch, state=rate_state)
                    if pcm_rms(pcm_16k) >= threshold:
                        hits += 1
                        if hits >= consecutive_blocks:
                            return True
                    else:
                        hits = 0
        except Exception:
            return False
        return False

    def synthesize_speech_bytes(self, text: str, voice: str | None = None) -> bytes:
        """Synthesize natural neural MP3 speech audio using edge-tts."""
        cleaned = clean_speech_text(text)
        if not cleaned:
            raise VoiceUnavailableError("Speech text must not be empty.")
        if len(cleaned) > 1800:
            cleaned = cleaned[:1797] + "..."
        chosen_voice = self.resolve_voice_name(voice or self.tts_voice)
        try:
            import edge_tts
        except ImportError as error:
            raise VoiceUnavailableError("Neural TTS requires `edge-tts`.") from error

        async def _gather() -> bytes:
            communicate = edge_tts.Communicate(cleaned, chosen_voice)
            audio_parts: list[bytes] = []
            async for item in communicate.stream():
                if item.get("type") == "audio" and item.get("data"):
                    audio_parts.append(bytes(item["data"]))
            return b"".join(audio_parts)

        try:
            audio_bytes = asyncio.run(_gather())
        except Exception as error:
            raise VoiceUnavailableError(f"Neural TTS failed: {error}") from error
        if not audio_bytes:
            raise VoiceUnavailableError("Neural TTS returned no audio.")
        return audio_bytes

    def play_mp3_bytes_interruptible(
        self,
        mp3_bytes: bytes,
        stop_event: threading.Event | None = None,
    ) -> None:
        """Play synthesized MP3 bytes via Windows MCI with instant stop/barge-in."""
        if not mp3_bytes:
            return
        if os.name != "nt":
            raise VoiceUnavailableError("Windows MCI playback is only available on Windows.")

        temp_file = tempfile.NamedTemporaryFile(prefix="nova_tts_", suffix=".mp3", delete=False)
        temp_path = Path(temp_file.name)
        alias = f"nova_tts_{int(time.monotonic() * 1000)}_{os.getpid()}"
        winmm = ctypes.windll.winmm
        mci = winmm.mciSendStringW

        def _cmd(text_cmd: str) -> tuple[int, str]:
            buf = ctypes.create_unicode_buffer(128)
            code = mci(text_cmd, buf, 128, 0)
            return int(code), buf.value.strip().lower()

        try:
            temp_file.write(mp3_bytes)
            temp_file.close()
            code, _ = _cmd(f'open "{temp_path}" type mpegvideo alias {alias}')
            if code != 0:
                raise VoiceUnavailableError(f"Audio player could not open TTS stream (code {code}).")
            _cmd(f"play {alias}")
            while True:
                if self._speak_stop_event.is_set() or (stop_event is not None and stop_event.is_set()):
                    _cmd(f"stop {alias}")
                    break
                rc, status = _cmd(f"status {alias} mode")
                if rc != 0 or status in {"stopped", ""}:
                    break
                time.sleep(0.04)
        finally:
            try:
                _cmd(f"stop {alias}")
                _cmd(f"close {alias}")
            except Exception:
                pass
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def speak_reply(
        self,
        text: str,
        *,
        voice: str | None = None,
        allow_fallback: bool = True,
    ) -> None:
        """Speak text with natural neural voice and instant stop, falling back to local SAPI."""
        cleaned = clean_speech_text(text)
        if not cleaned:
            return
        with self._speak_lock:
            self._speak_stop_event.clear()
            chunks, _rest = split_speakable_sentences(cleaned, flush=True)
            if not chunks:
                chunks = [cleaned]
            for sentence in chunks:
                if self._speak_stop_event.is_set():
                    break
                if self.tts_engine in {"auto", "neural"}:
                    try:
                        mp3_data = self.synthesize_speech_bytes(sentence, voice=voice)
                        if self._speak_stop_event.is_set():
                            break
                        self.play_mp3_bytes_interruptible(mp3_data)
                        continue
                    except VoiceUnavailableError:
                        if not allow_fallback:
                            raise
                self.speak(sentence)

    def speak_stream(self, event_iter: Iterator[dict[str, object]], *, voice: str | None = None) -> str:
        """Speak complete sentences while an assistant response is still streaming."""
        self._speak_stop_event.clear()
        buffer = ""
        collected: list[str] = []
        for event in event_iter:
            if not isinstance(event, dict):
                continue
            if event.get("type") == "token":
                delta = str(event.get("text") or "")
                if delta:
                    collected.append(delta)
                    buffer += delta
                    if not self._speak_stop_event.is_set():
                        ready, buffer = split_speakable_sentences(buffer, flush=False)
                        for sentence in ready:
                            if self._speak_stop_event.is_set():
                                break
                            self.speak_reply(sentence, voice=voice)
            elif event.get("type") == "done":
                reply_text = str(event.get("reply") or "".join(collected))
                if not self._speak_stop_event.is_set() and buffer.strip():
                    ready, _ = split_speakable_sentences(buffer, flush=True)
                    for sentence in ready:
                        if self._speak_stop_event.is_set():
                            break
                        self.speak_reply(sentence, voice=voice)
                return reply_text
        return "".join(collected)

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
