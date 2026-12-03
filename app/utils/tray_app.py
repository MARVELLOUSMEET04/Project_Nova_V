"""Zero-click Windows background runtime, single-instance lock, tray host, and native window."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from datetime import datetime
import json
import os
from pathlib import Path
import threading
from typing import Callable
from urllib.error import URLError
from urllib.request import urlopen

from app.api import fastapi_app
from app.api.web_bridge_server import WebBridgeServer, detect_tailscale_info
from app.brain.brain import Brain
from app.memory.conversation_store import ConversationStore
from app.memory.long_term import LongTermMemory
from app.notes.reminder_watcher import format_reminder_alerts, resolve_reminder_store
from app.speech.hands_free import HandsFreeListener
from app.speech.voice_manager import VoiceManager, VoiceUnavailableError
from app.ui.orb_overlay import NovaOrbOverlay
from app.utils.paths import get_app_root
from app.utils.windows_app import (
    DEFAULT_ICON_ICO,
    DEFAULT_ICON_PNG,
    build_ico_from_png,
    is_ollama_running,
    is_windows_startup_enabled,
    launch_ollama_background,
    load_desktop_prefs,
    open_nova_app_window,
    resolve_startup_dir,
    save_desktop_prefs,
    set_windows_startup,
)


_ERROR_ALREADY_EXISTS = 183
_EVENT_MODIFY_STATE = 0x0002
_WAIT_OBJECT_0 = 0x00000000


class WindowsSingleInstance:
    """Ensure only one NOVA desktop app runs per Windows user session."""

    def __init__(
        self,
        mutex_name: str = "Local\\NOVA_ZeroClick_Mutex",
        event_name: str = "Local\\NOVA_ZeroClick_OpenEvent",
    ):
        self.mutex_name = mutex_name
        self.event_name = event_name
        self._mutex_handle: int | None = None
        self._event_handle: int | None = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        last_error = kernel32.GetLastError()
        if not handle:
            return True
        if last_error == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._mutex_handle = handle
        self._event_handle = kernel32.CreateEventW(None, False, False, self.event_name)
        return True

    def signal_existing(self) -> bool:
        if os.name != "nt":
            return False
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenEventW(_EVENT_MODIFY_STATE, False, self.event_name)
        if not handle:
            return False
        try:
            return bool(kernel32.SetEvent(handle))
        finally:
            kernel32.CloseHandle(handle)

    def wait_for_signal(self, timeout_ms: int = 500) -> bool:
        if os.name != "nt" or not self._event_handle:
            return False
        kernel32 = ctypes.windll.kernel32
        return kernel32.WaitForSingleObject(self._event_handle, int(timeout_ms)) == _WAIT_OBJECT_0

    def close(self) -> None:
        if os.name != "nt":
            return
        kernel32 = ctypes.windll.kernel32
        if self._event_handle:
            kernel32.CloseHandle(self._event_handle)
            self._event_handle = None
        if self._mutex_handle:
            kernel32.CloseHandle(self._mutex_handle)
            self._mutex_handle = None


class NovaZeroClickRuntime:
    """Coordinate background Ollama, local/LAN bridges, hands-free voice, and reminders."""

    def __init__(
        self,
        brain: Brain | None = None,
        voice: VoiceManager | None = None,
        prefs_path: Path | None = None,
        startup_dir: Path | None = None,
        web_bridge: WebBridgeServer | None = None,
        on_notify: Callable[[str, str], None] | None = None,
        on_status_changed: Callable[[], None] | None = None,
    ):
        if brain is not None:
            self.brain = brain
        else:
            self.brain = Brain(
                memory_store=LongTermMemory(),
                conversation_store=ConversationStore(),
            )
        self.prefs_path = prefs_path
        self.startup_dir = startup_dir
        self.prefs = load_desktop_prefs(prefs_path)
        self._owns_voice = voice is None
        self.voice = voice or VoiceManager(input_device=self.prefs.audio_input_device)
        self.web_bridge = web_bridge or WebBridgeServer(self.brain, lan_mode=self.prefs.lan_mode)
        self.on_notify = on_notify
        self.on_status_changed = on_status_changed
        self.last_status = ""
        self.voice_replies_enabled = True
        self.overlay = NovaOrbOverlay(on_sleep_click=self._on_overlay_sleep_clicked)
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="nova-runtime")
        self._hands_free: HandsFreeListener | None = None
        self._reminder_store = resolve_reminder_store(self.brain)
        self._stop_event = threading.Event()
        self._reminder_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._listen_lock = threading.Lock()
        self._started = False
        self._recovery_count = 0
        self._last_recovery_at: str | None = None
        self._poll_cycles = 0

    @property
    def hands_free_running(self) -> bool:
        return bool(self._hands_free and self._hands_free.is_running)

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop_event.clear()
        self.overlay.start()

        if self.prefs.auto_start_web and not self.web_bridge.is_running:
            try:
                self.last_status = self.web_bridge.start(lan_mode=self.prefs.lan_mode)
            except Exception as error:
                if self.prefs.lan_mode:
                    try:
                        self.prefs.lan_mode = False
                        save_desktop_prefs(self.prefs, self.prefs_path)
                        self.last_status = self.web_bridge.start(lan_mode=False)
                    except Exception as inner_err:
                        self.last_status = f"Web App bridge paused: {inner_err}"
                else:
                    self.last_status = f"Web App bridge paused: {error}"

        fastapi_app.set_shared_brain(self.brain)
        fastapi_app.set_desktop_hooks({
            "get_status": self.get_status,
            "get_health": self.get_health,
            "recover": self.recover_runtime,
            "update_settings": self.update_settings,
            "start_ollama": self.start_ollama,
            "enable_phone_connect": self.enable_phone_connect,
            "stop_speaking": self.voice.stop_speaking,
            "listen_once": self.listen_once,
            "get_briefing": self.get_briefing,
            "get_integrations": self.get_integrations,
            "connect_google": self.connect_google,
            "list_mics": self.list_mics,
            "set_mic": self.set_mic,
            "wake_orb": self.wake_orb,
        })

        if self.prefs.auto_start_ollama and not is_ollama_running():
            def _deferred_ollama_start() -> None:
                # Give Windows Startup's own Ollama.lnk a brief moment if present so we don't spawn a duplicate instance at boot.
                try:
                    ollama_lnk = resolve_startup_dir(self.startup_dir) / "Ollama.lnk"
                    if ollama_lnk.is_file():
                        self._stop_event.wait(2.5)
                        if self._stop_event.is_set() or is_ollama_running():
                            return
                except Exception:
                    pass
                self.start_ollama()

            self.executor.submit(_deferred_ollama_start)

        if self.prefs.auto_start_hands_free:
            if self._owns_voice and hasattr(self.voice, "pick_best_working_device"):
                try:
                    best_id, best_name = self.voice.pick_best_working_device(
                        self.prefs.audio_input_device,
                        preferred_name=self.prefs.audio_input_name,
                    )
                    if best_id is not None and (
                        best_id != self.prefs.audio_input_device
                        or best_name != self.prefs.audio_input_name
                    ):
                        self.prefs.audio_input_device = best_id
                        self.prefs.audio_input_name = best_name
                        save_desktop_prefs(self.prefs, self.prefs_path)
                        self.last_status = f"Auto-selected working mic: {best_name}"
                except Exception:
                    pass
            self.set_hands_free(True)

        if self._reminder_store is not None:
            self._reminder_thread = threading.Thread(
                target=self._poll_reminders_loop,
                daemon=True,
                name="nova-tray-reminders",
            )
            self._reminder_thread.start()

        self._notify_ui()

    def start_ollama(self) -> str:
        message = launch_ollama_background()
        self.last_status = message
        self._notify_ui()
        return message

    def set_hands_free(self, enabled: bool) -> str:
        with self._lock:
            if not enabled:
                if self._hands_free is not None:
                    self._hands_free.stop()
                    self._hands_free = None
                self.overlay.sleep(announce=False)
                self.last_status = "Hands-free 'Hey NOVA' listener stopped."
                self._notify_ui()
                return self.last_status

            if self._hands_free is not None and self._hands_free.is_running:
                return "Hands-free 'Hey NOVA' listener is already active."

            listener = HandsFreeListener(
                voice=self.voice,
                on_command=self._on_hands_free_command,
                on_error=self._on_hands_free_error,
                on_wake=self._on_hands_free_wake,
                on_sleep=self._on_hands_free_sleep,
                on_partial=self.overlay.set_transcript,
                on_level=self.overlay.set_level,
                on_barge_in=self._on_hands_free_barge_in,
                on_mic_changed=self._on_mic_changed,
            )
            try:
                listener.start()
                self._hands_free = listener
                self.last_status = "Hands-free 'Hey NOVA' listener is active."
            except (VoiceUnavailableError, OSError, RuntimeError) as error:
                self._hands_free = None
                self.last_status = f"Hands-free unavailable: {error}"
        self._notify_ui()
        return self.last_status

    def _on_hands_free_wake(self) -> None:
        self.overlay.wake("I'm listening...", "What's on your mind?")
        self._notify("NOVA Listening", "Heard 'Hey NOVA' — listening...")

    def _on_hands_free_sleep(self) -> None:
        self.overlay.sleep(announce=True)

    def _on_overlay_sleep_clicked(self) -> None:
        listener = self._hands_free
        if listener is not None:
            listener.force_sleep()

    def _on_mic_changed(self, device_id: int | None, device_name: str) -> None:
        self.prefs.audio_input_device = device_id
        self.prefs.audio_input_name = str(device_name or "")
        try:
            save_desktop_prefs(self.prefs, self.prefs_path)
        except Exception:
            pass
        self.last_status = f"Switched microphone to: {device_name}"
        self._notify_ui()

    def _on_hands_free_barge_in(self) -> None:
        self.brain.request_stop()
        self.overlay.wake("I'm listening...", "Interrupted — go ahead")

    def _on_hands_free_command(self, command: str) -> None:
        def _run() -> None:
            listener = self._hands_free
            self.overlay.set_thinking(command)
            if self.voice_replies_enabled and hasattr(self.brain, "think_stream"):
                if listener is not None:
                    listener.set_speaking(True)
                try:
                    def _stream_with_overlay():
                        spoken_once = False
                        chunks: list[str] = []
                        for evt in self.brain.think_stream(command):
                            if isinstance(evt, dict) and evt.get("type") == "token" and evt.get("text"):
                                chunks.append(str(evt["text"]))
                                if not spoken_once and len("".join(chunks)) >= 12:
                                    spoken_once = True
                                    self.overlay.set_speaking("".join(chunks))
                            elif isinstance(evt, dict) and evt.get("type") == "done":
                                self.overlay.set_speaking(str(evt.get("reply") or "".join(chunks)))
                            yield evt

                    reply = self.voice.speak_stream(_stream_with_overlay())
                except Exception as error:
                    reply = f"Voice command failed: {error}"
                finally:
                    if listener is not None:
                        listener.set_speaking(False)
                        listener.notify_reply_finished()
                        if listener.is_awake:
                            self.overlay.wake("I'm listening...", "Ask a follow-up or say 'go to sleep'")
                fastapi_app.push_ui_alert(f"Voice ({command}): {reply}")
                self._notify("NOVA Voice", reply[:220])
                self._notify_ui()
                return

            try:
                reply = self.brain.think(command)
            except Exception as error:
                reply = f"Voice command failed: {error}"
            fastapi_app.push_ui_alert(f"Voice ({command}): {reply}")
            self._notify("NOVA Voice", reply[:220])
            if self.voice_replies_enabled and listener is not None:
                listener.set_speaking(True)
                self.overlay.set_speaking(reply)
                try:
                    self.voice.speak_reply(reply)
                except Exception:
                    pass
                finally:
                    if self._hands_free is not None:
                        self._hands_free.set_speaking(False)
                        self._hands_free.notify_reply_finished()
                        if self._hands_free.is_awake:
                            self.overlay.wake("I'm listening...", "Ask a follow-up or say 'go to sleep'")

        self.executor.submit(_run)

    def _on_hands_free_error(self, message: str) -> None:
        self.last_status = message
        fastapi_app.push_ui_alert(message)
        self._notify("NOVA Voice", message[:220])
        self._notify_ui()

    def _poll_reminders_loop(self) -> None:
        while not self._stop_event.wait(15.0):
            self._poll_cycles += 1
            if (
                self._poll_cycles % 2 == 0
                and self.prefs.auto_start_ollama
                and not is_ollama_running()
                and not self._stop_event.is_set()
            ):
                try:
                    msg = launch_ollama_background()
                    self._recovery_count += 1
                    self._last_recovery_at = datetime.now().isoformat(timespec="seconds")
                    self.last_status = f"Health monitor recovered Ollama: {msg}"
                    self._notify_ui()
                except Exception:
                    pass
            if self._reminder_store is None:
                continue
            try:
                alerts = self._reminder_store.claim_due_alerts()
            except Exception:
                alerts = []
            if alerts:
                formatted = format_reminder_alerts(alerts)
                fastapi_app.push_ui_alert(formatted)
                self._notify("NOVA Reminder", formatted[:220])
                if self.voice_replies_enabled:
                    try:
                        self.voice.speak_reply(formatted)
                    except Exception:
                        pass

            self._maybe_emit_morning_briefing()

    def _maybe_emit_morning_briefing(self) -> None:
        if not self.prefs.auto_morning_briefing or self._poll_cycles < 1 or self._stop_event.is_set():
            return
        now = datetime.now()
        today_str = now.date().isoformat()
        if now.hour < int(getattr(self.prefs, "briefing_hour", 8)) or self.prefs.last_briefing_date == today_str:
            return
        try:
            briefing = self.get_briefing()
        except Exception:
            return
        self.prefs.last_briefing_date = today_str
        save_desktop_prefs(self.prefs, self.prefs_path)
        fastapi_app.push_ui_alert(briefing)
        self._notify("NOVA Morning Briefing", briefing[:220])
        if self.voice_replies_enabled:
            try:
                self.voice.speak_reply(briefing)
            except Exception:
                pass
        self._notify_ui()

    def _notify(self, title: str, message: str) -> None:
        if self.on_notify is not None:
            try:
                self.on_notify(title, message)
            except Exception:
                pass

    def _notify_ui(self) -> None:
        if self.on_status_changed is not None:
            try:
                self.on_status_changed()
            except Exception:
                pass

    @staticmethod
    def _probe_ollama_models() -> tuple[bool, list[str]]:
        try:
            with urlopen("http://127.0.0.1:11434/api/tags", timeout=1.5) as response:
                data = json.loads(response.read(65536).decode("utf-8", errors="replace"))
            models = [str(item.get("name") or "") for item in data.get("models") or [] if item.get("name")]
            return True, models
        except (OSError, URLError, ValueError, json.JSONDecodeError):
            return False, []

    def get_health(self) -> dict:
        ollama_ok, models = self._probe_ollama_models()
        vision_model = os.getenv("OLLAMA_VISION_MODEL", "qwen2.5vl").strip() or "qwen2.5vl"
        vision_ready = any(name.split(":", 1)[0] == vision_model.split(":", 1)[0] for name in models)
        tailscale = self.web_bridge.tailscale_info() if hasattr(self.web_bridge, "tailscale_info") else detect_tailscale_info()
        return {
            "status": "ok" if (ollama_ok or bool(os.getenv("GEMINI_API_KEY", "").strip())) else "degraded",
            "checked_at": datetime.now().isoformat(timespec="seconds"),
            "ollama_running": ollama_ok or is_ollama_running(),
            "ollama_models": models[:20],
            "active_model": getattr(self.brain, "model", ""),
            "vision_model": vision_model,
            "vision_model_ready": vision_ready,
            "web_running": bool(self.web_bridge.is_running),
            "lan_running": bool(getattr(self.web_bridge, "is_lan_running", False)),
            "base_url": self.web_bridge.base_url,
            "lan_url": self.web_bridge.lan_url if self.web_bridge.is_running else None,
            "tailscale_url": getattr(self.web_bridge, "tailscale_url", None),
            "tailscale": tailscale,
            "hands_free_running": self.hands_free_running,
            "auto_recoveries": self._recovery_count,
            "last_recovery_at": self._last_recovery_at,
        }

    def recover_runtime(self) -> dict:
        actions: list[str] = []
        if not is_ollama_running():
            actions.append(self.start_ollama())
            self._recovery_count += 1
            self._last_recovery_at = datetime.now().isoformat(timespec="seconds")
        if self.prefs.auto_start_web and not self.web_bridge.is_running:
            try:
                actions.append(self.web_bridge.start(lan_mode=self.prefs.lan_mode))
            except Exception as error:
                actions.append(f"Web bridge restart failed: {error}")
        self._notify_ui()
        health = self.get_health()
        health["actions"] = actions or ["All core services are already healthy."]
        return health

    def get_status(self) -> dict:
        tailscale = self.web_bridge.tailscale_info() if hasattr(self.web_bridge, "tailscale_info") else detect_tailscale_info()
        listener = self._hands_free
        return {
            "desktop_runtime": True,
            "ollama_running": is_ollama_running(),
            "web_running": bool(self.web_bridge.is_running),
            "base_url": self.web_bridge.base_url,
            "lan_mode": bool(self.prefs.lan_mode),
            "lan_url": self.web_bridge.lan_url if self.web_bridge.is_running else None,
            "tailscale_url": getattr(self.web_bridge, "tailscale_url", None),
            "tailscale": tailscale,
            "hands_free_running": self.hands_free_running,
            "audio_input_device": self.voice.input_device,
            "live_mic_level": getattr(listener, "live_level", 0) if listener is not None else 0,
            "last_heard": getattr(listener, "last_heard", "") if listener is not None else "",
            "orb_awake": bool(listener and listener.is_awake),
            "auto_start_windows": is_windows_startup_enabled(self.startup_dir),
            "auto_start_ollama": bool(self.prefs.auto_start_ollama),
            "auto_start_hands_free": bool(self.prefs.auto_start_hands_free),
            "auto_start_web": bool(self.prefs.auto_start_web),
            "auto_morning_briefing": bool(self.prefs.auto_morning_briefing),
            "briefing_hour": int(self.prefs.briefing_hour),
            "last_status": self.last_status,
        }

    def list_mics(self) -> dict:
        """List clean Windows input microphones plus live wake-listener signal level."""
        cleaned: list[dict[str, object]] = []
        cleaner = getattr(self.voice, "list_clean_input_devices", None)
        if callable(cleaner):
            try:
                cleaned = [
                    {
                        "id": item["id"],
                        "name": (
                            f"{item['name']} [{item['hostapi'].replace('Windows ', '')}]"
                            if item.get("hostapi")
                            else str(item["name"])
                        ),
                    }
                    for item in cleaner()
                ]
            except VoiceUnavailableError:
                cleaned = []
        else:
            seen_names: set[str] = set()
            try:
                raw_devices = self.voice.list_input_devices()
            except VoiceUnavailableError:
                raw_devices = []
            for idx, name in raw_devices:
                lowered = name.lower()
                if any(skip in lowered for skip in ("sound mapper", "primary sound capture")):
                    continue
                key = " ".join(lowered.split())
                if key in seen_names:
                    continue
                seen_names.add(key)
                cleaned.append({"id": idx, "name": name})
        listener = self._hands_free
        return {
            "devices": cleaned,
            "selected_device": self.voice.input_device,
            "live_level": getattr(listener, "live_level", 0) if listener is not None else 0,
            "last_heard": getattr(listener, "last_heard", "") if listener is not None else "",
            "hands_free_running": self.hands_free_running,
            "orb_awake": bool(listener and listener.is_awake),
        }

    def set_mic(self, device_id: int | None) -> dict:
        """Switch NOVA's active microphone device, persist preference, and restart listener."""
        selected_name = self.voice.select_input_device(device_id)
        self.prefs.audio_input_device = self.voice.input_device
        self.prefs.audio_input_name = "" if device_id is None else str(selected_name or "")
        save_desktop_prefs(self.prefs, self.prefs_path)
        if self.hands_free_running:
            self.set_hands_free(False)
            self.set_hands_free(True)
        self.last_status = f"Microphone set to: {selected_name}"
        self._notify_ui()
        return self.list_mics()

    def listen_once(self, max_seconds: int = 8, silence_seconds: float = 1.1) -> str:
        """Capture and transcribe one offline utterance from Studio's Mic button safely."""
        with self._listen_lock:
            self.voice.stop_speaking()
            if self._owns_voice and hasattr(self.voice, "pick_best_working_device"):
                try:
                    best_id, best_name = self.voice.pick_best_working_device(
                        self.voice.input_device,
                        preferred_name=self.prefs.audio_input_name,
                    )
                    if best_id is not None and (
                        best_id != self.prefs.audio_input_device
                        or best_name != self.prefs.audio_input_name
                    ):
                        self.prefs.audio_input_device = best_id
                        self.prefs.audio_input_name = best_name
                        save_desktop_prefs(self.prefs, self.prefs_path)
                except Exception:
                    pass
            was_running = self.hands_free_running
            if was_running:
                self.set_hands_free(False)
            try:
                return self.voice.listen_vad(
                    max_seconds=max_seconds,
                    silence_seconds=silence_seconds,
                )
            finally:
                if was_running:
                    self.set_hands_free(True)

    def wake_orb(self) -> dict:
        """Pop the floating Orb HUD awake immediately so user can speak right away."""
        if not self.prefs.auto_start_hands_free:
            self.prefs.auto_start_hands_free = True
            save_desktop_prefs(self.prefs, self.prefs_path)
        if not self.hands_free_running:
            self.set_hands_free(True)
        if self._hands_free is not None:
            self._hands_free.wake_now()
        else:
            self.overlay.wake("I'm listening...", "What's on your mind?")
        return {"awake": True, "hands_free_running": self.hands_free_running}

    def get_briefing(self) -> str:
        """Assemble NOVA's daily briefing via registered workspace skills."""
        return str(self.brain.skill_manager.execute_skill("briefing", "daily", None))

    def get_integrations(self) -> dict:
        """Return Gmail, Google Calendar, and Morning Briefing readiness status."""
        email_skill = self.brain.skill_manager.get_skill("email")
        auth = getattr(email_skill, "auth", None)
        st = auth.status() if auth is not None else {}
        st["auto_morning_briefing"] = bool(self.prefs.auto_morning_briefing)
        st["briefing_hour"] = int(self.prefs.briefing_hour)
        st["last_briefing_date"] = str(self.prefs.last_briefing_date or "")
        return st

    def connect_google(self) -> dict:
        """Launch interactive local browser Google OAuth2 sign-in for Gmail & Calendar."""
        email_skill = self.brain.skill_manager.get_skill("email")
        auth = getattr(email_skill, "auth", None)
        if auth is None:
            raise ValueError("Google Workspace skill is not initialized.")
        try:
            auth.connect_interactive()
        except Exception as error:
            raise ValueError(str(error)) from None
        self.last_status = "Google Gmail & Calendar connected."
        self._notify_ui()
        return self.get_integrations()

    def enable_phone_connect(self) -> str:
        """Turn on encrypted LAN access cleanly without disturbing desktop UI and return URL."""
        try:
            self.web_bridge.set_lan_mode(True)
        except RuntimeError as error:
            raise ValueError(str(error)) from None
        self.prefs.lan_mode = True
        save_desktop_prefs(self.prefs, self.prefs_path)
        self._notify_ui()
        return self.web_bridge.lan_url or ""

    def update_settings(self, patch: dict) -> dict:
        if "lan_mode" in patch:
            new_lan = bool(patch["lan_mode"])
            if new_lan != self.prefs.lan_mode or (new_lan and not self.web_bridge.is_lan_running):
                try:
                    self.last_status = self.web_bridge.set_lan_mode(new_lan)
                except RuntimeError as error:
                    raise ValueError(str(error)) from None
            self.prefs.lan_mode = new_lan

        if "auto_start_web" in patch:
            self.prefs.auto_start_web = bool(patch["auto_start_web"])
        if "auto_start_ollama" in patch:
            self.prefs.auto_start_ollama = bool(patch["auto_start_ollama"])
        if "auto_start_hands_free" in patch:
            self.prefs.auto_start_hands_free = bool(patch["auto_start_hands_free"])
            self.set_hands_free(self.prefs.auto_start_hands_free)
        if "auto_morning_briefing" in patch:
            self.prefs.auto_morning_briefing = bool(patch["auto_morning_briefing"])
        if "briefing_hour" in patch and patch["briefing_hour"] is not None:
            self.prefs.briefing_hour = max(0, min(23, int(patch["briefing_hour"])))
        if "auto_start_windows" in patch:
            self.prefs.auto_start_windows = bool(patch["auto_start_windows"])
            set_windows_startup(
                self.prefs.auto_start_windows,
                startup_dir=self.startup_dir,
            )

        save_desktop_prefs(self.prefs, self.prefs_path)
        self._notify_ui()
        return self.get_status()

    def build_paired_url(self) -> str:
        if not self.web_bridge.is_running:
            self.last_status = self.web_bridge.start(lan_mode=self.prefs.lan_mode)
        code = fastapi_app.issue_launch_code()
        return f"{self.web_bridge.base_url}/#pair={code}"

    def open_ui(self) -> str:
        url = self.build_paired_url()
        return open_nova_app_window(url, project_root=get_app_root())

    def open_classic_window(self) -> None:
        from app.ui.desktop import NovaDesktopApp

        def _launch_tk() -> None:
            app = NovaDesktopApp(
                brain=self.brain,
                web_bridge=self.web_bridge,
                prefs_path=self.prefs_path,
                auto_start_web=False,
            )
            app.run()

        threading.Thread(target=_launch_tk, daemon=True, name="nova-classic-tk").start()

    def shutdown(self) -> None:
        self._stop_event.set()
        self.overlay.shutdown()
        fastapi_app.set_desktop_hooks(None)
        if self._hands_free is not None:
            try:
                self._hands_free.stop()
            except Exception:
                pass
            self._hands_free = None
        try:
            self.web_bridge.stop()
        except Exception:
            pass
        self.executor.shutdown(wait=False, cancel_futures=True)


