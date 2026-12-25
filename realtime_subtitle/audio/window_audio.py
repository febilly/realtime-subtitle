"""Windows application loopback, using the system WASAPI API (no extra DLLs).

Captures the selected window's process tree, not its pixels or other apps.
Requires an updated Windows 10 2004 (build 19041+) or Windows 11. Microsoft
documents build 20348+, but the runtime implementation was backported to
updated Windows 10 2004+ builds, so we verify support with a cached probe.
See Microsoft's ApplicationLoopback sample:
https://learn.microsoft.com/en-us/samples/microsoft/windows-classic-samples/applicationloopbackaudio-sample/
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import time
import uuid

import numpy as np

# Native COM references are invisible to Python's GC. Keep callback thunks
# alive until the final Release, including callbacks that arrive after timeout.
_activations = {}

_MIN_WINDOWS_BUILD = 19041  # Windows 10 2004 (earliest build with backported process loopback)
_PROBE_TIMEOUT_SECONDS = 3.0
_AUDCLNT_E_SERVICE_NOT_RUNNING = 0x8889001D

_windows_support_lock = threading.Lock()
_windows_support_cache: bool | None = None


def _reset_support_cache() -> None:
    """Clear the cached Windows capability probe result (for tests)."""
    global _windows_support_cache
    with _windows_support_lock:
        _windows_support_cache = None


def _probe_windows_process_loopback() -> tuple[bool, bool]:
    """Probe WASAPI process loopback on a dedicated MTA thread.

    Returns (supported, cacheable). Running on a fresh thread avoids COM
    apartment conflicts (RPC_E_CHANGED_MODE) when callers run on an STA thread.
    """
    outcome = {"supported": False, "cacheable": True}

    def worker():
        ole = None
        com_initialized = False
        resources = None
        try:
            ole = C.WinDLL("ole32")
            ole.CoInitializeEx.argtypes = [C.c_void_p, W.DWORD]
            _check(ole.CoInitializeEx(None, 0))  # MTA
            com_initialized = True
            resources = _open_windows_loopback(
                os.getpid(),
                16000,
                timeout=_PROBE_TIMEOUT_SECONDS,
                start=False,
            )
            outcome["supported"] = True
            outcome["cacheable"] = True
        except OSError as error:
            outcome["supported"] = False
            hr = getattr(error, "hresult", None)
            outcome["cacheable"] = hr != _AUDCLNT_E_SERVICE_NOT_RUNNING
        except Exception:
            outcome["supported"] = False
            outcome["cacheable"] = True
        finally:
            if resources is not None:
                _close_windows_loopback(resources, stop=False)
            if com_initialized and ole is not None:
                ole.CoUninitialize()

    thread = threading.Thread(target=worker, name="WasapiProcessLoopbackProbe", daemon=True)
    thread.start()
    thread.join(timeout=_PROBE_TIMEOUT_SECONDS + 1.0)
    if thread.is_alive():
        return False, True
    return outcome["supported"], outcome["cacheable"]


def supported() -> bool:
    if sys.platform == "win32":
        if sys.getwindowsversion().build < _MIN_WINDOWS_BUILD:
            return False
        global _windows_support_cache
        cached = _windows_support_cache
        if cached is not None:
            return cached
        with _windows_support_lock:
            if _windows_support_cache is not None:
                return _windows_support_cache
            ok, cacheable = _probe_windows_process_loopback()
            if cacheable:
                _windows_support_cache = ok
            return ok
    if sys.platform.startswith("linux"):
        return bool(shutil.which("pactl") and shutil.which("parec"))
    return False


def _libraries():
    user = C.WinDLL("user32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
    user.IsWindowVisible.argtypes = [W.HWND]
    user.GetWindowTextLengthW.argtypes = [W.HWND]
    user.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, C.c_int]
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
    kernel.GetProcessTimes.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [W.HANDLE]
    return user, kernel


def _process_identity(kernel, pid):
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        name = C.create_unicode_buffer(32768)
        size = W.DWORD(len(name))
        times = [W.FILETIME() for _ in range(4)]
        if not kernel.QueryFullProcessImageNameW(handle, 0, name, C.byref(size)):
            return None
        if not kernel.GetProcessTimes(handle, *(C.byref(t) for t in times)):
            return None
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return {"executable": name.value, "created": str(created)}
    finally:
        kernel.CloseHandle(handle)


def _linux_process_identity(pid: int, fallback_binary: str, fallback_id: str) -> tuple[str, str]:
    executable = fallback_binary or "unknown"
    created = fallback_id
    if pid <= 0:
        return executable, created
    try:
        executable = os.readlink(f"/proc/{pid}/exe") or executable
    except OSError:
        pass
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as handle:
            stat_text = handle.read()
        rparen = stat_text.rfind(")")
        if rparen >= 0:
            fields = stat_text[rparen + 2 :].split()
            # Field 22 in /proc/<pid>/stat is index 19 after the comm field.
            if len(fields) > 19:
                created = fields[19]
    except OSError:
        pass
    return executable, created


def _list_linux_windows() -> list[dict]:
    try:
        completed = subprocess.run(
            ["pactl", "--format=json", "list", "sink-inputs"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except Exception:
        return []
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        inputs = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return []
    if not isinstance(inputs, list):
        return []

    own_pid = os.getpid()
    result = []
    for item in inputs:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        if index is None:
            continue
        props = item.get("properties") or {}
        if not isinstance(props, dict):
            continue
        try:
            pid = int(props.get("application.process.id") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid == own_pid:
            continue

        binary = str(props.get("application.process.binary") or "").strip()
        app_name = str(props.get("application.name") or "").strip()
        media_name = str(props.get("media.name") or "").strip()
        if os.path.basename(binary) in ("parec", "pacat"):
            continue

        executable, created = _linux_process_identity(pid, binary or app_name, str(index))
        exe_label = os.path.basename(executable) if executable else ""
        base_name = app_name or exe_label
        if media_name and base_name and media_name.casefold() != base_name.casefold():
            title = f"{base_name} - {media_name}"
        else:
            title = base_name or media_name
        title = title.strip()
        if not title:
            continue

        result.append({
            "hwnd": str(index),
            "pid": pid,
            "title": title,
            "executable": executable,
            "created": created,
        })
    return sorted(result, key=lambda item: item["title"].casefold())


def list_windows() -> list[dict]:
    if not supported():
        return []
    if sys.platform.startswith("linux"):
        return _list_linux_windows()
    user, kernel = _libraries()
    result = []
    callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

    @callback_type
    def visit(hwnd, _):
        if not user.IsWindowVisible(hwnd):
            return True
        length = user.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        title = C.create_unicode_buffer(length + 1)
        user.GetWindowTextW(hwnd, title, len(title))
        pid = W.DWORD()
        user.GetWindowThreadProcessId(hwnd, C.byref(pid))
        identity = _process_identity(kernel, pid.value)
        if identity and pid.value != os.getpid() and title.value.strip():
            result.append({"hwnd": str(hwnd), "pid": pid.value,
                           "title": title.value, **identity})
        return True

    user.EnumWindows.argtypes = [callback_type, W.LPARAM]
    user.EnumWindows(visit, 0)
    return sorted(result, key=lambda item: item["title"].casefold())


def resolve_window(selection, *, restore=False):
    """Validate a live identity, or restore by path/title then by path alone."""
    if not isinstance(selection, dict):
        return None
    windows = list_windows()
    if restore:
        executable = str(selection.get("executable", "")).casefold()
        if not executable:
            return None
        candidates = [item for item in windows if item["executable"].casefold() == executable]
        return next((item for item in candidates if item["title"] == selection.get("title")),
                    candidates[0] if candidates else None)
    return next((item for item in windows
                 if all(str(item[key]) == str(selection.get(key, ""))
                        for key in ("hwnd", "pid", "created", "executable"))), None)


class GUID(C.Structure):
    _fields_ = [("data", C.c_ubyte * 16)]

    def __init__(self, value):
        super().__init__((C.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))


def _call(pointer, index, result_type, arg_types, *args):
    table = C.cast(pointer, C.POINTER(C.POINTER(C.c_void_p))).contents
    function = C.WINFUNCTYPE(result_type, C.c_void_p, *arg_types)(table[index])
    return function(pointer, *args)


def _check(hr):
    if hr < 0:
        code = hr & 0xffffffff
        error = OSError(f"WASAPI HRESULT 0x{code:08X}")
        error.hresult = code
        raise error


def _close_windows_loopback(resources: dict, *, stop: bool) -> None:
    client = resources.get("client")
    capture = resources.get("capture")
    operation = resources.get("operation")
    activation = resources.get("activation")
    if stop and client and client.value:
        try:
            _call(client, 11, C.c_long, [])  # Stop
        except Exception:
            pass
    for pointer in (capture, client, operation):
        if pointer and pointer.value:
            _call(pointer, 2, W.ULONG, [])
            pointer.value = None
    if activation is not None:
        activation["callbacks"][2](None)  # release our handler reference
        resources["activation"] = None


def _open_windows_loopback(pid: int, sample_rate: int, *, timeout: float = 5.0, start: bool = True) -> dict:
    # PROPVARIANT VT_BLOB layout is pointer-aligned on both x86 and x64.
    class Blob(C.Structure):
        _fields_ = [("size", W.ULONG), ("data", C.c_void_p)]

    class Variant(C.Structure):
        _fields_ = [("vt", W.WORD), ("reserved", W.WORD * 3), ("blob", Blob)]

    class Params(C.Structure):
        _fields_ = [("type", W.DWORD), ("pid", W.DWORD), ("mode", W.DWORD)]

    class WaveFormat(C.Structure):
        _pack_ = 1
        _fields_ = [("tag", W.WORD), ("channels", W.WORD), ("rate", W.DWORD),
                    ("bytes_per_second", W.DWORD), ("align", W.WORD),
                    ("bits", W.WORD), ("extra", W.WORD)]

    resources = {
        "client": C.c_void_p(),
        "capture": C.c_void_p(),
        "operation": C.c_void_p(),
        "activation": None,
    }
    started = False
    try:
        params = Params(1, int(pid), 0)  # include process tree
        variant = Variant(65, (W.WORD * 3)(), Blob(C.sizeof(params), C.addressof(params)))
        completed = threading.Event()
        result = {"hr": -1}
        holder = {}
        completion_lock = threading.Lock()
        query_type = C.WINFUNCTYPE(C.c_long, C.c_void_p, C.POINTER(GUID), C.POINTER(C.c_void_p))
        ref_type = C.WINFUNCTYPE(W.ULONG, C.c_void_p)
        done_type = C.WINFUNCTYPE(C.c_long, C.c_void_p, C.c_void_p)
        accepted = {uuid.UUID(value).bytes_le for value in (
            "00000000-0000-0000-C000-000000000046",  # IUnknown
            "41D949AB-9862-444A-80F6-C261334DA5EB",  # completion handler
            "94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90",  # IAgileObject
        )}

        @query_type
        def query(this, iid, out):
            out[0] = None
            if C.string_at(iid, 16) not in accepted:
                return -2147467262  # E_NOINTERFACE
            out[0] = this
            holder["refs"] += 1
            return 0

        @ref_type
        def add_ref(_):
            holder["refs"] += 1
            return holder["refs"]

        @ref_type
        def release(_):
            holder["refs"] -= 1
            if holder["refs"] == 0:
                _activations.pop(id(holder), None)
            return holder["refs"]

        @done_type
        def done(_, operation):
            try:
                hr = C.c_long()
                client = C.c_void_p()
                result["hr"] = _call(operation, 3, C.c_long,
                                     [C.POINTER(C.c_long), C.POINTER(C.c_void_p)],
                                     C.byref(hr), C.byref(client))
                if result["hr"] >= 0:
                    result["hr"] = hr.value
                with completion_lock:
                    if holder.get("abandoned"):
                        if client:
                            _call(client, 2, W.ULONG, [])
                    else:
                        resources["client"] = client
                    completed.set()
            finally:
                completed.set()
            return 0

        table = (C.c_void_p * 4)(*(C.cast(fn, C.c_void_p).value for fn in (query, add_ref, release, done)))
        handler = C.pointer(C.cast(table, C.POINTER(C.c_void_p)))
        holder.update(refs=1, callbacks=(query, add_ref, release, done), table=table,
                      handler=handler, params=params, variant=variant)
        resources["activation"] = holder
        _activations[id(holder)] = holder
        activate = C.WinDLL("Mmdevapi").ActivateAudioInterfaceAsync
        activate.argtypes = [W.LPCWSTR, C.POINTER(GUID), C.c_void_p, C.c_void_p, C.POINTER(C.c_void_p)]
        _check(activate("VAD\\Process_Loopback", C.byref(GUID("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")),
                        C.byref(variant), handler, C.byref(resources["operation"])))
        if not completed.wait(timeout):
            with completion_lock:
                if not completed.is_set():
                    holder["abandoned"] = True
                    raise TimeoutError("Windows application audio activation timed out")
        _check(result["hr"])

        fmt = WaveFormat(1, 1, sample_rate, sample_rate * 2, 2, 16, 0)
        _check(_call(resources["client"], 3, C.c_long,
                     [C.c_int, W.DWORD, C.c_longlong, C.c_longlong, C.c_void_p, C.c_void_p],
                     0, 0x80020000, 0, 0, C.byref(fmt), None))  # AUTOCONVERTPCM | LOOPBACK
        _check(_call(resources["client"], 14, C.c_long, [C.POINTER(GUID), C.POINTER(C.c_void_p)],
                     C.byref(GUID("C8ADBD64-E71E-48A0-A4DE-185C395CD317")), C.byref(resources["capture"])))
        if start:
            _check(_call(resources["client"], 10, C.c_long, []))  # Start
            started = True
        return resources
    except BaseException:
        _close_windows_loopback(resources, stop=started)
        raise


class ProcessRecorder:
    """SoundCard-compatible context/record contract, 16 kHz mono float32.

    All COM objects are created, polled and released on the capture thread.
    Empty packets are paced silence. A lost process never falls back to the
    full desktop mix.
    """

    def __init__(self, selection, sample_rate=16000, stop=None):
        self.selection = selection
        self.sample_rate = sample_rate
        self.stop = stop or (lambda: False)
        self.client = C.c_void_p()
        self.capture = C.c_void_p()
        self.operation = C.c_void_p()
        self.pending = bytearray()
        self.com_initialized = False
        self._activation = None
        self._linux_proc = None

    def __enter__(self):
        match = resolve_window(self.selection) if supported() else None
        if not match:
            raise RuntimeError("Selected audio window is unavailable")
        if sys.platform.startswith("linux"):
            self.selection = match
            self._start_linux_stream(str(match["hwnd"]))
            return self
        self.ole = C.WinDLL("ole32")
        self.ole.CoInitializeEx.argtypes = [C.c_void_p, W.DWORD]
        _check(self.ole.CoInitializeEx(None, 0))  # MTA
        self.com_initialized = True
        try:
            self._activate()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _activate(self):
        resources = _open_windows_loopback(
            int(self.selection["pid"]),
            self.sample_rate,
            timeout=5.0,
            start=True,
        )
        self.client = resources["client"]
        self.capture = resources["capture"]
        self.operation = resources["operation"]
        self._activation = resources["activation"]

    def _start_linux_stream(self, stream_index: str) -> None:
        self._stop_linux_stream()
        proc = subprocess.Popen(
            [
                "parec",
                f"--monitor-stream={stream_index}",
                f"--rate={int(self.sample_rate)}",
                "--channels=1",
                "--format=float32le",
                "--raw",
                "--latency-msec=20",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if proc.stdout is not None:
            os.set_blocking(proc.stdout.fileno(), False)
        self._linux_proc = proc

    def _stop_linux_stream(self) -> None:
        proc = self._linux_proc
        self._linux_proc = None
        if proc is None:
            return
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)

    def _record_linux(self, numframes: int) -> np.ndarray:
        needed = int(numframes) * 4
        deadline = time.monotonic() + numframes / self.sample_rate
        while len(self.pending) < needed and not self.stop():
            proc = self._linux_proc
            if proc is None or proc.stdout is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.01, remaining))
                continue

            fd = proc.stdout.fileno()
            remaining = max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select([fd], [], [], min(0.02, remaining))
            if ready:
                try:
                    chunk = os.read(fd, max(4096, needed - len(self.pending)))
                except BlockingIOError:
                    chunk = None
                except OSError:
                    chunk = b""
                if chunk:
                    self.pending.extend(chunk)
                    continue
                if chunk == b"":
                    self._stop_linux_stream()
                    replacement = resolve_window(self.selection, restore=True)
                    if replacement and int(replacement.get("pid") or 0) == int(self.selection.get("pid") or -1):
                        self.selection = replacement
                        self._start_linux_stream(str(replacement["hwnd"]))
                        continue
            if time.monotonic() >= deadline:
                break

        payload = self.pending[:needed]
        del self.pending[:needed]
        if len(payload) < needed:
            payload.extend(bytes(needed - len(payload)))
        return np.frombuffer(payload, dtype=np.float32).copy()

    def record(self, numframes):
        if sys.platform.startswith("linux"):
            return self._record_linux(numframes)
        needed = numframes * 2
        deadline = time.monotonic() + numframes / self.sample_rate
        while len(self.pending) < needed and not self.stop():
            count = W.UINT()
            _check(_call(self.capture, 5, C.c_long, [C.POINTER(W.UINT)], C.byref(count)))
            if count.value:
                data, frames, flags = C.c_void_p(), W.UINT(), W.DWORD()
                _check(_call(self.capture, 3, C.c_long,
                             [C.POINTER(C.c_void_p), C.POINTER(W.UINT), C.POINTER(W.DWORD), C.c_void_p, C.c_void_p],
                             C.byref(data), C.byref(frames), C.byref(flags), None, None))
                try:
                    self.pending.extend(bytes(frames.value * 2) if flags.value & 2
                                        else C.string_at(data, frames.value * 2))
                finally:
                    _check(_call(self.capture, 4, C.c_long, [W.UINT], frames.value))
            elif time.monotonic() >= deadline:
                break
            else:
                time.sleep(0.005)
        payload = self.pending[:needed]
        del self.pending[:needed]
        payload.extend(bytes(needed - len(payload)))
        return np.frombuffer(payload, dtype=np.int16).astype(np.float32) / 32768.0

    def __exit__(self, *_):
        if sys.platform.startswith("linux"):
            self._stop_linux_stream()
            return
        _close_windows_loopback(
            {
                "client": self.client,
                "capture": self.capture,
                "operation": self.operation,
                "activation": self._activation,
            },
            stop=True,
        )
        self._activation = None
        if self.com_initialized:
            self.ole.CoUninitialize()
            self.com_initialized = False
