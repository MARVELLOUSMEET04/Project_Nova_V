"""Local and cloud Vision AI skill for analyzing screenshots and approved images."""

from __future__ import annotations

import base64
from collections.abc import Iterator
import inspect
import io
import mimetypes
import os
from pathlib import Path
import threading
from typing import Callable

from ollama import RequestError, ResponseError, chat

from app.brain.providers import GeminiProvider, GeminiProviderError
from app.skills.file_search_skill import FileSearchSkill
from app.utils.config import OLLAMA_TRANSPORT_ERRORS
from app.utils.paths import get_app_root


ALLOWED_IMAGE_EXTENSIONS = {".gif", ".jpeg", ".jpg", ".png", ".webp"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
VISION_SYSTEM_PROMPT = (
    "You are NOVA's vision assistant. Describe what is clearly visible in the image "
    "and answer the user's question concisely and accurately. Do not guess illegible text."
)


class VisionSkill:
    """Analyze screenshots, approved local images, or uploaded phone photos."""

    def __init__(
        self,
        gemini_provider: GeminiProvider | None = None,
        allowed_roots: list[str | Path] | None = None,
        project_root: str | Path | None = None,
        ollama_chat: Callable | None = None,
        vision_model: str | None = None,
    ):
        default_root = get_app_root()
        valid_root = project_root if isinstance(project_root, (str, os.PathLike)) else default_root
        self.project_root = Path(valid_root).resolve()
        if allowed_roots is None:
            home = Path.home()
            allowed_roots = [
                self.project_root,
                home / "Documents",
                home / "Desktop",
                home / "Downloads",
                home / "Pictures",
            ]
        self.allowed_roots = FileSearchSkill._existing_roots(allowed_roots)
        self.gemini_provider = gemini_provider or GeminiProvider()
        self._ollama_chat = ollama_chat or chat
        self.vision_model = (
            vision_model
            if vision_model is not None
            else os.getenv("OLLAMA_VISION_MODEL", "").strip()
        )

    def execute(self, action: str = "analyze_path", value=None) -> str:
        if action == "analyze_path":
            prefer_local = True
            if isinstance(value, tuple):
                if len(value) >= 3:
                    raw_path, prompt, prefer_local = value[0], value[1], bool(value[2])
                else:
                    raw_path, prompt = value[0], value[1]
            else:
                raw_path, prompt = str(value or ""), "Describe what is in this image."
            return self.analyze_path(
                str(raw_path),
                str(prompt or "Describe what is in this image."),
                prefer_local=prefer_local,
            )

        if action == "analyze_bytes":
            prefer_local = True
            if len(value) >= 4:
                raw_bytes, mime_type, prompt, prefer_local = value[0], value[1], value[2], bool(value[3])
            else:
                raw_bytes, mime_type, prompt = value
            return self.analyze_bytes(
                bytes(raw_bytes),
                str(mime_type),
                str(prompt or "Describe what is in this image."),
                prefer_local=prefer_local,
            )

        raise ValueError("Supported vision actions are 'analyze_path' and 'analyze_bytes'.")

    def analyze_path(self, raw_path: str, prompt: str, prefer_local: bool = True) -> str:
        cleaned = raw_path.strip().strip('"')
        if not cleaned:
            raise ValueError("Provide an image path or use `/see <question>`.")
        candidate = Path(cleaned).expanduser()
        if not candidate.is_absolute():
            candidate = self.project_root / candidate
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as error:
            raise ValueError(f"I couldn't find image '{cleaned}'.") from error
        if not resolved.is_file() or candidate.is_symlink():
            raise ValueError("Vision can only read regular non-symlink image files.")
        if not any(FileSearchSkill._contains(root, resolved) for root in self.allowed_roots):
            raise ValueError("That image path is outside NOVA's approved folders.")
        if resolved.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
            raise ValueError("Vision supports .png, .jpg, .jpeg, .webp, and .gif images.")
        size = resolved.stat().st_size
        if size == 0 or size > MAX_IMAGE_BYTES:
            raise ValueError("Image size must be between 1 byte and 10 MB.")
        mime_type = mimetypes.guess_type(resolved.name)[0] or "image/png"
        return self.analyze_bytes(resolved.read_bytes(), mime_type, prompt, prefer_local=prefer_local)

    def _build_ollama_kwargs(
        self,
        image_bytes: bytes,
        cleaned_prompt: str,
        *,
        stream: bool = False,
    ) -> dict:
        encoded = base64.b64encode(image_bytes).decode("ascii")
        kwargs: dict = {
            "model": self.vision_model,
            "messages": [
                {"role": "system", "content": VISION_SYSTEM_PROMPT},
                {"role": "user", "content": cleaned_prompt, "images": [encoded]},
            ],
        }
        try:
            params = inspect.signature(self._ollama_chat).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if stream and (accepts_kw or "stream" in params):
            kwargs["stream"] = True
        if accepts_kw or "options" in params:
            kwargs["options"] = {"num_ctx": 1536, "num_predict": 220, "temperature": 0.2}
        if accepts_kw or "keep_alive" in params:
            kwargs["keep_alive"] = "15m"
        return kwargs

    def _try_local_vision(
        self,
        image_bytes: bytes,
        cleaned_prompt: str,
        failures: list[str],
    ) -> str | None:
        if not self.vision_model:
            return None
        try:
            response = self._ollama_chat(**self._build_ollama_kwargs(image_bytes, cleaned_prompt, stream=False))
            return str(response.message.content)
        except OLLAMA_TRANSPORT_ERRORS:
            failures.append("Local Ollama vision model is offline.")
        except (ResponseError, RequestError) as error:
            failures.append(f"Ollama vision error: {getattr(error, 'error', error)}")
        return None

    def _try_gemini_vision(
        self,
        image_bytes: bytes,
        mime_type: str,
        cleaned_prompt: str,
        failures: list[str],
    ) -> str | None:
        try:
            return self.gemini_provider.analyze_image(
                image_bytes=image_bytes,
                mime_type=mime_type,
                prompt=cleaned_prompt,
                system_prompt=VISION_SYSTEM_PROMPT,
            )
        except GeminiProviderError as error:
            failures.append(f"Gemini vision: {error}")
        return None

    def analyze_bytes(
        self,
        image_bytes: bytes,
        mime_type: str,
        prompt: str,
        prefer_local: bool = True,
    ) -> str:
        if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
            raise ValueError("Image size must be between 1 byte and 10 MB.")
        cleaned_prompt = prompt.strip() or "Describe what is in this image."
        image_bytes, mime_type = self._prepare_image_bytes(image_bytes, mime_type)
        failures: list[str] = []

        if prefer_local:
            reply = self._try_local_vision(image_bytes, cleaned_prompt, failures)
            if reply is not None:
                return reply
            reply = self._try_gemini_vision(image_bytes, mime_type, cleaned_prompt, failures)
            if reply is not None:
                return reply
        else:
            reply = self._try_gemini_vision(image_bytes, mime_type, cleaned_prompt, failures)
            if reply is not None:
                return reply
            reply = self._try_local_vision(image_bytes, cleaned_prompt, failures)
            if reply is not None:
                return reply

        hint = (
            ""
            if self.vision_model
            else " Set `OLLAMA_VISION_MODEL=qwen3-vl:2b` or `qwen2.5vl` in `.env` for offline vision or configure `GEMINI_API_KEY`."
        )
        return "Could not analyze image. " + " ".join(failures) + hint

    def analyze_bytes_stream(
        self,
        image_bytes: bytes,
        mime_type: str,
        prompt: str,
        *,
        prefer_local: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[dict[str, object]]:
        """Yield incremental tokens for vision replies so camera captures appear live."""
        if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
            raise ValueError("Image size must be between 1 byte and 10 MB.")
        cleaned_prompt = prompt.strip() or "Describe what is in this image."
        image_bytes, mime_type = self._prepare_image_bytes(image_bytes, mime_type)
        failures: list[str] = []

        def _is_cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        def _stream_local() -> Iterator[dict[str, object]] | None:
            if not self.vision_model:
                return None
            kwargs = self._build_ollama_kwargs(image_bytes, cleaned_prompt, stream=True)
            supports_stream = bool(kwargs.get("stream"))
            try:
                raw_resp = self._ollama_chat(**kwargs)
            except OLLAMA_TRANSPORT_ERRORS:
                failures.append("Local Ollama vision model is offline.")
                return None
            except (ResponseError, RequestError) as error:
                failures.append(f"Ollama vision error: {getattr(error, 'error', error)}")
                return None

            if not supports_stream:
                text = str(getattr(getattr(raw_resp, "message", None), "content", "") or raw_resp)
                def _single() -> Iterator[dict[str, object]]:
                    if _is_cancelled():
                        yield {"type": "done", "reply": "Response stopped.", "stopped": True}
                        return
                    yield {"type": "token", "text": text}
                    yield {"type": "done", "reply": text, "stopped": False}
                return _single()

            def _iter_chunks() -> Iterator[dict[str, object]]:
                collected: list[str] = []
                try:
                    for chunk in raw_resp:
                        if _is_cancelled():
                            partial = "".join(collected).strip()
                            yield {
                                "type": "done",
                                "reply": partial or "Response stopped.",
                                "stopped": True,
                            }
                            return
                        msg = chunk.get("message") if isinstance(chunk, dict) else getattr(chunk, "message", None)
                        delta = (
                            str(msg.get("content") or "")
                            if isinstance(msg, dict)
                            else str(getattr(msg, "content", "") or "")
                        )
                        if delta:
                            collected.append(delta)
                            yield {"type": "token", "text": delta}
                finally:
                    close_fn = getattr(raw_resp, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
                full = "".join(collected).strip()
                yield {"type": "done", "reply": full, "stopped": _is_cancelled()}

            return _iter_chunks()

        if prefer_local:
            local_iter = _stream_local()
            if local_iter is not None:
                yield from local_iter
                return
            reply = self._try_gemini_vision(image_bytes, mime_type, cleaned_prompt, failures)
            if reply is not None:
                if _is_cancelled():
                    yield {"type": "done", "reply": "Response stopped.", "stopped": True}
                    return
                yield {"type": "token", "text": reply}
                yield {"type": "done", "reply": reply, "stopped": False}
                return
        else:
            reply = self._try_gemini_vision(image_bytes, mime_type, cleaned_prompt, failures)
            if reply is not None:
                if _is_cancelled():
                    yield {"type": "done", "reply": "Response stopped.", "stopped": True}
                    return
                yield {"type": "token", "text": reply}
                yield {"type": "done", "reply": reply, "stopped": False}
                return
            local_iter = _stream_local()
            if local_iter is not None:
                yield from local_iter
                return

        hint = (
            ""
            if self.vision_model
            else " Set `OLLAMA_VISION_MODEL=qwen3-vl:2b` or `qwen2.5vl` in `.env` for offline vision or configure `GEMINI_API_KEY`."
        )
        msg_err = "Could not analyze image. " + " ".join(failures) + hint
        yield {"type": "token", "text": msg_err}
        yield {"type": "done", "reply": msg_err, "stopped": False}

    @staticmethod
    def _prepare_image_bytes(image_bytes: bytes, mime_type: str) -> tuple[bytes, str]:
        """Downscale oversized photos/screenshots cleanly so local and cloud vision stay fast."""
        try:
            from PIL import Image

            with Image.open(io.BytesIO(image_bytes)) as img:
                width, height = img.size
                if max(width, height) <= 896 and len(image_bytes) <= 220_000:
                    return image_bytes, mime_type
                rgb = img.convert("RGB")
                rgb.thumbnail((896, 896))
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=80, optimize=True)
                compressed = out.getvalue()
                if compressed and (max(width, height) > 896 or len(compressed) < len(image_bytes)):
                    return compressed, "image/jpeg"
        except Exception:
            pass
        return image_bytes, mime_type
