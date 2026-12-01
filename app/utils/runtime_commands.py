"""Shared runtime command handling for NOVA's CLI and desktop interfaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from app.api.server import NovaApiServer
from app.speech.hands_free import HandsFreeListener
from app.speech.voice_manager import VoiceManager, VoiceUnavailableError
from app.utils.status import build_status_report


@dataclass
class CommandResult:
    """Outcome of handling a runtime command or spoken request."""

    reply: str
    transcript: str | None = None
    speak: bool = False
    exit_requested: bool = False
    refresh_ui: bool = False


class RuntimeSession:
    """Manage session-level commands shared across terminal and GUI apps."""

    def __init__(
        self,
        brain,
        voice: VoiceManager | None = None,
        api_server=None,
        api_server_factory: Callable[[object], object] = NovaApiServer,
        hands_free_factory: Callable[..., object] = HandsFreeListener,
    ):
        self.brain = brain
        self.voice = voice or VoiceManager()
        self.api_server = api_server
        self._api_server_factory = api_server_factory
        self._hands_free_factory = hands_free_factory
        self.voice_replies_enabled = False
        self.hands_free_listener = None
        self._hands_free_on_command: Callable[[str], None] | None = None
        self._hands_free_on_error: Callable[[str], None] | None = None
        self._hands_free_on_wake: Callable[[], None] | None = None

    @property
    def hands_free_enabled(self) -> bool:
        return bool(getattr(self.hands_free_listener, "is_running", False))

    def configure_hands_free(
        self,
        on_command: Callable[[str], None],
        on_error: Callable[[str], None] | None = None,
        on_wake: Callable[[], None] | None = None,
    ) -> None:
        self._hands_free_on_command = on_command
        self._hands_free_on_error = on_error
        self._hands_free_on_wake = on_wake

    def handle_input(self, raw_input: str) -> CommandResult:
        """Process either a runtime command or a normal Brain turn."""
        handled = self.handle_command(raw_input)
        if handled is not None:
            return handled
        reply = self.brain.think(raw_input)
        return CommandResult(
            reply=reply,
            speak=self.voice_replies_enabled,
            refresh_ui=True,
        )

    def handle_command(self, raw_input: str) -> CommandResult | None:
        """Handle runtime slash commands; return None for Brain messages."""
        text = raw_input.strip()
        lowered = text.lower()

        if lowered in {"exit", "quit"}:
            self.shutdown()
            return CommandResult(reply="Goodbye!", exit_requested=True)

        if lowered == "/server start":
            try:
                if self.api_server is None:
                    self.api_server = self._api_server_factory(self.brain)
                address = self.api_server.start()
            except (OSError, ValueError) as error:
                return CommandResult(
                    reply=f"Could not start the companion API: {error}",
                    refresh_ui=True,
                )
            return CommandResult(
                reply=f"Companion API listening at {address}",
                refresh_ui=True,
            )

        if lowered == "/server stop":
            if self.api_server is not None:
                self.api_server.stop()
                self.api_server = None
                return CommandResult(reply="Companion API stopped.", refresh_ui=True)
            return CommandResult(reply="Companion API is not running.", refresh_ui=True)

        if lowered == "/server":
            state = "running" if getattr(self.api_server, "is_running", False) else "stopped"
            return CommandResult(reply=f"Companion API is {state}.")

        if lowered == "/status":
            return CommandResult(
                reply=build_status_report(
                    self.brain,
                    self.voice,
                    self.voice_replies_enabled,
                    self.api_server,
                    hands_free_enabled=self.hands_free_enabled,
                )
            )

        if lowered == "/handsfree":
            state = "on" if self.hands_free_enabled else "off"
            return CommandResult(
                reply=f"Hands-free wake listener ('Hey NOVA' / 'NOVA') is {state}."
            )

        if lowered == "/handsfree on":
            if self._hands_free_on_command is None:
                return CommandResult(
                    reply="Hands-free wake listener is only available in interactive CLI or desktop sessions."
                )
            if self.hands_free_enabled:
                return CommandResult(reply="Hands-free mode is already on.", refresh_ui=True)
            listener = self._hands_free_factory(
                self.voice,
                on_command=self._hands_free_on_command,
                on_error=self._hands_free_on_error,
                on_wake=self._hands_free_on_wake,
            )
            try:
                listener.start()
            except VoiceUnavailableError as error:
                return CommandResult(reply=str(error), refresh_ui=True)
            self.hands_free_listener = listener
            return CommandResult(
                reply="Hands-free mode is on. Say 'Hey NOVA' or 'NOVA' followed by your command.",
                refresh_ui=True,
            )

        if lowered == "/handsfree off":
            if self.hands_free_listener is not None:
                self.hands_free_listener.stop()
                self.hands_free_listener = None
            return CommandResult(reply="Hands-free mode is off.", refresh_ui=True)

        if lowered == "/voice":
            state = "on" if self.voice_replies_enabled else "off"
            return CommandResult(
                reply=f"Spoken replies are {state}. The microphone is only used by /listen."
            )

        if lowered == "/voice on":
            self.voice_replies_enabled = True
            try:
                self.voice.speak("Spoken replies are on. Use listen to speak to me.")
            except VoiceUnavailableError as error:
                self.voice_replies_enabled = False
                return CommandResult(reply=str(error), refresh_ui=True)
            return CommandResult(
                reply="Spoken replies are on. Use /listen to speak to me.",
                refresh_ui=True,
            )

        if lowered == "/voice off":
            self.voice_replies_enabled = False
            return CommandResult(reply="Spoken replies are off.", refresh_ui=True)

        if lowered == "/microphones":
            try:
                devices = self.voice.list_input_devices()
            except VoiceUnavailableError as error:
                return CommandResult(reply=str(error))
            lines = []
            for device_id, name in devices:
                selected = " (selected)" if device_id == self.voice.input_device else ""
                lines.append(f"Microphone {device_id}: {name}{selected}")
            if self.voice.input_device is None:
                lines.append("Using the Windows default microphone.")
            return CommandResult(reply="\n".join(lines))

        if lowered == "/microphone default":
            return CommandResult(
                reply=f"Using {self.voice.select_input_device(None)}."
            )

        if lowered.startswith("/microphone "):
            device_value = text[len("/microphone "):].strip()
            try:
                if not device_value.isdigit():
                    raise ValueError("Use `/microphone <ID>` or `/microphone default`.")
                device_name = self.voice.select_input_device(int(device_value))
            except (ValueError, VoiceUnavailableError) as error:
                return CommandResult(reply=str(error))
            return CommandResult(
                reply=f"Microphone set to {device_name}. Try `/listen`."
            )

        if lowered == "/listen":
            try:
                spoken = self.voice.listen_once()
            except VoiceUnavailableError as error:
                return CommandResult(reply=str(error))
            reply = self.brain.think(spoken)
            return CommandResult(
                reply=reply,
                transcript=spoken,
                speak=self.voice_replies_enabled,
                refresh_ui=True,
            )

        if lowered == "/model":
            return CommandResult(reply=f"Active model: {self.brain.model}")

        if lowered.startswith("/model "):
            model = text[len("/model "):].strip()
            try:
                self.brain.set_model(model)
            except ValueError as error:
                return CommandResult(reply=str(error))
            return CommandResult(
                reply=f"Switched to model: {self.brain.model}",
                refresh_ui=True,
            )

        if lowered == "/provider":
            fallback = self.brain.fallback_provider or "none"
            return CommandResult(
                reply=f"Primary: {self.brain.primary_provider}; fallback: {fallback}"
            )

        if lowered.startswith("/provider "):
            provider = text[len("/provider "):].strip()
            try:
                self.brain.set_provider(provider)
            except ValueError as error:
                return CommandResult(reply=str(error))
            return CommandResult(
                reply=(
                    f"Primary: {self.brain.primary_provider}; "
                    f"fallback: {self.brain.fallback_provider}"
                ),
                refresh_ui=True,
            )

        return None

    def speak_if_enabled(self, text: str) -> str | None:
        """Speak text when voice output is active, returning any error message."""
        if not self.voice_replies_enabled:
            return None
        listener = self.hands_free_listener
        if listener is not None:
            listener.set_speaking(True)
        try:
            if type(self.voice) is VoiceManager:
                self.voice.speak_reply(text)
            else:
                self.voice.speak(text)
        except VoiceUnavailableError as error:
            self.voice_replies_enabled = False
            return str(error)
        finally:
            if listener is not None:
                listener.set_speaking(False)
        return None

    def shutdown(self) -> None:
        """Stop any running background listeners and companion API server."""
        if self.hands_free_listener is not None:
            self.hands_free_listener.stop()
            self.hands_free_listener = None
        if self.api_server is not None:
            self.api_server.stop()
            self.api_server = None
