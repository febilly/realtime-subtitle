"""Process-wide shared Qwen3-ASR weight registry for concurrent Listen + Speak.

Both the desktop/system-audio ("Listen") pipeline and the microphone ("Speak")
pipeline may run local Qwen3-ASR simultaneously. Loading two copies of the GGUF
decoder and mtmd audio encoder would double VRAM usage while VRChat is running.

This registry keeps a single owner ``Qwen3ASREngine`` per (decoder_path,
mmproj_path, device, encoder_device) key with reference counting. Each caller
receives a ``SharedQwenASRHandle`` backed by ``owner.create_shared_context_worker()``:
- Model weights and audio encoder are shared (single VRAM allocation).
- Each caller has its own KV cache, speculative draft tokens, prompt context,
  hotword corpus, and forced-language setting.
- ``transcribe()`` and ``probe_transcribe()`` serialize on the owner's
  inference lock so concurrent calls queue safely on the GPU.
- Calling ``unload()`` on a handle releases its own KV context and decrements
  the owner refcount; the shared weights are unloaded only when the last handle
  is released.
"""
from __future__ import annotations

import gc
import logging
import threading
from typing import Any, Callable, Dict, Optional

import realtime_subtitle.core.config as config
from .asr_qwen3 import Qwen3ASREngine
from .model_manager import get_qwen3_asr_files

logger = logging.getLogger(__name__)


class SharedQwenASRHandle:
    """Per-stream proxy sharing weights with a process-wide owner engine."""

    def __init__(
        self,
        worker: Qwen3ASREngine,
        inference_lock: threading.Lock,
        release_fn: Callable[["SharedQwenASRHandle"], bool],
    ) -> None:
        self._worker = worker
        self._inference_lock = inference_lock
        self._release_fn = release_fn
        self._closed = False
        self._close_lock = threading.Lock()

    @property
    def language(self) -> Optional[str]:
        return getattr(self._worker, "language", None)

    @property
    def device(self) -> str:
        return str(getattr(self._worker, "device", "auto"))

    def set_language(self, language: str) -> None:
        with self._inference_lock:
            if not self._closed:
                self._worker.set_language(language)

    def set_corpus_text(self, text: Optional[str]) -> None:
        with self._inference_lock:
            if not self._closed:
                self._worker.set_corpus_text(text)

    def set_context(self, context: str) -> None:
        with self._inference_lock:
            if not self._closed:
                self._worker.set_context(context)

    def reset_draft(self) -> None:
        with self._inference_lock:
            if not self._closed:
                self._worker.reset_draft()

    def transcribe(self, audio, *args, **kwargs):
        with self._inference_lock:
            if self._closed:
                return None
            return self._worker.transcribe(audio, *args, **kwargs)

    def probe_transcribe(self, audio):
        with self._inference_lock:
            if self._closed:
                return None
            return self._worker.probe_transcribe(audio)

    def unload(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        with self._inference_lock:
            try:
                self._worker.unload()
            except Exception:
                logger.debug("Shared Qwen3-ASR worker unload failed", exc_info=True)
        self._release_fn(self)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._worker, name)


_registry: Dict[tuple, Dict[str, Any]] = {}
_registry_lock = threading.Lock()


def _registry_key(
    model_dir: Optional[str] = None,
    use_gpu_encoder: Optional[bool] = None,
) -> tuple:
    files = get_qwen3_asr_files(model_dir)
    if files is not None:
        decoder_path, mmproj_path = str(files[0]), str(files[1])
    else:
        decoder_path, mmproj_path = str(model_dir or ""), ""
    device = str(getattr(config, "LOCAL_INFERENCE_DEVICE", "auto") or "auto").strip().lower()
    if use_gpu_encoder is None:
        enc_choice = str(getattr(config, "LOCAL_QWEN_ENCODER_DEVICE", "auto") or "auto").strip().lower()
    else:
        enc_choice = "gpu" if use_gpu_encoder else "cpu"
    return (decoder_path, mmproj_path, device, enc_choice)


def _new_entry() -> Dict[str, Any]:
    return {
        "owner": None,
        "refcount": 0,
        "loading": False,
        "load_event": threading.Event(),
        "inference_lock": threading.Lock(),
    }


