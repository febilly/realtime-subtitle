"""Windows WASAPI audio capture backed by PyAudioWPatch (PortAudio).

Replaces SoundCard's MediaFoundation recorder on Windows so devices whose
WASAPI shared-mode mix format is plain WAVEFORMATEX (e.g. Bluetooth HFP/SCO
16-bit mono PCM, USB mono microphones, or non-extensible virtual drivers) do
not crash on SoundCard's hardcoded `wFormatTag == 0xFFFE` / `cbSize == 40`
assertions.
"""
from __future__ import annotations

from collections import deque
import math
import queue
import sys
import threading
import time
from typing import Callable, Optional

import numpy as np

try:
    import pyaudiowpatch as pyaudio
except Exception:
    pyaudio = None


_LOOPBACK_SUFFIX = " [Loopback]"
_FALLBACK_SAMPLE_RATES = (48000, 44100, 16000, 32000, 24000, 8000)

# PortAudio's Pa_Initialize / Pa_Terminate / stream open & close are not
# thread-safe when invoked concurrently (e.g. mix mode launching system and
# microphone workers together). Only lifecycle calls hold this lock; live
# callbacks and record() never touch it.
_lifecycle_lock = threading.Lock()


def is_available() -> bool:
    return sys.platform == "win32" and pyaudio is not None


def _normalize_name(name: str) -> str:
    return " ".join(str(name or "").strip().casefold().split())


def _strip_loopback_suffix(name: str) -> str:
    text = str(name or "").strip()
    if text.endswith(_LOOPBACK_SUFFIX):
        return text[: -len(_LOOPBACK_SUFFIX)].strip()
    return text


def _make_device_id(kind: str, name: str, occurrence: int = 0) -> str:
    base = f"wasapi:{kind}:{str(name or '').strip()}"
    return base if occurrence <= 0 else f"{base}#{occurrence + 1}"


def _parse_device_id(device_id: str, kind: str) -> Optional[tuple[str, int]]:
    prefix = f"wasapi:{kind}:"
    text = str(device_id or "").strip()
    if not text.startswith(prefix):
        return None
    body = text[len(prefix) :]
    if not body:
        return None
    if "#" in body:
        head, tail = body.rsplit("#", 1)
        if head and tail.isdigit():
            idx = int(tail) - 1
            if idx >= 0:
                return head, idx
    return body, 0


class StreamingResampler:
    """Stateful anti-aliased mono float32 resampler using pure NumPy."""

    def __init__(self, src_rate: int, dst_rate: int):
        self.src_rate = max(1, int(round(src_rate)))
        self.dst_rate = max(1, int(round(dst_rate)))
        self._step = float(self.src_rate) / float(self.dst_rate)
        self._phase = 0.0
        self._prev_sample = 0.0
        self._has_prev = False

        if self.src_rate > self.dst_rate:
            ratio = self.src_rate / float(self.dst_rate)
            num_taps = min(127, max(31, int(round(12.0 * ratio)) | 1))
            cutoff = 0.45 / ratio  # normalized to src_rate (Nyquist = 0.5)
            half = num_taps // 2
            n = np.arange(num_taps, dtype=np.float64) - half
            sinc = np.sinc(2.0 * cutoff * n)
            window = np.hamming(num_taps)
            kernel = sinc * window
            kernel /= np.sum(kernel)
            self._kernel: Optional[np.ndarray] = kernel.astype(np.float32)
            self._filter_tail: Optional[np.ndarray] = np.zeros(num_taps - 1, dtype=np.float32)
        else:
            self._kernel = None
            self._filter_tail = None

    def process(self, samples: np.ndarray) -> np.ndarray:
        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return np.zeros(0, dtype=np.float32)
        if self.src_rate == self.dst_rate:
            return arr

        if self._kernel is not None and self._filter_tail is not None:
            extended = np.concatenate((self._filter_tail, arr))
            filtered = np.convolve(extended, self._kernel, mode="valid").astype(np.float32, copy=False)
            self._filter_tail = extended[-(self._filter_tail.size) :].copy()
        else:
            filtered = arr

        if self._has_prev:
            buf = np.empty(filtered.size + 1, dtype=np.float32)
            buf[0] = self._prev_sample
            buf[1:] = filtered
        else:
            buf = filtered

        limit = buf.size - 1
        if self._phase > limit + 1e-9:
            self._phase -= float(limit)
            self._prev_sample = float(buf[-1])
            self._has_prev = True
            return np.zeros(0, dtype=np.float32)

        count = int(math.floor((limit - self._phase + 1e-9) / self._step)) + 1
        if count <= 0:
            self._phase -= float(limit)
            self._prev_sample = float(buf[-1])
            self._has_prev = True
            return np.zeros(0, dtype=np.float32)

        positions = self._phase + np.arange(count, dtype=np.float64) * self._step
        next_phase = self._phase + count * self._step
        positions = np.minimum(positions, float(limit))

        idx0 = np.floor(positions).astype(np.int64)
        idx1 = np.minimum(idx0 + 1, limit)
        frac = (positions - idx0).astype(np.float32)
        out = buf[idx0] * (1.0 - frac) + buf[idx1] * frac

        self._phase = next_phase - float(limit)
        self._prev_sample = float(buf[-1])
        self._has_prev = True
        return out.astype(np.float32, copy=False)


