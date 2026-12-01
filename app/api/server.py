import base64
import binascii
import hmac
import ipaddress
import json
import os
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from app.api.file_share import FileShareManager
from app.skills.file_share_skill import FileShareSkill
from app.utils.config import load_local_environment


class NovaApiServer:
    """Authenticated local API that can expose NOVA to a paired phone later."""

    def __init__(
        self,
        brain,
        host: str | None = None,
        port: int | None = None,
        token: str | None = None,
        tls_certfile: str | None = None,
        tls_keyfile: str | None = None,
    ):
        load_local_environment()
        self.brain = brain
        self.host = host or os.getenv("NOVA_REMOTE_HOST", "127.0.0.1")
        self.port = port if port is not None else int(os.getenv("NOVA_REMOTE_PORT", "8765"))
        self.token = token if token is not None else os.getenv("NOVA_REMOTE_TOKEN", "")
        self.tls_certfile = (
            tls_certfile if tls_certfile is not None else os.getenv("NOVA_REMOTE_TLS_CERT", "")
        )
        self.tls_keyfile = (
            tls_keyfile if tls_keyfile is not None else os.getenv("NOVA_REMOTE_TLS_KEY", "")
        )

        if len(self.token) < 32:
            raise ValueError("Set a random NOVA_REMOTE_TOKEN of at least 32 characters.")
        if not 0 <= self.port <= 65535:
            raise ValueError("NOVA_REMOTE_PORT must be between 0 and 65535.")
        if bool(self.tls_certfile) != bool(self.tls_keyfile):
            raise ValueError("Both NOVA_REMOTE_TLS_CERT and NOVA_REMOTE_TLS_KEY are required.")
        if not self._is_loopback(self.host) and not self.tls_certfile:
            raise ValueError("Remote network access requires TLS certificate and key files.")

        self._request_lock = threading.Lock()
        self._server = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        self._server.daemon_threads = True
        self._server_lock = threading.Lock()
        self._thread = None

        if self.tls_certfile:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(self.tls_certfile, self.tls_keyfile)
            self._server.socket = context.wrap_socket(self._server.socket, server_side=True)

    @property
    def base_url(self) -> str:
        scheme = "https" if self.tls_certfile else "http"
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{scheme}://{host}:{self._server.server_address[1]}"

    @property
    def is_running(self) -> bool:
        """Whether the serve-forever thread is currently alive."""
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> str:
        """Start serving requests on a background thread and return the base URL."""
        with self._server_lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
                self._thread.start()
        return self.base_url

    def stop(self) -> None:
        """Stop the server and close its listening socket."""
        with self._server_lock:
            if self._thread is not None:
                self._server.shutdown()
                self._thread.join(timeout=2)
                self._thread = None
            self._server.server_close()

    @staticmethod
    def is_authorized(authorization: str, expected_token: str) -> bool:
        prefix = "Bearer "
        if not authorization.startswith(prefix):
            return False
        supplied_token = authorization[len(prefix):]
        return hmac.compare_digest(supplied_token, expected_token)

    @staticmethod
    def _is_loopback(host: str) -> bool:
        if host.lower() == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "NOVA"
            sys_version = ""

            def log_message(self, format_string, *args):
                return

            def do_GET(self):
                path = urlsplit(self.path).path
                assets = {
                    "/": ("index.html", "text/html; charset=utf-8"),
                    "/index.html": ("index.html", "text/html; charset=utf-8"),
                    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
                    "/manifest.webmanifest": (
                        "manifest.webmanifest", "application/manifest+json; charset=utf-8"
                    ),
                    "/service-worker.js": (
                        "service-worker.js", "text/javascript; charset=utf-8"
                    ),
                    "/icon.svg": ("icon.svg", "image/svg+xml; charset=utf-8"),
                    "/icon-192.png": ("icon-192.png", "image/png"),
                    "/icon-512.png": ("icon-512.png", "image/png"),
                }
                if path in assets:
                    filename, content_type = assets[path]
                    asset_path = Path(__file__).with_name("web") / filename
                    self._send_bytes(200, asset_path.read_bytes(), content_type)
                    return
                if path == "/v1/shares":
                    if not self._authorized():
                        return
                    shares = server._share_manager().list_shares()
                    self._send_json(200, {"shares": shares})
                    return
                if path.startswith("/v1/shares/"):
                    if not self._authorized():
                        return
                    share_id = path[len("/v1/shares/"):].strip("/")
                    record = server._share_manager().get_share(share_id)
                    if record is None:
                        self._send_json(404, {"error": "shared file not found"})
                        return
                    try:
                        data = Path(record["file_path"]).read_bytes()
                    except OSError:
                        self._send_json(404, {"error": "shared file unreadable"})
                        return
                    safe_name = str(record["filename"]).replace('"', "_")
                    self._send_bytes(
                        200,
                        data,
                        str(record["mime_type"]),
                        extra_headers={
                            "Content-Disposition": f'attachment; filename="{safe_name}"'
                        },
                    )
                    return
                if path != "/v1/health":
                    self._send_json(404, {"error": "not found"})
                    return
                if not self._authorized():
                    return
                self._send_json(200, {"status": "ready"})

            def do_POST(self):
                path = urlsplit(self.path).path
                if path == "/v1/upload":
                    if not self._authorized():
                        return
                    self._handle_upload()
                    return
                if path == "/v1/shares/delete":
                    if not self._authorized():
                        return
                    self._handle_share_delete()
                    return
                if path != "/v1/chat":
                    self._send_json(404, {"error": "not found"})
                    return
                if not self._authorized():
                    return

                try:
                    content_length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "invalid content length"})
                    return
                if not 1 <= content_length <= 8192:
                    self._send_json(413, {"error": "request body must be 1 to 8192 bytes"})
                    return

                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "request body must be valid JSON"})
                    return
                message = body.get("message") if isinstance(body, dict) else None
                if not isinstance(message, str) or not message.strip() or len(message) > 2000:
                    self._send_json(400, {"error": "message must contain 1 to 2000 characters"})
                    return

                with server._request_lock:
                    try:
                        reply = server.brain.think(message.strip())
                    except Exception:
                        self._send_json(502, {"error": "NOVA could not complete the request"})
                        return
                self._send_json(200, {"reply": reply})

            def _handle_upload(self):
                try:
                    content_length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "invalid content length"})
                    return
                if not 1 <= content_length <= 14_500_000:
                    self._send_json(413, {"error": "upload request too large"})
                    return
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "request body must be valid JSON"})
                    return
                filename = body.get("filename") if isinstance(body, dict) else None
                raw_b64 = body.get("content_base64") if isinstance(body, dict) else None
                if not isinstance(filename, str) or not isinstance(raw_b64, str):
                    self._send_json(400, {"error": "filename and content_base64 are required"})
                    return
                try:
                    data = base64.b64decode(raw_b64, validate=True)
                    saved = server._share_manager().save_upload(filename, data)
                except (binascii.Error, ValueError) as error:
                    self._send_json(400, {"error": str(error)})
                    return
                self._send_json(200, saved)

            def _handle_share_delete(self):
                try:
                    content_length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "invalid content length"})
                    return
                if not 1 <= content_length <= 4096:
                    self._send_json(400, {"error": "invalid request body"})
                    return
                try:
                    body = json.loads(self.rfile.read(content_length).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"error": "invalid JSON"})
                    return
                share_id = body.get("share_id") if isinstance(body, dict) else None
                removed = server._share_manager().remove_share(str(share_id or ""))
                self._send_json(200, {"removed": removed})

            def _authorized(self) -> bool:
                if not NovaApiServer.is_authorized(
                    self.headers.get("Authorization", ""), server.token
                ):
                    self._send_json(401, {"error": "unauthorized"})
                    return False
                return True

            def _send_json(self, status: int, payload: dict[str, object]):
                encoded = json.dumps(payload).encode("utf-8")
                self._send_bytes(status, encoded, "application/json; charset=utf-8")

            def _send_bytes(
                self,
                status: int,
                encoded: bytes,
                content_type: str,
                extra_headers: dict[str, str] | None = None,
            ):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; connect-src 'self'; script-src 'self'; "
                    "style-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'",
                )
                if extra_headers:
                    for key, value in extra_headers.items():
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(encoded)

        return Handler

    def _share_manager(self) -> FileShareManager:
        skill_manager = getattr(self.brain, "skill_manager", None)
        if skill_manager is not None:
            skill = skill_manager.get_skill("file_share")
            if isinstance(skill, FileShareSkill):
                return skill._get_manager()
        return FileShareManager()