def run_tray_application(open_immediately: bool = True) -> None:
    """Run NOVA as a native WebView2 desktop window backed by the Windows tray service."""
    single = WindowsSingleInstance()
    if not single.acquire():
        single.signal_existing()
        return

    import win32api  # type: ignore[import-not-found]
    import win32con  # type: ignore[import-not-found]
    import win32gui  # type: ignore[import-not-found]

    app_root = get_app_root()
    WM_TRAYICON = win32con.WM_USER + 20
    CMD_OPEN_UI = 1001
    CMD_COPY_LAN = 1002
    CMD_OPEN_CLASSIC = 1003
    CMD_TOGGLE_STARTUP = 1004
    CMD_TOGGLE_LAN = 1005
    CMD_TOGGLE_HANDSFREE = 1006
    CMD_START_OLLAMA = 1007
    CMD_WAKE_ORB = 1008
    CMD_EXIT = 1099
    HOTKEY_WAKE_ORB = 9001

    hwnd_holder: dict[str, int] = {"hwnd": 0}
    hicon_holder: dict[str, int] = {"hicon": 0}
    tray_state: dict[str, bool] = {"added": False}
    native_holder: dict[str, object] = {"window": None}
    stop_watch = threading.Event()
    tray_ready = threading.Event()
    wm_taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")

    def _log_event(message: str) -> None:
        try:
            log_path = app_root / "data" / "nova_launcher.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{message}\n")
        except Exception:
            pass

    def _register_tray_icon() -> None:
        hwnd = hwnd_holder["hwnd"]
        hicon = hicon_holder["hicon"]
        if not hwnd:
            return
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        try:
            win32gui.Shell_NotifyIcon(
                win32gui.NIM_ADD,
                (hwnd, 0, flags, WM_TRAYICON, hicon, "NOVA AI Assistant"),
            )
            tray_state["added"] = True
        except Exception as err:
            tray_state["added"] = False
            _log_event(f"Tray icon registration deferred: {err}")

    def _tray_notify(title: str, message: str) -> None:
        hwnd = hwnd_holder["hwnd"]
        hicon = hicon_holder["hicon"]
        if not hwnd or not tray_state["added"]:
            return
        try:
            win32gui.Shell_NotifyIcon(
                win32gui.NIM_MODIFY,
                (
                    hwnd,
                    0,
                    win32gui.NIF_INFO,
                    WM_TRAYICON,
                    hicon,
                    "NOVA AI Assistant",
                    message[:240],
                    10,
                    title[:60],
                    win32gui.NIIF_INFO,
                ),
            )
        except Exception:
            pass

    runtime = NovaZeroClickRuntime(on_notify=_tray_notify)

    def _focus_or_open_ui() -> None:
        win = native_holder.get("window")
        if win is not None:
            win.show_and_focus()
            return
        try:
            via = runtime.open_ui()
            _log_event(f"Opened NOVA Studio ({runtime.web_bridge.base_url}) via {via}")
        except Exception as err:
            runtime.last_status = f"Could not open NOVA UI: {err}"
            _log_event(f"Failed to open NOVA UI: {err}")
            _tray_notify("NOVA Launch Error", str(err))

    def _request_exit() -> None:
        stop_watch.set()
        win = native_holder.get("window")
        if win is not None:
            win.close_permanently()
        hwnd = hwnd_holder["hwnd"]
        if hwnd:
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass

    def _copy_text_to_clipboard(text: str) -> None:
        import tkinter as tk

        clip = tk.Tk()
        clip.withdraw()
        clip.clipboard_clear()
        clip.clipboard_append(text)
        clip.update()
        clip.destroy()

    def _show_menu(hwnd: int) -> None:
        status = runtime.get_status()
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_OPEN_UI, "Open NOVA")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_WAKE_ORB, "Wake Floating Orb (Alt+Shift+N)")
        try:
            win32gui.SetMenuDefaultItem(menu, 0, True)
        except Exception:
            pass

        lan_url = status.get("lan_url")
        lan_label = f"Copy Phone URL ({lan_url})" if lan_url else "Phone URL (Enable LAN first)"
        lan_flags = win32con.MF_STRING | (0 if lan_url else win32con.MF_GRAYED)
        win32gui.AppendMenu(menu, lan_flags, CMD_COPY_LAN, lan_label)
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_OPEN_CLASSIC, "Open Classic Tk Window")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")

        def _check(flag: bool) -> int:
            return win32con.MF_STRING | (win32con.MF_CHECKED if flag else 0)

        win32gui.AppendMenu(
            menu, _check(bool(status["auto_start_windows"])), CMD_TOGGLE_STARTUP, "Start with Windows"
        )
        win32gui.AppendMenu(
            menu, _check(bool(status["lan_mode"])), CMD_TOGGLE_LAN, "Phone LAN (HTTPS)"
        )
        win32gui.AppendMenu(
            menu, _check(bool(status["hands_free_running"])), CMD_TOGGLE_HANDSFREE, 'Hands-Free ("Hey NOVA")'
        )
        ollama_label = "Ollama: Running" if status["ollama_running"] else "Start Ollama"
        win32gui.AppendMenu(
            menu,
            win32con.MF_STRING | (win32con.MF_GRAYED if status["ollama_running"] else 0),
            CMD_START_OLLAMA,
            ollama_label,
        )
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_EXIT, "Exit NOVA")

        pos = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(hwnd)
        win32gui.TrackPopupMenu(
            menu,
            win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN,
            pos[0],
            pos[1],
            0,
            hwnd,
            None,
        )
        win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)

    def _tray_thread_main() -> None:
        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_TRAYICON:
                if lparam in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK):
                    runtime.executor.submit(_focus_or_open_ui)
                elif lparam == win32con.WM_RBUTTONUP:
                    _show_menu(hwnd)
                return 0
            if msg == win32con.WM_COMMAND:
                cmd = win32api.LOWORD(wparam)
                if cmd == CMD_OPEN_UI:
                    runtime.executor.submit(_focus_or_open_ui)
                elif cmd == CMD_WAKE_ORB:
                    runtime.executor.submit(runtime.wake_orb)
                elif cmd == CMD_COPY_LAN:
                    lan_url = runtime.get_status().get("lan_url")
                    if lan_url:
                        _copy_text_to_clipboard(lan_url)
                        _tray_notify("NOVA Phone URL Copied", str(lan_url))
                elif cmd == CMD_OPEN_CLASSIC:
                    runtime.open_classic_window()
                elif cmd == CMD_TOGGLE_STARTUP:
                    current = runtime.get_status()["auto_start_windows"]
                    runtime.update_settings({"auto_start_windows": not current})
                elif cmd == CMD_TOGGLE_LAN:
                    current = runtime.get_status()["lan_mode"]
                    try:
                        runtime.update_settings({"lan_mode": not current})
                    except ValueError as err:
                        _tray_notify("NOVA Phone Mode", str(err))
                elif cmd == CMD_TOGGLE_HANDSFREE:
                    current = runtime.hands_free_running
                    msg_text = runtime.set_hands_free(not current)
                    _tray_notify("NOVA Hands-Free", msg_text)
                elif cmd == CMD_START_OLLAMA:
                    runtime.executor.submit(runtime.start_ollama)
                elif cmd == CMD_EXIT:
                    _request_exit()
                return 0
            if msg == win32con.WM_HOTKEY and wparam == HOTKEY_WAKE_ORB:
                listener = runtime._hands_free
                if listener is not None and listener.is_awake:
                    runtime.executor.submit(listener.force_sleep)
                else:
                    runtime.executor.submit(runtime.wake_orb)
                return 0
            if msg == wm_taskbar_created:
                _register_tray_icon()
                return 0
            if msg == win32con.WM_CLOSE:
                win32gui.DestroyWindow(hwnd)
                return 0
            if msg == win32con.WM_DESTROY:
                try:
                    ctypes.windll.user32.UnregisterHotKey(hwnd, HOTKEY_WAKE_ORB)
                except Exception:
                    pass
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (hwnd, 0))
                except Exception:
                    pass
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "NovaZeroClickTrayWindow"
        wc.lpfnWndProc = _wnd_proc
        try:
            class_atom = win32gui.RegisterClass(wc)
        except win32gui.error:
            class_atom = wc.lpszClassName
        hwnd = win32gui.CreateWindow(
            class_atom,
            "NOVA Tray Host",
            0,
            0,
            0,
            win32con.CW_USEDEFAULT,
            win32con.CW_USEDEFAULT,
            0,
            0,
            wc.hInstance,
            None,
        )
        hwnd_holder["hwnd"] = hwnd

        icon_target = DEFAULT_ICON_ICO if DEFAULT_ICON_ICO.is_file() else (app_root / "assets" / "nova.ico")
        try:
            hicon = win32gui.LoadImage(
                0,
                str(icon_target),
                win32con.IMAGE_ICON,
                0,
                0,
                win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
            )
        except Exception:
            hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        hicon_holder["hicon"] = hicon

        _register_tray_icon()
        try:
            # Global Alt+Shift+N shortcut to wake/sleep the Orb from anywhere on Windows
            ctypes.windll.user32.RegisterHotKey(hwnd, HOTKEY_WAKE_ORB, 0x0001 | 0x0004, 0x4E)
        except Exception:
            pass
        tray_ready.set()
        win32gui.PumpMessages()

    if DEFAULT_ICON_PNG.is_file() and not (app_root / "assets" / "nova.ico").is_file():
        build_ico_from_png(DEFAULT_ICON_PNG, app_root / "assets" / "nova.ico")

    tray_thread = threading.Thread(target=_tray_thread_main, daemon=True, name="nova-win32-tray")
    tray_thread.start()
    tray_ready.wait(timeout=2.0)

    def _watch_wake_event() -> None:
        while not stop_watch.is_set():
            if single.wait_for_signal(500):
                _focus_or_open_ui()

    threading.Thread(target=_watch_wake_event, daemon=True, name="nova-wake-watcher").start()

    if runtime.prefs.auto_start_windows:
        try:
            set_windows_startup(True, project_root=app_root, startup_dir=runtime.startup_dir)
        except Exception:
            pass

    def _retry_tray_registration() -> None:
        for _ in range(12):
            if tray_state["added"] or stop_watch.wait(2.5):
                return
            _register_tray_icon()

    if not tray_state["added"]:
        threading.Thread(target=_retry_tray_registration, daemon=True, name="nova-tray-retry").start()

    runtime.start()
    _log_event(
        f"Runtime started: web_running={runtime.web_bridge.is_running}, url={runtime.web_bridge.base_url}, lan={runtime.web_bridge.lan_url}, status={runtime.last_status}"
    )

    try:
        from app.ui.native_window import NativeNovaWindow

        paired_url = runtime.build_paired_url()
        native_window = NativeNovaWindow(
            paired_url,
            hidden=not open_immediately,
            icon_path=DEFAULT_ICON_ICO,
            should_hide_on_close=lambda: bool(tray_state["added"] or runtime.hands_free_running),
        )
        native_holder["window"] = native_window
        if not open_immediately:
            _tray_notify("NOVA Ready", "Running in your system tray. Click the icon or say Hey NOVA.")
        _log_event("Launching native WebView2 window...")
        native_window.run()
    except Exception as err:
        _log_event(f"Native WebView2 fallback activated: {err}")
        if open_immediately:
            _focus_or_open_ui()
        else:
            _tray_notify("NOVA Ready", "Running in your system tray.")
        tray_thread.join()
    finally:
        stop_watch.set()
        hwnd = hwnd_holder["hwnd"]
        if hwnd:
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
        tray_thread.join(timeout=2.0)
        runtime.shutdown()
        single.close()
