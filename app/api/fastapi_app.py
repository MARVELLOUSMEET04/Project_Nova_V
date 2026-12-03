"""Optional authenticated ASGI bridge for the React/Vite client.

The existing stdlib companion API remains available through ``/server start``.
This module is only imported when launching the separate FastAPI development API.
"""

import base64
import binascii
from datetime import datetime
import hmac
import ipaddress
import json
import mimetypes
import os
import secrets
import threading
import time
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
import tempfile

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.id_token import verify_firebase_token

from app.api.file_share import FileShareManager
from app.brain.brain import Brain
from app.brain.prompts import SYSTEM_PROMPT
from app.memory.long_term import LongTermMemory
from app.memory.memory_skill import MemorySkill
from app.notes.note_store import NoteStore
from app.notes.notes_skill import NotesSkill
from app.skills.file_share_skill import FileShareSkill
from app.skills.vision_skill import ALLOWED_IMAGE_EXTENSIONS, MAX_IMAGE_BYTES
from app.speech.voice_manager import DEFAULT_NEURAL_VOICE, VoiceManager, VoiceUnavailableError
from app.utils.config import load_local_environment
from app.utils.paths import get_asset_path
from app.utils.windows_app import (
    DesktopPrefs,
    is_ollama_running,
    is_windows_startup_enabled,
    launch_ollama_background,
    load_desktop_prefs,
    save_desktop_prefs,
    set_windows_startup,
)


load_local_environment()
_token = os.getenv("NOVA_REMOTE_TOKEN", "")
_firebase_project_id = os.getenv("FIREBASE_PROJECT_ID", "").strip()
_allowed_emails = {
    address.strip().lower()
    for address in os.getenv("FIREBASE_ALLOWED_EMAILS", "").replace(";", ",").split(",")
    if address.strip()
}
_public_presentation = os.getenv("NOVA_PRESENTATION_PUBLIC", "").strip().lower() in {
    "1", "true", "yes"
}
_brain_lock = threading.Lock()
_user_sessions: OrderedDict[tuple[str, str], Brain] = OrderedDict()
_google_auth_request = GoogleAuthRequest()
_pair_lock = threading.Lock()
_pair_codes: dict[str, float] = {}
_phone_pair_codes: dict[str, float] = {}
_alerts_lock = threading.Lock()
_pending_ui_alerts: list[str] = []
_desktop_hooks: dict[str, object] = {}


class _DisabledPresentationSkill:
    def execute(self, *args, **kwargs):
        return "That local NOVA feature is disabled in this shared presentation demo."


def _presentation_mode_enabled() -> bool:
    return os.getenv("NOVA_PRESENTATION_MODE", "").strip().lower() in {"1", "true", "yes"}


def _new_brain() -> Brain:
    brain = Brain()
    if _presentation_mode_enabled():
        for skill_name in (
            "memory",
            "notes",
            "reminders",
            "computer",
            "file_search",
            "system_info",
            "clipboard",
            "knowledge",
            "file_share",
            "projects",
            "file_editor",
            "system_control",
            "vision",
            "coding",
            "email",
            "calendar",
            "briefing",
        ):
            brain.skill_manager.register_skill(skill_name, _DisabledPresentationSkill())
        brain._sessions_disabled = True
    return brain


_brain = _new_brain()


def set_shared_brain(brain: Brain) -> None:
    """Allow the desktop app to share its live Brain with the local Web bridge."""
    global _brain, _token
    _brain = brain
    env_token = os.getenv("NOVA_REMOTE_TOKEN", "").strip()
    if env_token:
        _token = env_token


def set_desktop_hooks(hooks: dict[str, object] | None) -> None:
    """Register live tray/desktop runtime callbacks for the Desktop Studio controls."""
    global _desktop_hooks
    _desktop_hooks = dict(hooks or {})


def issue_launch_code(ttl_seconds: float = 45.0) -> str:
    """Mint a single-use loopback pairing code so the local app window avoids token copy/paste."""
    now = time.monotonic()
    code = secrets.token_urlsafe(32)
    with _pair_lock:
        expired = [k for k, exp in _pair_codes.items() if exp <= now]
        for k in expired:
            _pair_codes.pop(k, None)
        while len(_pair_codes) >= 16:
            oldest = next(iter(_pair_codes))
            _pair_codes.pop(oldest, None)
        _pair_codes[code] = now + max(5.0, float(ttl_seconds))
    return code


def issue_phone_pair_code(ttl_seconds: float = 120.0) -> str:
    """Mint a short-lived single-use LAN HTTPS QR pairing code for the user's phone."""
    now = time.monotonic()
    code = secrets.token_urlsafe(32)
    with _pair_lock:
        expired = [k for k, exp in _phone_pair_codes.items() if exp <= now]
        for k in expired:
            _phone_pair_codes.pop(k, None)
        while len(_phone_pair_codes) >= 8:
            oldest = next(iter(_phone_pair_codes))
            _phone_pair_codes.pop(oldest, None)
        _phone_pair_codes[code] = now + max(15.0, min(float(ttl_seconds), 300.0))
    return code


