"""Floating always-on-top translucent desktop orb HUD using native Win32 UpdateLayeredWindow + Pillow."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
from pathlib import Path
import queue
import threading
import time
from typing import Callable


_WIDTH = 316
_HEIGHT = 278
_ORB_SIZE = 144

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TOPMOST = 0x00000008
_WS_EX_NOACTIVATE = 0x08000000
_WS_POPUP = 0x80000000
_SW_SHOWNOACTIVATE = 4
_SW_HIDE = 0
_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_WM_CLOSE = 0x0010
_WM_DESTROY = 0x0002
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_MOUSEMOVE = 0x0200
_WM_NCHITTEST = 0x0084
_HTCLIENT = 1
_PM_REMOVE = 0x0001
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_HWND_TOPMOST = -1
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_ssize_t)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


def _load_fonts():
    from PIL import ImageFont

    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    title_font = None
    sub_font = None
    small_font = None
    for candidate in (windir / "segoeuib.ttf", windir / "arialbd.ttf"):
        if candidate.is_file():
            title_font = ImageFont.truetype(str(candidate), 18)
            break
    for candidate in (windir / "segoeui.ttf", windir / "arial.ttf"):
        if candidate.is_file():
            sub_font = ImageFont.truetype(str(candidate), 14)
            small_font = ImageFont.truetype(str(candidate), 11)
            break
    default = ImageFont.load_default()
    return title_font or default, sub_font or default, small_font or default


def _wrap_text(draw, text: str, font, max_width: int) -> list[str]:
    words = " ".join(str(text or "").split()).split()
    if not words:
        return []
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), trial, font=font)
        if (bbox[2] - bbox[0]) <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = word
            if len(lines) >= 2:
                break
    if current and len(lines) < 2:
        lines.append(current)
    elif current and len(lines) == 2:
        lines[1] = (lines[1][:34] + "...") if len(lines[1]) > 34 else lines[1]
    return lines


def render_orb_frame_pil(size: int, phase: float, level: float, state: str):
    """Render an anti-aliased glowing cobalt/cyan Siri-style orb frame as a Pillow RGBA Image."""
    from PIL import Image, ImageDraw, ImageFilter

    pad = max(14, size // 7)
    radius = size // 2 - pad
    cx = cy = size // 2
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    halo_pad = int(5 + level * 7)
    halo_color = {
        "listening": (0, 182, 255, 95),
        "thinking": (76, 130, 255, 108),
        "speaking": (24, 236, 255, 118),
        "sleeping": (35, 72, 160, 48),
    }.get(state, (0, 182, 255, 90))
    glow_draw.ellipse(
        (cx - radius - halo_pad, cy - radius - halo_pad, cx + radius + halo_pad, cy + radius + halo_pad),
        fill=halo_color,
    )
    glow = glow.filter(ImageFilter.GaussianBlur(10))
    img = Image.alpha_composite(img, glow)

    sphere = Image.new("RGBA", (size, size), (2, 8, 34, 255))
    sd = ImageDraw.Draw(sphere)

    pulse = 1.0 + level * 0.24
    wobble_x = math.sin(phase) * (7 + level * 10)
    wobble_y = math.cos(phase * 1.25) * (7 + level * 10)

    if state == "thinking":
        c1, c2, c3 = (44, 38, 220, 235), (0, 122, 255, 235), (75, 230, 255, 220)
    elif state == "speaking":
        c1, c2, c3 = (12, 56, 240, 240), (0, 175, 255, 240), (105, 255, 255, 240)
    elif state == "sleeping":
        c1, c2, c3 = (12, 24, 96, 220), (14, 70, 165, 200), (20, 140, 200, 160)
    else:
        c1, c2, c3 = (14, 42, 225, 240), (0, 132, 255, 240), (30, 244, 255, 230)

    sd.ellipse(
        (cx - radius * 0.9 + wobble_x * 0.4, cy - radius * 0.85 + wobble_y * 0.4, cx + radius * 0.85, cy + radius * 0.85),
        fill=c1,
    )
    sd.ellipse(
        (
            cx - radius * 0.25 - wobble_x * 0.6,
            cy - radius * 0.45 + wobble_y * 0.5,
            cx + radius * (1.06 * pulse),
            cy + radius * (0.96 * pulse),
        ),
        fill=c2,
    )
    sd.ellipse(
        (
            cx + radius * 0.05 + wobble_x * 0.7,
            cy - radius * 0.1 - wobble_y * 0.6,
            cx + radius * (1.04 * pulse),
            cy + radius * (1.02 * pulse),
        ),
        fill=c3,
    )
    sphere = sphere.filter(ImageFilter.GaussianBlur(13))

    mask = Image.new("L", (size * 2, size * 2), 0)
    md = ImageDraw.Draw(mask)
    m_pad = pad * 2
    md.ellipse((m_pad, m_pad, size * 2 - m_pad, size * 2 - m_pad), fill=255)
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)

    clipped = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    clipped.paste(sphere, (0, 0), mask)

    rim = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rim)
    rd.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        outline=(120, 205, 255, 110),
        width=2,
    )
    clipped = Image.alpha_composite(clipped, rim)
    return Image.alpha_composite(img, clipped)


def render_hud_card_pil(
    phase: float,
    level: float,
    state: str,
    title: str,
    subtitle: str,
    fonts: tuple | None = None,
):
    """Render the complete rounded translucent glass floating HUD card with orb and crisp text."""
    from PIL import Image, ImageDraw

    if fonts is None:
        fonts = _load_fonts()
    title_font, sub_font, small_font = fonts

    card = Image.new("RGBA", (_WIDTH, _HEIGHT), (0, 0, 0, 0))
    cd = ImageDraw.Draw(card)
    cd.rounded_rectangle(
        (4, 4, _WIDTH - 5, _HEIGHT - 5),
        radius=28,
        fill=(6, 20, 52, 232),
        outline=(64, 148, 255, 128),
        width=2,
    )

    # Subtle Sleep x pill in top-right corner
    cd.rounded_rectangle(
        (_WIDTH - 72, 14, _WIDTH - 16, 36),
        radius=11,
        fill=(18, 46, 102, 210),
        outline=(95, 165, 255, 110),
        width=1,
    )
    cd.text((_WIDTH - 44, 25), "Sleep ×", fill=(180, 214, 255, 240), font=small_font, anchor="mm")

    orb_frame = render_orb_frame_pil(_ORB_SIZE, phase, level, state)
    card.alpha_composite(orb_frame, ((_WIDTH - _ORB_SIZE) // 2, 16))

    cd.text((_WIDTH // 2, 180), title, fill=(255, 255, 255, 255), font=title_font, anchor="mm")
    sub_lines = _wrap_text(cd, subtitle, sub_font, _WIDTH - 44)
    y_cursor = 210
    for line in sub_lines:
        cd.text((_WIDTH // 2, y_cursor), line, fill=(198, 224, 255, 245), font=sub_font, anchor="mm")
        y_cursor += 20
    return card


def _to_premultiplied_bgra(rgba_img) -> bytes:
    """Convert Pillow RGBA Image into Windows 32-bit premultiplied BGRA bytes cleanly in C."""
    from PIL import Image

    r, g, b, a = rgba_img.split()
    premult = Image.new("RGB", rgba_img.size, (0, 0, 0))
    premult.paste(rgba_img.convert("RGB"), (0, 0), a)
    pr, pg, pb = premult.split()
    return Image.merge("RGBA", (pb, pg, pr, a)).tobytes()


class NovaOrbOverlay:
    """Thread-safe always-on-top per-pixel translucent glowing orb HUD for hands-free voice."""

    def __init__(self, on_sleep_click: Callable[[], None] | None = None, headless: bool = False):
        self.on_sleep_click = on_sleep_click
        self.headless = headless or (os.name != "nt")
        self._queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._hwnd = 0
        self._state = "sleeping"
        self._visible = False
        self._title = "I'm listening..."
        self._subtitle = "What's on your mind?"
        self._level = 0.0
        self._sleep_hide_at = 0.0

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def visible(self) -> bool:
        with self._lock:
            return self._visible

    @property
    def title(self) -> str:
        with self._lock:
            return self._title

    @property
    def subtitle(self) -> str:
        with self._lock:
            return self._subtitle

    def start(self) -> None:
        if self.headless or (self._thread is not None and self._thread.is_alive()):
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._ui_loop, name="nova-orb-hud", daemon=True)
        self._thread.start()

    def wake(self, title: str = "I'm listening...", subtitle: str = "What's on your mind?") -> None:
        with self._lock:
            self._state = "listening"
            self._visible = True
            self._title = title
            self._subtitle = subtitle
            self._sleep_hide_at = 0.0
        self._queue.put(("update", None))

    def set_level(self, level: float) -> None:
        clamped = max(0.0, min(float(level), 1.0))
        with self._lock:
            self._level = clamped

    def set_transcript(self, text: str) -> None:
        cleaned = " ".join(str(text or "").split()).strip()
        if not cleaned:
            return
        with self._lock:
            if not self._visible:
                return
            self._subtitle = f'"{cleaned[:92]}"'
        self._queue.put(("update", None))

    def set_thinking(self, command_text: str = "") -> None:
        preview = " ".join(str(command_text or "").split()).strip()[:84] or "Processing your request..."
        with self._lock:
            self._state = "thinking"
            self._visible = True
            self._title = "On it..."
            self._subtitle = preview
            self._sleep_hide_at = 0.0
        self._queue.put(("update", None))

    def set_speaking(self, reply_preview: str = "") -> None:
        cleaned = " ".join(str(reply_preview or "").split()).strip()[:96] or "Speaking..."
        with self._lock:
            self._state = "speaking"
            self._visible = True
            self._title = "NOVA"
            self._subtitle = cleaned
            self._sleep_hide_at = 0.0
        self._queue.put(("update", None))

    def sleep(self, announce: bool = True) -> None:
        with self._lock:
            if not self._visible:
                self._state = "sleeping"
                return
            self._state = "sleeping"
            self._title = "Going to sleep..."
            self._subtitle = "Say 'Hey NOVA' anytime"
            if not announce:
                self._visible = False
                self._sleep_hide_at = 0.0
            else:
                self._sleep_hide_at = time.monotonic() + 0.65
        self._queue.put(("sleep" if announce else "hide", None))

    def hide_immediately(self) -> None:
        self.sleep(announce=False)

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            self._visible = False
            self._state = "sleeping"
            hwnd = self._hwnd
        if os.name == "nt" and hwnd:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            except Exception:
                pass
        self._queue.put(("quit", None))
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def _ui_loop(self) -> None:
        if os.name != "nt":
            return
        try:
            fonts = _load_fonts()
        except Exception:
            return

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadCursorW.restype = wintypes.HANDLE
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_ssize_t]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_ssize_t]
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.SetCapture.argtypes = [wintypes.HWND]
        user32.SetCapture.restype = wintypes.HWND
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
            wintypes.HDC, ctypes.POINTER(_POINT), wintypes.COLORREF,
            ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
        ]
        user32.UpdateLayeredWindow.restype = wintypes.BOOL
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(_BITMAPINFOHEADER), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]

        pos_x = max(16, (user32.GetSystemMetrics(0) - _WIDTH) // 2)
        pos_y = max(16, user32.GetSystemMetrics(1) - _HEIGHT - 68)
        drag_state = {"active": False, "x": 0, "y": 0, "px": pos_x, "py": pos_y}

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_NCHITTEST:
                return _HTCLIENT
            if msg == _WM_LBUTTONDOWN:
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                if (_WIDTH - 76) <= lx <= (_WIDTH - 12) and 10 <= ly <= 40:
                    self.sleep(announce=False)
                    if self.on_sleep_click is not None:
                        try:
                            self.on_sleep_click()
                        except Exception:
                            pass
                    return 0
                drag_state["active"] = True
                drag_state["x"] = lx
                drag_state["y"] = ly
                user32.SetCapture(hwnd)
                return 0
            if msg == _WM_MOUSEMOVE and drag_state["active"]:
                lx = ctypes.c_short(lparam & 0xFFFF).value
                ly = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                drag_state["px"] += lx - drag_state["x"]
                drag_state["py"] += ly - drag_state["y"]
                user32.SetWindowPos(
                    hwnd,
                    wintypes.HWND(_HWND_TOPMOST),
                    drag_state["px"],
                    drag_state["py"],
                    0,
                    0,
                    _SWP_NOSIZE | _SWP_NOACTIVATE,
                )
                return 0
            if msg == _WM_LBUTTONUP and drag_state["active"]:
                drag_state["active"] = False
                user32.ReleaseCapture()
                return 0
            if msg == _WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == _WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wndproc_cb = _WNDPROC(_wnd_proc)
        hinst = kernel32.GetModuleHandleW(None)
        class_name = "NovaFloatingOrbHudClass"

        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_cb
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.cast(32512, wintypes.LPCWSTR))
        wc.lpszClassName = class_name
        user32.RegisterClassExW(ctypes.byref(wc))

        ex_style = _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_TOPMOST | _WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(
            ex_style,
            class_name,
            "NOVA Voice HUD",
            _WS_POPUP,
            pos_x,
            pos_y,
            _WIDTH,
            _HEIGHT,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            return
        with self._lock:
            self._hwnd = hwnd

        screen_dc = user32.GetDC(None)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = _WIDTH
        bmi.biHeight = -_HEIGHT  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = _BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
        old_bmp = gdi32.SelectObject(mem_dc, hbmp)

        msg_struct = wintypes.MSG()
        blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
        size_struct = _SIZE(_WIDTH, _HEIGHT)
        src_pt = _POINT(0, 0)

        phase = 0.0
        shown = False

        try:
            while not self._stop_event.is_set():
                while user32.PeekMessageW(ctypes.byref(msg_struct), None, 0, 0, _PM_REMOVE):
                    if msg_struct.message == 0x0012:  # WM_QUIT
                        self._stop_event.set()
                        break
                    user32.TranslateMessage(ctypes.byref(msg_struct))
                    user32.DispatchMessageW(ctypes.byref(msg_struct))

                if self._stop_event.is_set():
                    break

                with self._lock:
                    vis = self._visible
                    state = self._state
                    title = self._title
                    subtitle = self._subtitle
                    lvl = self._level
                    hide_at = self._sleep_hide_at

                if hide_at and time.monotonic() >= hide_at:
                    with self._lock:
                        self._visible = False
                        self._sleep_hide_at = 0.0
                    vis = False

                if vis:
                    speed = 0.16 if state == "thinking" else (0.12 + lvl * 0.22)
                    phase = (phase + speed) % (2.0 * math.pi)
                    card = render_hud_card_pil(phase, lvl, state, title, subtitle, fonts)
                    bgra = _to_premultiplied_bgra(card)
                    ctypes.memmove(bits_ptr, bgra, len(bgra))
                    dst_pt = _POINT(drag_state["px"], drag_state["py"])
                    user32.UpdateLayeredWindow(
                        hwnd,
                        screen_dc,
                        ctypes.byref(dst_pt),
                        ctypes.byref(size_struct),
                        mem_dc,
                        ctypes.byref(src_pt),
                        0,
                        ctypes.byref(blend),
                        _ULW_ALPHA,
                    )
                    if not shown:
                        user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
                        user32.SetWindowPos(
                            hwnd,
                            wintypes.HWND(_HWND_TOPMOST),
                            drag_state["px"],
                            drag_state["py"],
                            _WIDTH,
                            _HEIGHT,
                            _SWP_NOACTIVATE,
                        )
                        shown = True
                    time.sleep(0.045)
                else:
                    if shown:
                        user32.ShowWindow(hwnd, _SW_HIDE)
                        shown = False
                    time.sleep(0.06)
        finally:
            with self._lock:
                self._hwnd = 0
            try:
                user32.DestroyWindow(hwnd)
            except Exception:
                pass
            if old_bmp:
                gdi32.SelectObject(mem_dc, old_bmp)
            if hbmp:
                gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)
            # Keep callback reference alive through DestroyWindow
            _ = wndproc_cb
