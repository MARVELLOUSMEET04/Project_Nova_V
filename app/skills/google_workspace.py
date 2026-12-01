"""Shared Google OAuth2 Desktop Flow and REST helper for Gmail and Google Calendar."""

from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen
import webbrowser

from app.utils.paths import get_app_root


GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.events",
)
GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"


class GoogleAuthError(RuntimeError):
    """Raised when Google Workspace credentials are missing or rejected."""


class GoogleWorkspaceAuth:
    """Manage local Google OAuth2 client config, token refresh, and REST requests."""

    def __init__(self, data_dir: str | Path | None = None):
        base = Path(data_dir) if data_dir is not None else (get_app_root() / "data")
        self.data_dir = base
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.client_path = self.data_dir / "google_oauth_client.json"
        self.token_path = self.data_dir / "google_oauth_token.json"
        self._lock = threading.Lock()

    def load_client_config(self) -> dict[str, str] | None:
        env_id = os.getenv("NOVA_GOOGLE_CLIENT_ID", "").strip()
        env_secret = os.getenv("NOVA_GOOGLE_CLIENT_SECRET", "").strip()
        if env_id and env_secret:
            return {
                "client_id": env_id,
                "client_secret": env_secret,
                "auth_uri": GOOGLE_AUTH_URI,
                "token_uri": GOOGLE_TOKEN_URI,
            }
        if not self.client_path.is_file():
            return None
        try:
            raw = json.loads(self.client_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        block = raw.get("installed") or raw.get("web") or raw
        if not isinstance(block, dict):
            return None
        client_id = str(block.get("client_id") or "").strip()
        client_secret = str(block.get("client_secret") or "").strip()
        if not client_id:
            return None
        return {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": str(block.get("auth_uri") or GOOGLE_AUTH_URI),
            "token_uri": str(block.get("token_uri") or GOOGLE_TOKEN_URI),
        }

    def load_token_data(self) -> dict[str, Any] | None:
        if not self.token_path.is_file():
            return None
        try:
            data = json.loads(self.token_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    def save_token_data(self, payload: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def status(self) -> dict[str, object]:
        client_cfg = self.load_client_config()
        token_data = self.load_token_data()
        gmail_imap = bool(
            os.getenv("NOVA_GMAIL_ADDRESS", "").strip()
            and os.getenv("NOVA_GMAIL_APP_PASSWORD", "").strip()
        )
        ics_url = bool(os.getenv("NOVA_GOOGLE_CALENDAR_ICS_URL", "").strip())
        connected = bool(token_data and (token_data.get("access_token") or token_data.get("refresh_token")))
        return {
            "google_oauth_client_configured": client_cfg is not None,
            "google_connected": connected,
            "gmail_imap_configured": gmail_imap,
            "calendar_ics_configured": ics_url,
            "email_ready": connected or gmail_imap,
            "calendar_ready": True,  # local SQLite calendar is always ready offline too
            "default_city": os.getenv("NOVA_DEFAULT_CITY", "").strip(),
        }

    def get_access_token(self) -> str:
        with self._lock:
            token_data = self.load_token_data()
            if not token_data:
                raise GoogleAuthError(
                    "Google account is not connected yet. Add data/google_oauth_client.json and click Connect Google in Settings."
                )
            access_token = str(token_data.get("access_token") or "").strip()
            expires_at = float(token_data.get("expires_at") or 0.0)
            if access_token and expires_at > (time.time() + 45.0):
                return access_token

            refresh_token = str(token_data.get("refresh_token") or "").strip()
            client_cfg = self.load_client_config()
            if not refresh_token or not client_cfg:
                if access_token:
                    return access_token
                raise GoogleAuthError("Google session expired; reconnect Google in Settings.")

            form = {
                "client_id": client_cfg["client_id"],
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            }
            if client_cfg.get("client_secret"):
                form["client_secret"] = client_cfg["client_secret"]
            refreshed = self._post_form(client_cfg.get("token_uri") or GOOGLE_TOKEN_URI, form)
            new_token = str(refreshed.get("access_token") or "").strip()
            if not new_token:
                raise GoogleAuthError("Failed to refresh Google access token.")
            updated = dict(token_data)
            updated["access_token"] = new_token
            expires_in = int(refreshed.get("expires_in") or 3600)
            updated["expires_at"] = time.time() + max(60, expires_in)
            updated["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.save_token_data(updated)
            return new_token

    def connect_interactive(self, timeout_seconds: int = 120) -> dict[str, object]:
        """Run a loopback OAuth2 browser sign-in flow and store tokens locally."""
        client_cfg = self.load_client_config()
        if not client_cfg:
            raise GoogleAuthError(
                "Place your Google OAuth Desktop JSON at data/google_oauth_client.json "
                "(or set NOVA_GOOGLE_CLIENT_ID & NOVA_GOOGLE_CLIENT_SECRET in .env) first."
            )

        state_token = os.urandom(16).hex()
        result_holder: dict[str, str] = {}
        done_event = threading.Event()

        class _CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                params = parse_qs(parsed.query)
                if params.get("state", [""])[0] != state_token:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Invalid OAuth state.")
                    return
                if "error" in params:
                    result_holder["error"] = params["error"][0]
                elif "code" in params:
                    result_holder["code"] = params["code"][0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    b"<html><body style='font-family:sans-serif;padding:24px;'>"
                    b"<h2>NOVA connected to Google!</h2>"
                    b"<p>You may close this tab and return to NOVA.</p></body></html>"
                )
                done_event.set()

            def log_message(self, format: str, *args: object) -> None:
                return

        server = HTTPServer(("127.0.0.1", 0), _CallbackHandler)
        redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        thread.start()

        try:
            query = urlencode(
                {
                    "client_id": client_cfg["client_id"],
                    "redirect_uri": redirect_uri,
                    "response_type": "code",
                    "scope": " ".join(GOOGLE_SCOPES),
                    "access_type": "offline",
                    "prompt": "consent",
                    "state": state_token,
                }
            )
            auth_url = f"{client_cfg['auth_uri']}?{query}"
            webbrowser.open(auth_url)
            if not done_event.wait(timeout=timeout_seconds):
                raise GoogleAuthError("Timed out waiting for Google sign-in approval.")
            if "error" in result_holder:
                raise GoogleAuthError(f"Google sign-in denied: {result_holder['error']}")
            code = result_holder.get("code") or ""
            if not code:
                raise GoogleAuthError("Google did not return an authorization code.")

            form = {
                "code": code,
                "client_id": client_cfg["client_id"],
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }
            if client_cfg.get("client_secret"):
                form["client_secret"] = client_cfg["client_secret"]
            token_resp = self._post_form(client_cfg["token_uri"], form)
            expires_in = int(token_resp.get("expires_in") or 3600)
            token_resp["expires_at"] = time.time() + max(60, expires_in)
            token_resp["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.save_token_data(token_resp)
            return self.status()
        finally:
            server.shutdown()
            server.server_close()

    def api_json(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
        timeout: int = 12,
    ) -> dict[str, Any]:
        access_token = self.get_access_token()
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urlopen(request, timeout=timeout) as response:
                raw = response.read(512 * 1024).decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:250]
            raise GoogleAuthError(f"Google API HTTP {error.code}: {detail}") from None
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
            raise GoogleAuthError(f"Google API request failed: {error}") from None

    @staticmethod
    def _post_form(url: str, form: dict[str, str]) -> dict[str, Any]:
        encoded = urlencode(form).encode("utf-8")
        request = Request(
            url,
            data=encoded,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=12) as response:
                return json.loads(response.read(256 * 1024).decode("utf-8", errors="replace"))
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:250]
            raise GoogleAuthError(f"Google OAuth HTTP {error.code}: {detail}") from None
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
            raise GoogleAuthError(f"Google OAuth request failed: {error}") from None
