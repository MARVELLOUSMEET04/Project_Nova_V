"""SSRF-safe bounded HTTPS web-page reader and multi-source verification skill."""

from __future__ import annotations

from html.parser import HTMLParser
import ipaddress
import re
import socket
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_HTML_BYTES = 512 * 1024
MAX_EXTRACT_CHARS = 8000
MAX_REDIRECTS = 4
USER_AGENT = "NOVA-Local-Reader/1.0"
_ALLOWED_CONTENT_PREFIXES = (
    "text/html",
    "text/plain",
    "text/markdown",
    "application/xhtml+xml",
    "application/json",
    "application/xml",
    "text/xml",
)
_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}


class _SafeTextExtractor(HTMLParser):
    """Extract page title and readable body paragraphs while ignoring scripts/chrome."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
    _BLOCK_TAGS = {
        "p",
        "div",
        "section",
        "article",
        "header",
        "footer",
        "main",
        "aside",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "br",
        "blockquote",
        "pre",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if lower == "title" and self._skip_depth == 0:
            self._in_title = True
        if self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if lower == "title":
            self._in_title = False
        if self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        elif data.strip():
            self.text_parts.append(data)

    def result(self) -> tuple[str, str]:
        title = " ".join("".join(self.title_parts).split()).strip()
        raw_text = "".join(self.text_parts)
        lines = [" ".join(line.split()) for line in raw_text.splitlines()]
        cleaned_lines = [line for line in lines if line]
        return title, "\n".join(cleaned_lines)


def _is_disallowed_ip(raw_ip: str) -> bool:
    cleaned = raw_ip.split("%", 1)[0].strip()
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError:
        return True
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def validate_public_url(raw_url: str) -> str:
    """Validate URL scheme/host and reject loopback, private, link-local, or credentialed URLs."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("Provide an https:// or http:// webpage URL.")
    candidate = raw_url.strip()
    if len(candidate) > 2048:
        raise ValueError("URL is too long.")
    if "://" not in candidate:
        candidate = f"https://{candidate}"

    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Only http:// and https:// URLs are allowed.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing embedded credentials are blocked.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("Webpage URL must include a valid hostname.")
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(".local"):
        raise ValueError("Private or loopback addresses are blocked for security.")

    # Direct IP literal check before DNS lookup
    try:
        ipaddress.ip_address(hostname.strip("[]"))
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        if _is_disallowed_ip(hostname.strip("[]")):
            raise ValueError("Private or loopback IP addresses are blocked for security.")
    else:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        try:
            addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as error:
            raise ValueError(f"Couldn't resolve hostname '{hostname}': {error}") from error
        if not addr_info:
            raise ValueError(f"Couldn't resolve hostname '{hostname}'.")
        for info in addr_info:
            sockaddr = info[4]
            if not sockaddr or _is_disallowed_ip(str(sockaddr[0])):
                raise ValueError(f"Target host '{hostname}' resolves to a blocked private/local IP.")

    return candidate


class _ValidatedRedirectHandler(HTTPRedirectHandler):
    """Ensure every HTTP redirect destination passes SSRF validation before fetching."""

    def __init__(self) -> None:
        self._redirects = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._redirects += 1
        if self._redirects > MAX_REDIRECTS:
            raise URLError(f"Blocked after {MAX_REDIRECTS} redirects.")
        resolved = urljoin(req.full_url, str(newurl))
        validate_public_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _default_fetch_url(url: str) -> dict[str, Any]:
    validated = validate_public_url(url)
    opener = build_opener(_ValidatedRedirectHandler())
    request = Request(
        validated,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.5",
        },
    )
    try:
        with opener.open(request, timeout=10) as response:
            final_url = validate_public_url(str(response.geturl() or validated))
            content_type = str(response.headers.get("Content-Type", "text/html")).split(";", 1)[0].strip().lower()
            if content_type and not any(content_type.startswith(prefix) for prefix in _ALLOWED_CONTENT_PREFIXES):
                raise ValueError(f"Unsupported content type '{content_type}'. Only readable web pages/text are allowed.")
            raw_bytes = response.read(MAX_HTML_BYTES + 1)
    except HTTPError as error:
        raise RuntimeError(f"Website returned HTTP {error.code}.") from error
    except URLError as error:
        raise RuntimeError(f"Couldn't fetch webpage: {error.reason}") from error

    truncated_download = len(raw_bytes) > MAX_HTML_BYTES
    if truncated_download:
        raw_bytes = raw_bytes[:MAX_HTML_BYTES]
    text = raw_bytes.decode("utf-8", errors="replace")
    return {
        "url": final_url,
        "content_type": content_type or "text/html",
        "body": text,
        "truncated_download": truncated_download,
    }


