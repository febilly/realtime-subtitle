"""Startup check for the Microsoft Edge WebView2 Runtime (Windows only).

pywebview renders the main window with WebView2 on Windows. Without the
runtime it silently falls back to the legacy MSHTML (IE) engine, which cannot
run the UI. Before the window is created we look for the runtime and, when it
is missing, ask the user to install it automatically, download it manually, or
quit.

The dialogs use the native Win32 TaskDialog so nothing GUI-related is loaded
before pywebview starts. The only network access is the official Microsoft
download (bootstrapper / download page), and only after the user agrees.
"""

from __future__ import annotations

import ctypes
import http.client
import os
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

# Evergreen bootstrapper and download page published by Microsoft.
BOOTSTRAPPER_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
DOWNLOAD_PAGE_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"
BOOTSTRAPPER_FILENAME = "MicrosoftEdgeWebview2Setup.exe"

# pywebview (platforms/winforms.py) uses Edge Chromium when any of these
# EdgeUpdate clients reports a build of at least 86.0.622.0.
WEBVIEW2_CLIENT_GUIDS = (
    "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",  # stable runtime
    "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",  # beta
    "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}",  # dev
    "{65C35B14-6C1D-4122-AC46-7148CC9D6497}",  # canary
)
MIN_VERSION = (86, 0, 622, 0)

_HKCU = "HKEY_CURRENT_USER"
_HKLM = "HKEY_LOCAL_MACHINE"


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

def _parse_version(value) -> tuple[int, ...] | None:
    text = str(value or "").strip()
    if not text:
        return None
    parts = []
    for piece in text.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            return None
    version = tuple(parts)
    if not any(version):  # "0.0.0.0" means uninstalled
        return None
    return version


def _registry_locations() -> Iterable[tuple[str, str]]:
    for guid in WEBVIEW2_CLIENT_GUIDS:
        yield _HKCU, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"
        yield _HKLM, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{guid}"
        yield _HKLM, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"


def _read_registry_pv(hive: str, path: str) -> Optional[str]:
    import winreg

    try:
        with winreg.OpenKey(getattr(winreg, hive), path) as key:
            value, _kind = winreg.QueryValueEx(key, "pv")
            return str(value)
    except OSError:
        return None


def installed_version(
    reader: Callable[[str, str], Optional[str]] = _read_registry_pv,
) -> tuple[int, ...] | None:
    """Return the newest usable WebView2 runtime version, or None."""
    best = None
    for hive, path in _registry_locations():
        version = _parse_version(reader(hive, path))
        if version and version >= MIN_VERSION and (best is None or version > best):
            best = version
    return best


def is_installed(reader: Callable[[str, str], Optional[str]] = _read_registry_pv) -> bool:
    return installed_version(reader) is not None


def needs_check() -> bool:
    """Only the Windows WinForms/Edge Chromium backend depends on WebView2."""
    if os.name != "nt":
        return False
    forced_gui = (os.environ.get("PYWEBVIEW_GUI") or "").strip().lower()
    if forced_gui and forced_gui not in ("edgechromium", "winforms"):
        return False
    return True


# ---------------------------------------------------------------------------
# Localized text
# ---------------------------------------------------------------------------

