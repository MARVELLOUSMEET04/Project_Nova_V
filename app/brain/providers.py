import base64
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


class GeminiProviderError(Exception):
    """A safe, user-facing Gemini provider failure."""


_FALLBACK_GEMINI_MODELS = (
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
)


class GeminiProvider:
    """Minimal Gemini generateContent client using Python's standard library."""

    def __init__(self, api_key: str | None = None, model: str | None = None):
        self.api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")
        self._pinned_model = self.model
        self._preferred_working_model: str | None = None
        self._cooldown_until: dict[str, float] = {}

    def generate(self, messages: list[dict[str, str]], system_prompt: str) -> str:
        if not self.api_key:
            raise GeminiProviderError(
                "Gemini is not configured. Add GEMINI_API_KEY to the project .env file."
            )

        contents = [
            {
                "role": "model" if message["role"] == "assistant" else "user",
                "parts": [{"text": message["content"]}],
            }
            for message in messages
            if message["role"] != "system"
        ]
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
        }
        return self._post_generate_content(body)

    def analyze_image(
        self,
        image_bytes: bytes,
        mime_type: str,
        prompt: str,
        system_prompt: str,
    ) -> str:
        """Analyze an image with Gemini's multimodal generateContent API."""
        if not self.api_key:
            raise GeminiProviderError(
                "Gemini is not configured. Add GEMINI_API_KEY to the project .env file."
            )
        if not image_bytes:
            raise GeminiProviderError("Image data must not be empty.")
        encoded = base64.b64encode(image_bytes).decode("ascii")
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        {"inlineData": {"mimeType": mime_type, "data": encoded}},
                    ],
                }
            ],
        }
        return self._post_generate_content(body)

    def _candidate_models(self) -> list[str]:
        if self.model != self._pinned_model:
            self._pinned_model = self.model
            self._preferred_working_model = None
            self._cooldown_until.clear()

        ordered: list[str] = []
        if self._preferred_working_model:
            ordered.append(self._preferred_working_model)
        if self.model not in ordered:
            ordered.append(self.model)
        if self.model.lower().startswith("gemini-"):
            for fallback in _FALLBACK_GEMINI_MODELS:
                if fallback not in ordered:
                    ordered.append(fallback)

        now = time.monotonic()
        active = [m for m in ordered if self._cooldown_until.get(m, 0.0) <= now]
        cooling = [m for m in ordered if self._cooldown_until.get(m, 0.0) > now]
        return active + cooling

    def _post_generate_content(self, body: dict) -> str:
        payload_bytes = json.dumps(body).encode("utf-8")
        last_error: GeminiProviderError | None = None

        for model_name in self._candidate_models():
            endpoint = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{quote(model_name, safe='-_.')}:generateContent"
            )
            request = Request(
                endpoint,
                data=payload_bytes,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.api_key,
                },
                method="POST",
            )

            try:
                with urlopen(request, timeout=12) as response:
                    result = json.loads(response.read().decode("utf-8"))
                last_error = None
                self._cooldown_until.pop(model_name, None)
                self._preferred_working_model = model_name
                break
            except HTTPError as error:
                try:
                    detail = json.loads(error.read().decode("utf-8"))
                    message = detail.get("error", {}).get("message", "request failed")
                except (json.JSONDecodeError, AttributeError):
                    message = "request failed"
                last_error = GeminiProviderError(f"Gemini API error ({error.code}): {message}")
                if error.code in {404, 429, 500, 502, 503, 504}:
                    cooldown_sec = 600.0 if error.code == 404 else 120.0
                    self._cooldown_until[model_name] = time.monotonic() + cooldown_sec
                    if self._preferred_working_model == model_name:
                        self._preferred_working_model = None
                    continue
                raise last_error from None
            except (URLError, TimeoutError, OSError) as error:
                self._cooldown_until[model_name] = time.monotonic() + 60.0
                if self._preferred_working_model == model_name:
                    self._preferred_working_model = None
                last_error = GeminiProviderError(f"Gemini connection failed: {error}")
                continue

        if last_error is not None:
            raise last_error

        candidates = result.get("candidates", [])
        if not candidates:
            reason = result.get("promptFeedback", {}).get("blockReason", "no response returned")
            raise GeminiProviderError(f"Gemini could not answer: {reason}")

        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(part.get("text", "") for part in parts if isinstance(part, dict))
        if not text:
            raise GeminiProviderError("Gemini returned an empty response.")
        return text

    def search_web(self, query: str, system_prompt: str) -> str:
        """Use Gemini's Google Search grounding and return annotated sources."""
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise GeminiProviderError("Use a web search query between 1 and 1,000 characters.")
        if not self.api_key:
            raise GeminiProviderError(
                "Gemini is not configured. Add GEMINI_API_KEY to the project .env file."
            )
        if os.getenv("NOVA_WEB_SEARCH_ENABLED", "false").strip().lower() not in {
            "1", "true", "yes", "on"
        }:
            raise GeminiProviderError(
                "Grounded web search is disabled. Review Google's billing terms, then set "
                "NOVA_WEB_SEARCH_ENABLED=true in .env to enable it."
            )

        endpoint = "https://generativelanguage.googleapis.com/v1beta/interactions"
        request = Request(
            endpoint,
            data=json.dumps(
                {
                    "model": self.model,
                    "input": query,
                    "system_instruction": system_prompt,
                    "tools": [{"type": "google_search"}],
                    "store": False,
                }
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key,
                "Api-Revision": "2026-05-20",
            },
            method="POST",
        )

        try:
            with urlopen(request, timeout=60) as response:
                result = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            try:
                detail = json.loads(error.read().decode("utf-8"))
                message = detail.get("error", {}).get("message", "request failed")
            except (json.JSONDecodeError, AttributeError):
                message = "request failed"
            raise GeminiProviderError(f"Gemini web search error ({error.code}): {message}") from None
        except (URLError, TimeoutError, OSError) as error:
            raise GeminiProviderError(f"Gemini web search connection failed: {error}") from None

        answer_parts = []
        annotations = []
        search_queries = []
        for step in result.get("steps", []):
            if not isinstance(step, dict):
                continue
            if step.get("type") == "google_search_call":
                arguments = step.get("arguments", {})
                if isinstance(arguments, dict) and isinstance(arguments.get("queries"), list):
                    search_queries.extend(arguments["queries"])
            if step.get("type") != "model_output":
                continue
            for block in step.get("content", []):
                if isinstance(block, dict) and block.get("type") == "text":
                    answer_parts.append(block.get("text", ""))
                    annotations.extend(block.get("annotations", []))

        answer = "\n".join(part for part in answer_parts if part).strip()
        if not answer:
            raise GeminiProviderError("Gemini web search returned no answer.")

        answer, sources = self._apply_url_citations(answer, annotations)
        if sources:
            answer += "\n\nSources:\n" + "\n".join(
                f"[{index}] {title} - {url}"
                for index, (title, url) in enumerate(sources, start=1)
            )
        else:
            answer += "\n\nNo source links were returned; treat this answer as unverified."
        if search_queries:
            answer += "\n\nSearches: " + "; ".join(
                str(item) for item in dict.fromkeys(search_queries[:5])
            )
        return answer

    @staticmethod
    def _apply_url_citations(answer: str, annotations: list[dict]) -> tuple[str, list[tuple[str, str]]]:
        sources: list[tuple[str, str]] = []
        source_ids: dict[str, int] = {}
        insertions: dict[int, list[int]] = {}

        for annotation in annotations:
            if not isinstance(annotation, dict) or annotation.get("type") != "url_citation":
                continue
            url = annotation.get("url", "")
            if not isinstance(url, str) or not url.startswith(("https://", "http://")):
                continue
            if url not in source_ids:
                source_ids[url] = len(sources) + 1
                sources.append((str(annotation.get("title") or url), url))
            end = annotation.get("end_index")
            if isinstance(end, int) and 0 < end <= len(answer):
                insertions.setdefault(end, []).append(source_ids[url])

        for end in sorted(insertions, reverse=True):
            citation_text = " ".join(
                f"[{number}]" for number in dict.fromkeys(insertions[end])
            )
            answer = answer[:end] + f" {citation_text}" + answer[end:]
        return answer, sources
