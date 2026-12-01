"""Read-only runtime diagnostics that never print credential values."""

import importlib.util
import json
import os
from urllib.error import URLError
from urllib.request import urlopen


def build_status_report(
    brain,
    voice,
    voice_replies_enabled: bool,
    api_server,
    hands_free_enabled: bool = False,
) -> str:
    """Summarize configured providers and local features without exposing secrets."""
    fallback = brain.fallback_provider or "none"
    host = os.getenv("NOVA_REMOTE_HOST", "127.0.0.1")
    port = os.getenv("NOVA_REMOTE_PORT", "8765")
    tls_configured = _phone_tls_status()
    scheme = "https" if os.getenv("NOVA_REMOTE_TLS_CERT") and os.getenv("NOVA_REMOTE_TLS_KEY") else "http"
    lines = [
        "NOVA status",
        f"Primary AI: {brain.primary_provider} (model {brain.model})",
        f"Fallback AI: {fallback}",
        f"Gemini key: {'configured (validity not checked)' if _gemini_key_configured() else 'missing'}",
        f"Grounded web search: {'enabled (Gemini API billing may apply)' if _web_search_enabled() else 'disabled'}",
        f"Ollama: {_ollama_status(brain.model)}",
        f"Skills: {', '.join(sorted(brain.skill_manager.list_skills()))}",
        f"Voice input: {_voice_input_status(voice)}",
        f"Hands-free wake listener: {'on' if hands_free_enabled else 'off'}",
        f"Spoken replies: {'on' if voice_replies_enabled else 'off'}; "
        f"speech engine {_package_status('pyttsx3')}",
        f"Phone access: {tls_configured}; configured endpoint {scheme}://{host}:{port}",
        f"Phone companion API: {'running' if getattr(api_server, 'is_running', False) else 'stopped'}",
    ]
    return "\n".join(lines)


def _voice_input_status(voice) -> str:
    if getattr(voice, "engine", "vosk") == "whisper":
        missing = [
            name
            for name in ("faster_whisper", "numpy", "sounddevice")
            if not _package_available(name)
        ]
        if missing:
            return f"Whisper packages missing ({', '.join(missing)})"
        return f"Whisper {voice.whisper_model_name} (local CPU int8)"

    missing = [name for name in ("vosk", "sounddevice") if not _package_available(name)]
    if missing:
        return f"packages missing ({', '.join(missing)})"
    if not voice.model_path.is_dir():
        return "packages ready; model missing"
    return "ready (microphone permission/device not checked)"


def _package_status(name: str) -> str:
    return "available" if _package_available(name) else "not installed"


def _package_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _gemini_key_configured() -> bool:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    return bool(key) and not key.lower().startswith("replace_with_")


def _web_search_enabled() -> bool:
    return os.getenv("NOVA_WEB_SEARCH_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }


def _phone_tls_status() -> str:
    cert_path = os.getenv("NOVA_REMOTE_TLS_CERT", "").strip()
    key_path = os.getenv("NOVA_REMOTE_TLS_KEY", "").strip()
    if not cert_path or not key_path:
        return "TLS certificate not configured"
    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        return "TLS certificate and key present"
    return "TLS configured but certificate file missing"


def _ollama_status(model_name: str) -> str:
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").strip()
    if not host:
        host = "http://127.0.0.1:11434"
    if "://" not in host:
        host = "http://" + host
    try:
        with urlopen(host.rstrip("/") + "/api/tags", timeout=1.0) as response:
            payload = json.load(response)
        installed = {
            entry.get("name", "")
            for entry in payload.get("models", [])
            if isinstance(entry, dict)
        }
    except (OSError, URLError, ValueError, json.JSONDecodeError):
        return "unavailable"
    if model_name in installed:
        return "available; configured model installed"
    return "available; configured model not found"