_TEXT = {
    "zh": {
        "title": "Realtime Subtitle",
        "missing_heading": "缺少 Microsoft Edge WebView2 运行时",
        "missing_body": "程序界面需要 WebView2 运行时才能显示，但这台电脑上没有检测到它。",
        "auto": "自动安装（推荐）\n从微软官网下载并安装，一般需要一两分钟",
        "manual": "手动下载安装\n在浏览器中打开微软的下载页面",
        "exit": "退出程序",
        "manual_heading": "请在浏览器中下载并安装 WebView2",
        "manual_body": "在打开的页面中下载“常青版引导程序”（Evergreen Bootstrapper）并运行。"
                       "安装完成后点“重新检测”。\n\n如果浏览器没有打开，请手动访问：\n" + DOWNLOAD_PAGE_URL,
        "recheck": "重新检测",
        "back": "返回",
        "downloading": "正在下载 WebView2 安装程序……",
        "installing": "正在安装 WebView2 运行时……",
        "installing_body": "如果弹出用户账户控制提示，请选择“是”。",
        "failed_heading": "WebView2 安装没有完成",
        "download_failed": "下载安装程序失败：{error}\n\n可以重试，或改用手动下载。",
        "install_failed": "安装程序退出代码：{code}\n\n可以重试，或改用手动下载。",
        "install_launch_failed": "无法启动安装程序：{error}\n\n可以重试，或改用手动下载。",
        "still_missing": "安装程序已结束，但仍未检测到 WebView2 运行时。\n\n可以重试，或改用手动下载。",
        "not_detected": "仍未检测到 WebView2 运行时。安装完成后再点“重新检测”。",
        "cancel": "取消",
        "fallback_body": "程序界面需要 Microsoft Edge WebView2 运行时，但这台电脑上没有检测到它。\n\n"
                         "是：自动下载并安装\n否：在浏览器中打开下载页面\n取消：退出程序",
    },
    "ja": {
        "title": "Realtime Subtitle",
        "missing_heading": "Microsoft Edge WebView2 ランタイムが見つかりません",
        "missing_body": "画面の表示には WebView2 ランタイムが必要ですが、このパソコンでは検出されませんでした。",
        "auto": "自動インストール（推奨）\nMicrosoft の公式サイトからダウンロードしてインストールします（1〜2 分程度）",
        "manual": "手動でダウンロード\nブラウザーで Microsoft のダウンロードページを開きます",
        "exit": "終了",
        "manual_heading": "ブラウザーで WebView2 をダウンロードしてインストールしてください",
        "manual_body": "開いたページで「エバーグリーン ブートストラップ」（Evergreen Bootstrapper）をダウンロードして実行し、"
                       "完了したら「再確認」を押してください。\n\nブラウザーが開かない場合は次の URL にアクセスしてください：\n"
                       + DOWNLOAD_PAGE_URL,
        "recheck": "再確認",
        "back": "戻る",
        "downloading": "WebView2 インストーラーをダウンロードしています……",
        "installing": "WebView2 ランタイムをインストールしています……",
        "installing_body": "ユーザー アカウント制御の確認が表示されたら「はい」を選んでください。",
        "failed_heading": "WebView2 のインストールが完了しませんでした",
        "download_failed": "インストーラーのダウンロードに失敗しました：{error}\n\n再試行するか、手動でダウンロードしてください。",
        "install_failed": "インストーラーの終了コード：{code}\n\n再試行するか、手動でダウンロードしてください。",
        "install_launch_failed": "インストーラーを起動できませんでした：{error}\n\n再試行するか、手動でダウンロードしてください。",
        "still_missing": "インストーラーは終了しましたが、WebView2 ランタイムが検出されません。\n\n再試行するか、手動でダウンロードしてください。",
        "not_detected": "WebView2 ランタイムはまだ検出されません。インストール完了後に「再確認」を押してください。",
        "cancel": "キャンセル",
        "fallback_body": "画面の表示には Microsoft Edge WebView2 ランタイムが必要ですが、検出されませんでした。\n\n"
                         "はい：自動でダウンロードしてインストール\nいいえ：ブラウザーでダウンロードページを開く\nキャンセル：終了",
    },
    "en": {
        "title": "Realtime Subtitle",
        "missing_heading": "Microsoft Edge WebView2 Runtime is missing",
        "missing_body": "The app window needs the WebView2 Runtime, but it was not found on this computer.",
        "auto": "Install automatically (recommended)\nDownload and install it from Microsoft; usually takes a minute or two",
        "manual": "Download manually\nOpen Microsoft's download page in your browser",
        "exit": "Quit",
        "manual_heading": "Download and install WebView2 in your browser",
        "manual_body": "On the page that opened, download the Evergreen Bootstrapper and run it. "
                       "Click \"Check again\" when the installation has finished.\n\n"
                       "If no browser opened, visit:\n" + DOWNLOAD_PAGE_URL,
        "recheck": "Check again",
        "back": "Back",
        "downloading": "Downloading the WebView2 installer...",
        "installing": "Installing the WebView2 Runtime...",
        "installing_body": "If a User Account Control prompt appears, choose \"Yes\".",
        "failed_heading": "WebView2 installation did not complete",
        "download_failed": "Failed to download the installer: {error}\n\nYou can retry or download it manually.",
        "install_failed": "The installer exited with code {code}.\n\nYou can retry or download it manually.",
        "install_launch_failed": "Could not start the installer: {error}\n\nYou can retry or download it manually.",
        "still_missing": "The installer finished, but the WebView2 Runtime is still not detected.\n\n"
                         "You can retry or download it manually.",
        "not_detected": "The WebView2 Runtime is still not detected. Click \"Check again\" after installing it.",
        "cancel": "Cancel",
        "fallback_body": "The app window needs the Microsoft Edge WebView2 Runtime, but it was not found.\n\n"
                         "Yes: download and install it automatically\nNo: open the download page in your browser\n"
                         "Cancel: quit",
    },
}


