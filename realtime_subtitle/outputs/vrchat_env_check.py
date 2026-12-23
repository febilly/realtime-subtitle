"""VRChat environment checks ported from Yakutan (process, UDP port, OSCQuery, accelerator)."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _subprocess_kwargs() -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if _CREATE_NO_WINDOW:
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    return kwargs


def _is_vrchat_process(name: str) -> bool:
    n = (name or "").strip().lower()
    if n.endswith(".exe"):
        n = n[:-4]
    return n == "vrchat"


def _dedupe_entries(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: set[int] = set()
    out: List[Dict[str, Any]] = []
    for entry in entries:
        pid = int(entry["pid"])
        if pid in seen:
            continue
        seen.add(pid)
        out.append(entry)
    return out


def _win_powershell_owners(port: int) -> List[Dict[str, Any]]:
    ps = (
        f"$eps = @(); "
        f"try {{ $eps = Get-NetUDPEndpoint -LocalPort {int(port)} -ErrorAction Stop }} catch {{ }}; "
        r"foreach ($e in $eps) { "
        r"  $proc = Get-Process -Id $e.OwningProcess -ErrorAction SilentlyContinue; "
        r"  if ($null -ne $proc) { Write-Output ($e.OwningProcess.ToString() + '|' + $proc.ProcessName) } "
        r"}"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        timeout=15,
        **_subprocess_kwargs(),
    )
    if proc.returncode != 0 and not (proc.stdout or "").strip():
        return []
    out: List[Dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        pid_s, _, name = line.partition("|")
        pid_s, name = pid_s.strip(), name.strip()
        if not pid_s.isdigit() or not name:
            continue
        out.append({"pid": int(pid_s), "name": name})
    return out


def _win_pid_to_name(pid: int) -> str:
    ps = f"(Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue).ProcessName"
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            timeout=10,
            **_subprocess_kwargs(),
        )
    except OSError:
        return ""
    return (proc.stdout or "").strip()


def _win_netstat_owners(port: int) -> List[Dict[str, Any]]:
    token = f":{int(port)}"
    try:
        proc = subprocess.run(
            ["cmd", "/c", "netstat -ano -p udp"],
            timeout=15,
            **_subprocess_kwargs(),
        )
    except OSError:
        return []
    pids: List[int] = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if "UDP" not in line.upper() or token not in line:
            continue
        parts = line.split()
        if not parts:
            continue
        if not any(part.endswith(token) for part in parts):
            continue
        tail = parts[-1]
        if tail.isdigit():
            pids.append(int(tail))
    out: List[Dict[str, Any]] = []
    for pid in dict.fromkeys(pids):
        name = _win_pid_to_name(pid)
        if name:
            out.append({"pid": pid, "name": name})
    return out


def _lsof_udp_owners(port: int) -> List[Dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["lsof", "-i", f"UDP:{int(port)}", "-P", "-n"],
            timeout=10,
            **_subprocess_kwargs(),
        )
    except (FileNotFoundError, OSError):
        return []
    out: List[Dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        if not line.strip() or line.startswith("COMMAND"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        name, pid_s = parts[0], parts[1]
        if not pid_s.isdigit():
            continue
        out.append({"pid": int(pid_s), "name": name})
    return out


def _ss_udp_owners(port: int) -> List[Dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["ss", "-H", "-ulnp", f"sport = :{int(port)}"],
            timeout=10,
            **_subprocess_kwargs(),
        )
    except (FileNotFoundError, OSError):
        return []
    out: List[Dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        m = re.search(r"pid=(\d+)", line)
        if not m:
            continue
        pid = int(m.group(1))
        cm = re.search(r'"([^"]+)"', line)
        name = cm.group(1) if cm else "?"
        out.append({"pid": pid, "name": name})
    return out


def _collect_udp_owners(port: int) -> List[Dict[str, Any]]:
    if sys.platform == "win32":
        owners = _win_powershell_owners(port)
        if not owners:
            owners = _win_netstat_owners(port)
        return owners
    if sys.platform.startswith("linux"):
        owners = _ss_udp_owners(port)
        if not owners:
            owners = _lsof_udp_owners(port)
        return owners
    return _lsof_udp_owners(port)


def get_udp_port_occupants(port: int) -> List[Dict[str, Any]]:
    """Return [{'pid', 'name'}] occupying local UDP `port` (empty list on failure)."""
    try:
        p = int(port)
    except (TypeError, ValueError):
        return []
    if p < 1 or p > 65535:
        return []
    try:
        return _dedupe_entries(_collect_udp_owners(p))
    except Exception:
        return []


def get_non_vrchat_udp_port_occupants(port: int) -> List[Dict[str, Any]]:
    return [
        entry for entry in get_udp_port_occupants(port)
        if not _is_vrchat_process(str(entry.get("name", "")))
    ]


def get_vrchat_udp_port_occupants(port: int) -> List[Dict[str, Any]]:
    return [
        entry for entry in get_udp_port_occupants(port)
        if _is_vrchat_process(str(entry.get("name", "")))
    ]


def is_vrchat_running() -> bool:
    """Return True if VRChat appears to be running locally."""
    try:
        if sys.platform == "win32":
            proc = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq VRChat.exe", "/NH"],
                timeout=10,
                **_subprocess_kwargs(),
            )
            return "vrchat.exe" in (proc.stdout or "").lower()
        for pattern in ("VRChat.exe", "VRChat"):
            try:
                proc = subprocess.run(
                    ["pgrep", "-x", pattern],
                    timeout=8,
                    **_subprocess_kwargs(),
                )
            except (FileNotFoundError, OSError):
                return False
            if proc.returncode == 0 and (proc.stdout or "").strip():
                return True
        return False
    except Exception:
        return False


def find_window_titles_containing(keyword: str) -> List[str]:
    """Enumerate visible top-level window titles containing `keyword` (Windows only)."""
    if os.name != "nt" or not keyword:
        return []
    matches: List[str] = []
    seen: set[str] = set()
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @enum_proc_type
        def _enum_proc(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, len(buf))
            title = buf.value.strip()
            if title and keyword in title and title not in seen:
                seen.add(title)
                matches.append(title)
            return True

        user32.EnumWindows(_enum_proc, 0)
    except Exception:
        return []
    return matches


def run_vrchat_env_checks(
    osc_mgr: Any = None,
    *,
    target_port: int = 9000,
    check_vrchat_running: bool = True,
    check_udp_port_conflict: bool = True,
    check_vrchat_osc: bool = True,
    check_accelerator: bool = True,
    oscquery_timeout: float = 1.8,
) -> List[Dict[str, Any]]:
    """Run enabled VRChat environment checks and return warning descriptors."""
    warnings: List[Dict[str, Any]] = []
    port = int(target_port or 9000)

    vrchat_listening = False
    need_port_scan = check_udp_port_conflict or check_vrchat_running or check_vrchat_osc
    if need_port_scan:
        occupants = get_udp_port_occupants(port)
        conflicts = [e for e in occupants if not _is_vrchat_process(str(e.get("name", "")))]
        vrchat_occupants = [e for e in occupants if _is_vrchat_process(str(e.get("name", "")))]
        vrchat_listening = len(vrchat_occupants) > 0

        if check_udp_port_conflict and conflicts:
            names = ", ".join(
                f"{e.get('name', '?')} (PID {e.get('pid', '?')})" for e in conflicts[:4]
            )
            warnings.append({
                "code": "udp_port_conflict",
                "message_key": "env_warn_udp_port_conflict",
                "params": {"port": port, "processes": names},
                "focus_key": "env_check_udp_port_conflict",
            })

        if not vrchat_listening and (check_vrchat_running or check_vrchat_osc):
            running = is_vrchat_running()
            if not running:
                if check_vrchat_running:
                    warnings.append({
                        "code": "vrchat_not_running",
                        "message_key": "env_warn_vrchat_not_running",
                        "params": {"port": port},
                        "focus_key": "env_check_vrchat_running",
                    })
            elif check_vrchat_osc:
                oscquery: Dict[str, Any] = {"detected": False, "osc_port": None}
                if osc_mgr is not None and hasattr(osc_mgr, "inspect_vrchat_oscquery"):
                    try:
                        oscquery = osc_mgr.inspect_vrchat_oscquery(timeout=oscquery_timeout)
                    except Exception:
                        oscquery = {"detected": False, "osc_port": None}
                detected = bool(oscquery.get("detected"))
                actual_port: Optional[int] = oscquery.get("osc_port")
                if not detected:
                    warnings.append({
                        "code": "vrchat_osc_disabled",
                        "message_key": "env_warn_vrchat_osc_disabled",
                        "params": {"port": port},
                        "focus_key": "env_check_vrchat_osc",
                    })
                elif actual_port and int(actual_port) != port:
                    warnings.append({
                        "code": "vrchat_osc_port_mismatch",
                        "message_key": "env_warn_vrchat_osc_port_mismatch",
                        "params": {"actual_port": int(actual_port), "port": port},
                        "focus_key": "env_check_vrchat_osc",
                    })
                else:
                    warnings.append({
                        "code": "vrchat_osc_not_listening",
                        "message_key": "env_warn_vrchat_osc_not_listening",
                        "params": {"port": port},
                        "focus_key": "env_check_vrchat_osc",
                    })

    if check_accelerator:
        titles = find_window_titles_containing("加速器")
        if titles:
            warnings.append({
                "code": "accelerator_conflict",
                "message_key": "env_warn_accelerator_conflict",
                "params": {"titles": ", ".join(titles[:3])},
                "focus_key": "env_check_accelerator",
            })

    return warnings
