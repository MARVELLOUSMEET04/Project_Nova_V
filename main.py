import threading

from app.brain.brain import Brain
from app.memory.conversation_store import ConversationStore
from app.memory.long_term import LongTermMemory
from app.notes.reminder_watcher import (
    ReminderWatcher,
    format_reminder_alerts,
    resolve_reminder_store,
)
from app.speech.voice_manager import VoiceManager
from app.utils.runtime_commands import RuntimeSession

APP_VERSION = "0.2"


def banner():
    print("=" * 50)
    print("🚀 NOVA AI Assistant")
    print(f"Version {APP_VERSION}")
    print("=" * 50)


def main():
    banner()

    brain = Brain(
        memory_store=LongTermMemory(),
        conversation_store=ConversationStore(),
    )
    voice = VoiceManager()
    session = RuntimeSession(brain=brain, voice=voice)
    output_lock = threading.Lock()
    waiting_for_input = False

    def handle_reminder_alerts(alerts: list[dict[str, object]]) -> None:
        message = format_reminder_alerts(alerts)
        if not message:
            return
        with output_lock:
            prefix = "\n" if waiting_for_input else ""
            print(f"{prefix}NOVA > {message}", flush=True)
            voice_error = session.speak_if_enabled(message)
            if voice_error:
                print(f"NOVA > {voice_error}", flush=True)
            if waiting_for_input:
                print("\nYou > ", end="", flush=True)

    def handle_hands_free_command(spoken: str) -> None:
        with output_lock:
            prefix = "\n" if waiting_for_input else ""
            print(f"{prefix}You (hands-free) > {spoken}", flush=True)
        result = session.handle_input(spoken)
        with output_lock:
            print(f"\nNOVA > {result.reply}", flush=True)
            if result.speak:
                voice_error = session.speak_if_enabled(result.reply)
                if voice_error:
                    print(f"NOVA > {voice_error}", flush=True)
            if waiting_for_input:
                print("\nYou > ", end="", flush=True)

    def handle_hands_free_error(message: str) -> None:
        with output_lock:
            prefix = "\n" if waiting_for_input else ""
            print(f"{prefix}NOVA > {message}", flush=True)
            if waiting_for_input:
                print("\nYou > ", end="", flush=True)

    def handle_hands_free_wake() -> None:
        with output_lock:
            prefix = "\n" if waiting_for_input else ""
            print(f"{prefix}NOVA > Listening...", flush=True)

    session.configure_hands_free(
        on_command=handle_hands_free_command,
        on_error=handle_hands_free_error,
        on_wake=handle_hands_free_wake,
    )

    reminder_store = resolve_reminder_store(brain)
    reminder_watcher = (
        ReminderWatcher(reminder_store, handle_reminder_alerts)
        if reminder_store is not None
        else None
    )
    if reminder_watcher is not None:
        reminder_watcher.start()

    try:
        while True:
            waiting_for_input = True
            try:
                user = input("\nYou > ")
            except EOFError:
                print("\nNOVA > Goodbye!")
                break
            finally:
                waiting_for_input = False

            if user.strip().lower() == "/listen":
                print(f"NOVA > Listening for up to {voice.duration} seconds. Speak now.")

            result = session.handle_input(user)

            with output_lock:
                if result.transcript is not None:
                    print(f"You (voice) > {result.transcript}")
                if user.strip().lower() == "/status":
                    print(result.reply)
                else:
                    print(f"\nNOVA > {result.reply}")
                if result.speak:
                    voice_error = session.speak_if_enabled(result.reply)
                    if voice_error:
                        print(f"NOVA > {voice_error}")

            if result.exit_requested:
                break
    finally:
        if reminder_watcher is not None:
            reminder_watcher.stop()
        session.shutdown()


if __name__ == "__main__":
    main()