def ui_language() -> str:
    code = ""
    if os.name == "nt":
        try:
            import locale

            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            code = locale.windows_locale.get(lang_id, "")
        except Exception:
            code = ""
    primary = code.replace("-", "_").split("_", 1)[0].lower()
    return primary if primary in _TEXT else "en"


# ---------------------------------------------------------------------------
# Native dialogs
# ---------------------------------------------------------------------------

CHOICE_AUTO = "auto"
CHOICE_MANUAL = "manual"
CHOICE_EXIT = "exit"
CHOICE_RECHECK = "recheck"
CHOICE_BACK = "back"

_ID_AUTO = 1001
_ID_MANUAL = 1002
_ID_EXIT = 1003
_ID_RECHECK = 1004
_ID_BACK = 1005
_IDCANCEL = 2

_TDF_ALLOW_DIALOG_CANCELLATION = 0x0008
_TDF_USE_COMMAND_LINKS = 0x0010
_TDF_SHOW_MARQUEE_PROGRESS_BAR = 0x0400
_TDF_CALLBACK_TIMER = 0x0800
_TDF_SIZE_TO_CONTENT = 0x01000000
_TDCBF_CANCEL_BUTTON = 0x0008
_TDN_CREATED = 0
_TDN_TIMER = 4
_TDM_CLICK_BUTTON = 0x0400 + 102
_TDM_SET_PROGRESS_BAR_MARQUEE = 0x0400 + 107

_TD_WARNING_ICON = 0xFFFF
_TD_ERROR_ICON = 0xFFFE
_TD_INFORMATION_ICON = 0xFFFD

_MB_YESNOCANCEL = 0x3
_MB_ICONWARNING = 0x30
_MB_SETFOREGROUND = 0x10000
_IDYES = 6
_IDNO = 7

_COMCTL6_MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <dependency>
    <dependentAssembly>
      <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0"
        processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>
    </dependentAssembly>
  </dependency>