def _enumerate_wasapi(pa_instance) -> tuple[dict, list[dict], list[dict], list[dict]]:
    wasapi = pa_instance.get_host_api_info_by_type(pyaudio.paWASAPI)
    outputs: list[dict] = []
    inputs: list[dict] = []
    loopbacks: list[dict] = []
    for info in pa_instance.get_device_info_generator_by_host_api(host_api_index=wasapi["index"]):
        is_lb = bool(info.get("isLoopbackDevice", False))
        if is_lb:
            if int(info.get("maxInputChannels", 0) or 0) > 0:
                loopbacks.append(info)
            continue
        if int(info.get("maxOutputChannels", 0) or 0) > 0:
            outputs.append(info)
        if int(info.get("maxInputChannels", 0) or 0) > 0:
            inputs.append(info)
    return wasapi, outputs, inputs, loopbacks


def _find_loopback_for_output(output_name: str, loopbacks: list[dict], occurrence: int = 0) -> Optional[dict]:
    """Match an output endpoint to its exact WASAPI loopback device.

    Never performs substring matching so overlapping names like
    "耳机 (2- HECATE G2 Pro)" and "头戴式耳机 (2- HECATE G2 Pro)" cannot cross-match.
    """
    target_exact = str(output_name or "").strip()
    if not target_exact:
        return None

    expected = f"{target_exact}{_LOOPBACK_SUFFIX}"
    exact_matches = [d for d in loopbacks if str(d.get("name") or "").strip() == expected]
    if exact_matches:
        return exact_matches[occurrence] if 0 <= occurrence < len(exact_matches) else exact_matches[0]

    target_norm = _normalize_name(target_exact)
    norm_matches = [
        d for d in loopbacks if _normalize_name(_strip_loopback_suffix(str(d.get("name") or ""))) == target_norm
    ]
    if norm_matches:
        return norm_matches[occurrence] if 0 <= occurrence < len(norm_matches) else norm_matches[0]

    return None


def _find_input_for_name(mic_name: str, inputs: list[dict], occurrence: int = 0) -> Optional[dict]:
    target_exact = str(mic_name or "").strip()
    if not target_exact:
        return None

    exact_matches = [d for d in inputs if str(d.get("name") or "").strip() == target_exact]
    if exact_matches:
        return exact_matches[occurrence] if 0 <= occurrence < len(exact_matches) else exact_matches[0]

    target_norm = _normalize_name(target_exact)
    norm_matches = [d for d in inputs if _normalize_name(str(d.get("name") or "")) == target_norm]
    if norm_matches:
        return norm_matches[occurrence] if 0 <= occurrence < len(norm_matches) else norm_matches[0]

    return None


def _find_fallback_mic_candidates(pa_instance, mic_name: str, is_default: bool) -> list[dict]:
    """Find DirectSound/MME input devices matching a microphone as fallback."""
    candidates: list[dict] = []
    seen_indices: set[int] = set()
    target_exact = str(mic_name or "").strip()
    target_norm = _normalize_name(target_exact)

    for host_api_type in (pyaudio.paDirectSound, pyaudio.paMME):
        try:
            host_info = pa_instance.get_host_api_info_by_type(host_api_type)
        except Exception:
            continue
        try:
            devices = [
                d
                for d in pa_instance.get_device_info_generator_by_host_api(host_api_index=host_info["index"])
                if int(d.get("maxInputChannels", 0) or 0) > 0 and not d.get("isLoopbackDevice", False)
            ]
        except Exception:
            continue

        matched = None
        if target_exact:
            for d in devices:
                if str(d.get("name") or "").strip() == target_exact:
                    matched = d
                    break
            if matched is None:
                for d in devices:
                    if _normalize_name(str(d.get("name") or "")) == target_norm:
                        matched = d
                        break
            if matched is None and host_api_type == pyaudio.paMME:
                # Windows MME truncates legacy device names at 31 chars.
                for d in devices:
                    cand_name = str(d.get("name") or "").strip()
                    if len(cand_name) >= 24 and target_exact.startswith(cand_name):
                        matched = d
                        break

        if matched is None and is_default:
            default_idx = int(host_info.get("defaultInputDevice", -1))
            if default_idx >= 0:
                try:
                    matched = pa_instance.get_device_info_by_index(default_idx)
                except Exception:
                    matched = None

        if matched is not None:
            idx = int(matched["index"])
            if idx not in seen_indices:
                seen_indices.add(idx)
                candidates.append(matched)

    return candidates


