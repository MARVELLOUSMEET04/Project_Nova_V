"""Local and cloud Vision AI skill for analyzing screenshots and approved images."""

from __future__ import annotations

import base64
import io
import mimetypes
import os
from pathlib import Path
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
            if isinstance(value, tuple):
                raw_path, prompt = value
            else:
                raw_path, prompt = str(value or ""), "Describe what is in this image."
            return self.analyze_path(str(raw_path), str(prompt or "Describe what is in this image."))

        if action == "analyze_bytes":
            raw_bytes, mime_type, prompt = value
            return self.analyze_bytes(
                bytes(raw_bytes),
                str(mime_type),
                str(prompt or "Describe what is in this image."),
            )

        raise ValueError("Supported vision actions are 'analyze_path' and 'analyze_bytes'.")

    def analyze_path(self, raw_path: str, prompt: str) -> str:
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
        return self.analyze_bytes(resolved.read_bytes(), mime_type, prompt)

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

        if prefer_local and self.vision_model:
            try:
                encoded = base64.b64encode(image_bytes).decode("ascii")
                response = self._ollama_chat(
                    model=self.vision_model,
                    messages=[
                        {"role": "system", "content": VISION_SYSTEM_PROMPT},
                        {"role": "user", "content": cleaned_prompt, "images": [encoded]},
                    ],
                )
                return str(response.message.content)
            except OLLAMA_TRANSPORT_ERRORS:
                failures.append("Local Ollama vision model is offline.")
            except (ResponseError, RequestError) as error:
                failures.append(f"Ollama vision error: {getattr(error, 'error', error)}")

        try:
            return self.gemini_provider.analyze_image(
                image_bytes=image_bytes,
                mime_type=mime_type,
                prompt=cleaned_prompt,
                system_prompt=VISION_SYSTEM_PROMPT,
            )
        except GeminiProviderError as error:
            failures.append(f"Gemini vision: {error}")

        hint = (
            ""
            if self.vision_model
            else " Set `OLLAMA_VISION_MODEL=qwen2.5vl` in `.env` for offline vision or configure `GEMINI_API_KEY`."
        )
        return "Could not analyze image. " + " ".join(failures) + hint

    @staticmethod
    def _prepare_image_bytes(image_bytes: bytes, mime_type: str) -> tuple[bytes, str]:
        """Downscale very large screenshots cleanly for fast, reliable vision uploads."""
        if len(image_bytes) <= 450_000:
            return image_bytes, mime_type
        try:
            from PIL import Image

            with Image.open(io.BytesIO(image_bytes)) as img:
                rgb = img.convert("RGB")
                rgb.thumbnail((1600, 1600))
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=85, optimize=True)
                compressed = out.getvalue()
                if compressed and len(compressed) < len(image_bytes):
                    return compressed, "image/jpeg"
        except Exception:
            pass
        return image_bytes, mime_type
