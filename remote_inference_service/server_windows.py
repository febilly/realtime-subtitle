#!/usr/bin/env python3
"""Unified WebSocket inference service for Realtime Subtitle on Windows hosts (Foreground Console).

默认模型：Qwen3-ASR 1.7B + Hy-MT3 7B StreamRevise。
- Qwen3-ASR 使用原生 llama.cpp mtmd，Qwen 微批池默认关闭以节省显存；
- 翻译模型优先使用进程内引擎（local_models/hymt3-7b/*.gguf 存在时），外部 llama-server 仅作回退；
- 默认仅监听 127.0.0.1；供局域网连接请显式传 --host 0.0.0.0（服务无鉴权）；
- 支持启动预热 (--warmup auto|all|none)。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import socket
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import numpy as np
from websockets.asyncio.server import serve

SERVICE_DIR = Path(__file__).resolve().parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from protocol import (  # noqa: E402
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
    warmup_prompt,
)
from winutils import check_dependencies, get_local_ips  # noqa: E402


def log(tag: str, msg: str) -> None:
    now_str = datetime.now().strftime("%H:%M:%S")
    print(f"[{now_str}] [{tag}] {msg}", flush=True)


def log_err(tag: str, msg: str) -> None:
    now_str = datetime.now().strftime("%H:%M:%S")
    print(f"[{now_str}] [{tag}] [ERROR] {msg}", flush=True)


def get_client_str(websocket: Any) -> str:
    try:
        addr = getattr(websocket, "remote_address", None)
        if addr and isinstance(addr, tuple):
            return f"{addr[0]}:{addr[1]}"
    except Exception:
        pass
    return "client"


def check_runtime_dependencies() -> list[str]:
    _, missing = check_dependencies()
    return missing


def parse_args() -> argparse.Namespace:
    project_root = SERVICE_DIR.parent
    default_runtime = os.getenv("REALTIME_SUBTITLE_RUNTIME_ROOT") or str(project_root)
    default_models = os.getenv("REALTIME_SUBTITLE_MODELS_ROOT") or str(project_root / "local_models")
    default_mt = os.getenv("REMOTE_TRANSLATION_MODEL") or os.getenv("LOCAL_MT_MODEL") or DEFAULT_TRANSLATION_MODEL
    default_llama_url = (
        os.getenv("REMOTE_HYMT_LLAMA_URL")
        or os.getenv("YAKUTAN_HYMT2_LLAMA_URL")
        or "http://127.0.0.1:18776/completion"
    )

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="监听地址 (默认 127.0.0.1 仅本机使用；供局域网连接请显式指定 0.0.0.0，注意本服务无鉴权)",
    )
    parser.add_argument("--port", type=int, default=18775, help="WebSocket 监听端口 (默认 18775)")
    parser.add_argument("--runtime-root", default=default_runtime)
    parser.add_argument("--models-root", default=default_models)
    parser.add_argument(
        "--translation-model",
        default=default_mt,
        help="翻译模型类型 (默认 hymt3-7b；可选 hymt3-7b / hymt3-1.8b / index-translate / hymt2)",
    )
    parser.add_argument("--llama-url", default=default_llama_url)
    parser.add_argument("--max-message-bytes", type=int, default=16 * 1024 * 1024)
    parser.add_argument("--hymt-max-new-tokens", "--hymt2-max-new-tokens", dest="hymt_max_new_tokens", type=int, default=160)
    parser.add_argument("--history-limit", type=int, default=10)
    parser.add_argument(
        "--microbatch",
        action="store_true",
        default=False,
        help="启用 Qwen 动态微批并发池 (适用于大显存 GPU；默认关闭以节省显存)",
    )
    parser.add_argument(
        "--qwen-workers",
        type=int,
        default=int(os.getenv("REMOTE_QWEN_WORKERS") or "16"),
        help="maximum Qwen sequence IDs combined into one llama.cpp microbatch",
    )
    parser.add_argument(
        "--qwen-batch-wait-ms",
        type=float,
        default=float(os.getenv("REMOTE_QWEN_BATCH_WAIT_MS") or "80"),
        help="maximum adaptive batching delay for the oldest Qwen request",
    )
    parser.add_argument(
        "--hymt-device",
        "--hymt2-device",
        dest="hymt_device",
        default=os.getenv("REMOTE_HYMT_DEVICE") or "auto",
        choices=["auto", "cpu", "gpu"],
        help="翻译模型运行设备 (默认 auto: 优先 GPU，显存不足自动降级至 CPU)",
    )
    parser.add_argument(
        "--warmup",
        dest="warmup",
        choices=["auto", "all", "none"],
        default="auto",
        help="启动预热策略 (默认 auto/all 预热 Qwen3-ASR 与翻译模型；none 不预热)",
    )
    parser.add_argument(
        "--no-warmup",
        dest="warmup",
        action="store_const",
        const="none",
        help="禁用启动预热 (等价于 --warmup none)",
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
            sock.settimeout(0.15)
            return sock.connect_ex((host, port)) == 0
    except Exception:
        return False


def _model_status(
    models_root: Path,
    llama_url: str = "",
    *,
    translation_model: str = DEFAULT_TRANSLATION_MODEL,
) -> dict[str, dict[str, Any]]:
    from realtime_subtitle.local_inference.model_manager import (
        TRANSLATION_MODEL_SPECS,
        llama_runtime_required_paths,
        qwen3_required_paths,
    )

    kind = normalize_model_kind(translation_model)
    qwen_missing = [str(path) for path in qwen3_required_paths(models_root) if not path.is_file()]
    result: dict[str, dict[str, Any]] = {
        "qwen3-asr": {"ready": not qwen_missing, "missing": qwen_missing},
    }

    mt_gguf = find_translation_gguf(models_root, kind)
    spec = TRANSLATION_MODEL_SPECS.get(kind, {})
    dir_name = spec.get("dir_name", kind)
    if mt_gguf is not None:
        missing = [str(path) for path in llama_runtime_required_paths(models_root) if not path.is_file()]
        mt_entry: dict[str, Any] = {
            "ready": not missing,
            "missing": missing,
            "model_kind": kind,
            "model": mt_gguf.stem,
        }
    elif llama_url and _is_llama_server_online(llama_url):
        mt_entry = {
            "ready": True,
            "missing": [],
            "model_kind": kind,
            "model": model_label(models_root, kind),
        }
    else:
        mt_entry = {
            "ready": False,
            "missing": [f"缺失模型文件: {dir_name}/*.gguf 且外部 llama-server 未运行"],
            "model_kind": kind,
            "model": model_label(models_root, kind),
        }

    result["hymt2"] = dict(mt_entry)
    if kind != "hymt2":
        result[kind] = dict(mt_entry)

    if result["qwen3-asr"]["ready"]:
        missing_mods = []
        for mod in ("gguf", "soundfile"):
            try:
                __import__(mod)
            except ImportError:
                missing_mods.append(f"Python 依赖: {mod}")
        if missing_mods:
            result["qwen3-asr"]["ready"] = False
            result["qwen3-asr"]["missing"].extend(missing_mods)

    return result


@dataclass
class ASRSessionState:
    context: str = ""
    draft_tokens: list[int] = field(default_factory=list)
    qwen_worker: Any | None = None


class ASREngineManager:
    def __init__(
        self,
        models_root: Path,
        *,
        use_microbatch: bool = False,
        qwen_workers: int = 16,
        qwen_batch_wait_ms: float = 80.0,
    ) -> None:
        self.models_root = models_root
        self.use_microbatch = use_microbatch
        self._qwen_engine: Any | None = None
        self._qwen_lock = asyncio.Lock()
        self._qwen_workers = max(1, int(qwen_workers))
        self._qwen_batch_wait_ms = max(0.0, float(qwen_batch_wait_ms))
        self._qwen_scheduler: Any | None = None

    @staticmethod
    def _load_qwen_base():
        from realtime_subtitle.local_inference.asr_qwen3 import Qwen3ASREngine

        return Qwen3ASREngine(corpus_text=None)

    async def _ensure_qwen(self) -> None:
        if self._qwen_engine is not None:
            return
        async with self._qwen_lock:
            if self._qwen_engine is not None:
                return
            log("Qwen3-ASR", "正在初始化并加载 Qwen3-ASR 引擎...")
            base = await asyncio.to_thread(self._load_qwen_base)
            if self.use_microbatch:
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
                    engine, max_wait_ms=self._qwen_batch_wait_ms
                )
                self._qwen_engine = engine
            else:
                self._qwen_engine = base
            log("Qwen3-ASR", "Qwen3-ASR 引擎就绪！")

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
        await self._ensure_qwen()
        started_at = asyncio.get_running_loop().time()

        if self.use_microbatch and self._qwen_scheduler is not None:
            from realtime_subtitle.local_inference.qwen_microbatch import QwenBatchInput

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

        async with self._qwen_lock:
            if state.qwen_worker is None:
                try:
                    state.qwen_worker = await asyncio.to_thread(
                        self._qwen_engine.create_shared_context_worker
                    )
                except Exception as exc:
                    log("Qwen3-ASR", f"[提示] 会话独立 worker 创建失败，退回共享实例: {exc}")
            engine = state.qwen_worker or self._qwen_engine
            engine.set_language(str(payload.get("language") or "auto"))
            engine.set_corpus_text(str(payload.get("corpus_text") or ""))
            engine.set_context(str(payload.get("context") or state.context or ""))
            if payload.get("reset_draft"):
                engine.reset_draft()

            update_ctx = bool(payload.get("update_context", True))
            result = await asyncio.to_thread(engine.transcribe, audio, update_context=update_ctx)
            run_ms = round((asyncio.get_running_loop().time() - started_at) * 1000, 3)
            queue_ms = round(max(0.0, (started_at - queued_at) * 1000), 3)
            state.context = getattr(engine, "_context", "") or ""
            return result, state.context, {
                "queue_ms": queue_ms,
                "run_ms": run_ms,
                "workers": 1,
            }


class HyMTBackend:
    def __init__(
        self,
        models_root: Path,
        url: str,
        max_new_tokens: int,
        *,
        device: str = "auto",
        model_kind: str = DEFAULT_TRANSLATION_MODEL,
    ) -> None:
        self.models_root = models_root
        self.url = url
        self.max_new_tokens = max_new_tokens
        self.preferred_device = device
        self.model_kind = normalize_model_kind(model_kind)
        self.stop_sequences = stop_sequences_for(self.model_kind)
        self._local_engine = None
        self._local_lock = asyncio.Lock()
        self.model_path = find_translation_gguf(models_root, self.model_kind)
        self.has_local_model = self.model_path is not None

    def _get_local_engine(self):
        if self._local_engine is not None:
            return self._local_engine
        from realtime_subtitle.streaming_translation.api.hymt2 import acquire_local_engine

        if self.model_path is None:
            raise FileNotFoundError(f"未找到 {self.model_kind} GGUF 模型文件")
        target_device = self.preferred_device
        try:
            self._local_engine = acquire_local_engine(
                str(self.model_path), device=target_device, model_id=self.model_kind
            )
            return self._local_engine
        except Exception as exc:
            if target_device != "cpu":
                log(self.model_kind, "[显存自愈] GPU 加载失败，正在自动降级至 CPU 运行...")
                try:
                    self._local_engine = acquire_local_engine(
                        str(self.model_path), device="cpu", model_id=self.model_kind
                    )
                    log(self.model_kind, "[显存自愈] 已在 CPU 模式下就绪！")
                    return self._local_engine
                except Exception as cpu_exc:
                    raise RuntimeError(f"GPU 与 CPU 加载 {self.model_kind} 均失败: {cpu_exc}") from exc
            raise

    async def complete(self, prompt: str, repeat_penalty: float = 1.0, max_new_tokens: int = 0) -> str:
        if self.has_local_model:
            async with self._local_lock:
                if self._local_engine is None:
                    log(self.model_kind, f"首次收到翻译请求，正在加载内置 {self.model_kind} 模型...")
                    self._local_engine = await asyncio.to_thread(self._get_local_engine)
                    log(self.model_kind, f"内置 {self.model_kind} 翻译引擎就绪！")

                def call_local() -> str:
                    clean, _ = self._local_engine.generate(
                        prompt,
                        max_tokens=max(self.max_new_tokens, max_new_tokens),
                        repeat_penalty=repeat_penalty,
                    )
                    return clean

                text = await asyncio.to_thread(call_local)
                return clean_translation_output(text, model_kind=self.model_kind)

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

        def call_http() -> dict[str, Any]:
            request = urllib.request.Request(
                self.url, data=body, headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(request, timeout=600) as response:
                return json.loads(response.read().decode("utf-8"))

        data = await asyncio.to_thread(call_http)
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
    client = get_client_str(websocket)
    engine = str(init.get("engine") or "")
    if engine != "qwen3-asr":
        log_err("ASR", f"来自 {client} 的请求指定了不支持的引擎: {engine}")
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
    log("ASR", f"客户端 {client} 已建立 ASR 会话 (引擎: {engine})")
    async for raw in websocket:
        try:
            payload = json.loads(raw)
            if payload.get("type") != "transcribe":
                raise ValueError("transcribe_required")
            if payload.get("audio_format") != "f32le" or int(payload.get("sample_rate") or 0) != 16000:
                raise ValueError("unsupported_audio_format")

            def decode_audio() -> np.ndarray:
                return np.frombuffer(base64.b64decode(payload.get("audio_base64") or ""), dtype="<f4").copy()

            audio = await asyncio.to_thread(decode_audio)
            audio_dur = round(len(audio) / 16000.0, 2)
            lang = payload.get("language") or "auto"
            req_id = payload.get("request_id", "-")
            log("ASR", f"接到 {client} 转录请求 [req_id={req_id}] ({audio_dur}s, 语种: {lang})")

            result, context, timing = await manager.transcribe(engine, state, audio, payload)
            text_preview = (result or {}).get("text", "")
            log(
                "ASR",
                f"[{engine}] 完成 [req_id={req_id}] -> \"{text_preview}\" "
                f"(排队: {timing.get('queue_ms', 0.0)}ms, 推理: {timing.get('run_ms', 0.0)}ms)",
            )
            await websocket.send(json.dumps({
                "type": "recognition",
                "request_id": payload.get("request_id"),
                "engine": engine,
                "result": result,
                "context": context,
                "timing": timing,
            }, ensure_ascii=False))
        except Exception as exc:
            log_err("ASR", f"来自 {client} 的 ASR 请求失败: {exc}")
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
    client = get_client_str(websocket)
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
    log(model_kind, f"客户端 {client} 已建立翻译会话 ({source_lang} -> {target_lang}, 模型: {model_name})")
    prev_context_sig: tuple | None = None
    async for raw in websocket:
        try:
            payload = json.loads(raw)
            if payload.get("type") != "update":
                raise ValueError("update_required")
            source = source_text(payload)
            current_sig = history_signature(payload.get("history"), history_limit, model_kind=model_kind)
            context_unchanged = prev_context_sig is None or prev_context_sig == current_sig
            t0 = time.perf_counter()
            prompt = build_translation_prompt(
                payload, source, model_kind=model_kind, history_limit=history_limit
            )
            translation = await _translate(backend, prompt, source)
            cost_ms = round((time.perf_counter() - t0) * 1000, 1)
            committed, stop_reason = finalize_translation(
                payload,
                source,
                translation,
                model_kind=model_kind,
                context_unchanged=context_unchanged,
            )
            is_final = bool(payload.get("is_final"))
            prev_context_sig = None if is_final else current_sig
            log(model_kind, f"[{source_lang}->{target_lang}] -> \"{committed}\" ({cost_ms}ms)")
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
            err_text = str(exc)
            if "10061" in err_text or "refused" in err_text.lower():
                user_msg = (
                    "服务端未开启外部 llama-server (18776 端口未运行)，且本地未找到翻译 GGUF 模型。"
                    "请放置模型或运行 run_hymt3_llama_server.bat。"
                )
            else:
                user_msg = err_text
            log_err(model_kind, f"来自 {client} 的翻译请求失败: {exc}")
            await websocket.send(json.dumps({
                "type": "error",
                "code": "hymt2_request_failed",
                "message": user_msg,
            }, ensure_ascii=False))


def _select_warmup_engines(mode: str, *, qw_ready: bool, mt_ready: bool) -> tuple[bool, bool]:
    if mode == "none":
        return False, False
    return qw_ready, mt_ready


async def main() -> None:
    args = parse_args()
    runtime_root = _require_dir(args.runtime_root, "runtime root")
    models_root = _require_dir(args.models_root, "models root")
    configure_runtime(runtime_root, models_root)

    model_kind = normalize_model_kind(args.translation_model)
    active_model_name = model_label(models_root, model_kind)

    print("=======================================================================")
    print("       Realtime Subtitle 远程推理服务端 (Windows 前台控制台)")
    print("=======================================================================")
    print(f"项目目录: {runtime_root}")
    print(f"模型目录: {models_root}")
    print(f"翻译模型: {model_kind} ({active_model_name})")

    missing_deps = check_runtime_dependencies()
    if missing_deps:
        print("\n[警告] 检测到缺少以下依赖库:")
        for dep in missing_deps:
            print(f"  - 缺少: {dep}")

    status = _model_status(models_root, args.llama_url, translation_model=model_kind)
    print("\n模型检测状态:")
    for name, info in status.items():
        if name == "hymt2" and model_kind != "hymt2":
            continue
        state_str = "就绪 [OK]" if info.get("ready") else f"未就绪 (缺失/离线: {info.get('missing')})"
        print(f"  - {name:<12}: {state_str}")

    local_ips = get_local_ips()
    print("\n-----------------------------------------------------------------------")
    print(f"服务端监听: {args.host}:{args.port}")
    if args.host in ("127.0.0.1", "localhost", "::1"):
        print("当前仅监听本机回环地址；如需局域网连接，请使用 start_server.bat 或传 --host 0.0.0.0")
    else:
        print("供局域网客户端填写的 WebSocket 地址:")
        for ip in local_ips:
            print(f"   ► ws://{ip}:{args.port}")
        print("[安全提醒] 服务无鉴权，请仅在可信局域网内开放。")
    print("-----------------------------------------------------------------------")
    print("提示: 按 Ctrl+C 或直接关闭此控制台窗口即可停止服务。")
    print("=======================================================================\n")

    manager = ASREngineManager(
        models_root,
        use_microbatch=args.microbatch,
        qwen_workers=args.qwen_workers,
        qwen_batch_wait_ms=args.qwen_batch_wait_ms,
    )
    hymt = HyMTBackend(
        models_root,
        args.llama_url,
        args.hymt_max_new_tokens,
        device=args.hymt_device,
        model_kind=model_kind,
    )

    do_qw, do_mt = _select_warmup_engines(
        str(args.warmup),
        qw_ready=bool(status.get("qwen3-asr", {}).get("ready")),
        mt_ready=bool(hymt.has_local_model),
    )
    if do_qw or do_mt:
        t_warmup = time.perf_counter()
        try:
            if do_qw:
                log("预热", "正在预热 Qwen3-ASR 识别引擎...")
                t0 = time.perf_counter()
                dummy_audio = np.zeros(16000, dtype=np.float32)
                await manager.transcribe(
                    "qwen3-asr",
                    ASRSessionState(),
                    dummy_audio,
                    {"language": "zh", "corpus_text": "", "update_context": False, "reset_draft": True},
                )
                log("预热", f"Qwen3-ASR 预热完毕 ({round((time.perf_counter() - t0) * 1000, 1)}ms)")
            if do_mt:
                log("预热", f"正在预热 {model_kind} 翻译引擎...")
                t0 = time.perf_counter()
                await hymt.complete(warmup_prompt(model_kind))
                log("预热", f"{model_kind} 预热完毕 ({round((time.perf_counter() - t0) * 1000, 1)}ms)")
            log("预热", f"预热总耗时: {round((time.perf_counter() - t_warmup) * 1000, 1)}ms")
        except Exception as exc:
            log_err("预热", f"预热异常 (不影响后续运行): {exc}")

    async def connection(websocket) -> None:
        client = get_client_str(websocket)
        try:
            raw = await websocket.recv()
            message = json.loads(raw)
            if message.get("type") == "health":
                current_status = _model_status(models_root, args.llama_url, translation_model=model_kind)
                await websocket.send(json.dumps({
                    "type": "health_ok",
                    "protocol_version": PROTOCOL_VERSION,
                    "ready": bool(current_status.get("qwen3-asr", {}).get("ready")),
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
        finally:
            log("连接", f"客户端 {client} 会话结束或已断开")

    async with serve(
        connection,
        args.host,
        args.port,
        max_size=args.max_message_bytes,
        ping_interval=20,
        ping_timeout=20,
    ):
        log("系统", f"WebSocket 推理服务已监听在 ws://{args.host}:{args.port}")
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[系统] 用户按下 Ctrl+C，服务端已安全退出。")
        sys.exit(0)