def list_microphone_devices() -> dict:
    """List WASAPI microphones when PyAudioWPatch is the sole Windows backend."""
    if not is_available():
        return {"available": False, "default": None, "devices": [], "message": "PyAudioWPatch is not installed"}

    with _lifecycle_lock:
        try:
            pa = pyaudio.PyAudio()
        except Exception as error:
            return {"available": False, "default": None, "devices": [], "message": str(error)}
        try:
            wasapi, _, inputs, _ = _enumerate_wasapi(pa)
            default_index = int(wasapi.get("defaultInputDevice", -1))
        except Exception as error:
            return {"available": False, "default": None, "devices": [], "message": str(error)}
        finally:
            try:
                pa.terminate()
            except Exception:
                pass

    seen: set[str] = set()
    devices: list[dict] = []
    default_entry = None
    for info in inputs:
        name = str(info.get("name") or "").strip()
        if not name:
            continue
        norm = _normalize_name(name)
        is_default = int(info.get("index", -2)) == default_index
        if norm in seen:
            continue
        seen.add(norm)
        device_id = _make_device_id("in", name, 0)
        entry = {"id": device_id, "name": name, "is_default": is_default}
        devices.append(entry)
        if is_default:
            default_entry = {"id": device_id, "name": name}

    devices.sort(key=lambda item: (not item.get("is_default"), str(item.get("name", "")).casefold()))
    return {"available": True, "default": default_entry, "devices": devices}


def list_output_devices() -> dict:
    """List WASAPI output devices with loopback support when PyAudioWPatch is the sole backend."""
    if not is_available():
        return {"available": False, "default": None, "devices": [], "message": "PyAudioWPatch is not installed"}

    with _lifecycle_lock:
        try:
            pa = pyaudio.PyAudio()
        except Exception as error:
            return {"available": False, "default": None, "devices": [], "message": str(error)}
        try:
            wasapi, outputs, _, loopbacks = _enumerate_wasapi(pa)
            default_index = int(wasapi.get("defaultOutputDevice", -1))
        except Exception as error:
            return {"available": False, "default": None, "devices": [], "message": str(error)}
        finally:
            try:
                pa.terminate()
            except Exception:
                pass

    counts: dict[str, int] = {}
    devices: list[dict] = []
    default_entry = None
    for info in outputs:
        name = str(info.get("name") or "").strip()
        if not name:
            continue
        occurrence = counts.get(name, 0)
        counts[name] = occurrence + 1
        if _find_loopback_for_output(name, loopbacks, occurrence) is None:
            continue
        device_id = _make_device_id("out", name, occurrence)
        is_default = int(info.get("index", -2)) == default_index
        devices.append({"id": device_id, "name": name, "is_default": is_default})
        if is_default:
            default_entry = {"id": device_id, "name": name}

    devices.sort(key=lambda item: (not item.get("is_default"), str(item.get("name", "")).casefold()))
    return {"available": True, "default": default_entry, "devices": devices}


def resolve_device_selection(kind: str, selected_id: str) -> tuple[str, int, bool, bool]:
    """Resolve a PyAudioWPatch device ID when SoundCard is not available.

    Returns `(target_name, occurrence, is_default, cleared_stale_selection)`.
    """
    if not is_available():
        return "", 0, True, False

    listing = list_output_devices() if kind == "out" else list_microphone_devices()
    devices = listing.get("devices") or []
    default = listing.get("default")
    default_name = str(default.get("name") or "") if isinstance(default, dict) else ""

    if selected_id:
        for item in devices:
            if item.get("id") == selected_id:
                parsed = _parse_device_id(selected_id, kind)
                occ = parsed[1] if parsed is not None else 0
                return str(item.get("name") or ""), occ, False, False
        return default_name, 0, True, True

    return default_name, 0, True, False


