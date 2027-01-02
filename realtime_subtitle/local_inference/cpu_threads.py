"""CPU thread budgeting for local llama.cpp / mtmd / transcribe.cpp inference.

Why this exists (measured on i5-14600KF 6P+8E 14C/20T + DDR4-3200):
- Using all logical threads (including Hyper-Threading) for ``n_threads_batch``
  hurts batched / speculative decode by ~10-13% compared to capping at physical
  core count (``14/14`` beat ``10/20`` and ``14/20``).
- When both local ASR and local translation run on CPU concurrently, giving
  each engine a full thread pool oversubscribes physical cores and causes ggml
  barrier stalls; splitting physical cores evenly (``P // 2`` each) improves
  combined throughput by ~10-11% and lowers latency for *both* engines.
"""

from __future__ import annotations

import ctypes
import functools
import os
from pathlib import Path
import struct
import sys
from typing import Optional

from .gpu_devices import DEVICE_CPU, probe_gpu_devices, sanitize_device

_MAX_DECODE_THREADS = 16
_MAX_BATCH_THREADS = 32


def _windows_physical_cores() -> Optional[int]:
    """Count physical processor cores via Win32 GetLogicalProcessorInformationEx."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        get_info = kernel32.GetLogicalProcessorInformationEx
        get_info.argtypes = [
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        get_info.restype = ctypes.c_bool

        relation_processor_core = 0
        buf_size = ctypes.c_uint32(0)
        get_info(relation_processor_core, None, ctypes.byref(buf_size))
        if buf_size.value == 0:
            return None

        buf = (ctypes.c_byte * buf_size.value)()
        if not get_info(relation_processor_core, buf, ctypes.byref(buf_size)):
            return None

        raw = bytes(buf[: buf_size.value])
        offset = 0
        count = 0
        total = len(raw)
        while offset + 8 <= total:
            rel, rec_size = struct.unpack_from("<II", raw, offset)
            if rec_size < 8 or offset + rec_size > total:
                break
            if rel == relation_processor_core:
                count += 1
            offset += rec_size
        return count if count > 0 else None
    except Exception:
        return None


def _linux_physical_cores() -> Optional[int]:
    """Count unique (package_id, core_id) pairs visible to this process on Linux."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        cpu_root = Path("/sys/devices/system/cpu")
        if not cpu_root.is_dir():
            return None
        allowed: Optional[set[int]] = None
        if hasattr(os, "sched_getaffinity"):
            try:
                allowed = set(os.sched_getaffinity(0))
            except OSError:
                allowed = None

        pairs: set[tuple[str, str]] = set()
        for entry in cpu_root.iterdir():
            name = entry.name
            if not name.startswith("cpu") or not name[3:].isdigit():
                continue
            cpu_id = int(name[3:])
            if allowed is not None and cpu_id not in allowed:
                continue
            topo = entry / "topology"
            core_file = topo / "core_id"
            pkg_file = topo / "physical_package_id"
            if core_file.is_file():
                core_id = core_file.read_text(encoding="utf-8").strip()
                pkg_id = (
                    pkg_file.read_text(encoding="utf-8").strip()
                    if pkg_file.is_file()
                    else "0"
                )
                pairs.add((pkg_id, core_id))
        return len(pairs) if pairs else None
    except Exception:
        return None


def _macos_physical_cores() -> Optional[int]:
    """Query hw.physicalcpu via libc sysctlbyname on macOS."""
    if sys.platform != "darwin":
        return None
    try:
        libc = ctypes.CDLL("libc.dylib")
        val = ctypes.c_int(0)
        size = ctypes.c_size_t(ctypes.sizeof(val))
        if libc.sysctlbyname(b"hw.physicalcpu", ctypes.byref(val), ctypes.byref(size), None, 0) == 0:
            return int(val.value) if val.value > 0 else None
    except Exception:
        return None
    return None


@functools.lru_cache(maxsize=1)
def physical_cpu_count() -> int:
    """Return the physical CPU core count (excluding Hyper-Threading/SMT)."""
    logical = max(1, int(os.cpu_count() or 4))
    detected = (
        _windows_physical_cores()
        or _linux_physical_cores()
        or _macos_physical_cores()
    )
    if detected and detected > 0:
        return min(int(detected), logical)
    return max(1, logical // 2)


def device_runs_on_cpu(setting, *, devices: Optional[list[dict]] = None) -> bool:
    """Return True when *setting* executes on CPU (explicit 'cpu' or no Vulkan GPU)."""
    if sanitize_device(setting) == DEVICE_CPU:
        return True
    if devices is None:
        devices = probe_gpu_devices()
    return len(devices) == 0


def compute_cpu_thread_budget(
    physical_cores: int,
    *,
    shared_with_peer: bool = False,
    override: Optional[int] = None,
) -> tuple[int, int]:
    """Compute ``(n_threads, n_threads_batch)`` from physical core count.

    * Solo CPU engine: uses physical cores without SMT (capped for huge servers).
    * Co-resident CPU ASR + MT: splits physical cores evenly (``P // 2`` each) so
      combined thread count stays within physical cores.
    * Positive *override* forces ``(override, override)``.
    """
    if override is not None and int(override) > 0:
        forced = int(override)
        return forced, forced

    cores = max(1, int(physical_cores))
    if shared_with_peer:
        per_engine = max(1, min(cores // 2, _MAX_DECODE_THREADS))
        return per_engine, per_engine

    n_threads = max(1, min(cores, _MAX_DECODE_THREADS))
    n_threads_batch = max(1, min(cores, _MAX_BATCH_THREADS))
    return n_threads, n_threads_batch


def _env_thread_override() -> Optional[int]:
    raw = os.environ.get("LOCAL_CPU_THREADS", "").strip()
    if not raw:
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def resolve_cpu_threads(
    *,
    this_device,
    peer_device=None,
    devices: Optional[list[dict]] = None,
    override: Optional[int] = None,
) -> tuple[int, int]:
    """Resolve ``(n_threads, n_threads_batch)`` for a local inference engine.

    When both *this_device* and *peer_device* execute on CPU, the physical core
    budget is split evenly between the two engines to avoid thread oversubscription.
    """
    effective_override = override if override is not None else _env_thread_override()
    if effective_override is not None and int(effective_override) > 0:
        return compute_cpu_thread_budget(
            physical_cpu_count(), override=int(effective_override)
        )

    this_on_cpu = device_runs_on_cpu(this_device, devices=devices)
    peer_on_cpu = (
        peer_device is not None
        and this_on_cpu
        and device_runs_on_cpu(peer_device, devices=devices)
    )
    return compute_cpu_thread_budget(
        physical_cpu_count(),
        shared_with_peer=(this_on_cpu and peer_on_cpu),
    )