def extract_webpage_summary(url: str, payload: dict[str, Any], max_chars: int = MAX_EXTRACT_CHARS) -> dict[str, str]:
    body = str(payload.get("body") or "")
    content_type = str(payload.get("content_type") or "text/html").lower()
    final_url = str(payload.get("url") or url)
    title = ""
    if "html" in content_type or "<html" in body[:500].lower():
        parser = _SafeTextExtractor()
        parser.feed(body)
        parser.close()
        title, extracted = parser.result()
    else:
        extracted = body.strip()

    if len(extracted) > max_chars:
        extracted = extracted[:max_chars].rstrip() + "\n\n[Webpage text truncated.]"
    return {
        "url": final_url,
        "title": title or final_url,
        "content": extracted,
    }


def extract_urls_from_text(text: str) -> list[str]:
    if not isinstance(text, str):
        return []
    matches = re.findall(r"https?://[^\s<>\"'\)\]]+", text, re.IGNORECASE)
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in matches:
        normalized = item.rstrip(".,;:!?")
        if normalized and normalized not in seen:
            seen.add(normalized)
            cleaned.append(normalized)
    return cleaned


class WebReaderSkill:
    """Fetch bounded public webpage text and compare multiple URLs for verification."""

    def __init__(self, fetch_url: Callable[[str], dict[str, Any]] | None = None):
        self._fetch_url = fetch_url or _default_fetch_url

    def read_page(self, url: str) -> dict[str, str]:
        validated = validate_public_url(url)
        payload = self._fetch_url(validated)
        return extract_webpage_summary(validated, payload)

    def execute(self, action: str = "read", value: object = None) -> str:
        act = str(action or "read").strip().lower()
        if act == "read":
            target = str(value or "").strip()
            urls = extract_urls_from_text(target)
            target_url = urls[0] if urls else target
            try:
                page = self.read_page(target_url)
            except (ValueError, RuntimeError) as error:
                return f"Web reader couldn't open that page: {error}"
            if not page["content"]:
                return f"I opened {page['url']}, but it didn't contain readable text."
            return f"Title: {page['title']}\nURL: {page['url']}\n\n{page['content']}"

        if act == "verify":
            raw_urls: list[str]
            if isinstance(value, (list, tuple)):
                raw_urls = [str(u).strip() for u in value if str(u).strip()]
            else:
                text_val = str(value or "").strip()
                raw_urls = extract_urls_from_text(text_val)
                if not raw_urls:
                    raw_urls = [part.strip() for part in re.split(r"[\s,]+", text_val) if part.strip()]
            if not raw_urls:
                return "Provide 1 to 3 public URLs to read and compare, for example: `/verify https://... https://...`."

            blocks: list[str] = []
            for idx, candidate in enumerate(raw_urls[:3], start=1):
                try:
                    page = self.read_page(candidate)
                except (ValueError, RuntimeError) as error:
                    blocks.append(f"[{idx}] {candidate} — Error: {error}")
                    continue
                excerpt = page["content"][:2200].strip() or "(No readable text extracted.)"
                blocks.append(f"[{idx}] Title: {page['title']}\nURL: {page['url']}\n{excerpt}")
            return "\n\n".join(blocks)

        raise ValueError("Web reader action not recognized.")
