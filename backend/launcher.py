from __future__ import annotations

import argparse
import os
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any


def _ensure_stdio_for_windowed() -> Path | None:
    """Under pythonw.exe or PyInstaller --noconsole on Windows, sys.stdout/stderr are None,
    which crashes uvicorn's logging formatter (isatty). Redirect them safely to a log file.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return None
    log_path = Path(tempfile.gettempdir()) / "tracelens_gui.log"
    try:
        fh = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = fh  # type: ignore[assignment]
        return log_path
    except Exception:
        devnull = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = devnull  # type: ignore[assignment]
        if sys.stderr is None:
            sys.stderr = devnull  # type: ignore[assignment]
        return None


def _pick_port(host: str, preferred: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, preferred))
            return preferred
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def _wait_for_health(url: str, timeout_s: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=0.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.12)
    return False


def _find_icon_file(filename: str) -> Path | None:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = Path(getattr(sys, "_MEIPASS"))
        candidates.append(meipass / "assets" / filename)
    here = Path(__file__).resolve().parent
    candidates.append(here.parent / "build_scripts" / filename)
    candidates.append(here / "assets" / filename)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _apply_windows_app_identity_and_icon(ico_path: Path | None) -> None:
    """Give Windows a dedicated AppUserModelID so TraceLens gets its own taskbar icon instead of Python IDLE."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TheObserver.TraceLens.Desktop")
    except Exception:
        pass


