"""Background FastAPI + built Web UI server managed by the NOVA Desktop app."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time

import uvicorn

from app.api import fastapi_app
from app.brain.brain import Brain
from app.utils.config import load_local_environment
from app.utils.paths import get_app_root
from app.utils.windows_app import silent_subprocess_kwargs


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def detect_lan_ip() -> str:
    """Return the primary local LAN IPv4 address without sending network traffic."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    return "127.0.0.1"


def detect_tailscale_info() -> dict[str, object]:
    """Detect Tailscale installation, login state, IPv4, and MagicDNS name quietly."""
    candidates = [
        shutil.which("tailscale"),
        r"C:\Program Files\Tailscale\tailscale.exe",
        r"C:\Program Files (x86)\Tailscale\tailscale.exe",
    ]
    binary = next((item for item in candidates if item and Path(item).is_file()), None)
    if not binary:
        return {
            "installed": False,
            "running": False,
            "backend_state": "NotInstalled",
            "ip": None,
            "dns_name": None,
            "binary": None,
        }

    try:
        completed = subprocess.run(
            [binary, "status", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.5,
            shell=False,
            check=False,
            **silent_subprocess_kwargs(),
        )
        payload = json.loads(completed.stdout) if completed.returncode == 0 and completed.stdout.strip() else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
        payload = {}

    backend_state = str(payload.get("BackendState") or "Unknown")
    self_node = payload.get("Self") if isinstance(payload.get("Self"), dict) else {}
    raw_ips = self_node.get("TailscaleIPs") or payload.get("TailscaleIPs") or []
    ipv4 = next((str(ip).strip() for ip in raw_ips if "." in str(ip)), None)
    raw_dns = str(self_node.get("DNSName") or "").strip().rstrip(".") or None
    running = backend_state.lower() == "running" and bool(ipv4)
    return {
        "installed": True,
        "running": running,
        "backend_state": backend_state,
        "ip": ipv4,
        "dns_name": raw_dns,
        "binary": binary,
    }


def ensure_lan_tls_certs(app_root: Path | None = None) -> tuple[str, str]:
    """Return valid (cert_path, key_path), generating a local self-signed SAN cert if needed."""
    root = Path(app_root or get_app_root()).resolve()
    raw_cert = os.getenv("NOVA_REMOTE_TLS_CERT", "").strip()
    raw_key = os.getenv("NOVA_REMOTE_TLS_KEY", "").strip()
    if raw_cert and raw_key:
        cert_p = Path(raw_cert)
        key_p = Path(raw_key)
        if not cert_p.is_absolute():
            cert_p = root / cert_p
        if not key_p.is_absolute():
            key_p = root / key_p
        if cert_p.is_file() and key_p.is_file():
            return str(cert_p), str(key_p)
        raise RuntimeError(
            "LAN + Phone mode requires HTTPS certificates "
            "(configured NOVA_REMOTE_TLS_CERT / NOVA_REMOTE_TLS_KEY files were not found)."
        )

    certs_dir = root / "certs"
    certs_dir.mkdir(parents=True, exist_ok=True)
    cert_p = certs_dir / "nova-cert.pem"
    key_p = certs_dir / "nova-key.pem"

    lan_ip = detect_lan_ip()
    ts_info = detect_tailscale_info()
    desired_ips: list[str] = ["127.0.0.1"]
    for candidate_ip in (lan_ip, str(ts_info.get("ip") or "")):
        if candidate_ip and candidate_ip not in desired_ips:
            try:
                parsed = ipaddress.ip_address(candidate_ip)
                if not parsed.is_loopback:
                    desired_ips.append(candidate_ip)
            except ValueError:
                pass
    desired_dns: list[str] = ["localhost"]
    if ts_info.get("dns_name"):
        desired_dns.append(str(ts_info["dns_name"]))

    needs_generate = not (cert_p.is_file() and key_p.is_file())
    if not needs_generate:
        try:
            from cryptography import x509

            existing = x509.load_pem_x509_certificate(cert_p.read_bytes())
            ext = existing.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            existing_ips = {str(ip) for ip in ext.get_values_for_type(x509.IPAddress)}
            existing_dns = {str(name).lower() for name in ext.get_values_for_type(x509.DNSName)}
            if any(ip not in existing_ips for ip in desired_ips) or any(
                dns.lower() not in existing_dns for dns in desired_dns
            ):
                needs_generate = True
        except Exception:
            needs_generate = True

    if needs_generate:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "NOVA Local Bridge")])
        sans: list[x509.GeneralName] = [x509.DNSName(name) for name in desired_dns]
        for ip_str in desired_ips:
            sans.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .sign(key, hashes.SHA256())
        )
        key_p.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        cert_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(cert_p), str(key_p)