def acquire_shared_qwen_asr(
    *,
    model_dir: Optional[str] = None,
    use_gpu_encoder: Optional[bool] = None,
    corpus_text: Optional[str] = None,
    source_language: str = "auto",
    owner_factory: Optional[Callable[[], Qwen3ASREngine]] = None,
) -> SharedQwenASRHandle:
    """Acquire an isolated worker handle backed by a shared Qwen3-ASR owner."""
    key = _registry_key(model_dir=model_dir, use_gpu_encoder=use_gpu_encoder)
    while True:
        with _registry_lock:
            entry = _registry.get(key)
            if entry is None:
                entry = _new_entry()
                _registry[key] = entry
            if entry["owner"] is not None:
                entry["refcount"] += 1
                owner = entry["owner"]
                inf_lock = entry["inference_lock"]
                wait_inflight = False
                need_load = False
            elif entry["loading"]:
                event = entry["load_event"]
                wait_inflight = True
                need_load = False
                owner = None
                inf_lock = None
            else:
                entry["loading"] = True
                entry["load_event"].clear()
                entry["refcount"] += 1
                wait_inflight = False
                need_load = True
                owner = None
                inf_lock = entry["inference_lock"]

        if wait_inflight:
            event.wait()
            continue

        if need_load:
            try:
                if owner_factory is not None:
                    owner = owner_factory()
                else:
                    owner = Qwen3ASREngine(
                        model_dir=model_dir,
                        use_gpu_encoder=use_gpu_encoder,
                    )
            except Exception:
                with _registry_lock:
                    entry["owner"] = None
                    entry["loading"] = False
                    entry["refcount"] = max(0, entry["refcount"] - 1)
                    if entry["refcount"] == 0 and _registry.get(key) is entry:
                        del _registry[key]
                    entry["load_event"].set()
                raise
            with _registry_lock:
                entry["owner"] = owner
                entry["loading"] = False
                entry["load_event"].set()
                logger.info(
                    "Shared Qwen3-ASR owner loaded (refcount=%d): %s",
                    entry["refcount"],
                    key,
                )

        try:
            with inf_lock:
                worker = owner.create_shared_context_worker()
                if source_language:
                    worker.set_language(source_language)
                if corpus_text:
                    worker.set_corpus_text(corpus_text)
        except Exception:
            _release_entry_ref(key, owner)
            raise

        def _release(_handle: SharedQwenASRHandle, _k=key, _o=owner) -> bool:
            return _release_entry_ref(_k, _o)

        return SharedQwenASRHandle(worker, inf_lock, _release)


def _release_entry_ref(key: tuple, owner: Qwen3ASREngine) -> bool:
    disposed_owner = None
    inf_lock = None
    with _registry_lock:
        entry = _registry.get(key)
        if entry is None or entry["owner"] is not owner:
            return False
        entry["refcount"] -= 1
        if entry["refcount"] <= 0:
            entry["refcount"] = 0
            disposed_owner = entry["owner"]
            inf_lock = entry["inference_lock"]
            entry["owner"] = None
            del _registry[key]
        else:
            logger.debug(
                "Shared Qwen3-ASR handle released (remaining refcount=%d)",
                entry["refcount"],
            )
            return False

    if disposed_owner is not None:
        if inf_lock is not None:
            inf_lock.acquire()
        try:
            disposed_owner.unload()
        finally:
            if inf_lock is not None:
                inf_lock.release()
        gc.collect()
        logger.info("Shared Qwen3-ASR owner unloaded (refcount=0)")
        return True
    return False


def get_shared_asr_runtime_status() -> Dict[str, Any]:
    """Return a snapshot of loaded shared Qwen3-ASR owners."""
    with _registry_lock:
        owners = [
            {
                "decoder_path": key[0] or None,
                "device": key[2],
                "encoder_device": key[3],
                "loaded": entry["owner"] is not None,
                "loading": bool(entry["loading"] and entry["owner"] is None),
                "refcount": int(entry["refcount"]),
            }
            for key, entry in _registry.items()
        ]
    return {
        "loaded": any(item["loaded"] for item in owners),
        "loading": any(item["loading"] for item in owners),
        "owners": owners,
    }
