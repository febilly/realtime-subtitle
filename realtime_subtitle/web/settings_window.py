"""Standalone Settings window subprocess (pywebview).

Runs in its own OS process (separate WinForms STA thread, separate Python GIL,
and separate WebView2 user data folder) so it can never deadlock with the main
pywebview window or freeze the main app's GUI event loop.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import threading
import time

WINDOW_TITLE = "Realtime Subtitle - Settings"
RUN_FLAG = "--run-settings-window"
MODULE = "realtime_subtitle.web.settings_window"


def _focus_existing_window_nt(title: str = WINDOW_TITLE) -> bool:
    """Bring an existing Settings window to the foreground without blocking."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False
        SW_RESTORE = 9
        user32.ShowWindowAsync(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _set_window_on_top_nt(on_top: bool, title: str = WINDOW_TITLE) -> bool:
    """Toggle TOPMOST on the Settings window asynchronously via Win32."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False
        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        SWP_ASYNCWINDOWPOS = 0x4000
        insert_after = HWND_TOPMOST if bool(on_top) else HWND_NOTOPMOST
        flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
        return bool(user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags))
    except Exception:
        return False


def _apply_dwm_dark_titlebar_nt(is_dark: bool, title: str = WINDOW_TITLE) -> None:
    """Match the native Settings title bar to the selected theme."""
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = ctypes.windll.user32.FindWindowW(None, title)
        if not hwnd:
            return
        val = ctypes.c_int(1 if is_dark else 0)
        dwm = ctypes.windll.dwmapi
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
        flags = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, flags)
    except Exception:
        pass


class SettingsWindowManager:
    """Manages the dedicated Settings pywebview child process."""

    RUN_FLAG = RUN_FLAG
    MODULE = MODULE

    def __init__(self, server_url: str, web_server=None, repo_root: str | None = None):
        self.server_url = server_url.rstrip("/")
        self.web_server = web_server
        self.repo_root = repo_root or os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def is_open(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _build_command(
        self,
        section: str = "listen",
        focus: str = "",
        on_top: bool = False,
        debug: bool = False,
    ) -> list[str]:
        args = [
            self.RUN_FLAG,
            "--url",
            self.server_url,
            "--section",
            str(section or "listen"),
            "--parent-pid",
            str(os.getpid()),
        ]
        if focus:
            args.extend(["--focus", str(focus)])
        if on_top:
            args.append("--on-top")
        if debug:
            args.append("--debug")
        if getattr(sys, "frozen", False):
            return [sys.executable, *args]
        return [sys.executable, "-m", self.MODULE, *args]

    def open(
        self,
        section: str = "listen",
        focus: str = "",
        on_top: bool = False,
        debug: bool = False,
    ) -> bool:
        sec = str(section or "listen").strip().lower() or "listen"
        foc = str(focus or "").strip().lower()
        with self._lock:
            if self.is_open():
                _focus_existing_window_nt(WINDOW_TITLE)
                return True

            kwargs: dict = {}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
            kwargs["cwd"] = self.repo_root
            try:
                self._proc = subprocess.Popen(
                    self._build_command(section=sec, focus=foc, on_top=on_top, debug=debug),
                    **kwargs,
                )
            except Exception as error:
                print(f"⚠️  Failed to launch settings window subprocess: {error}")
                self._proc = None
                return False

            try:
                from realtime_subtitle.outputs.child_job import bind_to_app_lifetime

                bind_to_app_lifetime(self._proc.pid)
            except Exception:
                pass
            return True

    def set_on_top(self, on_top: bool) -> bool:
        if not self.is_open():
            return False
        return _set_window_on_top_nt(bool(on_top), WINDOW_TITLE)

    def close(self) -> bool:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        return False


def _start_parent_watchdog(parent_pid: int | None) -> None:
    if not parent_pid or parent_pid <= 0:
        return

    def _watch():
        if os.name == "nt":
            try:
                import ctypes

                SYNCHRONIZE = 0x00100000
                INFINITE = 0xFFFFFFFF
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
                if not handle:
                    os._exit(0)
                try:
                    kernel32.WaitForSingleObject(handle, INFINITE)
                finally:
                    kernel32.CloseHandle(handle)
                os._exit(0)
            except Exception:
                pass
        while True:
            time.sleep(1.5)
            try:
                os.kill(int(parent_pid), 0)
            except OSError:
                os._exit(0)

    threading.Thread(target=_watch, daemon=True, name="settings-parent-watchdog").start()


def _storage_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    path = os.path.join(base, "RealtimeSubtitle", "settings_webview")
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        path = os.path.join(tempfile.gettempdir(), "RealtimeSubtitle_settings_webview")
        os.makedirs(path, exist_ok=True)
    return path


class SettingsWindowApi:
    def __init__(self):
        self._dirty = False
        self._window = None

    def settings_message(self, message: str) -> None:
        if message == "dirty:1":
            self._dirty = True
        elif message == "dirty:0":
            self._dirty = False
        elif message.startswith("theme:"):
            _apply_dwm_dark_titlebar_nt(message == "theme:dark")
        elif message == "close_now":
            self._dirty = False
            self._window.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Realtime Subtitle Settings Window")
    parser.add_argument(RUN_FLAG, action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--url", required=True, help="Local server URL")
    parser.add_argument("--section", default="listen", help="Initial settings section")
    parser.add_argument("--focus", default="", help="Optional setting to highlight")
    parser.add_argument("--parent-pid", type=int, default=None, help="Main server PID")
    parser.add_argument("--on-top", action="store_true", help="Keep window always on top")
    parser.add_argument("--debug", action="store_true", help="Enable WebView DevTools")
    args, _ = parser.parse_known_args(argv if argv is not None else sys.argv[1:])

    _start_parent_watchdog(args.parent_pid)
    if os.name == "nt":
        # WebView2 reads this when creating the controller, before pywebview
        # can apply the control's background. This only affects our child.
        os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = "FF161824"

    import webview

    section_slug = str(args.section or "listen").strip().lower() or "listen"
    focus_slug = str(args.focus or "").strip().lower()
    hash_fragment = f"{section_slug}?focus={focus_slug}" if focus_slug else section_slug
    target_url = f"{args.url.rstrip('/')}/settings#{hash_fragment}"
    api = SettingsWindowApi()
    win = webview.create_window(
        WINDOW_TITLE,
        target_url,
        js_api=api,
        width=860,
        height=620,
        min_size=(680, 480),
        resizable=True,
        background_color="#161824",
        on_top=False,
        text_select=True,
    )
    api._window = win

    def _on_closing():
        if api._dirty:
            # WinForms waits for this handler. Call back into the WebView after
            # returning so the UI thread is free to show the unsaved prompt.
            threading.Thread(
                target=win.evaluate_js,
                args=("window.SettingsApp?.requestClose();",),
                daemon=True,
            ).start()
            return False
        if os.name == "nt":
            try:
                import ctypes

                hwnd = ctypes.windll.user32.FindWindowW(None, WINDOW_TITLE)
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE — instant <1ms
            except Exception:
                pass
        threading.Timer(0.03, lambda: os._exit(0)).start()
        return False

    def _on_closed():
        os._exit(0)

    win.events.closing += _on_closing
    win.events.closed += _on_closed

    def _on_loaded():
        try:
            from realtime_subtitle.core import local_store

            is_dark = str(local_store.load().get("theme", "")).strip().lower() != "light"
        except Exception:
            is_dark = True
        _apply_dwm_dark_titlebar_nt(is_dark)

    win.events.loaded += _on_loaded

    start_kwargs: dict = {
        "debug": bool(args.debug),
        "private_mode": False,
        "storage_path": _storage_dir(),
    }
    if sys.platform.startswith("linux") and not os.environ.get("PYWEBVIEW_GUI"):
        import importlib.util

        if (
            importlib.util.find_spec("qtpy") is None
            and importlib.util.find_spec("gi") is not None
        ):
            start_kwargs["gui"] = "gtk"

    try:
        webview.start(**start_kwargs)
    except KeyboardInterrupt:
        pass
    finally:
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