def device_signature(source: str, selected_id: str) -> str:
    """Return a signature string when SoundCard is absent on Windows."""
    kind = "out" if source == "system" else "in"
    name, occurrence, _, _ = resolve_device_selection(kind, selected_id)
    if not name:
        return ""
    return _make_device_id(kind, name, occurrence)


class PyAudioRecorder:
    """SoundCard-compatible context manager using PyAudioWPatch callback streams.

    Opens the WASAPI endpoint at its native sample rate and channel count,
    downmixes to mono float32, and resamples cleanly to `sample_rate`.
    When loopback is silent (no callbacks delivered by WASAPI), `record()`
    returns paced silence without blocking stop/source-switch events.
    """

    def __init__(
        self,
        *,
        is_loopback: bool,
        target_name: str = "",
        occurrence: int = 0,
        is_default: bool = True,
        sample_rate: int = 16000,
        stop: Optional[Callable[[], bool]] = None,
    ):
        self.is_loopback = bool(is_loopback)
        self.target_name = str(target_name or "").strip()
        self.occurrence = max(0, int(occurrence))
        self.is_default = bool(is_default)
        self.sample_rate = max(1, int(sample_rate))
        self.stop = stop or (lambda: False)

        self._pa = None
        self._stream = None
        self._channels = 1
        self._sample_format = None
        self._native_rate = self.sample_rate
        self._resampler: Optional[StreamingResampler] = None
        self._queue: "queue.Queue[bytes]" = queue.Queue(maxsize=64)
        self._pending: "deque[np.ndarray]" = deque()
        self._pending_len = 0
        self._closed = False
        self.opened_device_name = ""

    def __enter__(self):
        if not is_available():
            raise RuntimeError("PyAudioWPatch is not available on this platform")

        with _lifecycle_lock:
            self._closed = False
            self._pa = pyaudio.PyAudio()
            try:
                candidates = self._resolve_candidates(self._pa)
                if not candidates:
                    kind = "loopback output" if self.is_loopback else "microphone"
                    raise RuntimeError(f"No matching WASAPI {kind} device found for '{self.target_name or 'default'}'")
                self._open_first_working_stream(self._pa, candidates)
                return self
            except BaseException:
                self._cleanup_locked()
                raise

    def _resolve_candidates(self, pa_instance) -> list[dict]:
        wasapi, outputs, inputs, loopbacks = _enumerate_wasapi(pa_instance)
        candidates: list[dict] = []

        if self.is_loopback:
            primary = None
            if self.target_name:
                primary = _find_loopback_for_output(self.target_name, loopbacks, self.occurrence)
            if primary is None and self.is_default:
                default_out_idx = int(wasapi.get("defaultOutputDevice", -1))
                default_out = next((d for d in outputs if int(d.get("index", -2)) == default_out_idx), None)
                if default_out is not None:
                    primary = _find_loopback_for_output(str(default_out.get("name") or ""), loopbacks, 0)
            if primary is not None:
                candidates.append(primary)
            return candidates

        primary = None
        if self.target_name:
            primary = _find_input_for_name(self.target_name, inputs, self.occurrence)
        if primary is None and self.is_default:
            default_in_idx = int(wasapi.get("defaultInputDevice", -1))
            primary = next((d for d in inputs if int(d.get("index", -2)) == default_in_idx), None)
        if primary is not None:
            candidates.append(primary)

        for fallback in _find_fallback_mic_candidates(pa_instance, self.target_name, self.is_default):
            candidates.append(fallback)
        return candidates

    def _open_first_working_stream(self, pa_instance, candidates: list[dict]) -> None:
        last_error: Optional[Exception] = None
        for device in candidates:
            max_channels = max(1, int(device.get("maxInputChannels", 1) or 1))
            channel_attempts: list[int] = []
            for ch in (max_channels, 2, 1):
                if 1 <= ch <= max_channels and ch not in channel_attempts:
                    channel_attempts.append(ch)
            if 1 not in channel_attempts:
                channel_attempts.append(1)

            default_rate = int(round(float(device.get("defaultSampleRate", 0) or 0)))
            rate_attempts: list[int] = []
            for rate in (default_rate, self.sample_rate, *_FALLBACK_SAMPLE_RATES):
                if rate > 0 and rate not in rate_attempts:
                    rate_attempts.append(rate)

            format_attempts = (pyaudio.paFloat32, pyaudio.paInt16)
            for rate in rate_attempts:
                for channels in channel_attempts:
                    for sample_format in format_attempts:
                        frames_per_buffer = max(160, int(round(rate * 0.02)))
                        stream = None
                        try:
                            self._channels = channels
                            self._sample_format = sample_format
                            self._native_rate = rate
                            self._resampler = StreamingResampler(rate, self.sample_rate)
                            stream = pa_instance.open(
                                format=sample_format,
                                channels=channels,
                                rate=rate,
                                input=True,
                                input_device_index=int(device["index"]),
                                frames_per_buffer=frames_per_buffer,
                                stream_callback=self._on_audio,
                            )
                            stream.start_stream()
                            self._stream = stream
                            self.opened_device_name = str(device.get("name") or "")
                            return
                        except Exception as error:
                            last_error = error
                            if stream is not None:
                                try:
                                    stream.stop_stream()
                                except Exception:
                                    pass
                                try:
                                    stream.close()
                                except Exception:
                                    pass

        if last_error is not None:
            raise OSError(f"Failed to open audio capture stream: {last_error}") from last_error
        raise OSError("Failed to open audio capture stream")

    def _on_audio(self, in_data, frame_count, time_info, status):
        if self._closed:
            return (None, pyaudio.paComplete)
        if in_data:
            try:
                self._queue.put_nowait(in_data)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(in_data)
                except queue.Full:
                    pass
        return (None, pyaudio.paContinue)

    def _decode_chunk(self, raw: bytes) -> np.ndarray:
        if not raw:
            return np.zeros(0, dtype=np.float32)
        if self._sample_format == pyaudio.paInt16:
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        else:
            samples = np.frombuffer(raw, dtype=np.float32)

        channels = max(1, int(self._channels))
        usable = (samples.size // channels) * channels
        if usable == 0:
            return np.zeros(0, dtype=np.float32)
        if channels > 1:
            mono = np.mean(samples[:usable].reshape(-1, channels), axis=1, dtype=np.float32)
        else:
            mono = samples[:usable].astype(np.float32, copy=False)

        if self._resampler is not None:
            return self._resampler.process(mono)
        return mono

    def _enqueue_decoded(self, raw: bytes) -> None:
        chunk = self._decode_chunk(raw)
        if chunk.size > 0:
            self._pending.append(chunk)
            self._pending_len += int(chunk.size)

    def _consume_pending(self, count: int) -> np.ndarray:
        remaining = min(int(count), self._pending_len)
        if remaining <= 0:
            return np.zeros(0, dtype=np.float32)
        parts: list[np.ndarray] = []
        while remaining > 0 and self._pending:
            head = self._pending[0]
            head_len = int(head.size)
            if head_len <= remaining:
                parts.append(head)
                self._pending.popleft()
                remaining -= head_len
                self._pending_len -= head_len
                continue
            parts.append(head[:remaining])
            self._pending[0] = head[remaining:]
            self._pending_len -= remaining
            remaining = 0
        if not parts:
            return np.zeros(0, dtype=np.float32)
        if len(parts) == 1:
            return parts[0]
        return np.concatenate(parts)

    def record(self, numframes: int) -> np.ndarray:
        target = max(1, int(numframes))
        had_initial_data = self._pending_len > 0
        deadline = time.monotonic() + (target / float(self.sample_rate))

        while self._pending_len < target and not self._closed and not self.stop():
            drained = False
            while self._pending_len < target:
                try:
                    raw = self._queue.get_nowait()
                except queue.Empty:
                    break
                self._enqueue_decoded(raw)
                drained = True

            if self._pending_len >= target:
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if not drained and self._stream is not None and not self._stream.is_active():
                    raise OSError("Audio capture stream is no longer active")
                break

            try:
                raw = self._queue.get(timeout=min(0.015, remaining))
                self._enqueue_decoded(raw)
            except queue.Empty:
                if self._stream is not None and not self._stream.is_active():
                    raise OSError("Audio capture stream is no longer active")

        chunk = self._consume_pending(target)
        if chunk.size == target:
            return chunk
        if chunk.size == 0:
            return np.zeros(target, dtype=np.float32)

        pad = np.zeros(target - chunk.size, dtype=np.float32)
        if had_initial_data:
            return np.concatenate((chunk, pad))
        return np.concatenate((pad, chunk))

    def _cleanup_locked(self) -> None:
        self._closed = True
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        pa = self._pa
        self._pa = None
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._pending.clear()
        self._pending_len = 0

    def __exit__(self, *_):
        with _lifecycle_lock:
            self._cleanup_locked()
        return False
