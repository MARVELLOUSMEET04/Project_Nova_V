import os

from app.utils.paths import get_app_root

try:
    import httpx as _httpx

    OLLAMA_TRANSPORT_ERRORS = (ConnectionError, OSError, TimeoutError, _httpx.HTTPError)
except ImportError:
    OLLAMA_TRANSPORT_ERRORS = (ConnectionError, OSError, TimeoutError)


def load_local_environment() -> None:
    """Load simple KEY=value settings from the project .env without overriding the OS."""
    env_file = get_app_root() / ".env"
    if not env_file.is_file():
        return

    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name:
            os.environ.setdefault(name, value)