def build_qr_rows(url: str) -> list[str]:
    """Generate a dependency-free SVG-friendly boolean string grid for the given URL."""
    import qrcode

    qr = qrcode.QRCode(border=2, box_size=1)
    qr.add_data(url)
    qr.make(fit=True)
    return ["".join("1" if cell else "0" for cell in row) for row in qr.get_matrix()]


def push_ui_alert(message: str) -> None:
    """Queue a due-reminder or system notification for the active Web/App UI."""
    cleaned = message.strip()
    if not cleaned:
        return
    with _alerts_lock:
        _pending_ui_alerts.append(cleaned)
        if len(_pending_ui_alerts) > 20:
            del _pending_ui_alerts[:-20]


def pop_ui_alerts() -> list[str]:
    with _alerts_lock:
        alerts = list(_pending_ui_alerts)
        _pending_ui_alerts.clear()
        return alerts


app = FastAPI(
    title="NOVA API",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
_allowed_origins = [
    origin.strip()
    for origin in os.getenv("NOVA_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if origin.strip()
]
if _firebase_project_id:
    _allowed_origins.extend([
        f"https://{_firebase_project_id}.web.app",
        f"https://{_firebase_project_id}.firebaseapp.com",
    ])

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys(_allowed_origins)),
    allow_origin_regex=(
        r"^https?://(?:localhost|127\.0\.0\.1|10(?:\.\d{1,3}){3}|"
        r"172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|"
        r"192\.168(?:\.\d{1,3}){2})(?::\d+)?$"
    ),
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Filename"],
    expose_headers=["Content-Disposition"],
)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str = Field(default="default", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class ControlRequest(BaseModel):
    action: str = Field(min_length=1, max_length=32)
    value: str = Field(default="", max_length=128)
    session_id: str = Field(default="default", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class FileUploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1, max_length=14_000_000)


class VisionRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1, max_length=14_000_000)
    prompt: str = Field(default="Describe what is in this image.", max_length=1000)
    session_id: str = Field(default="default", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    prefer_local: bool | None = None


class PairRequest(BaseModel):
    code: str = Field(min_length=16, max_length=128)


class DesktopSettingsRequest(BaseModel):
    auto_start_windows: bool | None = None
    auto_start_ollama: bool | None = None
    auto_start_hands_free: bool | None = None
    auto_start_web: bool | None = None
    lan_mode: bool | None = None
    auto_morning_briefing: bool | None = None
    briefing_hour: int | None = None


class WebReadRequest(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    mode: str = Field(default="read", max_length=16)
    session_id: str = Field(default="default", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class VoiceTtsRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice: str = Field(default=DEFAULT_NEURAL_VOICE, max_length=64)


class DesktopMicRequest(BaseModel):
    device_id: int | None = None


class VoiceListenRequest(BaseModel):
    max_seconds: int = Field(default=8, ge=2, le=20)
    silence_seconds: float = Field(default=1.1, ge=0.4, le=3.0)


_tts_voice_manager: VoiceManager | None = None


def _get_tts_voice_manager() -> VoiceManager:
    global _tts_voice_manager
    if _tts_voice_manager is None:
        _tts_voice_manager = VoiceManager()
    return _tts_voice_manager


def _authorize(authorization: str | None) -> str:
    if _firebase_project_id:
        if not _public_presentation and not _allowed_emails:
            raise HTTPException(status_code=503, detail="No presentation users are configured.")
        prefix = "Bearer "
        if not authorization or not authorization.startswith(prefix):
            raise HTTPException(status_code=401, detail="sign in required")
        try:
            claims = verify_firebase_token(
                authorization[len(prefix):],
                _google_auth_request,
                audience=_firebase_project_id,
            )
        except Exception:
            raise HTTPException(status_code=401, detail="Firebase sign-in expired; sign in again.") from None
        email = str(claims.get("email", "")).strip().lower()
        user_id = str(claims.get("uid", "")).strip()
        firebase_claims = claims.get("firebase") or {}
        anonymous_user = firebase_claims.get("sign_in_provider") == "anonymous"
        if not user_id:
            raise HTTPException(status_code=403, detail="A valid Firebase session is required.")
        if _public_presentation and anonymous_user:
            return user_id
        if claims.get("email_verified") is not True:
            raise HTTPException(status_code=403, detail="Use a verified account or enable public guest access.")
        if not _public_presentation and email not in _allowed_emails:
            raise HTTPException(status_code=403, detail="This account is not invited to this NOVA demo.")
        return user_id

    if len(_token) < 32:
        raise HTTPException(status_code=503, detail="Set NOVA_REMOTE_TOKEN to a random 32+ character value.")
    prefix = "Bearer "
    if not authorization or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="unauthorized")
    if not hmac.compare_digest(authorization[len(prefix):], _token):
        raise HTTPException(status_code=401, detail="unauthorized")
    return "local"


def _brain_for_session(user_id: str, session_id: str) -> Brain:
    if not _firebase_project_id:
        return _brain
    key = (user_id, session_id)
    with _brain_lock:
        if key in _user_sessions:
            _user_sessions.move_to_end(key)
            return _user_sessions[key]
        user_hash = sha256(user_id.encode("utf-8")).hexdigest()
        user_dir = Path(tempfile.gettempdir()) / "nova-presentation" / user_hash
        brain = _new_brain()
        brain.skill_manager.register_skill(
            "memory", MemorySkill(LongTermMemory(user_dir / "memories.sqlite3"))
        )
        brain.skill_manager.register_skill(
            "notes", NotesSkill(NoteStore(user_dir / "notes.sqlite3"))
        )
        _user_sessions[key] = brain
        while len(_user_sessions) > 100:
            _user_sessions.popitem(last=False)
        return brain


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return address.lower() == "localhost"


def _is_private_or_loopback(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return address.lower() == "localhost"


def _require_secure_transport(request: Request) -> None:
    client = request.client.host if request.client else "127.0.0.1"
    forwarded_scheme = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip()
    cloud_run_https = bool(os.getenv("K_SERVICE")) and forwarded_scheme == "https"
    if not _is_loopback(client) and request.url.scheme != "https" and not cloud_run_https:
        raise HTTPException(
            status_code=426,
            detail="Remote NOVA API connections require HTTPS.",
        )


def _resolve_share_manager(brain: Brain) -> FileShareManager:
    skill = brain.skill_manager.get_skill("file_share")
    if isinstance(skill, FileShareSkill):
        return skill._get_manager()
    return FileShareManager()


def _session_summary(brain: Brain) -> dict:
    active_model = (
        brain.gemini_provider.model
        if brain.primary_provider == "gemini"
        else brain.model
    )
    executor = getattr(brain, "executor", None)
    plan = getattr(executor, "active_plan", None)
    pending_plan = None
    if plan is not None and not plan.is_finished():
        pending_plan = {
            "goal": plan.goal,
            "remaining": sum(1 for step in plan.steps if step.status == "pending"),
            "total": len(plan.steps),
        }
    presentation = _presentation_mode_enabled()
    shared_files = [] if presentation else _resolve_share_manager(brain).list_shares()
    return {
        "primary_provider": brain.primary_provider,
        "fallback_provider": brain.fallback_provider or "none",
        "model": active_model,
        "ollama_model": brain.model,
        "gemini_model": brain.gemini_provider.model,
        "skills": sorted(brain.skill_manager.list_skills()),
        "presentation_mode": presentation,
        "pending_plan": pending_plan,
        "shared_files": shared_files,
    }


@app.get("/shares")
def list_shared_files(
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="File sharing is disabled in presentation mode.")
    brain = _brain_for_session(user_id, session_id)
    return {"shares": _resolve_share_manager(brain).list_shares()}


@app.get("/shares/{share_id}/download")
def download_shared_file(
    share_id: str,
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="File sharing is disabled in presentation mode.")
    brain = _brain_for_session(user_id, session_id)
    record = _resolve_share_manager(brain).get_share(share_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Shared file not found or expired.")
    return FileResponse(
        path=record["file_path"],
        media_type=str(record["mime_type"]),
        filename=str(record["filename"]),
    )


@app.delete("/shares/{share_id}")
def delete_shared_file(
    share_id: str,
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="File sharing is disabled in presentation mode.")
    brain = _brain_for_session(user_id, session_id)
    removed = _resolve_share_manager(brain).remove_share(share_id)
    return {"removed": removed}


@app.post("/files/upload")
def upload_file_to_laptop(
    body: FileUploadRequest,
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="File upload is disabled in presentation mode.")
    try:
        content = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Invalid base64 file payload.") from None
    brain = _brain_for_session(user_id, session_id)
    try:
        saved = _resolve_share_manager(brain).save_upload(body.filename, content)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    return saved


def _validate_vision_payload(body: VisionRequest) -> tuple[bytes, str, str]:
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Vision analysis is disabled in presentation mode.")
    ext = Path(body.filename).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Only .png, .jpg, .jpeg, .webp, and .gif images are supported.",
        )
    try:
        image_bytes = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Invalid base64 image payload.") from None
    if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="Image size must be between 1 byte and 10 MB.")
    mime_type = mimetypes.guess_type(body.filename)[0] or "image/png"
    prompt = body.prompt.strip() or "Describe what is in this image."
    return image_bytes, mime_type, prompt


@app.post("/vision")
def vision_query(
    body: VisionRequest,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    image_bytes, mime_type, prompt = _validate_vision_payload(body)

    brain = _brain_for_session(user_id, body.session_id)
    use_local = body.prefer_local if body.prefer_local is not None else (brain.primary_provider != "gemini")
    skill_args = (
        (image_bytes, mime_type, prompt)
        if use_local
        else (image_bytes, mime_type, prompt, False)
    )
    stop_before = brain._stop_seq if isinstance(getattr(brain, "_stop_seq", None), int) else None
    with brain._think_lock:
        try:
            reply = brain.skill_manager.execute_skill(
                "vision", "analyze_bytes", skill_args
            )
        except Exception:
            raise HTTPException(status_code=502, detail="NOVA could not analyze that image.") from None
        brain._record_turn({"role": "user", "content": f"[Image: {body.filename}] {prompt}"}, reply)
        stopped = stop_before is not None and getattr(brain, "_stop_seq", None) != stop_before
        if not stopped:
            _auto_save_history(brain, body.session_id)
    active_model = (
        brain.gemini_provider.model
        if (brain.primary_provider == "gemini" or not use_local)
        else brain.model
    )
    return {"reply": reply, "model": active_model}


@app.post("/vision/stream")
def vision_stream(
    body: VisionRequest,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    image_bytes, mime_type, prompt = _validate_vision_payload(body)

    brain = _brain_for_session(user_id, body.session_id)
    use_local = body.prefer_local if body.prefer_local is not None else (brain.primary_provider != "gemini")
    active_model = (
        brain.gemini_provider.model
        if (brain.primary_provider == "gemini" or not use_local)
        else brain.model
    )

    def _event_lines():
        stop_before = brain._stop_seq if isinstance(getattr(brain, "_stop_seq", None), int) else None
        cancel_event = threading.Event()
        with brain._think_lock:
            with brain._stop_lock:
                brain._active_cancel_event = cancel_event
            final_reply = ""
            stopped = False
            try:
                vision_skill = brain.skill_manager.get_skill("vision")
                stream_fn = getattr(vision_skill, "analyze_bytes_stream", None)
                if callable(stream_fn):
                    for chunk in stream_fn(
                        image_bytes,
                        mime_type,
                        prompt,
                        prefer_local=use_local,
                        cancel_event=cancel_event,
                    ):
                        if chunk.get("type") == "done":
                            final_reply = str(chunk.get("reply") or "")
                            stopped = bool(chunk.get("stopped")) or cancel_event.is_set() or (
                                stop_before is not None and getattr(brain, "_stop_seq", None) != stop_before
                            )
                            payload = dict(chunk)
                            payload.setdefault("model", active_model)
                            payload["stopped"] = stopped
                            yield json.dumps(payload, ensure_ascii=False) + "\n"
                        else:
                            yield json.dumps(chunk, ensure_ascii=False) + "\n"
                else:
                    args = (
                        (image_bytes, mime_type, prompt)
                        if use_local
                        else (image_bytes, mime_type, prompt, False)
                    )
                    final_reply = str(brain.skill_manager.execute_skill("vision", "analyze_bytes", args))
                    stopped = cancel_event.is_set() or (
                        stop_before is not None and getattr(brain, "_stop_seq", None) != stop_before
                    )
                    yield json.dumps({"type": "token", "text": final_reply}, ensure_ascii=False) + "\n"
                    yield json.dumps(
                        {"type": "done", "reply": final_reply, "stopped": stopped, "model": active_model},
                        ensure_ascii=False,
                    ) + "\n"
                if not stopped and final_reply:
                    brain._record_turn({"role": "user", "content": f"[Image: {body.filename}] {prompt}"}, final_reply)
                    _auto_save_history(brain, body.session_id)
            except Exception:
                yield json.dumps(
                    {
                        "type": "done",
                        "reply": "NOVA could not analyze that image.",
                        "stopped": False,
                        "model": active_model,
                    },
                    ensure_ascii=False,
                ) + "\n"
            finally:
                with brain._stop_lock:
                    if brain._active_cancel_event is cancel_event:
                        brain._active_cancel_event = None

    return StreamingResponse(_event_lines(), media_type="application/x-ndjson")


@app.get("/health")
def health(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    return {"status": "ok", "service": "NOVA"}


@app.get("/auth-mode")
def auth_mode(request: Request):
    _require_secure_transport(request)
    return {"auth_mode": "firebase" if _firebase_project_id else "token"}


@app.post("/auth/pair")
def pair_local_session(body: PairRequest, request: Request):
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_loopback(client):
        raise HTTPException(status_code=403, detail="Pairing is restricted to localhost.")
    if _firebase_project_id or _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Local pairing is disabled.")
    global _token
    if not _token:
        _token = os.getenv("NOVA_REMOTE_TOKEN", "").strip()
    if len(_token) < 32:
        raise HTTPException(status_code=503, detail="Set NOVA_REMOTE_TOKEN to a 32+ character value.")
    candidate = body.code.strip()
    with _pair_lock:
        expires_at = _pair_codes.pop(candidate, None)
    if expires_at is None or time.monotonic() > expires_at:
        raise HTTPException(status_code=401, detail="Invalid or expired pairing code.")
    return {"token": _token, "remember": True}


@app.post("/auth/phone-pair")
def pair_phone_session(body: PairRequest, request: Request):
    _require_secure_transport(request)
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_private_or_loopback(client):
        raise HTTPException(status_code=403, detail="Phone QR pairing is allowed only on your private network.")
    if _firebase_project_id or _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Phone pairing is disabled.")
    global _token
    if not _token:
        _token = os.getenv("NOVA_REMOTE_TOKEN", "").strip()
    if len(_token) < 32:
        raise HTTPException(status_code=503, detail="Set NOVA_REMOTE_TOKEN to a 32+ character value.")
    candidate = body.code.strip()
    with _pair_lock:
        expires_at = _phone_pair_codes.pop(candidate, None)
    if expires_at is None or time.monotonic() > expires_at:
        raise HTTPException(status_code=401, detail="QR pairing code expired or already used. Refresh QR on your PC.")
    return {"token": _token, "remember": True}


def _default_desktop_status() -> dict:
    from app.api.web_bridge_server import detect_tailscale_info

    prefs = load_desktop_prefs()
    return {
        "desktop_runtime": False,
        "ollama_running": is_ollama_running(),
        "web_running": True,
        "lan_mode": prefs.lan_mode,
        "lan_url": None,
        "tailscale_url": None,
        "tailscale": detect_tailscale_info(),
        "hands_free_running": False,
        "auto_start_windows": is_windows_startup_enabled(),
        "auto_start_ollama": prefs.auto_start_ollama,
        "auto_start_hands_free": prefs.auto_start_hands_free,
        "auto_start_web": prefs.auto_start_web,
        "auto_morning_briefing": prefs.auto_morning_briefing,
        "briefing_hour": prefs.briefing_hour,
        "last_status": "",
    }


def _default_desktop_health() -> dict:
    from app.api.web_bridge_server import detect_tailscale_info

    return {
        "status": "ok" if (is_ollama_running() or bool(os.getenv("GEMINI_API_KEY", "").strip())) else "degraded",
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "ollama_running": is_ollama_running(),
        "ollama_models": [],
        "active_model": os.getenv("OLLAMA_MODEL", "qwen2.5:3b"),
        "vision_model": os.getenv("OLLAMA_VISION_MODEL", "qwen2.5vl"),
        "vision_model_ready": False,
        "web_running": True,
        "lan_running": False,
        "base_url": None,
        "lan_url": None,
        "tailscale_url": None,
        "tailscale": detect_tailscale_info(),
        "hands_free_running": False,
        "auto_recoveries": 0,
        "last_recovery_at": None,
    }


@app.get("/desktop/status")
def desktop_status(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Desktop controls are disabled in presentation mode.")
    getter = _desktop_hooks.get("get_status")
    status = getter() if callable(getter) else _default_desktop_status()
    status["alerts"] = pop_ui_alerts()
    return status


@app.get("/desktop/health")
def desktop_health(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Desktop controls are disabled in presentation mode.")
    getter = _desktop_hooks.get("get_health")
    return getter() if callable(getter) else _default_desktop_health()


@app.post("/desktop/health/recover")
def desktop_recover(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Desktop controls are disabled in presentation mode.")
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_loopback(client):
        raise HTTPException(status_code=403, detail="Runtime recovery can only be triggered from the host PC.")
    recover = _desktop_hooks.get("recover")
    if callable(recover):
        return recover()
    msg = launch_ollama_background() if not is_ollama_running() else "Ollama is already running."
    health_data = _default_desktop_health()
    health_data["actions"] = [msg]
    return health_data


@app.post("/desktop/settings")
def update_desktop_settings(
    body: DesktopSettingsRequest,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Desktop controls are disabled in presentation mode.")
    patch = body.model_dump(exclude_none=True)
    updater = _desktop_hooks.get("update_settings")
    try:
        if callable(updater):
            status = updater(patch)
        else:
            prefs = load_desktop_prefs()
            updated = DesktopPrefs(
                auto_start_web=patch.get("auto_start_web", prefs.auto_start_web),
                lan_mode=patch.get("lan_mode", prefs.lan_mode),
                auto_start_windows=patch.get("auto_start_windows", prefs.auto_start_windows),
                auto_start_ollama=patch.get("auto_start_ollama", prefs.auto_start_ollama),
                auto_start_hands_free=patch.get("auto_start_hands_free", prefs.auto_start_hands_free),
                remember_local_token=prefs.remember_local_token,
                auto_morning_briefing=patch.get("auto_morning_briefing", prefs.auto_morning_briefing),
                briefing_hour=(
                    max(0, min(23, int(patch["briefing_hour"])))
                    if "briefing_hour" in patch and patch["briefing_hour"] is not None
                    else prefs.briefing_hour
                ),
                last_briefing_date=prefs.last_briefing_date,
                audio_input_device=prefs.audio_input_device,
            )
            save_desktop_prefs(updated)
            if "auto_start_windows" in patch:
                set_windows_startup(bool(patch["auto_start_windows"]))
            status = _default_desktop_status()
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    status["alerts"] = pop_ui_alerts()
    return status


@app.post("/desktop/ollama/start")
def desktop_start_ollama(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Desktop controls are disabled in presentation mode.")
    starter = _desktop_hooks.get("start_ollama")
    message = starter() if callable(starter) else launch_ollama_background()
    getter = _desktop_hooks.get("get_status")
    status = getter() if callable(getter) else _default_desktop_status()
    status["message"] = message
    status["alerts"] = pop_ui_alerts()
    return status


@app.post("/desktop/phone-connect")
def desktop_phone_connect(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Phone Connect is disabled in presentation mode.")
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_loopback(client):
        raise HTTPException(status_code=403, detail="Phone QR codes can only be generated from the host PC.")

    from urllib.parse import urlparse
    from app.api.web_bridge_server import detect_lan_ip, detect_tailscale_info

    connector = _desktop_hooks.get("enable_phone_connect")
    if callable(connector):
        lan_url = str(connector() or "").strip()
    else:
        lan_port = int(os.getenv("NOVA_LAN_PORT", "8443") or "8443")
        lan_url = f"https://{detect_lan_ip()}:{lan_port}"

    if not lan_url:
        raise HTTPException(status_code=503, detail="Could not start LAN HTTPS listener for Phone Connect.")

    ttl = 120
    code = issue_phone_pair_code(ttl_seconds=ttl)
    pair_url = f"{lan_url}/#phone_pair={code}"

    ts_info = detect_tailscale_info()
    parsed_lan = urlparse(lan_url)
    lan_port = parsed_lan.port or int(os.getenv("NOVA_LAN_PORT", "8443") or "8443")
    ts_url = f"https://{ts_info['ip']}:{lan_port}" if (ts_info.get("running") and ts_info.get("ip")) else None
    ts_pair_url = f"{ts_url}/#phone_pair={code}" if ts_url else None
    ts_qr_rows = build_qr_rows(ts_pair_url) if ts_pair_url else None

    return {
        "lan_url": lan_url,
        "pair_url": pair_url,
        "expires_in": ttl,
        "qr_rows": build_qr_rows(pair_url),
        "tailscale": ts_info,
        "tailscale_url": ts_url,
        "tailscale_pair_url": ts_pair_url,
        "tailscale_qr_rows": ts_qr_rows,
    }


def _default_integrations_status() -> dict:
    from app.skills.google_workspace import GoogleWorkspaceAuth

    prefs = load_desktop_prefs()
    email_skill = _brain.skill_manager.get_skill("email")
    auth = getattr(email_skill, "auth", None) or GoogleWorkspaceAuth()
    status = auth.status()
    status["auto_morning_briefing"] = bool(prefs.auto_morning_briefing)
    status["briefing_hour"] = int(prefs.briefing_hour)
    status["last_briefing_date"] = str(prefs.last_briefing_date or "")
    return status


@app.get("/desktop/briefing")
def desktop_briefing(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Personal briefing is disabled in presentation mode.")
    getter = _desktop_hooks.get("get_briefing")
    if callable(getter):
        briefing_text = str(getter() or "")
    else:
        briefing_text = str(_brain.skill_manager.execute_skill("briefing", "daily", None))
    return {"briefing": briefing_text, "alerts": pop_ui_alerts()}


@app.get("/desktop/integrations")
def desktop_integrations(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Workspace integrations are disabled in presentation mode.")
    getter = _desktop_hooks.get("get_integrations")
    return getter() if callable(getter) else _default_integrations_status()


@app.post("/desktop/integrations/google-connect")
def desktop_connect_google(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Google authentication is disabled in presentation mode.")
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_loopback(client):
        raise HTTPException(status_code=403, detail="Google sign-in must be completed from the host PC.")
    connector = _desktop_hooks.get("connect_google")
    try:
        if callable(connector):
            return connector()
        email_skill = _brain.skill_manager.get_skill("email")
        auth = getattr(email_skill, "auth", None)
        if auth is None:
            raise ValueError("Google Workspace skill is not initialized.")
        auth.connect_interactive()
        return _default_integrations_status()
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


@app.get("/desktop/mics")
def desktop_list_mics(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Microphone controls are disabled in presentation mode.")
    getter = _desktop_hooks.get("list_mics")
    if callable(getter):
        return getter()
    vm = _get_tts_voice_manager()
    try:
        cleaner = getattr(vm, "list_clean_input_devices", None)
        if callable(cleaner):
            devices = [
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
        else:
            devices = [
                {"id": idx, "name": name}
                for idx, name in vm.list_input_devices()
                if not any(s in name.lower() for s in ("sound mapper", "primary sound capture"))
            ]
    except VoiceUnavailableError:
        devices = []
    return {
        "devices": devices,
        "selected_device": load_desktop_prefs().audio_input_device,
        "live_level": 0,
        "last_heard": "",
        "hands_free_running": False,
        "orb_awake": False,
    }


@app.post("/desktop/mics")
def desktop_set_mic(
    body: DesktopMicRequest,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Microphone controls are disabled in presentation mode.")
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_loopback(client):
        raise HTTPException(status_code=403, detail="Microphone selection can only be changed from the host PC.")
    setter = _desktop_hooks.get("set_mic")
    try:
        if callable(setter):
            return setter(body.device_id)
        vm = _get_tts_voice_manager()
        vm.select_input_device(body.device_id)
        prefs = load_desktop_prefs()
        prefs.audio_input_device = vm.input_device
        save_desktop_prefs(prefs)
        return {
            "devices": [{"id": idx, "name": name} for idx, name in vm.list_input_devices()],
            "selected_device": vm.input_device,
            "live_level": 0,
            "last_heard": "",
            "hands_free_running": False,
            "orb_awake": False,
        }
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


@app.post("/desktop/orb/wake")
def desktop_wake_orb(request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Desktop voice wake is disabled in presentation mode.")
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_loopback(client):
        raise HTTPException(status_code=403, detail="Desktop Orb wake must be triggered from the host PC.")
    waker = _desktop_hooks.get("wake_orb")
    if callable(waker):
        return waker()
    return {"awake": False, "hands_free_running": False}


def _auto_save_history(brain: Brain, session_id: str) -> None:
    """Persist chat turns automatically into SQLite so older chats are always resumable."""
    if _presentation_mode_enabled() or getattr(brain, "_sessions_disabled", True) is not False:
        return
    messages = getattr(brain, "messages", None)
    store_fn = getattr(brain, "_get_conversation_store", None)
    if not isinstance(messages, list) or not callable(store_fn):
        return
    try:
        store_fn().upsert_thread(session_id, messages)
    except Exception:
        pass


@app.get("/history")
def list_history(
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        return {"sessions": []}
    brain = _brain_for_session(user_id, session_id)
    if getattr(brain, "_sessions_disabled", True) is not False or not hasattr(brain, "_get_conversation_store"):
        return {"sessions": []}
    return {"sessions": brain._get_conversation_store().list()}


@app.post("/history/{target}/load")
def load_history_session(
    target: str,
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Saved history is disabled in presentation mode.")
    brain = _brain_for_session(user_id, session_id)
    store = brain._get_conversation_store()
    loaded = store.load(target)
    if loaded is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if not loaded.get("thread_key"):
        loaded["thread_key"] = store.ensure_thread_key(int(loaded["id"]), f"session-{loaded['id']}")
    with brain._think_lock:
        brain.messages = [{"role": "system", "content": SYSTEM_PROMPT}, *loaded["messages"]]
        if getattr(brain, "executor", None) is not None:
            brain.executor.active_plan = None
    return loaded


@app.delete("/history/{target}")
def delete_history_session(
    target: str,
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Saved history is disabled in presentation mode.")
    brain = _brain_for_session(user_id, session_id)
    deleted = brain._get_conversation_store().delete(target)
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return {"deleted": True}


@app.get("/session")
def session_info(
    request: Request,
    session_id: str = "default",
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    brain = _brain_for_session(user_id, session_id)
    return _session_summary(brain)


@app.post("/control")
def control(
    body: ControlRequest,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    brain = _brain_for_session(user_id, body.session_id)
    action = body.action.strip().lower()

    if action == "stop":
        stop_fn = getattr(brain, "request_stop", None)
        if callable(stop_fn):
            stop_fn()
        voice_stop = _desktop_hooks.get("stop_speaking")
        if callable(voice_stop):
            try:
                voice_stop()
            except Exception:
                pass
        return _session_summary(brain)

    if action == "reset_chat":
        brain.messages = brain.messages[:1]
        if getattr(brain, "executor", None) is not None:
            brain.executor.active_plan = None
        return _session_summary(brain)

    if _presentation_mode_enabled():
        raise HTTPException(
            status_code=403,
            detail="Provider and model switching are disabled in presentation mode.",
        )

    try:
        if action == "set_provider":
            brain.set_provider(body.value)
        elif action == "set_model":
            brain.set_model(body.value)
        else:
            raise HTTPException(status_code=400, detail="Unsupported control action.")
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None

    return _session_summary(brain)


@app.post("/chat")
def chat(body: ChatRequest, request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if not body.message.strip():
        raise HTTPException(status_code=422, detail="message must not be blank")
    try:
        brain = _brain_for_session(user_id, body.session_id)
        stop_before = brain._stop_seq if isinstance(getattr(brain, "_stop_seq", None), int) else None
        reply = brain.think(body.message.strip())
    except Exception:
        raise HTTPException(status_code=502, detail="NOVA could not complete the request.") from None
    stopped = (stop_before is not None and getattr(brain, "_stop_seq", None) != stop_before) or (
        reply == "Response stopped."
    )
    if not stopped:
        _auto_save_history(brain, body.session_id)
    active_model = (
        brain.gemini_provider.model
        if brain.primary_provider == "gemini"
        else brain.model
    )
    return {"reply": reply, "model": active_model}


@app.post("/chat/stream")
def chat_stream(body: ChatRequest, request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message must not be blank")
    brain = _brain_for_session(user_id, body.session_id)
    active_model = (
        brain.gemini_provider.model
        if brain.primary_provider == "gemini"
        else brain.model
    )

    def _event_lines():
        stop_before = brain._stop_seq if isinstance(getattr(brain, "_stop_seq", None), int) else None
        if hasattr(brain, "think_stream"):
            final_reply = ""
            stopped = False
            try:
                for chunk in brain.think_stream(message):
                    if isinstance(chunk, dict) and chunk.get("type") == "done":
                        final_reply = str(chunk.get("reply") or "")
                        stopped = bool(chunk.get("stopped")) or (
                            stop_before is not None and getattr(brain, "_stop_seq", None) != stop_before
                        )
                    yield json.dumps(chunk, ensure_ascii=False) + "\n"
            except Exception:
                yield json.dumps(
                    {
                        "type": "done",
                        "reply": "NOVA could not complete the request.",
                        "stopped": False,
                        "model": active_model,
                    },
                    ensure_ascii=False,
                ) + "\n"
                return
            if not stopped and final_reply:
                _auto_save_history(brain, body.session_id)
            return

        # Fallback for test doubles implementing only think()
        try:
            reply = brain.think(message)
        except Exception:
            reply = "NOVA could not complete the request."
        stopped = (stop_before is not None and getattr(brain, "_stop_seq", None) != stop_before) or (
            reply == "Response stopped."
        )
        if not stopped:
            _auto_save_history(brain, body.session_id)
        yield json.dumps({"type": "token", "text": reply}, ensure_ascii=False) + "\n"
        yield json.dumps(
            {"type": "done", "reply": reply, "stopped": stopped, "model": active_model},
            ensure_ascii=False,
        ) + "\n"

    return StreamingResponse(_event_lines(), media_type="application/x-ndjson")


@app.post("/web/read")
def web_read(body: WebReadRequest, request: Request, authorization: str | None = Header(default=None)):
    _require_secure_transport(request)
    user_id = _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Web reading is disabled in presentation mode.")
    brain = _brain_for_session(user_id, body.session_id)
    mode = body.mode.strip().lower()
    if mode not in {"read", "verify"}:
        raise HTTPException(status_code=422, detail="mode must be 'read' or 'verify'")
    try:
        output = brain.skill_manager.execute_skill("web_reader", mode, body.url.strip())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Web reader failed to fetch the requested page.") from None
    return {"content": output, "mode": mode}


@app.post("/voice/listen")
def listen_voice_once(
    body: VoiceListenRequest,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    _authorize(authorization)
    if _presentation_mode_enabled():
        raise HTTPException(status_code=403, detail="Offline microphone capture is disabled in presentation mode.")
    client = request.client.host if request.client else "127.0.0.1"
    if not _is_loopback(client):
        raise HTTPException(status_code=403, detail="Host microphone capture is only available on the local PC.")
    listener = _desktop_hooks.get("listen_once")
    try:
        if callable(listener):
            transcript = listener(max_seconds=body.max_seconds, silence_seconds=body.silence_seconds)
        else:
            transcript = _get_tts_voice_manager().listen_vad(
                max_seconds=body.max_seconds,
                silence_seconds=body.silence_seconds,
            )
    except VoiceUnavailableError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Offline speech recognition failed.") from None
    return {"transcript": str(transcript or "").strip()}


@app.post("/voice/tts")
def synthesize_voice_tts(
    body: VoiceTtsRequest,
    request: Request,
    authorization: str | None = Header(default=None),
):
    _require_secure_transport(request)
    _authorize(authorization)
    try:
        audio_bytes = _get_tts_voice_manager().synthesize_speech_bytes(
            body.text,
            voice=body.voice,
        )
    except VoiceUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Neural voice synthesis failed.") from None
    return Response(
        content=audio_bytes,
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-store"},
    )


_WEB_DIST_DIR = get_asset_path("web", "dist")


@app.get("/")
def serve_web_app(request: Request):
    _require_secure_transport(request)
    index_path = _WEB_DIST_DIR / "index.html"
    if _firebase_project_id or not index_path.is_file():
        raise HTTPException(status_code=404, detail="Built web interface not found.")
    return FileResponse(
        index_path,
        headers={"Cache-Control": "no-store, max-age=0, must-revalidate"},
    )


@app.get("/favicon.ico")
def serve_favicon(request: Request):
    _require_secure_transport(request)
    ico_path = get_asset_path("assets", "nova.ico")
    if ico_path.is_file():
        return FileResponse(ico_path, media_type="image/x-icon", headers={"Cache-Control": "no-store"})
    return Response(status_code=204)


@app.get("/assets/{asset_path:path}")
def serve_web_asset(asset_path: str, request: Request):
    _require_secure_transport(request)
    if _firebase_project_id:
        raise HTTPException(status_code=404, detail="Web assets disabled in Firebase backend mode.")
    assets_dir = (_WEB_DIST_DIR / "assets").resolve()
    try:
        target = (assets_dir / asset_path).resolve()
        target.relative_to(assets_dir)
    except ValueError:
        raise HTTPException(status_code=404, detail="Asset not found.") from None
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Asset not found.")
    media_type, _ = mimetypes.guess_type(str(target))
    return FileResponse(
        target,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