</assembly>
"""


if os.name == "nt":
    from ctypes import wintypes

    class _TaskDialogButton(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("nButtonID", ctypes.c_int), ("pszButtonText", wintypes.LPCWSTR)]

    _TaskDialogCallback = ctypes.WINFUNCTYPE(
        ctypes.c_long, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, ctypes.c_ssize_t,
    )

    class _TaskDialogConfig(ctypes.Structure):
        _pack_ = 1
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("hwndParent", wintypes.HWND),
            ("hInstance", wintypes.HINSTANCE),
            ("dwFlags", ctypes.c_int),
            ("dwCommonButtons", ctypes.c_int),
            ("pszWindowTitle", wintypes.LPCWSTR),
            ("pszMainIcon", ctypes.c_void_p),
            ("pszMainInstruction", wintypes.LPCWSTR),
            ("pszContent", wintypes.LPCWSTR),
            ("cButtons", wintypes.UINT),
            ("pButtons", ctypes.POINTER(_TaskDialogButton)),
            ("nDefaultButton", ctypes.c_int),
            ("cRadioButtons", wintypes.UINT),
            ("pRadioButtons", ctypes.POINTER(_TaskDialogButton)),
            ("nDefaultRadioButton", ctypes.c_int),
            ("pszVerificationText", wintypes.LPCWSTR),
            ("pszExpandedInformation", wintypes.LPCWSTR),
            ("pszExpandedControlText", wintypes.LPCWSTR),
            ("pszCollapsedControlText", wintypes.LPCWSTR),
            ("pszFooterIcon", ctypes.c_void_p),
            ("pszFooter", wintypes.LPCWSTR),
            ("pfCallback", _TaskDialogCallback),
            ("lpCallbackData", ctypes.c_ssize_t),
            ("cxWidth", wintypes.UINT),
        ]

    class _ActCtxW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.ULONG),
            ("dwFlags", wintypes.DWORD),
            ("lpSource", wintypes.LPCWSTR),
            ("wProcessorArchitecture", wintypes.USHORT),
            ("wLangId", wintypes.USHORT),
            ("lpAssemblyDirectory", wintypes.LPCWSTR),
            ("lpResourceName", wintypes.LPCWSTR),
            ("lpApplicationName", wintypes.LPCWSTR),
            ("hModule", wintypes.HMODULE),
        ]

    class _ShellExecuteInfoW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]


@dataclass
class _Button:
    button_id: int
    text: str


class NativeDialogs:
    """TaskDialog-based prompts, with a MessageBox fallback for the main question."""

    def __init__(self, lang: str | None = None):
        self.text = _TEXT[lang or ui_language()]
        self._task_dialog = None
        try:
            ctypes.windll.user32.SetProcessDPIAware()  # pywebview makes the same call later
        except Exception:
            pass
        try:
            self._task_dialog = self._load_task_dialog()
        except Exception as error:
            print(f"⚠️  TaskDialog unavailable, using MessageBox: {error}")

    # -- comctl32 v6 -------------------------------------------------------
    def _load_task_dialog(self):
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateActCtxW.restype = wintypes.HANDLE
        kernel32.CreateActCtxW.argtypes = [ctypes.POINTER(_ActCtxW)]
        kernel32.ActivateActCtx.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t)]
        kernel32.DeactivateActCtx.argtypes = [wintypes.DWORD, ctypes.c_size_t]

        manifest_path = os.path.join(tempfile.gettempdir(), "realtime-subtitle-comctl6.manifest")
        with open(manifest_path, "w", encoding="utf-8") as handle:
            handle.write(_COMCTL6_MANIFEST)

        actctx = _ActCtxW()
        actctx.cbSize = ctypes.sizeof(_ActCtxW)
        actctx.lpSource = manifest_path
        handle = kernel32.CreateActCtxW(ctypes.byref(actctx))
        if not handle or handle == wintypes.HANDLE(-1).value:
            raise OSError(ctypes.get_last_error(), "CreateActCtxW failed")
        self._actctx = handle
        self._kernel32 = kernel32
        with self._activated():
            comctl32 = ctypes.WinDLL("comctl32.dll")
            func = comctl32.TaskDialogIndirect
        func.restype = ctypes.c_long
        func.argtypes = [
            ctypes.POINTER(_TaskDialogConfig),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(wintypes.BOOL),
        ]
        return func

    class _Activation:
        def __init__(self, owner):
            self.owner = owner
            self.cookie = ctypes.c_size_t(0)

        def __enter__(self):
            if not self.owner._kernel32.ActivateActCtx(self.owner._actctx, ctypes.byref(self.cookie)):
                self.cookie = None
            return self

        def __exit__(self, *_exc):
            if self.cookie is not None:
                self.owner._kernel32.DeactivateActCtx(0, self.cookie.value)
            return False

    def _activated(self):
        return NativeDialogs._Activation(self)

    def _show(
        self,
        heading: str,
        body: str,
        buttons: list[_Button],
        *,
        icon: int = _TD_WARNING_ICON,
        command_links: bool = False,
        marquee: bool = False,
        cancel_button: bool = False,
        poll: Callable[[], bool] | None = None,
    ) -> int:
        """Show a TaskDialog and return the clicked button id.

        When ``poll`` is given, it runs every timer tick; returning True closes
        the dialog with IDCANCEL-like result ``0``.
        """
        if self._task_dialog is None:
            raise RuntimeError("TaskDialog unavailable")

        array = (_TaskDialogButton * max(1, len(buttons)))()
        for index, button in enumerate(buttons):
            array[index].nButtonID = button.button_id
            array[index].pszButtonText = button.text

        finished = {"by_poll": False}

        def callback(hwnd, notification, wparam, lparam, _data):
            if notification == _TDN_CREATED:
                if marquee:
                    ctypes.windll.user32.SendMessageW(hwnd, _TDM_SET_PROGRESS_BAR_MARQUEE, 1, 30)
                try:
                    ctypes.windll.user32.SetForegroundWindow(hwnd)
                except Exception:
                    pass
            elif notification == _TDN_TIMER and poll is not None and not finished["by_poll"]:
                try:
                    done = poll()
                except Exception:
                    done = True
                if done:
                    finished["by_poll"] = True
                    ctypes.windll.user32.PostMessageW(hwnd, _TDM_CLICK_BUTTON, _IDCANCEL, 0)
            return 0

        config = _TaskDialogConfig()
        config.cbSize = ctypes.sizeof(_TaskDialogConfig)
        # Esc / the close button return IDCANCEL, which callers treat as quit or cancel.
        flags = _TDF_SIZE_TO_CONTENT | _TDF_ALLOW_DIALOG_CANCELLATION
        if command_links:
            flags |= _TDF_USE_COMMAND_LINKS
        if marquee:
            flags |= _TDF_SHOW_MARQUEE_PROGRESS_BAR
        if poll is not None:
            flags |= _TDF_CALLBACK_TIMER
        config.dwFlags = flags
        config.dwCommonButtons = _TDCBF_CANCEL_BUTTON if cancel_button else 0
        config.pszWindowTitle = self.text["title"]
        config.pszMainIcon = icon
        config.pszMainInstruction = heading
        config.pszContent = body
        config.cButtons = len(buttons)
        config.pButtons = ctypes.cast(array, ctypes.POINTER(_TaskDialogButton)) if buttons else None
        config.nDefaultButton = buttons[0].button_id if buttons else 0
        config.pfCallback = _TaskDialogCallback(callback)

        clicked = ctypes.c_int(0)
        with self._activated():
            hr = self._task_dialog(ctypes.byref(config), ctypes.byref(clicked), None, None)
        if hr != 0:
            raise OSError(hr, "TaskDialogIndirect failed")
        if finished["by_poll"]:
            return 0
        return clicked.value

    # -- prompts -----------------------------------------------------------
    def ask_missing(self, note: str | None = None) -> str:
        t = self.text
        body = t["missing_body"] if not note else f"{note}\n\n{t['missing_body']}"
        if self._task_dialog is not None:
            try:
                result = self._show(
                    t["missing_heading"], body,
                    [_Button(_ID_AUTO, t["auto"]), _Button(_ID_MANUAL, t["manual"]), _Button(_ID_EXIT, t["exit"])],
                    command_links=True,
                )
                return {_ID_AUTO: CHOICE_AUTO, _ID_MANUAL: CHOICE_MANUAL}.get(result, CHOICE_EXIT)
            except Exception as error:
                print(f"⚠️  TaskDialog failed, using MessageBox: {error}")
        fallback = t["fallback_body"] if not note else f"{note}\n\n{t['fallback_body']}"
        result = ctypes.windll.user32.MessageBoxW(
            None, fallback, t["title"], _MB_YESNOCANCEL | _MB_ICONWARNING | _MB_SETFOREGROUND)
        return {_IDYES: CHOICE_AUTO, _IDNO: CHOICE_MANUAL}.get(result, CHOICE_EXIT)

    def ask_after_manual(self, note: str | None = None) -> str:
        t = self.text
        body = t["manual_body"] if not note else f"{note}\n\n{t['manual_body']}"
        if self._task_dialog is not None:
            try:
                result = self._show(
                    t["manual_heading"], body,
                    [_Button(_ID_RECHECK, t["recheck"]), _Button(_ID_BACK, t["back"]), _Button(_ID_EXIT, t["exit"])],
                    icon=_TD_INFORMATION_ICON,
                )
                return {_ID_RECHECK: CHOICE_RECHECK, _ID_BACK: CHOICE_BACK}.get(result, CHOICE_EXIT)
            except Exception as error:
                print(f"⚠️  TaskDialog failed, using MessageBox: {error}")
        result = ctypes.windll.user32.MessageBoxW(
            None, body, t["title"], 0x1 | 0x40 | _MB_SETFOREGROUND)  # MB_OKCANCEL | MB_ICONINFORMATION
        return CHOICE_RECHECK if result == 1 else CHOICE_EXIT

    def wait_with_progress(self, heading: str, body: str, done: Callable[[], bool]) -> bool:
        """Show a marquee dialog until ``done()``; return False if the user cancelled."""
        if self._task_dialog is not None:
            try:
                result = self._show(
                    heading, body, [], icon=_TD_INFORMATION_ICON,
                    marquee=True, cancel_button=True, poll=done,
                )
                return result == 0
            except Exception as error:
                print(f"⚠️  Progress dialog failed: {error}")
        print(heading)
        while not done():
            time.sleep(0.2)
        return True

    def show_error(self, message: str) -> None:
        # Errors are shown as a note on the next "missing" prompt; nothing to do here.
        print(f"⚠️  {message}")


# ---------------------------------------------------------------------------
# Download / install
# ---------------------------------------------------------------------------

class _Cancelled(Exception):
    pass


_REDIRECT_STATUSES = (301, 302, 303, 307, 308)


def _connection_for(parts) -> http.client.HTTPConnection:
    """Direct connection, or a CONNECT tunnel through the system/env HTTPS proxy."""
    host = parts.hostname or ""
    https = parts.scheme == "https"
    port = parts.port or (443 if https else 80)
    proxy = None
    try:
        if not urllib.request.proxy_bypass(host):
            proxy = urllib.request.getproxies().get(parts.scheme)
    except Exception:
        proxy = None
    if proxy and https:
        proxy_parts = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        conn = http.client.HTTPSConnection(proxy_parts.hostname, proxy_parts.port or 80, timeout=30)
        conn.set_tunnel(host, port)
        return conn
    if https:
        return http.client.HTTPSConnection(host, port, timeout=30)
    return http.client.HTTPConnection(host, port, timeout=30)


def _open(url: str, headers: dict, max_redirects: int = 5):
    # urllib always sends "Connection: close", and with it the Microsoft CDN has been
    # seen cutting off the end of the file. A plain keep-alive request arrives intact.
    for _ in range(max_redirects + 1):
        parts = urllib.parse.urlsplit(url)
        conn = _connection_for(parts)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        conn.request("GET", target, headers=headers)
        response = conn.getresponse()
        if response.status in _REDIRECT_STATUSES:
            location = response.getheader("Location")
            response.read()
            conn.close()
            if not location:
                raise OSError(f"HTTP {response.status} without Location")
            url = urllib.parse.urljoin(url, location)
            continue
        if response.status not in (200, 206):
            conn.close()
            raise OSError(f"HTTP {response.status} {response.reason}")
        return conn, response
    raise OSError("too many redirects")


def _download_once(url: str, partial: str, cancel: threading.Event) -> tuple[int, int | None]:
    """Append to ``partial`` (resuming with Range); return (bytes on disk, total size)."""
    done = os.path.getsize(partial) if os.path.exists(partial) else 0
    headers = {"User-Agent": "RealtimeSubtitle"}
    if done:
        headers["Range"] = f"bytes={done}-"
    conn, response = _open(url, headers)
    try:
        length = response.getheader("Content-Length")
        length = int(length) if length and length.isdigit() else None
        if done and response.status == 206:
            total = done + length if length is not None else None
            mode = "ab"
        else:
            done, total, mode = 0, length, "wb"
        with open(partial, mode) as out:
            while True:
                if cancel.is_set():
                    raise _Cancelled()
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
    finally:
        conn.close()
    return done, total


def _download(url: str, target: str, cancel: threading.Event, attempts: int = 5) -> None:
    partial = target + ".part"
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            done, total = _download_once(url, partial, cancel)
            # A dropped connection ends the read loop quietly; never run a truncated installer.
            if done and (total is None or done == total):
                os.replace(partial, target)
                return
            last_error = OSError(f"incomplete download ({done}/{total} bytes)")
        except _Cancelled:
            raise
        except Exception as error:
            last_error = error
        print(f"⚠️  WebView2 installer download attempt {attempt}/{attempts} failed: {last_error}")
        if cancel.wait(1.0):
            raise _Cancelled()
    raise last_error or OSError("download failed")


def _launch_installer(path: str) -> int:
    """Start the bootstrapper (elevating if it asks to) and return its process handle."""
    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SEE_MASK_NOASYNC = 0x00000100
    SEE_MASK_FLAG_NO_UI = 0x00000400  # report errors to us instead of a shell message box
    info = _ShellExecuteInfoW()
    info.cbSize = ctypes.sizeof(_ShellExecuteInfoW)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "open"
    info.lpFile = path
    info.lpParameters = "/silent /install"
    info.nShow = 1
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfoW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    if not shell32.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        raise ctypes.WinError(ctypes.get_last_error())
    return info.hProcess


def _process_exit_code(handle) -> int | None:
    """Return the exit code, or None while the process is still running."""
    kernel32 = ctypes.windll.kernel32
    if kernel32.WaitForSingleObject(wintypes.HANDLE(handle), 0) != 0:
        return None
    code = wintypes.DWORD(0)
    kernel32.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code))
    return code.value


def auto_install(dialogs: NativeDialogs) -> str | None:
    """Download and run the bootstrapper. Return an error note, '' on cancel, None on success."""
    t = dialogs.text
    workdir = tempfile.mkdtemp(prefix="rs-webview2-")
    installer = os.path.join(workdir, BOOTSTRAPPER_FILENAME)

    cancel = threading.Event()
    outcome: dict = {}

    def worker():
        try:
            _download(BOOTSTRAPPER_URL, installer, cancel)
            outcome["ok"] = True
        except _Cancelled:
            outcome["cancelled"] = True
        except Exception as error:  # network / disk errors
            outcome["error"] = error

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    print("⬇️  Downloading WebView2 Runtime bootstrapper...")
    if not dialogs.wait_with_progress(t["downloading"], "", lambda: not thread.is_alive()):
        cancel.set()
        return ""
    if "error" in outcome:
        return t["download_failed"].format(error=outcome["error"])
    if not outcome.get("ok"):
        return ""

    print("📦 Running WebView2 Runtime installer...")
    try:
        process = _launch_installer(installer)
    except OSError as error:
        if getattr(error, "winerror", None) == 1223:  # ERROR_CANCELLED: UAC declined
            return ""
        return t["install_launch_failed"].format(error=error)

    state: dict = {}

    def installer_done() -> bool:
        code = _process_exit_code(process)
        if code is None:
            return False
        state["code"] = code
        return True

    try:
        if not dialogs.wait_with_progress(t["installing"], t["installing_body"], installer_done):
            return ""  # user stopped waiting; the installer keeps running on its own
    finally:
        ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(process))

    code = state.get("code", 0)
    if code != 0 and not is_installed():
        return t["install_failed"].format(code=f"0x{code & 0xFFFFFFFF:08X}")
    return None


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def ensure_webview2_runtime(
    *,
    dialogs_factory: Callable[[], NativeDialogs] = NativeDialogs,
    detector: Callable[[], bool] = is_installed,
    installer: Callable[[NativeDialogs], str | None] = auto_install,
    open_url: Callable[[str], object] = webbrowser.open,
) -> bool:
    """Return True when the app can continue, False when the user chose to quit."""
    if detector():
        return True

    print("⚠️  Microsoft Edge WebView2 Runtime not found")
    dialogs = dialogs_factory()
    note: str | None = None
    while True:
        choice = dialogs.ask_missing(note)
        note = None
        if choice == CHOICE_AUTO:
            error = installer(dialogs)
            if detector():
                print("✅ WebView2 Runtime installed")
                return True
            if error is None:
                error = dialogs.text["still_missing"]
            if error:
                dialogs.show_error(error)
                note = error
            continue
        if choice == CHOICE_MANUAL:
            try:
                open_url(DOWNLOAD_PAGE_URL)
            except Exception as error:
                print(f"⚠️  Failed to open browser: {error}")
            manual_note = None
            while True:
                manual_choice = dialogs.ask_after_manual(manual_note)
                if manual_choice == CHOICE_BACK:
                    break
                if manual_choice != CHOICE_RECHECK:
                    return False
                if detector():
                    print("✅ WebView2 Runtime detected")
                    return True
                manual_note = dialogs.text["not_detected"]
            continue
        return False
