"""Path resolution helpers that work identically in source mode and frozen PyInstaller EXEs."""

from __future__ import annotations

import os
from pathlib import Path
import sys


_REPO_ROOT = Path(__file__).resolve().parents[2]


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    """Return read-only packaged asset root (sys._MEIPASS when frozen, repo root otherwise)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if is_frozen() and meipass:
        return Path(meipass).resolve()
    return _REPO_ROOT


def get_app_root() -> Path:
    """Return mutable application root holding .env, data/, certs/, and models/."""
    override = os.getenv("NOVA_HOME_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / ".env").is_file():
            return exe_dir
        repo_parent = exe_dir.parent.parent
        if (repo_parent / "app").is_dir() and (
            (repo_parent / ".env").is_file() or (repo_parent / "data").is_dir()
        ):
            return repo_parent
        return exe_dir
    return _REPO_ROOT


def get_asset_path(*parts: str) -> Path:
    """Resolve a packaged asset, checking app root first and bundle root second."""
    app_candidate = get_app_root().joinpath(*parts)
    if app_candidate.exists():
        return app_candidate
    bundle_candidate = get_bundle_root().joinpath(*parts)
    if bundle_candidate.exists():
        return bundle_candidate
    return app_candidate
