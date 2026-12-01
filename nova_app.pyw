"""Zero-click native desktop entrypoint for Project NOVA (WebView2 + Tray)."""

from __future__ import annotations

import os
from pathlib import Path
import sys


if not getattr(sys, "frozen", False):
    _SRC_ROOT = Path(__file__).resolve().parent
    if str(_SRC_ROOT) not in sys.path:
        sys.path.insert(0, str(_SRC_ROOT))

from app.utils.paths import get_app_root


def _ensure_stdio() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    _ensure_stdio()
    app_root = get_app_root()
    try:
        os.chdir(app_root)
    except OSError:
        pass
    args = set(argv if argv is not None else sys.argv[1:])

    try:
        if "--classic" in args:
            from app.ui.desktop import main as run_classic

            run_classic()
            return

        if os.name == "nt":
            from app.utils.tray_app import run_tray_application

            run_tray_application(open_immediately="--tray" not in args)
        else:
            from app.ui.desktop import main as run_classic

            run_classic()
    except Exception as exc:  # pragma: no cover - fatal startup dialog
        try:
            import traceback

            log_path = app_root / "data" / "nova_launcher.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(traceback.format_exc() + "\n")
        except Exception:
            pass
        if sys.stdin is not None or "--tray" not in args:
            try:
                import tkinter as tk
                from tkinter import messagebox

                root = tk.Tk()
                root.withdraw()
                messagebox.showerror("NOVA Startup Error", f"Could not launch NOVA:\n{exc}")
                root.destroy()
            except Exception:
                pass
        raise


if __name__ == "__main__":
    main()