def _can_bind_port(bind_host: str, port: int) -> bool:
    """Return True if neither bind_host nor 127.0.0.1 already owns the TCP port."""
    hosts_to_check = [bind_host]
    if bind_host in {"0.0.0.0", "::"}:
        hosts_to_check.append("127.0.0.1")
    for check_host in hosts_to_check:
        family = socket.AF_INET6 if ":" in check_host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.bind((check_host, port))
        except OSError:
            return False
        finally:
            sock.close()
    return True


def find_available_port(bind_host: str, preferred_port: int, attempts: int = 20) -> int:
    """Pick preferred_port when free, or scan nearby ports when occupied."""
    if preferred_port == 0:
        return 0
    for offset in range(max(1, attempts)):
        candidate = preferred_port + offset
        if _can_bind_port(bind_host, candidate):
            return candidate
    return preferred_port


def _spawn_uvicorn(
    bind_host: str,
    target_port: int,
    ssl_certfile: str | None = None,
    ssl_keyfile: str | None = None,
    thread_name: str = "nova-web-bridge",
) -> tuple[uvicorn.Server, threading.Thread, int]:
    config = uvicorn.Config(
        fastapi_app.app,
        host=bind_host,
        port=target_port,
        ssl_certfile=ssl_certfile,
        ssl_keyfile=ssl_keyfile,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    startup_error: list[BaseException] = []

    def _runner() -> None:
        try:
            server.run()
        except BaseException as exc:  # pragma: no cover
            startup_error.append(exc)

    thread = threading.Thread(target=_runner, daemon=True, name=thread_name)
    thread.start()

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if startup_error:
            err = startup_error[0]
            raise RuntimeError(f"Could not start Web App server: {err}") from err
        if server.started:
            bound_port = target_port
            servers = getattr(server, "servers", None) or []
            if servers:
                sockets = getattr(servers[0], "sockets", None) or []
                if sockets:
                    try:
                        bound_port = int(sockets[0].getsockname()[1])
                    except (OSError, IndexError, TypeError, ValueError):
                        pass
            return server, thread, bound_port
        if not thread.is_alive():
            raise RuntimeError(
                f"Web App server stopped during startup on {bind_host}:{target_port}."
            )
        time.sleep(0.05)

    server.should_exit = True
    thread.join(timeout=2.0)
    raise RuntimeError(f"Timed out waiting for Web App server on {bind_host}:{target_port}.")


class WebBridgeServer:
    """Manage local desktop HTTP bridge plus optional HTTPS LAN listener for Pixel phones."""

    def __init__(
        self,
        brain: Brain | None = None,
        host: str | None = None,
        port: int | None = None,
        lan_mode: bool = False,
        lan_port: int | None = None,
    ):
        load_local_environment()
        self.brain = brain
        self._explicit_host = host
        self._explicit_port = port
        self._explicit_lan_port = lan_port
        self.lan_mode = bool(lan_mode)
        if port is not None:
            self.port = int(port)
        else:
            raw_port = os.getenv("NOVA_API_PORT", "8000").strip() or "8000"
            self.port = int(raw_port)
        if lan_port is not None:
            self.lan_port = int(lan_port)
        else:
            raw_lan_port = os.getenv("NOVA_LAN_PORT", "8443").strip() or "8443"
            self.lan_port = int(raw_lan_port)

        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._lan_server: uvicorn.Server | None = None
        self._lan_thread: threading.Thread | None = None
        self._ssl_certfile: str | None = None
        self._ssl_keyfile: str | None = None
        self.bound_port: int = self.port
        self.bound_lan_port: int = self.lan_port

    @property
    def host(self) -> str:
        if self._explicit_host:
            return self._explicit_host
        return os.getenv("NOVA_API_HOST", "127.0.0.1").strip() or "127.0.0.1"

    @property
    def is_running(self) -> bool:
        return (
            self._thread is not None
            and self._thread.is_alive()
            and self._server is not None
            and bool(getattr(self._server, "started", False))
        )

    @property
    def is_lan_running(self) -> bool:
        return (
            self._lan_thread is not None
            and self._lan_thread.is_alive()
            and self._lan_server is not None
            and bool(getattr(self._lan_server, "started", False))
        )

    @property
    def scheme(self) -> str:
        return "https" if (self._ssl_certfile and self._explicit_host and self._explicit_host not in _LOOPBACK_HOSTS) else "http"

    @property
    def base_url(self) -> str:
        active_host = "127.0.0.1" if self.host in {"0.0.0.0", "::"} else self.host
        return f"{self.scheme}://{active_host}:{self.bound_port}"

    @property
    def _active_lan_port(self) -> int:
        if not self.is_lan_running and self._explicit_host and self._explicit_host not in _LOOPBACK_HOSTS:
            return self.bound_port
        return self.bound_lan_port

    @property
    def lan_url(self) -> str | None:
        if self.is_lan_running or self.lan_mode:
            return f"https://{detect_lan_ip()}:{self._active_lan_port}"
        return None

    @property
    def tailscale_url(self) -> str | None:
        if not self.lan_mode and not self.is_lan_running:
            return None
        info = detect_tailscale_info()
        if not info.get("running") or not info.get("ip"):
            return None
        return f"https://{info['ip']}:{self._active_lan_port}"

    def tailscale_info(self) -> dict[str, object]:
        info = detect_tailscale_info()
        info["url"] = self.tailscale_url
        return info

    def _resolve_tls(self, target_host: str) -> tuple[str | None, str | None]:
        if target_host in _LOOPBACK_HOSTS and not self.lan_mode:
            return None, None
        return ensure_lan_tls_certs()

    def start(self, lan_mode: bool | None = None) -> str:
        if lan_mode is not None:
            self.lan_mode = bool(lan_mode)

        load_local_environment()
        token = os.getenv("NOVA_REMOTE_TOKEN", "").strip()
        firebase_project = os.getenv("FIREBASE_PROJECT_ID", "").strip()
        if not firebase_project and len(token) < 32:
            raise RuntimeError(
                "Set NOVA_REMOTE_TOKEN to a 32+ character value in .env before starting the Web App."
            )

        if self.brain is not None:
            fastapi_app.set_shared_brain(self.brain)

        if self.lan_mode:
            certfile, keyfile = self._resolve_tls("0.0.0.0")
            self._ssl_certfile = certfile
            self._ssl_keyfile = keyfile
        else:
            certfile, keyfile = None, None
            self._ssl_certfile = None
            self._ssl_keyfile = None

        if not self.is_running:
            bind_host = self.host
            # Always keep the primary local desktop UI on clean HTTP on loopback.
            local_cert = certfile if bind_host not in _LOOPBACK_HOSTS else None
            local_key = keyfile if bind_host not in _LOOPBACK_HOSTS else None
            target_port = (
                find_available_port(bind_host, self.port)
                if self._explicit_port is None
                else self.port
            )
            self._server, self._thread, self.bound_port = _spawn_uvicorn(
                bind_host,
                target_port,
                ssl_certfile=local_cert,
                ssl_keyfile=local_key,
                thread_name="nova-web-bridge",
            )

        if self.lan_mode and not self.is_lan_running and self.host in _LOOPBACK_HOSTS:
            lan_bind_port = (
                find_available_port("0.0.0.0", self.lan_port)
                if self._explicit_lan_port is None
                else self.lan_port
            )
            if lan_bind_port == self.bound_port:
                lan_bind_port = find_available_port("0.0.0.0", self.lan_port + 1)
            self._lan_server, self._lan_thread, self.bound_lan_port = _spawn_uvicorn(
                "0.0.0.0",
                lan_bind_port,
                ssl_certfile=certfile,
                ssl_keyfile=keyfile,
                thread_name="nova-lan-bridge",
            )
        elif not self.lan_mode and self.is_lan_running:
            self.stop_lan()

        return self.status_text()

    def set_lan_mode(self, enabled: bool) -> str:
        self.lan_mode = bool(enabled)
        if not self.is_running:
            if not self.lan_mode:
                self.stop_lan()
            return self.status_text()
        return self.start(lan_mode=self.lan_mode)

    def stop_lan(self) -> None:
        server = self._lan_server
        thread = self._lan_thread
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=4.0)
        self._lan_server = None
        self._lan_thread = None

    def stop(self) -> str:
        self.stop_lan()
        server = self._server
        thread = self._thread
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        self._server = None
        self._thread = None
        return "Web App server stopped."

    def status_text(self) -> str:
        if not self.is_running:
            return "Web App server is off."
        msg = f"NOVA Desktop ready at {self.base_url}"
        if self.lan_url:
            msg += f" (Phone HTTPS: {self.lan_url})"
        if self.tailscale_url:
            msg += f" (Tailscale HTTPS: {self.tailscale_url})"
        return msg
