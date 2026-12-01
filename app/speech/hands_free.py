"""Background wake-word listener for hands-free local NOVA control."""

from __future__ import annotations

import threading
from typing import Callable

from app.speech.voice_manager import (
    VoiceManager,
    VoiceUnavailableError,
    extract_wake_command,
)


class HandsFreeListener:
    """Continuously listen for 'Hey NOVA' / 'NOVA' and dispatch spoken commands."""

    def __init__(
        self,
        voice: VoiceManager,
        on_command: Callable[[str], None],
        on_error: Callable[[str], None] | None = None,
        on_wake: Callable[[], None] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        wake_window_seconds: int = 3,
        pause_seconds: float = 0.25,
    ):
        self.voice = voice
        self.on_command = on_command
        self.on_error = on_error
        self.on_wake = on_wake
        self.on_barge_in = on_barge_in
        self.wake_window_seconds = max(1, min(int(wake_window_seconds), 8))
        self.pause_seconds = max(0.05, float(pause_seconds))
        self._stop_event = threading.Event()
        self._speaking_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_speaking(self, active: bool) -> None:
        """Pause microphone listening while NOVA is speaking to avoid feedback."""
        if active:
            self._speaking_event.set()
        else:
            self._speaking_event.clear()

    def start(self) -> None:
        """Validate local speech availability and start the background listener."""
        if self.is_running:
            return
        if self.voice.engine == "vosk" and not self.voice.model_path.is_dir():
            raise VoiceUnavailableError(
                f"The local Vosk model is missing at {self.voice.model_path}."
            )
        if self.voice.engine not in {"vosk", "whisper"}:
            raise VoiceUnavailableError("NOVA_STT_ENGINE must be 'whisper' or 'vosk'.")
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="nova-hands-free",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the background wake-word loop."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def process_once(self) -> str | None:
        """Run one wake-word listen cycle; returns dispatched command text or None."""
        if self._speaking_event.is_set():
            return None
        try:
            transcript = self.voice.listen_vad(
                max_seconds=self.wake_window_seconds,
                silence_seconds=0.9,
            )
        except VoiceUnavailableError as error:
            # Silence or unclear ambient audio during idle wake listening is normal.
            if "didn't hear clear speech" in str(error).lower():
                return None
            raise

        command = extract_wake_command(transcript)
        if command is None:
            return None
        if command == "":
            if self.on_wake is not None:
                self.on_wake()
            try:
                command = self.voice.listen_vad(
                    max_seconds=self.voice.duration,
                    silence_seconds=1.2,
                )
            except VoiceUnavailableError as error:
                if "didn't hear clear speech" in str(error).lower():
                    return None
                raise

        if command.strip():
            self.on_command(command.strip())
            return command.strip()
        return None

    def _monitor_barge_in(self) -> bool:
        """Interrupt active speech if sustained user speech is detected during playback."""
        detector = getattr(self.voice, "detect_speech_burst", None)
        if not callable(detector):
            return False
        if not detector(stop_event=self._stop_event):
            return False
        stopper = getattr(self.voice, "stop_speaking", None)
        if callable(stopper):
            stopper()
        self.set_speaking(False)
        if self.on_barge_in is not None:
            try:
                self.on_barge_in()
            except Exception:
                pass
        return True

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            if self._speaking_event.is_set():
                if self.on_barge_in is not None and self._monitor_barge_in():
                    continue
                if self._stop_event.wait(self.pause_seconds):
                    break
                continue
            try:
                self.process_once()
            except VoiceUnavailableError as error:
                if self.on_error is not None:
                    self.on_error(str(error))
                self._stop_event.set()
                break
            except Exception as error:
                if self.on_error is not None:
                    self.on_error(f"Hands-free listener stopped: {error}")
                self._stop_event.set()
                break
            if self._stop_event.wait(self.pause_seconds):
                break
