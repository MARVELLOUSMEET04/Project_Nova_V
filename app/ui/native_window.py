"""Native Windows desktop WebView2 window host for NOVA Studio."""

from __future__ import annotations

import ctypes
from hashlib import sha256
from pathlib import Path
import shutil
from typing import Callable

from app.utils.paths import get_app_root, get_asset_path
from app.utils.windows_app import DEFAULT_ICON_ICO


def _invalidate_stale_http_cache(storage_dir: Path, index_path: Path | None = None) -> bool:
    """Clear WebView2 HTTP/code disk cache when the bundled web build changes, keeping storage."""
    target_index = index_path or get_asset_path("web", "dist", "index.html")
    try:
        current_digest = sha256(target_index.read_bytes()).hexdigest()
    except OSError:
        return False

    stamp_path = storage_dir / ".web_index_sha256"
    try:
        if stamp_path.is_file() and stamp_path.read_text(encoding="utf-8").strip() == current_digest:
            return False
    except OSError:
        pass

    for rel in (
        Path("EBWebView") / "Default" / "Cache",
        Path("EBWebView") / "Default" / "Code Cache",
    ):
        shutil.rmtree(storage_dir / rel, ignore_errors=True)

    try:
        stamp_path.write_text(current_digest, encoding="utf-8")
    except OSError:
        pass
    return True


def _apply_win32_window_icon(window, icon_path: Path) -> None:
    """Attach NOVA's custom .ico to the native WebView2 window and taskbar button."""
    if not icon_path.is_file():
        return
    try:
        import win32con  # type: ignore[import-not-found]
        import win32gui  # type: ignore[import-not-found]

        hwnd = int(getattr(getattr(window, "native", None), "Handle", 0) or 0)
        if not hwnd:
            hwnd = int(win32gui.FindWindow(None, str(window.title)) or 0)
        if not hwnd:
            return
        small_icon = win32gui.LoadImage(
            0,
            str(icon_path),
            win32con.IMAGE_ICON,
            16,
            16,
            win32con.LR_LOADFROMFILE,
        )
        big_icon = win32gui.LoadImage(
            0,
            str(icon_path),
            win32con.IMAGE_ICON,
            48,
            48,
            win32con.LR_LOADFROMFILE,
        )
        if small_icon:
            ctypes.windll.user32.SendMessageW(hwnd, win32con.WM_SETICON, win32con.ICON_SMALL, small_icon)
        if big_icon:
            ctypes.windll.user32.SendMessageW(hwnd, win32con.WM_SETICON, win32con.ICON_BIG, big_icon)
    except Exception:
        pass


class NativeNovaWindow:
    """Embed NOVA Studio inside a true native Windows WebView2 window with minimize-to-tray."""

    def __init__(
        self,
        url: str,
        hidden: bool = False,
        icon_path: Path | None = None,
        should_hide_on_close: Callable[[], bool] | None = None,
    ):
        import webview

        self._webview = webview
        self.url = url
        self.icon_path = icon_path or DEFAULT_ICON_ICO
        self._should_hide_on_close = should_hide_on_close or (lambda: True)
        self._allow_close = False

        storage_dir = get_app_root() / "data" / "webview2_profile"
        storage_dir.mkdir(parents=True, exist_ok=True)
        _invalidate_stale_http_cache(storage_dir)
        self._storage_dir = storage_dir

        self.window = webview.create_window(
            "NOVA Studio",
            url,
            width=1280,
            height=820,
            min_size=(720, 520),
            background_color="#050811",
            hidden=hidden,
            text_select=True,
        )
        self.window.events.closing += self._on_closing
        self.window.events.shown += lambda: _apply_win32_window_icon(self.window, self.icon_path)

    def _on_closing(self) -> bool:
        if not self._allow_close and self._should_hide_on_close():
            try:
                self.window.hide()
            except Exception:
                pass
            return False
        return True

    def show_and_focus(self, url: str | None = None) -> None:
        if url:
            try:
                current = self.window.get_current_url() or ""
                if not current.startswith(url.split("#", 1)[0]):
                    self.window.load_url(url)
            except Exception:
                pass
        try:
            self.window.show()
            self.window.restore()
            _apply_win32_window_icon(self.window, self.icon_path)
        except Exception:
            pass

    def close_permanently(self) -> None:
        self._allow_close = True
        try:
            self.window.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self._webview.start(
            gui="edgechromium",
            debug=False,
            private_mode=False,
            storage_path=str(self._storage_dir),
        )
