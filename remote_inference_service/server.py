#!/usr/bin/env python3
"""Unified WebSocket inference service for Realtime Subtitle's remote models.

Default models:
- ASR: Qwen3-ASR 1.7B on llama.cpp b11985 native mtmd (dynamic microbatching)
- Translation: Hy-MT3 7B StreamRevise via private llama-server HTTP endpoint
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import socket
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from websockets.asyncio.server import serve

SERVICE_DIR = Path(__file__).resolve().parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import protocol  # noqa: E402
from protocol import (  # noqa: E402
    ASR_ENGINES,
    DEFAULT_TRANSLATION_MODEL,
    PROTOCOL_VERSION,
    TRANSLATION_SERVICES,
    build_translation_prompt,
    clean_translation_output,
    finalize_translation,
    find_translation_gguf,
    history_signature,
    model_label,
    normalize_model_kind,
    prompt_mode_for,
    source_text,
    stop_sequences_for,
)


def parse_args() -> argparse.Namespace:
    project_root = SERVICE_DIR.parent
    default_runtime = os.getenv("REALTIME_SUBTITLE_RUNTIME_ROOT") or os.getenv("YAKUTAN_RUNTIME_ROOT") or str(project_root)
    default_models = (
        os.getenv("REALTIME_SUBTITLE_MODELS_ROOT")
        or os.getenv("YAKUTAN_MODELS_ROOT")
        or str(project_root / "local_models")
    )
    default_mt_model = (
        os.getenv("REMOTE_TRANSLATION_MODEL")
        or os.getenv("LOCAL_MT_MODEL")
        or DEFAULT_TRANSLATION_MODEL
    )
    default_llama_url = (
        os.getenv("REMOTE_HYMT_LLAMA_URL")
        or os.getenv("YAKUTAN_HYMT2_LLAMA_URL")
        or "http://127.0.0.1:18776/completion"
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18775)
    parser.add_argument("--runtime-root", default=default_runtime)
    parser.add_argument("--models-root", default=default_models)
    parser.add_argument(
        "--translation-model",
        default=default_mt_model,
        help="translation model kind served by llama-server (default: hymt3-7b)",
    )
    parser.add_argument("--llama-url", default=default_llama_url)
    parser.add_argument("--max-message-bytes", type=int, default=16 * 1024 * 1024)
    parser.add_argument("--hymt-max-new-tokens", "--hymt2-max-new-tokens", dest="hymt_max_new_tokens", type=int, default=160)
    parser.add_argument("--history-limit", type=int, default=10)
    parser.add_argument(
        "--qwen-workers",
        type=int,
        default=int(os.getenv("REMOTE_QWEN_WORKERS") or os.getenv("YAKUTAN_QWEN_WORKERS") or "16"),
        help="maximum Qwen sequence IDs combined into one llama.cpp microbatch",
    )
    parser.add_argument(
        "--qwen-batch-wait-ms",
        type=float,
        default=float(os.getenv("REMOTE_QWEN_BATCH_WAIT_MS") or os.getenv("YAKUTAN_QWEN_BATCH_WAIT_MS") or "80"),
        help="maximum adaptive batching delay for the oldest Qwen request",
    )
    return parser.parse_args()


def _require_dir(value: str, label: str) -> Path:
    path = Path(value).expanduser().resolve() if value else None
    if path is None or not path.is_dir():
        raise SystemExit(f"{label} is missing or not a directory: {value!r}")
    return path


def configure_runtime(runtime_root: Path, models_root: Path) -> None:
    root_str = str(runtime_root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    # Keep subprocess GPU probes aligned with the server's models/runtime paths.
    os.environ["REALTIME_SUBTITLE_LOCAL_MODELS_DIR"] = str(models_root)
    os.environ.pop("YAKUTAN_LLAMA_ABI_PROFILE", None)

    import realtime_subtitle.core.config as config
    from realtime_subtitle.local_inference import model_manager

    model_manager.MODELS_DIR = models_root
    os.environ["REALTIME_SUBTITLE_LLAMA_BIN_DIR"] = str(
        (models_root / model_manager.QWEN_LLAMA_VULKAN_BIN_DIR_NAME).resolve()
    )
    model_manager.prepare_qwen_llama_runtime_env()
    config.LOCAL_INFERENCE_DEVICE = "auto"
    config.LOCAL_QWEN_ENCODER_DEVICE = "gpu"
    config.LOCAL_QWEN_LOG_PIPELINE_TIMING = True


def _is_llama_server_online(url: str) -> bool:
    try:
        import urllib.parse

        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 18776
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.25)
            return sock.connect_ex((host, port)) == 0
    except Exception:
        return False


def _model_status(
    models_root: Path,
    *,
    translation_model: str = DEFAULT_TRANSLATION_MODEL,
    llama_url: str = "",
) -> dict[str, dict[str, Any]]:
    from realtime_subtitle.local_inference.model_manager import TRANSLATION_MODEL_SPECS, qwen3_required_paths

    kind = normalize_model_kind(translation_model)
    qwen_paths = qwen3_required_paths(models_root)
    qwen_missing = [str(path) for path in qwen_paths if not path.is_file()]

    mt_gguf = find_translation_gguf(models_root, kind)
    spec = TRANSLATION_MODEL_SPECS.get(kind, {})
    dir_name = spec.get("dir_name", kind)
    if mt_gguf is not None:
        mt_ready = True
        mt_missing: list[str] = []
    elif llama_url and _is_llama_server_online(llama_url):
        mt_ready = True
        mt_missing = []
    else:
        mt_ready = False
        mt_missing = [str(models_root / dir_name / "*.gguf")]

    mt_entry: dict[str, Any] = {
        "ready": mt_ready,
        "missing": mt_missing,
        "model_kind": kind,
        "model": mt_gguf.stem if mt_gguf is not None else model_label(models_root, kind),
    }

    result: dict[str, dict[str, Any]] = {
        "qwen3-asr": {"ready": not qwen_missing, "missing": qwen_missing},
        # Protocol v1 clients check models["hymt2"]["ready"] for remote MT readiness.
        "hymt2": dict(mt_entry),
    }
    if kind != "hymt2":
        result[kind] = dict(mt_entry)
    return result


@dataclass
class ASRSessionState:
    context: str = ""
    draft_tokens: list[int] = field(default_factory=list)


class ASREngineManager:
    def __init__(self, models_root: Path, *, qwen_workers: int, qwen_batch_wait_ms: float) -> None:
        self.models_root = models_root
        self._qwen_workers = max(1, int(qwen_workers))
        self._qwen_load_lock = asyncio.Lock()
        self._qwen_loaded = False
        self._qwen_scheduler: Any | None = None
        self._qwen_batch_wait_ms = max(0.0, float(qwen_batch_wait_ms))

    @staticmethod
    def _load_qwen_base():
        from realtime_subtitle.local_inference.asr_qwen3 import Qwen3ASREngine

        return Qwen3ASREngine(corpus_text=None)

    async def _ensure_qwen_pool(self) -> None:
        if self._qwen_loaded:
            return
        async with self._qwen_load_lock:
            if self._qwen_loaded:
                return
            base = await asyncio.to_thread(self._load_qwen_base)
            import realtime_subtitle.core.config as config
            from realtime_subtitle.local_inference.qwen_microbatch import (
                QwenDynamicBatchScheduler,
                QwenMicroBatchEngine,
            )

            n_ctx = int(getattr(config, "LOCAL_QWEN_ASR_N_CTX", 2048))
            engine = await asyncio.to_thread(
                QwenMicroBatchEngine,
                base,
                max_sequences=self._qwen_workers,
                n_ctx_per_sequence=n_ctx,
            )
            self._qwen_scheduler = QwenDynamicBatchScheduler(
                engine,
                max_wait_ms=self._qwen_batch_wait_ms,
            )
            self._qwen_loaded = True

    async def transcribe(
        self,
        name: str,
        state: ASRSessionState,
        audio: np.ndarray,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, float | int]]:
        queued_at = asyncio.get_running_loop().time()
        if name != "qwen3-asr":
            raise ValueError(f"unsupported ASR engine: {name}")
        await self._ensure_qwen_pool()
        from realtime_subtitle.local_inference.qwen_microbatch import QwenBatchInput

        if self._qwen_scheduler is None:
            raise RuntimeError("Qwen microbatch scheduler failed to initialize")
        result, context, draft, timing = await self._qwen_scheduler.submit(
            QwenBatchInput(
                audio=audio,
                language=str(payload.get("language") or "auto"),
                corpus_text=str(payload.get("corpus_text") or ""),
                context=str(payload.get("context") or state.context),
                draft_tokens=[] if payload.get("reset_draft") else list(state.draft_tokens),
                update_context=bool(payload.get("update_context", True)),
            )
        )
        state.context = context
        state.draft_tokens = draft
        total_ms = (asyncio.get_running_loop().time() - queued_at) * 1000
        timing["queue_ms"] = round(max(0.0, total_ms - float(timing.get("run_ms", 0.0))), 3)
        return result, state.context, timing


class HyMTBackend:
    def __init__(self, url: str, max_new_tokens: int, *, model_kind: str = DEFAULT_TRANSLATION_MODEL) -> None:
        self.url = url
        self.max_new_tokens = max_new_tokens
        self.model_kind = normalize_model_kind(model_kind)
        self.stop_sequences = stop_sequences_for(self.model_kind)

    async def complete(self, prompt: str, repeat_penalty: float = 1.0, max_new_tokens: int = 0) -> str:
        payload: dict[str, Any] = {
            "prompt": prompt,
            "n_predict": max(self.max_new_tokens, max_new_tokens),
            "repeat_penalty": repeat_penalty,
            "temperature": 0,
            "cache_prompt": True,
        }
        if self.stop_sequences:
            payload["stop"] = self.stop_sequences
        body = json.dumps(payload).encode("utf-8")

        def call() -> dict[str, Any]:
            request = urllib.request.Request(
                self.url, data=body, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(request, timeout=600) as response:
                return json.loads(response.read().decode("utf-8"))

        data = await asyncio.to_thread(call)
        return clean_translation_output(str(data.get("content") or ""), model_kind=self.model_kind)


async def _translate(backend: HyMTBackend, prompt: str, source: str) -> str:
    from realtime_subtitle.local_inference.repetition_guard import (
        RETRY_REPEAT_PENALTY,
        is_runaway,
        max_translation_tokens,
    )

    max_new_tokens = max_translation_tokens(source)
    translation = await backend.complete(prompt, max_new_tokens=max_new_tokens)
    if is_runaway(translation, source):
        translation = await backend.complete(
            prompt, repeat_penalty=RETRY_REPEAT_PENALTY, max_new_tokens=max_new_tokens
        )
    return translation


async def handle_asr(websocket, init: dict[str, Any], manager: ASREngineManager) -> None:
    engine = str(init.get("engine") or "")
    if engine not in ASR_ENGINES or engine != "qwen3-asr":
        await websocket.send(json.dumps({"type": "error", "code": "unsupported_engine"}))
        return
    state = ASRSessionState()
    await websocket.send(json.dumps({
        "type": "init_ok",
        "service": "asr",
        "protocol_version": PROTOCOL_VERSION,
        "engine": engine,
        "sample_rate": 16000,
    }))
    async for raw in websocket:
        try:
            payload = json.loads(raw)
            if payload.get("type") != "transcribe":
                raise ValueError("transcribe_required")
            if payload.get("audio_format") != "f32le" or int(payload.get("sample_rate") or 0) != 16000:
                raise ValueError("unsupported_audio_format")
            audio = np.frombuffer(base64.b64decode(payload.get("audio_base64") or ""), dtype="<f4").copy()
            result, context, timing = await manager.transcribe(engine, state, audio, payload)
            await websocket.send(json.dumps({
                "type": "recognition",
                "request_id": payload.get("request_id"),
                "engine": engine,
                "result": result,
                "context": context,
                "timing": timing,
            }, ensure_ascii=False))
        except Exception as exc:
            await websocket.send(json.dumps({
                "type": "error",
                "code": "asr_request_failed",
                "message": str(exc),
            }, ensure_ascii=False))


async def handle_translation(
    websocket,
    init: dict[str, Any],
    backend: HyMTBackend,
    history_limit: int,
    *,
    model_name: str,
) -> None:
    source_lang = str(init.get("source_lang") or "en").lower()
    target_lang = str(init.get("target_lang") or "zh").lower()
    model_kind = backend.model_kind
    await websocket.send(json.dumps({
        "type": "init_ok",
        "service": "hymt2",
        "protocol_version": PROTOCOL_VERSION,
        "direction": f"{source_lang}->{target_lang}",
        "model": model_name,
        "model_kind": model_kind,
        "hypothesis_mode": "sentence_revision",
        "source_token_join_mode": "verbatim",
        "prompt_mode": prompt_mode_for(model_kind),
    }))
    prev_context_sig: tuple | None = None
    async for raw in websocket:
        try:
            payload = json.loads(raw)
            if payload.get("type") != "update":
                raise ValueError("update_required")
            source = source_text(payload)
            current_sig = history_signature(payload.get("history"), history_limit, model_kind=model_kind)
            context_unchanged = prev_context_sig is None or prev_context_sig == current_sig
            prompt = build_translation_prompt(
                payload, source, model_kind=model_kind, history_limit=history_limit
            )
            translation = await _translate(backend, prompt, source)
            committed, stop_reason = finalize_translation(
                payload,
                source,
                translation,
                model_kind=model_kind,
                context_unchanged=context_unchanged,
            )
            is_final = bool(payload.get("is_final"))
            prev_context_sig = None if is_final else current_sig
            await websocket.send(json.dumps({
                "type": "translation",
                "seq": payload.get("seq"),
                "source_lang": str(payload.get("source_lang") or source_lang).lower(),
                "target_lang": str(payload.get("target_lang") or target_lang).lower(),
                "committed_text": committed,
                "committed_delta": "",
                "buffer_text": "",
                "covered_source_units": len(source),
                "stop_reason": stop_reason,
                "final": is_final,
            }, ensure_ascii=False))
        except Exception as exc:
            await websocket.send(json.dumps({
                "type": "error",
                "code": "hymt2_request_failed",
                "message": str(exc),
            }, ensure_ascii=False))


async def main() -> None:
    args = parse_args()
    runtime_root = _require_dir(args.runtime_root, "runtime root")
    models_root = _require_dir(args.models_root, "models root")
    configure_runtime(runtime_root, models_root)

    model_kind = normalize_model_kind(args.translation_model)
    active_model_name = model_label(models_root, model_kind)
    status = _model_status(models_root, translation_model=model_kind, llama_url=args.llama_url)

    manager = ASREngineManager(
        models_root,
        qwen_workers=args.qwen_workers,
        qwen_batch_wait_ms=args.qwen_batch_wait_ms,
    )
    hymt = HyMTBackend(args.llama_url, args.hymt_max_new_tokens, model_kind=model_kind)

    async def connection(websocket) -> None:
        try:
            raw = await websocket.recv()
            message = json.loads(raw)
            if message.get("type") == "health":
                current_status = _model_status(
                    models_root, translation_model=model_kind, llama_url=args.llama_url
                )
                ready = bool(
                    current_status.get("qwen3-asr", {}).get("ready")
                    and current_status.get("hymt2", {}).get("ready")
                )
                await websocket.send(json.dumps({
                    "type": "health_ok",
                    "protocol_version": PROTOCOL_VERSION,
                    "ready": ready,
                    "translation_model": model_kind,
                    "models": current_status,
                    "hostname": socket.gethostname(),
                }))
                return
            if message.get("type") != "init":
                await websocket.send(json.dumps({"type": "error", "code": "init_required"}))
                return
            service = str(message.get("service") or "hymt2")
            if service == "asr":
                await handle_asr(websocket, message, manager)
            elif service in TRANSLATION_SERVICES:
                await handle_translation(
                    websocket, message, hymt, args.history_limit, model_name=active_model_name
                )
            else:
                await websocket.send(json.dumps({"type": "error", "code": "unsupported_service"}))
        except Exception as exc:
            try:
                await websocket.send(json.dumps({
                    "type": "error",
                    "code": "connection_failed",
                    "message": str(exc),
                }, ensure_ascii=False))
            except Exception:
                pass

    async with serve(
        connection,
        args.host,
        args.port,
        max_size=args.max_message_bytes,
        ping_interval=20,
        ping_timeout=20,
    ):
        print(json.dumps({
            "ready": True,
            "host": args.host,
            "port": args.port,
            "translation_model": model_kind,
            "model_name": active_model_name,
            "models": status,
            "hostname": socket.gethostname(),
        }), flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
