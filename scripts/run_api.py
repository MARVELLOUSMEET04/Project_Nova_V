"""Start the FastAPI bridge with TLS enforced for non-loopback binding."""

import ipaddress
import os
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.utils.config import load_local_environment


def main() -> None:
    load_local_environment()
    host = os.getenv("NOVA_API_HOST", "127.0.0.1").strip()
    port = int(os.getenv("NOVA_API_PORT", "8000"))
    try:
        loopback = ipaddress.ip_address(host).is_loopback or host.lower() == "localhost"
    except ValueError:
        loopback = False

    cert = os.getenv("NOVA_REMOTE_TLS_CERT", "").strip()
    key = os.getenv("NOVA_REMOTE_TLS_KEY", "").strip()
    if not loopback and (not cert or not key):
        raise SystemExit(
            "LAN binding requires NOVA_REMOTE_TLS_CERT and NOVA_REMOTE_TLS_KEY in .env. "
            "Use the existing phone TLS setup before exposing the API."
        )
    if bool(cert) != bool(key):
        raise SystemExit("Configure both NOVA_REMOTE_TLS_CERT and NOVA_REMOTE_TLS_KEY.")
    if cert and (not Path(cert).is_file() or not Path(key).is_file()):
        raise SystemExit("The configured NOVA API TLS certificate or key file is missing.")

    import uvicorn

    uvicorn.run(
        "app.api.fastapi_app:app",
        host=host,
        port=port,
        reload=False,
        ssl_certfile=cert if not loopback else None,
        ssl_keyfile=key if not loopback else None,
        log_level="info",
    )


if __name__ == "__main__":
    main()