def _apply_windows_window_chrome(ico_path: Path | None) -> None:
    """Apply dark title bar and explicit Win32 WM_SETICON (big + small) to the TraceLens window on Windows."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "TraceLens")
        if not hwnd:
            return
        # Windows 10/11 dark title bar (DWMWA_USE_IMMERSIVE_DARK_MODE = 20)
        dark = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        if ico_path and ico_path.is_file():
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            LR_DEFAULTSIZE = 0x0040
            WM_SETICON = 0x0080
            hicon_big = user32.LoadImageW(0, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
            hicon_small = user32.LoadImageW(0, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            if not hicon_big:
                hicon_big = user32.LoadImageW(0, str(ico_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, hicon_big)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
    except Exception:
        pass


def _load_tray_image() -> Any:
    from PIL import Image, ImageDraw

    cand = _find_icon_file("tracelens_512.png")
    if cand is not None:
        try:
            return Image.open(cand).convert("RGBA").resize((64, 64))
        except Exception:
            pass

    # Fallback geometric icon drawn on the fly
    img = Image.new("RGBA", (64, 64), (13, 17, 23, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse([10, 10, 44, 44], outline=(88, 166, 255, 255), width=5)
    draw.line([(40, 40), (54, 54)], fill=(88, 166, 255, 255), width=6)
    return img


def _run_desktop_gui(url: str, server: Any, start_hidden: bool) -> bool:
    """Launch native OS WebView window with system tray hide-to-tray support.
    Returns True if native GUI ran cleanly, or False if unavailable (e.g. headless Linux).
    """
    ico_path = _find_icon_file("tracelens.ico")
    _apply_windows_app_identity_and_icon(ico_path)
    try:
        import webview  # type: ignore[import-untyped]
    except Exception:
        return False

    quitting = threading.Event()
    tray_icon_holder: list[Any] = []

    window = webview.create_window(
        title="TraceLens",
        url=url,
        width=1360,
        height=880,
        min_size=(960, 640),
        background_color="#0d1117",
        hidden=start_hidden,
    )

    def show_window(_icon: Any = None, _item: Any = None) -> None:
        try:
            window.show()
            window.restore()
        except Exception:
            pass

    def hide_window(_icon: Any = None, _item: Any = None) -> None:
        try:
            window.hide()
        except Exception:
            pass

    def reload_window(_icon: Any = None, _item: Any = None) -> None:
        try:
            window.load_url(url)
        except Exception:
            pass

    def open_in_browser(_icon: Any = None, _item: Any = None) -> None:
        webbrowser.open(url)

    def quit_app(_icon: Any = None, _item: Any = None) -> None:
        quitting.set()
        for ic in tray_icon_holder:
            try:
                ic.stop()
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            pass
        server.should_exit = True

    def on_closing() -> bool:
        if quitting.is_set():
            return True
        # Hide to system tray instead of exiting (keeps Live Tail running off the taskbar)
        if tray_icon_holder:
            try:
                window.hide()
                return False
            except Exception:
                return True
        return True

    window.events.closing += on_closing
    window.events.shown += lambda: _apply_windows_window_chrome(ico_path)

    def _start_tray() -> None:
        try:
            import pystray  # type: ignore[import-untyped]

            menu = pystray.Menu(
                pystray.MenuItem("Show TraceLens", show_window, default=True),
                pystray.MenuItem("Hide to Tray", hide_window),
                pystray.MenuItem("Reload UI", reload_window),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Open in Browser", open_in_browser),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit TraceLens", quit_app),
            )
            icon = pystray.Icon("TraceLens", _load_tray_image(), "TraceLens (Click to Show)", menu)
            tray_icon_holder.append(icon)
            icon.run()
        except Exception:
            # If system tray is unavailable (e.g. minimal WM), closing X simply exits cleanly
            pass

    tray_thread = threading.Thread(target=_start_tray, daemon=True)
    tray_thread.start()

    try:
        webview.start(debug=False, icon=str(ico_path) if ico_path else None)
    except Exception as exc:
        print(f"Native WebView error: {type(exc).__name__}: {exc}", flush=True)
        for ic in tray_icon_holder:
            try:
                ic.stop()
            except Exception:
                pass
        return False
    finally:
        quitting.set()
        for ic in tray_icon_holder:
            try:
                ic.stop()
            except Exception:
                pass
        server.should_exit = True
    return True


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="TraceLens",
        description="TraceLens — Offline JSONL & AI Agent-Trace Inspector, Repair Workbench, and MCP Server",
    )
    parser.add_argument("--mcp", action="store_true", help="Run as a stdio JSON-RPC 2.0 MCP server (10 tools)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765; auto-picks free port if busy)")
    parser.add_argument("--browser", action="store_true", help="Open in default web browser instead of native desktop window")
    parser.add_argument("--tray", action="store_true", help="Start native desktop app hidden in the system tray")
    parser.add_argument("--no-browser", action="store_true", help="Run headless HTTP server without opening GUI or browser")
    args = parser.parse_args()

    if args.mcp:
        from app.mcp_server import main as mcp_main

        mcp_main()
        return

    _ensure_stdio_for_windowed()

    import uvicorn
    from app.main import app

    port = _pick_port(args.host, args.port)
    url = f"http://{args.host}:{port}"
    print(f"TraceLens starting on {url} (100% offline, local-only)", flush=True)

    if args.no_browser or args.browser:
        if args.browser:
            def _open_later() -> None:
                if _wait_for_health(url):
                    webbrowser.open(url)
            threading.Thread(target=_open_later, daemon=True).start()
        print("Press Ctrl+C to stop.", flush=True)
        uvicorn.run(app, host=args.host, port=port, log_level="warning", log_config=None)
        return

    config = uvicorn.Config(app, host=args.host, port=port, log_level="warning", log_config=None)
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()

    if not _wait_for_health(url):
        print(f"Warning: server health check timed out on {url}", flush=True)
    ran_native = _run_desktop_gui(url, server, start_hidden=args.tray)
    if not ran_native:
        print("Native WebView unavailable; falling back to browser mode.")
        webbrowser.open(url)
        try:
            srv_thread.join()
        except KeyboardInterrupt:
            server.should_exit = True
    else:
        srv_thread.join(timeout=3.0)


if __name__ == "__main__":
    main()
