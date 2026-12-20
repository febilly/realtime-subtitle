"""Isolated worker subprocess for Cohere Transcribe 2.0 on transcribe.cpp.

Why a dedicated child process:
transcribe.cpp ships its own ggml.dll / ggml-base.dll / ggml-vulkan.dll
(libggml*.so on Linux), while llama.cpp (used by Hy-MT local translation and
Qwen3-ASR) ships a different ggml build with the exact same DLL filenames.
Windows resolves DLL imports by base filename per process, so loading both
runtimes into one process would mix incompatible ggml builds.

Running transcribe.cpp in this worker keeps its DLL namespace completely
separate from the main process, while adding <1 ms IPC overhead per utterance.
At startup, stdout (fd 1) is duplicated for the binary framing protocol and
fd 1 is redirected to stderr so C-level ggml logs never corrupt the stream.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import struct
import sys
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np

logger = logging.getLogger(__name__)

# Status codes from transcribe.cpp v0.6.0 include/transcribe.h
TRANSCRIBE_OK = 0
TRANSCRIBE_ERR_OUTPUT_TRUNCATED = 18
TRANSCRIBE_ERR_OUTPUT_REPETITION = 19

# Backends
TRANSCRIBE_BACKEND_AUTO = 0
TRANSCRIBE_BACKEND_CPU = 1
TRANSCRIBE_BACKEND_METAL = 2
TRANSCRIBE_BACKEND_VULKAN = 3

# Device types
TRANSCRIBE_DEVICE_TYPE_CPU = 0
TRANSCRIBE_DEVICE_TYPE_GPU = 1
TRANSCRIBE_DEVICE_TYPE_IGPU = 2
TRANSCRIBE_DEVICE_TYPE_ACCEL = 3

# Tasks / timestamps / punctuation / style
TRANSCRIBE_TASK_TRANSCRIBE = 0
TRANSCRIBE_TIMESTAMPS_NONE = 0
TRANSCRIBE_PNC_MODE_ON = 2
TRANSCRIBE_TRANSCRIPT_STYLE_DEFAULT = 0
TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM = 1
TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN = 2

# ABI struct IDs (from transcribe_abi_struct enum in transcribe.h v0.6.0)
_ABI_MODEL_LOAD_PARAMS = 0
_ABI_SESSION_PARAMS = 1
_ABI_RUN_PARAMS = 2
_ABI_TIMINGS = 5
_ABI_DEVICE_INFO = 13

# Minimum audio accepted by transcribe.cpp Cohere v2 (2 frame hops = 20 ms at 16 kHz)
COHERE_MIN_SAMPLES = 320

_FRAME_HEADER_FMT = ">I"
_FRAME_HEADER_SIZE = struct.calcsize(_FRAME_HEADER_FMT)
_MAX_HEADER_BYTES = 16 * 1024 * 1024
_MAX_PAYLOAD_BYTES = 256 * 1024 * 1024


class TranscribeDeviceInfo(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("name", ctypes.c_char_p),
        ("description", ctypes.c_char_p),
        ("kind", ctypes.c_char_p),
        ("device_id", ctypes.c_char_p),
        ("memory_total", ctypes.c_uint64),
        ("memory_free", ctypes.c_uint64),
        ("device_type", ctypes.c_int),
        ("device_uuid", ctypes.c_char_p),
    ]


class TranscribeModelLoadParams(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("backend", ctypes.c_int),
        ("device", ctypes.c_void_p),
        ("no_mmap", ctypes.c_bool),
        ("metadata_only", ctypes.c_bool),
    ]


class TranscribeSessionParams(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("n_threads", ctypes.c_int),
        ("kv_type", ctypes.c_int),
        ("n_ctx", ctypes.c_int32),
    ]


class TranscribeRunParams(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("task", ctypes.c_int),
        ("timestamps", ctypes.c_int),
        ("pnc", ctypes.c_int),
        ("itn", ctypes.c_int),
        ("diarize", ctypes.c_int),
        ("language", ctypes.c_char_p),
        ("target_language", ctypes.c_char_p),
        ("keep_special_tags", ctypes.c_bool),
        ("family", ctypes.c_void_p),
        ("spec_k_drafts", ctypes.c_int32),
        ("vocabulary", ctypes.POINTER(ctypes.c_char_p)),
        ("n_vocabulary", ctypes.c_int32),
        ("prompt", ctypes.c_char_p),
        ("prefix", ctypes.c_char_p),
        ("transcript_style", ctypes.c_int),
    ]


class TranscribeTimings(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("load_ms", ctypes.c_float),
        ("mel_ms", ctypes.c_float),
        ("encode_ms", ctypes.c_float),
        ("decode_ms", ctypes.c_float),
    ]


_ABI_CHECKS = (
    ("transcribe_device_info", TranscribeDeviceInfo, _ABI_DEVICE_INFO),
    ("transcribe_model_load_params", TranscribeModelLoadParams, _ABI_MODEL_LOAD_PARAMS),
    ("transcribe_session_params", TranscribeSessionParams, _ABI_SESSION_PARAMS),
    ("transcribe_run_params", TranscribeRunParams, _ABI_RUN_PARAMS),
    ("transcribe_timings", TranscribeTimings, _ABI_TIMINGS),
)

_LogCallback = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)
_TRANSCRIBE_LOG_WARN = 2
_TRANSCRIBE_LOG_ERROR = 3


def _read_exact(stream: BinaryIO, length: int) -> bytes | None:
    if length <= 0:
        return b""
    buf = bytearray()
    while len(buf) < length:
        chunk = stream.read(length - len(buf))
        if not chunk:
            return None if not buf else (_ for _ in ()).throw(EOFError("Unexpected EOF in worker IPC"))
        buf.extend(chunk)
    return bytes(buf)


def read_frame(stream: BinaryIO) -> tuple[dict[str, Any], bytes] | None:
    raw_len = _read_exact(stream, _FRAME_HEADER_SIZE)
    if raw_len is None:
        return None
    (header_len,) = struct.unpack(_FRAME_HEADER_FMT, raw_len)
    if header_len <= 0 or header_len > _MAX_HEADER_BYTES:
        raise ValueError(f"Invalid IPC header length: {header_len}")
    header_bytes = _read_exact(stream, header_len)
    if header_bytes is None:
        raise EOFError("Truncated IPC header")
    header = json.loads(header_bytes.decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError("IPC header must be a JSON object")
    payload_len = int(header.get("payload_bytes") or 0)
    if payload_len < 0 or payload_len > _MAX_PAYLOAD_BYTES:
        raise ValueError(f"Invalid IPC payload length: {payload_len}")
    payload = _read_exact(stream, payload_len) if payload_len else b""
    if payload is None:
        raise EOFError("Truncated IPC payload")
    return header, payload


def write_frame(stream: BinaryIO, message: dict[str, Any], payload: bytes = b"") -> None:
    if payload:
        message = {**message, "payload_bytes": len(payload)}
    header_bytes = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    stream.write(struct.pack(_FRAME_HEADER_FMT, len(header_bytes)))
    stream.write(header_bytes)
    if payload:
        stream.write(payload)
    stream.flush()


class TranscribeCppRuntime:
    """Thin ctypes wrapper over transcribe.cpp v0.6.0 for Cohere Transcribe 2.0."""

    def __init__(self, runtime_dir: str | Path) -> None:
        self.runtime_dir = Path(runtime_dir).resolve()
        self._dll_dir_handle = None
        self._log_cb = None
        self._has_draft_bias = False
        self._lib = self._load_library(self.runtime_dir)
        self._model = ctypes.c_void_p(0)
        self._session = ctypes.c_void_p(0)
        self.active_device: str = "cpu"
        self.version: str = (self._lib.transcribe_version() or b"").decode("utf-8", "replace")

    def _load_library(self, lib_dir: Path) -> ctypes.CDLL:
        lib_name = "transcribe.dll" if os.name == "nt" else "libtranscribe.so"
        lib_path = lib_dir / lib_name
        if not lib_path.is_file():
            raise FileNotFoundError(f"transcribe.cpp library not found: {lib_path}")

        if os.name == "nt":
            if hasattr(os, "add_dll_directory"):
                self._dll_dir_handle = os.add_dll_directory(str(lib_dir))
            os.environ["PATH"] = str(lib_dir) + os.pathsep + os.environ.get("PATH", "")

        lib = ctypes.CDLL(str(lib_path))

        def bind(symbol: str, argtypes: list[Any], restype: Any) -> Any:
            fn = getattr(lib, symbol)
            fn.argtypes = argtypes
            fn.restype = restype
            return fn

        vp = ctypes.c_void_p
        bind("transcribe_version", [], ctypes.c_char_p)
        bind("transcribe_status_string", [ctypes.c_int], ctypes.c_char_p)
        bind("transcribe_abi_struct_size", [ctypes.c_int], ctypes.c_size_t)
        bind("transcribe_abi_struct_align", [ctypes.c_int], ctypes.c_size_t)
        bind("transcribe_init_backends", [ctypes.c_char_p], ctypes.c_int)
        bind("transcribe_device_count", [], ctypes.c_int)
        bind("transcribe_device_get", [ctypes.c_int], vp)
        bind("transcribe_device_info_init", [ctypes.POINTER(TranscribeDeviceInfo)], None)
        bind("transcribe_device_get_info", [vp, ctypes.POINTER(TranscribeDeviceInfo)], ctypes.c_int)
        bind("transcribe_model_load_params_init", [ctypes.POINTER(TranscribeModelLoadParams)], None)
        bind(
            "transcribe_model_load_file",
            [ctypes.c_char_p, ctypes.POINTER(TranscribeModelLoadParams), ctypes.POINTER(vp)],
            ctypes.c_int,
        )
        bind("transcribe_model_free", [vp], None)
        bind("transcribe_session_params_init", [ctypes.POINTER(TranscribeSessionParams)], None)
        bind(
            "transcribe_session_init",
            [vp, ctypes.POINTER(TranscribeSessionParams), ctypes.POINTER(vp)],
            ctypes.c_int,
        )
        bind("transcribe_session_free", [vp], None)
        bind("transcribe_run_params_init", [ctypes.POINTER(TranscribeRunParams)], None)
        bind(
            "transcribe_run",
            [vp, ctypes.POINTER(ctypes.c_float), ctypes.c_int, ctypes.POINTER(TranscribeRunParams)],
            ctypes.c_int,
        )
        bind("transcribe_full_text", [vp], ctypes.c_char_p)
        bind("transcribe_detected_language", [vp], ctypes.c_char_p)
        bind("transcribe_timings_init", [ctypes.POINTER(TranscribeTimings)], None)
        bind("transcribe_get_timings", [vp, ctypes.POINTER(TranscribeTimings)], ctypes.c_int)

        if (
            hasattr(lib, "transcribe_session_set_draft_bias")
            and hasattr(lib, "transcribe_session_get_last_generated_tokens")
            and hasattr(lib, "transcribe_session_get_draft_stats")
        ):
            bind(
                "transcribe_session_set_draft_bias",
                [
                    vp,
                    ctypes.POINTER(ctypes.c_int32),
                    ctypes.c_int,
                    ctypes.c_float,
                    ctypes.c_int,
                    ctypes.c_int,
                ],
                ctypes.c_int,
            )
            bind(
                "transcribe_session_get_last_generated_tokens",
                [vp, ctypes.POINTER(ctypes.c_int32), ctypes.c_int],
                ctypes.c_int,
            )
            bind(
                "transcribe_session_get_draft_stats",
                [
                    vp,
                    ctypes.POINTER(ctypes.c_int),
                    ctypes.POINTER(ctypes.c_int),
                    ctypes.POINTER(ctypes.c_int),
                    ctypes.POINTER(ctypes.c_int),
                ],
                None,
            )
            self._has_draft_bias = True

        if hasattr(lib, "transcribe_log_set"):
            bind("transcribe_log_set", [_LogCallback, vp], None)

            @_LogCallback
            def _on_log(level: int, text: bytes | None, _user_data: Any) -> None:
                if level >= _TRANSCRIBE_LOG_ERROR and text:
                    logger.error("[transcribe.cpp] %s", text.decode("utf-8", "replace").rstrip())
                elif level >= _TRANSCRIBE_LOG_WARN and text:
                    logger.warning("[transcribe.cpp] %s", text.decode("utf-8", "replace").rstrip())

            self._log_cb = _on_log
            lib.transcribe_log_set(self._log_cb, None)

        self._verify_abi(lib)

        rc = lib.transcribe_init_backends(os.fsencode(lib_dir))
        if rc != TRANSCRIBE_OK:
            status_text = (lib.transcribe_status_string(rc) or b"unknown").decode("utf-8", "replace")
            raise RuntimeError(f"transcribe_init_backends failed ({rc}: {status_text})")
        return lib

    @staticmethod
    def _verify_abi(lib: ctypes.CDLL) -> None:
        mismatches: list[str] = []
        for name, cls, abi_id in _ABI_CHECKS:
            native_size = int(lib.transcribe_abi_struct_size(abi_id))
            native_align = int(lib.transcribe_abi_struct_align(abi_id))
            if native_size != ctypes.sizeof(cls) or native_align != ctypes.alignment(cls):
                mismatches.append(
                    f"{name}: py=({ctypes.sizeof(cls)},{ctypes.alignment(cls)}) "
                    f"!= native=({native_size},{native_align})"
                )
        if mismatches:
            raise RuntimeError("transcribe.cpp ABI layout mismatch: " + "; ".join(mismatches))

    def _enumerate_vulkan_devices(self) -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        count = int(self._lib.transcribe_device_count())
        for i in range(count):
            handle = self._lib.transcribe_device_get(i)
            if not handle:
                continue
            info = TranscribeDeviceInfo()
            self._lib.transcribe_device_info_init(ctypes.byref(info))
            if self._lib.transcribe_device_get_info(handle, ctypes.byref(info)) != TRANSCRIBE_OK:
                continue
            kind = (info.kind or b"").decode("utf-8", "replace").lower()
            if kind != "vulkan" and info.device_type not in (
                TRANSCRIBE_DEVICE_TYPE_GPU,
                TRANSCRIBE_DEVICE_TYPE_IGPU,
            ):
                continue
            description = (info.description or b"").decode("utf-8", "replace")
            name = (info.name or b"").decode("utf-8", "replace")
            devices.append(
                {
                    "index": len(devices),
                    "handle": handle,
                    "name": name,
                    "description": description,
                    "kind": kind,
                    "memory_total": int(info.memory_total),
                    "is_igpu": info.device_type == TRANSCRIBE_DEVICE_TYPE_IGPU,
                }
            )
        return devices

    def _select_device(self, requested_device: str, main_gpu: int | None) -> tuple[int, Any, str]:
        setting = str(requested_device or "auto").strip().lower()
        if setting == "cpu":
            return TRANSCRIBE_BACKEND_CPU, None, "CPU"

        gpus = self._enumerate_vulkan_devices()
        if not gpus:
            return TRANSCRIBE_BACKEND_CPU, None, "CPU (no Vulkan GPU)"

        chosen: dict[str, Any] | None = None
        if setting.startswith("vulkan:"):
            suffix = setting[len("vulkan:") :]
            if suffix.isdigit():
                idx = int(suffix)
                if 0 <= idx < len(gpus):
                    chosen = gpus[idx]
        elif main_gpu is not None and 0 <= int(main_gpu) < len(gpus):
            chosen = gpus[int(main_gpu)]

        if chosen is None:
            from .gpu_devices import is_discrete_like

            chosen = max(
                gpus,
                key=lambda d: (
                    0 if d["is_igpu"] else (1 if is_discrete_like(d["description"]) else 0),
                    d["memory_total"],
                    -d["index"],
                ),
            )
        desc = f"Vulkan GPU {chosen['index']} ({chosen['description'] or chosen['name']})"
        return TRANSCRIBE_BACKEND_VULKAN, chosen["handle"], desc

    def load(
        self,
        model_path: str | Path,
        *,
        device: str = "auto",
        main_gpu: int | None = None,
        n_threads: int = 0,
    ) -> dict[str, Any]:
        self.close_model()
        path = Path(model_path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Cohere Transcribe 2.0 GGUF not found: {path}")

        backend, dev_handle, dev_desc = self._select_device(device, main_gpu)
        load_params = TranscribeModelLoadParams()
        self._lib.transcribe_model_load_params_init(ctypes.byref(load_params))
        load_params.backend = backend
        load_params.device = dev_handle

        model_ptr = ctypes.c_void_p(0)
        rc = self._lib.transcribe_model_load_file(
            str(path).encode("utf-8"),
            ctypes.byref(load_params),
            ctypes.byref(model_ptr),
        )
        if rc != TRANSCRIBE_OK or not model_ptr.value:
            status_text = (self._lib.transcribe_status_string(rc) or b"unknown").decode("utf-8", "replace")
            raise RuntimeError(f"transcribe_model_load_file failed ({rc}: {status_text})")

        session_params = TranscribeSessionParams()
        self._lib.transcribe_session_params_init(ctypes.byref(session_params))
        if n_threads > 0:
            session_params.n_threads = int(n_threads)

        session_ptr = ctypes.c_void_p(0)
        rc = self._lib.transcribe_session_init(
            model_ptr,
            ctypes.byref(session_params),
            ctypes.byref(session_ptr),
        )
        if rc != TRANSCRIBE_OK or not session_ptr.value:
            self._lib.transcribe_model_free(model_ptr)
            status_text = (self._lib.transcribe_status_string(rc) or b"unknown").decode("utf-8", "replace")
            raise RuntimeError(f"transcribe_session_init failed ({rc}: {status_text})")

        self._model = model_ptr
        self._session = session_ptr
        self.active_device = dev_desc
        return {
            "version": self.version,
            "device": dev_desc,
            "backend": "vulkan" if backend == TRANSCRIBE_BACKEND_VULKAN else "cpu",
            "draft_bias_supported": self._has_draft_bias,
        }

    def transcribe(
        self,
        audio: np.ndarray,
        *,
        language: str | None = None,
        transcript_style: str = "verbatim",
        draft_tokens: list[int] | None = None,
        draft_bias: float = 0.0,
        bias_tail: int = 0,
        repetition_guard: bool = True,
    ) -> dict[str, Any]:
        if not self._session.value:
            raise RuntimeError("Cohere Transcribe 2.0 session is not loaded")

        samples = np.ascontiguousarray(audio, dtype=np.float32)
        if samples.ndim != 1 or samples.size < COHERE_MIN_SAMPLES:
            return {
                "text": "",
                "language": "",
                "timings": {},
                "truncated": False,
                "stopped_on_repetition": False,
                "tokens": [],
                "draft_stats": {},
            }

        if self._has_draft_bias:
            if draft_tokens:
                arr_type = ctypes.c_int32 * len(draft_tokens)
                draft_arr = arr_type(*(int(tok) for tok in draft_tokens))
                draft_ptr = ctypes.cast(draft_arr, ctypes.POINTER(ctypes.c_int32))
                n_draft = len(draft_tokens)
            else:
                draft_arr = None
                draft_ptr = None
                n_draft = 0
            self._lib.transcribe_session_set_draft_bias(
                self._session,
                draft_ptr,
                int(n_draft),
                ctypes.c_float(max(0.0, float(draft_bias))),
                int(max(0, int(bias_tail))),
                1 if repetition_guard else 0,
            )

        params = TranscribeRunParams()
        self._lib.transcribe_run_params_init(ctypes.byref(params))
        params.task = TRANSCRIBE_TASK_TRANSCRIBE
        params.timestamps = TRANSCRIBE_TIMESTAMPS_NONE
        params.pnc = TRANSCRIBE_PNC_MODE_ON
        style = str(transcript_style or "verbatim").strip().lower()
        if style == "clean":
            params.transcript_style = TRANSCRIBE_TRANSCRIPT_STYLE_CLEAN
        else:
            params.transcript_style = TRANSCRIBE_TRANSCRIPT_STYLE_VERBATIM

        lang_bytes = language.encode("utf-8") if language else None
        params.language = lang_bytes

        pcm_ptr = samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        rc = self._lib.transcribe_run(self._session, pcm_ptr, int(samples.size), ctypes.byref(params))
        if rc not in (TRANSCRIBE_OK, TRANSCRIBE_ERR_OUTPUT_TRUNCATED, TRANSCRIBE_ERR_OUTPUT_REPETITION):
            status_text = (self._lib.transcribe_status_string(rc) or b"unknown").decode("utf-8", "replace")
            raise RuntimeError(f"transcribe_run failed ({rc}: {status_text})")
        truncated = rc == TRANSCRIBE_ERR_OUTPUT_TRUNCATED
        stopped_on_repetition = rc == TRANSCRIBE_ERR_OUTPUT_REPETITION
        if truncated:
            logger.warning("Cohere Transcribe 2.0 hit 512-token output cap; returning partial transcript")
        elif stopped_on_repetition:
            logger.warning("Cohere Transcribe 2.0 stopped early on repetition loop")

        raw_text = self._lib.transcribe_full_text(self._session) or b""
        raw_lang = self._lib.transcribe_detected_language(self._session) or b""
        text = raw_text.decode("utf-8", "replace").strip()
        detected = raw_lang.decode("utf-8", "replace").strip().lower()

        tokens_out: list[int] = []
        draft_stats: dict[str, int] = {}
        if self._has_draft_bias:
            n_gen = int(self._lib.transcribe_session_get_last_generated_tokens(self._session, None, 0))
            if n_gen > 0:
                buf = (ctypes.c_int32 * n_gen)()
                copied = int(self._lib.transcribe_session_get_last_generated_tokens(self._session, buf, n_gen))
                tokens_out = [int(buf[i]) for i in range(min(copied, n_gen))]
            c_drafted = ctypes.c_int(0)
            c_accepted = ctypes.c_int(0)
            c_biased = ctypes.c_int(0)
            c_passes = ctypes.c_int(0)
            self._lib.transcribe_session_get_draft_stats(
                self._session,
                ctypes.byref(c_drafted),
                ctypes.byref(c_accepted),
                ctypes.byref(c_biased),
                ctypes.byref(c_passes),
            )
            draft_stats = {
                "drafted": int(c_drafted.value),
                "accepted": int(c_accepted.value),
                "biased": int(c_biased.value),
                "passes": int(c_passes.value),
            }

        timings = TranscribeTimings()
        self._lib.transcribe_timings_init(ctypes.byref(timings))
        timing_dict: dict[str, float] = {}
        if self._lib.transcribe_get_timings(self._session, ctypes.byref(timings)) == TRANSCRIBE_OK:
            timing_dict = {
                "mel_ms": float(timings.mel_ms),
                "encode_ms": float(timings.encode_ms),
                "decode_ms": float(timings.decode_ms),
            }
        return {
            "text": text,
            "language": detected,
            "timings": timing_dict,
            "truncated": truncated,
            "stopped_on_repetition": stopped_on_repetition,
            "tokens": tokens_out,
            "draft_stats": draft_stats,
        }

    def close_model(self) -> None:
        if getattr(self, "_session", None) and self._session.value:
            try:
                self._lib.transcribe_session_free(self._session)
            finally:
                self._session = ctypes.c_void_p(0)
        if getattr(self, "_model", None) and self._model.value:
            try:
                self._lib.transcribe_model_free(self._model)
            finally:
                self._model = ctypes.c_void_p(0)

    def close(self) -> None:
        self.close_model()
        if getattr(self, "_dll_dir_handle", None) is not None:
            try:
                self._dll_dir_handle.close()
            except Exception:
                pass
            self._dll_dir_handle = None


def _serve_streams(stdin_stream: BinaryIO, stdout_stream: BinaryIO) -> int:
    runtime: TranscribeCppRuntime | None = None
    try:
        while True:
            frame = read_frame(stdin_stream)
            if frame is None:
                return 0
            header, payload = frame
            cmd = str(header.get("cmd") or "").strip().lower()
            try:
                if cmd == "init":
                    if runtime is not None:
                        runtime.close()
                        runtime = None
                    runtime_dir = str(header["runtime_dir"])
                    model_path = str(header["model_path"])
                    device = str(header.get("device") or "auto")
                    main_gpu = header.get("main_gpu")
                    n_threads = int(header.get("n_threads") or 0)
                    runtime = TranscribeCppRuntime(runtime_dir)
                    info = runtime.load(
                        model_path,
                        device=device,
                        main_gpu=main_gpu,
                        n_threads=n_threads,
                    )
                    write_frame(stdout_stream, {"ok": True, **info})
                elif cmd == "transcribe":
                    if runtime is None:
                        raise RuntimeError("Worker not initialized")
                    audio = np.frombuffer(payload, dtype=np.float32)
                    kwargs: dict[str, Any] = {
                        "language": header.get("language") or None,
                        "transcript_style": str(header.get("transcript_style") or "verbatim"),
                    }
                    if any(
                        k in header
                        for k in ("draft_tokens", "draft_bias", "bias_tail", "repetition_guard")
                    ):
                        raw_draft = header.get("draft_tokens")
                        kwargs["draft_tokens"] = (
                            [int(t) for t in raw_draft]
                            if isinstance(raw_draft, list) and raw_draft
                            else None
                        )
                        kwargs["draft_bias"] = float(header.get("draft_bias") or 0.0)
                        kwargs["bias_tail"] = int(header.get("bias_tail") or 0)
                        kwargs["repetition_guard"] = bool(header.get("repetition_guard", True))
                    result = runtime.transcribe(audio, **kwargs)
                    write_frame(stdout_stream, {"ok": True, **result})
                elif cmd == "shutdown":
                    write_frame(stdout_stream, {"ok": True})
                    return 0
                else:
                    write_frame(stdout_stream, {"ok": False, "error": f"Unknown command: {cmd}"})
            except Exception as exc:
                write_frame(stdout_stream, {"ok": False, "error": str(exc)})
    finally:
        if runtime is not None:
            try:
                runtime.close()
            except Exception:
                pass


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s [cohere-asr-worker] %(message)s",
    )
    # Reserve the original stdout fd for framed IPC and send any C-level
    # stdout prints (e.g. ggml backend logs) to stderr so they cannot corrupt frames.
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    with os.fdopen(proto_fd, "wb", buffering=0) as proto_out:
        return _serve_streams(sys.stdin.buffer, proto_out)


if __name__ == "__main__":
    sys.exit(main())
