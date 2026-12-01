"""Tk desktop chat and control interface for the local NOVA Brain."""

from concurrent.futures import Future, ThreadPoolExecutor
import os
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from app.api import fastapi_app
from app.api.web_bridge_server import WebBridgeServer
from app.brain.brain import Brain
from app.notes.reminder_watcher import format_reminder_alerts, resolve_reminder_store
from app.utils.config import load_local_environment
from app.utils.runtime_commands import CommandResult, RuntimeSession
from app.utils.windows_app import (
    DEFAULT_ICON_ICO,
    DEFAULT_ICON_PNG,
    install_nova_shortcuts,
    launch_ollama_background,
    load_desktop_prefs,
    open_nova_app_window,
    save_desktop_prefs,
)


class NovaDesktopApp:
    """Keep the GUI responsive while Brain, voice, and web requests run in background threads."""

    def __init__(
        self,
        root: tk.Tk | None = None,
        brain: Brain | None = None,
        reminder_interval_ms: int = 15_000,
        session: RuntimeSession | None = None,
        web_bridge: WebBridgeServer | None = None,
        prefs_path: Path | None = None,
        auto_start_web: bool | None = None,
    ):
        self.root = root or tk.Tk()
        self.brain = brain or Brain()
        self.session = session or RuntimeSession(self.brain)
        self._prefs_path = prefs_path
        self.prefs = load_desktop_prefs(prefs_path)
        self.web_bridge = web_bridge or WebBridgeServer(self.brain, lan_mode=self.prefs.lan_mode)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-brain")
        self._control_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-ctl")
        self.pending: Future | None = None
        self._control_pending: Future | None = None
        self._reminder_store = resolve_reminder_store(self.brain)
        self._reminder_interval_ms = max(100, int(reminder_interval_ms))
        self._reminder_after_id: str | None = None
        self._icon_image: tk.PhotoImage | None = None
        self._closed = False

        self.root.title("NOVA AI Assistant")
        self.root.geometry("960x700")
        self.root.minsize(720, 480)
        self.root.configure(bg="#0b1220")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._apply_window_icon()

        style = ttk.Style()
        style.configure("Nova.TCheckbutton", background="#101827", foreground="#bac7d8")

        header = tk.Frame(self.root, bg="#101827", padx=18, pady=12)
        header.pack(fill="x")
        tk.Label(
            header,
            text="🚀 NOVA",
            font=("Segoe UI", 18, "bold"),
            fg="#9bd1ff",
            bg="#101827",
        ).pack(anchor="w")

        self.subtitle_var = tk.StringVar()
        tk.Label(
            header,
            textvariable=self.subtitle_var,
            font=("Segoe UI", 9),
            fg="#bac7d8",
            bg="#101827",
        ).pack(anchor="w", pady=(2, 8))

        controls = tk.Frame(header, bg="#101827")
        controls.pack(fill="x")

        tk.Label(
            controls, text="Provider:", font=("Segoe UI", 9), fg="#bac7d8", bg="#101827"
        ).pack(side="left")
        self.provider_var = tk.StringVar(value=self.brain.primary_provider)
        self.provider_combo = ttk.Combobox(
            controls,
            textvariable=self.provider_var,
            values=["ollama", "gemini"],
            state="readonly",
            width=8,
        )
        self.provider_combo.pack(side="left", padx=(4, 10))
        self.provider_combo.bind("<<ComboboxSelected>>", self._on_provider_selected)

        tk.Label(
            controls, text="Model:", font=("Segoe UI", 9), fg="#bac7d8", bg="#101827"
        ).pack(side="left")
        self.model_var = tk.StringVar(value=self.brain.model)
        self.model_entry = ttk.Entry(controls, textvariable=self.model_var, width=16)
        self.model_entry.pack(side="left", padx=(4, 4))
        self.model_entry.bind("<Return>", lambda _e: self._apply_model())
        self.model_button = ttk.Button(controls, text="Set", width=4, command=self._apply_model)
        self.model_button.pack(side="left", padx=(0, 10))

        self.status_button = ttk.Button(
            controls, text="Status", command=lambda: self.submit_text("/status")
        )
        self.status_button.pack(side="left", padx=(0, 6))

        self.voice_button = ttk.Button(controls, text="Voice: Off", command=self._toggle_voice)
        self.voice_button.pack(side="left", padx=(0, 6))

        self.listen_button = ttk.Button(controls, text="Listen", command=self._listen_once)
        self.listen_button.pack(side="left", padx=(0, 6))

        self.hands_free_button = ttk.Button(
            controls, text="Hands-Free: Off", command=self._toggle_hands_free
        )
        self.hands_free_button.pack(side="left", padx=(0, 6))

        self.server_button = ttk.Button(controls, text="API: Off", command=self._toggle_server)
        self.server_button.pack(side="left")

        app_controls = tk.Frame(header, bg="#101827")
        app_controls.pack(fill="x", pady=(8, 0))

        self.web_button = ttk.Button(
            app_controls, text="Web App: Off", command=self._toggle_web_bridge
        )
        self.web_button.pack(side="left", padx=(0, 6))

        self.open_web_button = ttk.Button(
            app_controls, text="Open Web UI", command=self._open_web_ui
        )
        self.open_web_button.pack(side="left", padx=(0, 8))

        self.lan_var = tk.BooleanVar(value=bool(self.web_bridge.lan_mode))
        self.lan_check = ttk.Checkbutton(
            app_controls,
            text="LAN + Phone",
            variable=self.lan_var,
            style="Nova.TCheckbutton",
            command=self._on_lan_toggled,
        )
        self.lan_check.pack(side="left", padx=(0, 10))

        self.copy_token_button = ttk.Button(
            app_controls, text="Copy Token", command=self._copy_remote_token
        )
        self.copy_token_button.pack(side="left", padx=(0, 6))

        self.ollama_button = ttk.Button(
            app_controls, text="Start Ollama", command=self._start_ollama
        )
        self.ollama_button.pack(side="left", padx=(0, 6))

        self.shortcut_button = ttk.Button(
            app_controls, text="Install Icon", command=self._install_shortcut
        )
        self.shortcut_button.pack(side="left")

        self.body = tk.Frame(self.root, bg="#0b1220", padx=16, pady=12)
        self.body.pack(fill="both", expand=True)
        self.transcript = tk.Text(
            self.body,
            wrap="word",
            state="disabled",
            relief="flat",
            borderwidth=0,
            bg="#111b2b",
            fg="#e7edf5",
            insertbackground="#e7edf5",
            padx=14,
            pady=12,
            font=("Segoe UI", 11),
        )
        self.transcript.pack(fill="both", expand=True)
        self.transcript.tag_configure("you", foreground="#9bd1ff", spacing1=10)
        self.transcript.tag_configure("nova", foreground="#78dfbb", spacing1=10)
        self.transcript.tag_configure("alert", foreground="#ffd166", spacing1=10)
        self.transcript.tag_configure("error", foreground="#ff9b9b", spacing1=10)
        self._append(
            "NOVA",
            "Hi! Ask me something, use the toolbar above (Web UI, Voice, Hands-Free, Ollama), or run /plan, /agent, /kb, /ask, /see, and /reminders list.",
        )

        self.agent_bar = tk.Frame(self.body, bg="#162238", padx=10, pady=8)
        self.agent_label_var = tk.StringVar()
        tk.Label(
            self.agent_bar,
            textvariable=self.agent_label_var,
            font=("Segoe UI", 9, "bold"),
            fg="#ffd166",
            bg="#162238",
        ).pack(side="left", padx=(0, 10))
        self.approve_all_button = ttk.Button(
            self.agent_bar, text="Approve All", command=lambda: self.submit_text("/approve")
        )
        self.approve_all_button.pack(side="left", padx=(0, 4))
        self.approve_step_button = ttk.Button(
            self.agent_bar, text="Next Step", command=lambda: self.submit_text("/approve step")
        )
        self.approve_step_button.pack(side="left", padx=(0, 4))
        self.skip_step_button = ttk.Button(
            self.agent_bar, text="Skip", command=lambda: self.submit_text("/skip")
        )
        self.skip_step_button.pack(side="left", padx=(0, 4))
        self.cancel_plan_button = ttk.Button(
            self.agent_bar, text="Cancel Plan", command=lambda: self.submit_text("/cancel")
        )
        self.cancel_plan_button.pack(side="left")

        self.composer = tk.Frame(self.body, bg="#0b1220", pady=10)
        self.composer.pack(fill="x")
        self.message = tk.StringVar()
        self.entry = ttk.Entry(self.composer, textvariable=self.message, font=("Segoe UI", 11))
        self.entry.pack(side="left", fill="x", expand=True, ipady=8)
        self.entry.bind("<Return>", self._submit_event)
        self.send_button = ttk.Button(self.composer, text="Send", command=self.submit)
        self.send_button.pack(side="left", padx=(10, 0), ipady=5)
        self.entry.focus_set()

        self._interactive_widgets = [
            self.send_button,
            self.entry,
            self.provider_combo,
            self.model_entry,
            self.model_button,
            self.status_button,
            self.voice_button,
            self.listen_button,
            self.hands_free_button,
            self.server_button,
            self.approve_all_button,
            self.approve_step_button,
            self.skip_step_button,
            self.cancel_plan_button,
        ]
        self._web_control_widgets = [
            self.web_button,
            self.open_web_button,
            self.lan_check,
            self.ollama_button,
            self.shortcut_button,
        ]
        self.session.configure_hands_free(
            on_command=lambda cmd: self.root.after(0, self._handle_hands_free_command, cmd),
            on_error=lambda err: self.root.after(0, self._handle_hands_free_error, err),
            on_wake=lambda: self.root.after(0, self._append, "NOVA", "Listening..."),
        )
        self._refresh_controls()

        if self._reminder_store is not None:
            self._reminder_after_id = self.root.after(1_000, self._poll_reminders)

        if auto_start_web is True:
            self.root.after(150, self._auto_start_web_bridge)

    def _apply_window_icon(self) -> None:
        if DEFAULT_ICON_PNG.is_file():
            try:
                self._icon_image = tk.PhotoImage(file=str(DEFAULT_ICON_PNG))
                self.root.iconphoto(True, self._icon_image)
            except tk.TclError:
                pass
        if DEFAULT_ICON_ICO.is_file():
            try:
                self.root.iconbitmap(default=str(DEFAULT_ICON_ICO))
            except tk.TclError:
                pass

    def _append(self, speaker: str, text: str, tag: str | None = None) -> None:
        style = tag or ("you" if speaker.startswith("You") else "nova")
        self.transcript.configure(state="normal")
        self.transcript.insert("end", f"{speaker}  ", (style,))
        self.transcript.insert("end", f"{text}\n\n", (style,))
        self.transcript.configure(state="disabled")
        self.transcript.see("end")

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for widget in self._interactive_widgets:
            if widget is self.provider_combo:
                widget.configure(state="disabled" if busy else "readonly")
            else:
                widget.configure(state=state)

    def _set_web_controls_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for widget in self._web_control_widgets:
            widget.configure(state=state)

    def _refresh_controls(self) -> None:
        voice_state = "On" if self.session.voice_replies_enabled else "Off"
        hands_free_state = "On" if self.session.hands_free_enabled else "Off"
        api_running = bool(getattr(self.session.api_server, "is_running", False))
        web_running = bool(getattr(self.web_bridge, "is_running", False))
        web_state = (
            getattr(self.web_bridge, "lan_url", None) or getattr(self.web_bridge, "base_url", "On")
            if web_running
            else "Off"
        )

        self.subtitle_var.set(
            f"{self.brain.primary_provider} · {self.brain.model}  |  "
            f"Voice: {voice_state}  |  Hands-Free: {hands_free_state}  |  Web: {web_state}"
        )
        self.provider_var.set(self.brain.primary_provider)
        self.model_var.set(self.brain.model)
        self.voice_button.configure(text=f"Voice: {voice_state}")
        self.hands_free_button.configure(text=f"Hands-Free: {hands_free_state}")
        self.server_button.configure(text="API: On" if api_running else "API: Off")
        self.web_button.configure(text="Web App: On" if web_running else "Web App: Off")
        self.lan_var.set(bool(getattr(self.web_bridge, "lan_mode", False)))

        executor = getattr(self.brain, "executor", None)
        plan = getattr(executor, "active_plan", None)
        is_packed = bool(self.agent_bar.winfo_manager())
        if plan is not None and not plan.is_finished():
            remaining = sum(1 for step in plan.steps if step.status == "pending")
            self.agent_label_var.set(
                f"Pending agent plan ({remaining} step(s) left): {plan.goal[:48]}"
            )
            if not is_packed:
                self.agent_bar.pack(fill="x", before=self.composer, pady=(8, 0))
        elif is_packed:
            self.agent_bar.pack_forget()

    def _run_control_task(self, action, on_success=None, on_error=None) -> None:
        if getattr(self, "_closed", False) or self._control_pending is not None:
            return
        self._set_web_controls_busy(True)
        future = self._control_executor.submit(action)
        self._control_pending = future

        def _poll() -> None:
            if getattr(self, "_closed", False) or self._control_pending is not future:
                return
            if not future.done():
                self.root.after(60, _poll)
                return
            self._control_pending = None
            self._set_web_controls_busy(False)
            try:
                outcome = future.result()
                if on_success is not None:
                    on_success(outcome)
                elif outcome:
                    self._append("NOVA", str(outcome))
            except Exception as error:
                if on_error is not None:
                    on_error(error)
                else:
                    self._append("NOVA", str(error), "error")
            self._refresh_controls()

        self.root.after(60, _poll)

    def _auto_start_web_bridge(self) -> None:
        if self._closed or self.web_bridge.is_running:
            return
        self._run_control_task(
            lambda: self.web_bridge.start(lan_mode=self.prefs.lan_mode),
            on_success=lambda msg: self._append("NOVA", msg),
            on_error=lambda err: self._append("NOVA", f"Web App auto-start skipped: {err}", "alert"),
        )

    def _toggle_web_bridge(self) -> None:
        if self.web_bridge.is_running:
            self.prefs.auto_start_web = False
            save_desktop_prefs(self.prefs, self._prefs_path)
            self._run_control_task(self.web_bridge.stop)
        else:
            lan = bool(self.lan_var.get())
            self.prefs.auto_start_web = True
            self.prefs.lan_mode = lan
            save_desktop_prefs(self.prefs, self._prefs_path)
            self._run_control_task(lambda: self.web_bridge.start(lan_mode=lan))

    def _open_web_ui(self) -> None:
        if self.web_bridge.is_running:
            code = fastapi_app.issue_launch_code()
            url = f"{self.web_bridge.base_url}/#pair={code}"
            open_nova_app_window(url)
            self._append("NOVA", f"Opened NOVA Studio ({self.web_bridge.base_url}).")
            return

        lan = bool(self.lan_var.get())
        self.prefs.auto_start_web = True
        self.prefs.lan_mode = lan
        save_desktop_prefs(self.prefs, self._prefs_path)

        def _start_and_open() -> str:
            return self.web_bridge.start(lan_mode=lan)

        def _after_open(msg: str) -> None:
            code = fastapi_app.issue_launch_code()
            open_nova_app_window(f"{self.web_bridge.base_url}/#pair={code}")
            self._append("NOVA", f"{msg} Opened NOVA Studio.")

        self._run_control_task(_start_and_open, on_success=_after_open)

    def _on_lan_toggled(self) -> None:
        requested = bool(self.lan_var.get())
        self.prefs.lan_mode = requested
        save_desktop_prefs(self.prefs, self._prefs_path)
        if not self.web_bridge.is_running:
            self.web_bridge.lan_mode = requested
            self._refresh_controls()
            self._append(
                "NOVA",
                f"Web App mode set to {'LAN + Phone (HTTPS)' if requested else 'Localhost only'}.",
            )
            return

        def _restart() -> str:
            self.web_bridge.stop()
            return self.web_bridge.start(lan_mode=requested)

        def _revert_error(err: Exception) -> None:
            self.prefs.lan_mode = False
            self.web_bridge.lan_mode = False
            self.lan_var.set(False)
            save_desktop_prefs(self.prefs, self._prefs_path)
            self._append("NOVA", f"{err} Falling back to Localhost mode.", "error")
            self._run_control_task(lambda: self.web_bridge.start(lan_mode=False))

        self._run_control_task(_restart, on_error=_revert_error)

    def _copy_remote_token(self) -> None:
        load_local_environment()
        token = os.getenv("NOVA_REMOTE_TOKEN", "").strip()
        if not token:
            self._append("NOVA", "NOVA_REMOTE_TOKEN is not set in .env.", "error")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(token)
        self.root.update_idletasks()
        self._append("NOVA", "Copied NOVA_REMOTE_TOKEN to your clipboard (kept hidden from log).")

    def _start_ollama(self) -> None:
        self._run_control_task(launch_ollama_background)

    def _install_shortcut(self) -> None:
        def _install() -> str:
            paths = install_nova_shortcuts()
            return (
                "Installed desktop & Start Menu shortcuts:\n"
                f"- Desktop: {paths['desktop_shortcut']}\n"
                f"- Start Menu: {paths['start_menu_shortcut']}"
            )

        self._run_control_task(_install)

    def _on_provider_selected(self, _event=None) -> None:
        selected = self.provider_var.get().strip()
        if selected and selected != self.brain.primary_provider:
            self.submit_text(f"/provider {selected}")

    def _apply_model(self) -> None:
        model = self.model_var.get().strip()
        if model and model != self.brain.model:
            self.submit_text(f"/model {model}")

    def _toggle_voice(self) -> None:
        command = "/voice off" if self.session.voice_replies_enabled else "/voice on"
        self.submit_text(command)

    def _toggle_hands_free(self) -> None:
        command = "/handsfree off" if self.session.hands_free_enabled else "/handsfree on"
        self.submit_text(command)

    def _handle_hands_free_command(self, command: str) -> None:
        if self.pending is not None:
            return
        self.submit_text(command, speaker="You (voice)")

    def _handle_hands_free_error(self, message: str) -> None:
        self._append("NOVA", message, "error")
        self._refresh_controls()

    def _toggle_server(self) -> None:
        running = bool(getattr(self.session.api_server, "is_running", False))
        self.submit_text("/server stop" if running else "/server start")

    def _listen_once(self) -> None:
        self.submit_text("/listen")

    def _submit_event(self, _event) -> str:
        self.submit()
        return "break"

    def submit(self) -> None:
        text = self.message.get().strip()
        if not text:
            return
        if self.pending is not None:
            return
        self.message.set("")
        self.submit_text(text)

    def submit_text(self, text: str, speaker: str = "You") -> None:
        """Send a command or message to the background worker thread."""
        text = text.strip()
        if not text or self.pending is not None:
            return
        self._append(speaker, text)
        if text.lower() == "/listen":
            self._append(
                "NOVA",
                f"Listening for up to {self.session.voice.duration} seconds. Speak now.",
            )
        self._set_busy(True)
        self.pending = self.executor.submit(self._run_turn, text)
        self.root.after(80, self._poll_response)

    def _run_turn(self, text: str) -> tuple[CommandResult, str | None]:
        result = self.session.handle_input(text)
        voice_error = self.session.speak_if_enabled(result.reply) if result.speak else None
        return result, voice_error

    def _poll_response(self) -> None:
        if self.pending is None:
            return
        if not self.pending.done():
            self.root.after(80, self._poll_response)
            return
        future = self.pending
        self.pending = None
        should_close = False
        try:
            result, voice_error = future.result()
            if result.transcript is not None:
                self._append("You (voice)", result.transcript)
            self._append("NOVA", result.reply)
            if voice_error:
                self._append("NOVA", voice_error, "error")
            should_close = result.exit_requested
        except Exception as error:
            self._append("NOVA", f"The request failed: {error}", "error")
        self._set_busy(False)
        self._refresh_controls()
        if should_close:
            self.close()
            return
        self.entry.focus_set()

    def _poll_reminders(self) -> None:
        self._reminder_after_id = None
        if getattr(self, "_closed", False) or self._reminder_store is None:
            return
        try:
            alerts = self._reminder_store.claim_due_alerts()
        except Exception:
            alerts = []
        if alerts:
            formatted = format_reminder_alerts(alerts)
            self._append("NOVA", formatted, "alert")
            try:
                self.root.bell()
            except tk.TclError:
                pass
            session = getattr(self, "session", None)
            if session is not None and session.voice_replies_enabled and self.pending is None:
                self.executor.submit(session.speak_if_enabled, formatted)
        self._reminder_after_id = self.root.after(
            self._reminder_interval_ms, self._poll_reminders
        )

    def close(self) -> None:
        self._closed = True
        if self._reminder_after_id is not None:
            try:
                self.root.after_cancel(self._reminder_after_id)
            except tk.TclError:
                pass
            self._reminder_after_id = None
        self.session.shutdown()
        try:
            self.web_bridge.stop()
        except Exception:
            pass
        self.executor.shutdown(wait=False, cancel_futures=True)
        self._control_executor.shutdown(wait=False, cancel_futures=True)
        self._icon_image = None
        for attr in ("subtitle_var", "provider_var", "model_var", "lan_var", "agent_label_var", "message"):
            setattr(self, attr, None)
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    prefs = load_desktop_prefs()
    NovaDesktopApp(auto_start_web=prefs.auto_start_web).run()


if __name__ == "__main__":
    main()
