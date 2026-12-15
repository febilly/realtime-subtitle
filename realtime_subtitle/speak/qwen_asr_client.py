"""Raw WebSocket client for DashScope Qwen-Audio-3.1 streaming ASR.

Implements DashScope's `run-task` / `continue-task` / `finish-task` duplex
WebSocket protocol directly over ``websockets`` (zero DashScope SDK dependency)
and exposes an injectable ``endpoint_resolver`` matching ``gemini_client.py``:

- Direct BYOK mode: connects to DashScope official WS URL with
  ``Authorization: Bearer <DASHSCOPE_API_KEY>``.
- Hosted relay mode (future): swap ``endpoint_resolver`` to call
  ``config.relay_connect_info("qwen", ...)`` returning ``{url, headers,
  session_id}`` while keeping the wire protocol, hotwords, and dynamic context
  completely unchanged.

Each client instance maintains its own ``relay_session_id`` and error state so
Speak and Listen never share global relay state.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

import websockets

from .config import (
    DASHSCOPE_LANGUAGE_HINTS,
    resolve_dashscope_api_key,
    resolve_dashscope_model,
    resolve_dashscope_ws_url,
)

logger = logging.getLogger(__name__)

MAX_VOCABULARY_ENTRIES = 2000
MAX_SUPER_HOT_WORDS = 50
SUPER_HOT_WORD_WEIGHT = 50
DEFAULT_HOT_WORD_WEIGHT = 4
MAX_CONTEXT_ROUNDS = 5
MAX_CONTEXT_CHARS_PER_ROUND = 400


def build_vocabulary(hot_words: Optional[Iterable[Any]]) -> Dict[str, int]:
    """Convert hotword entries to DashScope `{term: weight}` map."""
    vocabulary: Dict[str, int] = {}
    super_hot_words = 0

    for entry in hot_words or ():
        if isinstance(entry, dict):
            text = str(entry.get("text") or "").strip()
            raw_weight = entry.get("weight", DEFAULT_HOT_WORD_WEIGHT)
        else:
            text = str(entry or "").strip()
            raw_weight = DEFAULT_HOT_WORD_WEIGHT

        if not text or text in vocabulary:
            continue
        if (len(text) > 15 if not text.isascii() else len(text.split()) > 7):
            continue
        if len(vocabulary) >= MAX_VOCABULARY_ENTRIES:
            break

        try:
            weight = int(raw_weight)
        except (TypeError, ValueError):
            weight = DEFAULT_HOT_WORD_WEIGHT

        if weight == SUPER_HOT_WORD_WEIGHT and super_hot_words < MAX_SUPER_HOT_WORDS:
            super_hot_words += 1
        else:
            weight = min(5, max(1, weight))
        vocabulary[text] = weight
    return vocabulary


@dataclass(frozen=True)
class QwenEndpointInfo:
    url: str
    headers: Dict[str, str]
    session_id: Optional[str] = None
    hosted: bool = False


def resolve_direct_qwen_endpoint(
    *,
    api_key: Optional[str] = None,
    use_international: bool = False,
) -> QwenEndpointInfo:
    key = (api_key or resolve_dashscope_api_key()).strip()
    if not key:
        raise RuntimeError(
            "DASHSCOPE_API_KEY is not configured. Set DASHSCOPE_API_KEY in your environment or .env file."
        )
    url = resolve_dashscope_ws_url(use_international=use_international)
    return QwenEndpointInfo(
        url=url,
        headers={"Authorization": f"Bearer {key}"},
        session_id=None,
        hosted=False,
    )


def resolve_hosted_qwen_endpoint(*, run_id: str, model: str) -> QwenEndpointInfo:
    """Request a short-lived relay ticket for Qwen ASR from subtitle-server."""
    from realtime_subtitle.core import config as core_config

    info = core_config.relay_connect_info("qwen", model=model, run_id=run_id)
    return QwenEndpointInfo(
        url=str(info["url"]),
        headers=dict(info.get("headers") or {}),
        session_id=info.get("session_id"),
        hosted=True,
    )


def _create_ogg_opus_encoder(sample_rate: int):
    try:
        from realtime_subtitle.sessions.soniox_audio import OggOpusEncoder
        return OggOpusEncoder(sample_rate=sample_rate)
    except Exception as exc:
        logger.warning("[Speak/Qwen] OggOpusEncoder unavailable (%s); falling back to PCM16", exc)
        return None


class QwenAudio3WsClient:
    """Async/thread-bridged Qwen-Audio-3.1 streaming ASR client.

    Designed to accept raw PCM16 16kHz mono chunks via ``send(bytes)`` from
    ``AudioStreamer``'s background thread while running its WebSocket loop on
    an asyncio event loop.
    """

    def __init__(
        self,
        *,
        on_result: Callable[[str, bool, Dict[str, Any]], None],
        on_error: Callable[[str, str], None],
        on_state_change: Optional[Callable[[str], None]] = None,
        on_billing_state: Optional[Callable[[Dict[str, Any]], None]] = None,
        endpoint_resolver: Optional[Callable[[str], QwenEndpointInfo]] = None,
        transport: Any = None,
        model: Optional[str] = None,
        sample_rate: int = 16000,
        source_language: str = "auto",
        max_sentence_silence_ms: int = 800,
        hot_words: Optional[Iterable[Any]] = None,
        context_provider: Optional[Callable[[], List[str]]] = None,
        use_international: bool = False,
        use_opus: bool = True,
    ) -> None:
        self._on_result = on_result
        self._on_error = on_error
        self._on_state_change = on_state_change
        self._on_billing_state = on_billing_state
        self._endpoint_resolver = endpoint_resolver
        self._transport = transport
        self._model = model or resolve_dashscope_model()
        self._sample_rate = int(sample_rate or 16000)
        self._source_language = str(source_language or "auto").strip()
        self._max_sentence_silence_ms = max(200, min(6000, int(max_sentence_silence_ms or 800)))
        self._vocabulary = build_vocabulary(hot_words)
        self._context_provider = context_provider
        self._use_international = bool(use_international)
        self._use_opus = bool(use_opus)

        # Independent per-session relay state (never touches Listen globals)
        self.relay_session_id: Optional[str] = None
        self.run_id: str = uuid.uuid4().hex
        self._task_id: str = uuid.uuid4().hex

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._task: Optional[asyncio.Task] = None
        self._send_queue: Optional[asyncio.Queue] = None
        self._stop_event = threading.Event()
        self._paused = False
        self._ws = None
        self._applied_context: Optional[List[str]] = None
        self._audio_sent_in_task = False

    def set_hotwords(self, hot_words: Optional[Iterable[Any]]) -> None:
        self._vocabulary = build_vocabulary(hot_words)

    def _build_context_payload(self) -> Optional[Dict[str, Any]]:
        if self._context_provider is None:
            return None
        try:
            raw_items = self._context_provider() or []
        except Exception:
            return None
        rounds = [
            str(item).strip()[:MAX_CONTEXT_CHARS_PER_ROUND]
            for item in raw_items
            if isinstance(item, str) and item.strip()
        ][-MAX_CONTEXT_ROUNDS:]
        if not rounds:
            return None
        return {
            "context": [
                {"role": "user", "content": [{"type": "input_text", "text": chunk}]}
                for chunk in rounds
            ]
        }

    def build_run_task_message(self, task_id: str, *, audio_format: str = "pcm") -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "format": "opus" if audio_format == "opus" else "pcm",
            "sample_rate": self._sample_rate,
            "max_sentence_silence": self._max_sentence_silence_ms,
        }
        hint = DASHSCOPE_LANGUAGE_HINTS.get(self._source_language.lower())
        if hint:
            params["language_hints"] = [hint]
        if self._vocabulary:
            params["vocabulary"] = dict(self._vocabulary)

        ctx_input = self._build_context_payload()
        self._applied_context = (
            [m["content"][0]["text"] for m in ctx_input["context"]]
            if ctx_input else []
        )

        payload: Dict[str, Any] = {
            "task_group": "audio",
            "task": "asr",
            "function": "recognition",
            "model": self._model,
            "parameters": params,
            "input": ctx_input or {},
        }
        return {
            "header": {
                "action": "run-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": payload,
        }

    def build_continue_context_message(self, task_id: str, context_payload: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "header": {
                "action": "continue-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": {
                "input": context_payload,
            },
        }

    def build_finish_task_message(self, task_id: str) -> Dict[str, Any]:
        return {
            "header": {
                "action": "finish-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": {
                "input": {},
            },
        }

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._stop_event.clear()
        self._paused = False
        self._send_queue = asyncio.Queue(maxsize=256)
        self._task = asyncio.run_coroutine_threadsafe(self._run_loop(), loop)

    def stop(self) -> None:
        self._stop_event.set()
        loop = self._loop
        q = self._send_queue
        if loop and not loop.is_closed() and q is not None:
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, ("__STOP__", None))
            except Exception:
                pass
        task = self._task
        self._task = None
        if task is not None:
            try:
                task.result(timeout=3.0)
            except Exception:
                try:
                    task.cancel()
                except Exception:
                    pass

    def pause(self) -> None:
        """Pause streaming (e.g. VRChat MuteSelf=True) and finalize active task."""
        if self._paused:
            return
        self._paused = True
        loop = self._loop
        if loop and not loop.is_closed() and self._send_queue is not None:
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, ("__FINISH_PAUSE__", None))
            except Exception:
                pass

    def resume(self) -> None:
        if not self._paused:
            return
        self._paused = False
        loop = self._loop
        if loop and not loop.is_closed() and self._send_queue is not None:
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, ("__RESUME__", None))
            except Exception:
                pass

    def send(self, pcm_bytes: bytes) -> None:
        """AudioStreamer-compatible sink."""
        if not pcm_bytes or self._stop_event.is_set() or self._paused:
            return
        loop = self._loop
        if loop is None or loop.is_closed() or self._send_queue is None:
            return
        try:
            loop.call_soon_threadsafe(self._enqueue_nowait, ("audio", pcm_bytes))
        except Exception:
            pass

    def send_text(self, text: str) -> None:
        """Send a multiplexed control/LLM JSON frame over the active relay socket."""
        if not text or self._stop_event.is_set():
            raise RuntimeError("Qwen ASR stream is stopped")
        loop = self._loop
        if loop is None or loop.is_closed() or self._send_queue is None:
            raise RuntimeError("Qwen ASR stream is offline")
        loop.call_soon_threadsafe(self._enqueue_nowait, ("text", str(text)))

    def _enqueue_nowait(self, item) -> None:
        q = self._send_queue
        if q is None:
            return
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def _notify_state(self, state: str) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change(state)
            except Exception:
                pass

    def _resolve_endpoint(self) -> QwenEndpointInfo:
        if self._endpoint_resolver is not None:
            return self._endpoint_resolver(self.run_id)
        from realtime_subtitle.core import config as core_config

        if getattr(core_config, "RELAY_MODE", False):
            return resolve_hosted_qwen_endpoint(run_id=self.run_id, model=self._model)
        return resolve_direct_qwen_endpoint(use_international=self._use_international)

    async def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            if self._paused:
                await self._wait_until_unpaused_or_stopped()
                if self._stop_event.is_set():
                    break
            try:
                endpoint = self._resolve_endpoint()
                self.relay_session_id = endpoint.session_id
            except Exception as exc:
                self._on_error("missing_api_key", str(exc))
                return

            try:
                await self._run_single_connection(endpoint)
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                msg = str(exc) or type(exc).__name__
                logger.warning("[Speak/Qwen] WebSocket error: %s", msg)
                close_code = None
                rcvd = getattr(exc, "rcvd", None)
                if rcvd is not None:
                    close_code = getattr(rcvd, "code", None)
                if close_code is None:
                    close_code = getattr(exc, "code", None)
                low = msg.lower()
                if close_code == 4001 or getattr(exc, "status_code", None) == 402 or any(
                    tok in low for tok in ("insufficient", "exhausted", "4001", "balance")
                ):
                    self._on_error("billing_exhausted", msg)
                    return
                # Fatal auth / quota errors stop immediately without spin-reconnecting.
                if close_code in (4003, 4004) or any(tok in low for tok in ("401", "403", "invalidapi", "quota")):
                    self._on_error("auth_or_balance", msg)
                    return
                self._on_error("connection_error", msg)
                await asyncio.sleep(min(backoff, 8.0))
                backoff = min(backoff * 1.8, 8.0)

    async def _wait_until_unpaused_or_stopped(self) -> None:
        q = self._send_queue
        while self._paused and not self._stop_event.is_set():
            if q is None:
                await asyncio.sleep(0.1)
                continue
            try:
                kind, _ = await asyncio.wait_for(q.get(), timeout=0.2)
                if kind == "__STOP__":
                    return
                if kind == "__RESUME__":
                    return
            except asyncio.TimeoutError:
                continue

    async def _run_single_connection(self, endpoint: QwenEndpointInfo) -> None:
        self._task_id = uuid.uuid4().hex
        self._audio_sent_in_task = False
        self._notify_state("connecting")

        connect_kwargs: Dict[str, Any] = {
            "ping_interval": 20,
            "ping_timeout": 20,
            "max_size": 4 * 1024 * 1024,
        }
        if endpoint.headers:
            connect_kwargs["additional_headers"] = endpoint.headers

        async with websockets.connect(endpoint.url, **connect_kwargs) as ws:
            self._ws = ws
            opus_encoder = _create_ogg_opus_encoder(self._sample_rate) if self._use_opus else None
            audio_format = "opus" if opus_encoder is not None else "pcm"
            run_msg = self.build_run_task_message(self._task_id, audio_format=audio_format)
            await ws.send(json.dumps(run_msg, ensure_ascii=False))

            started = asyncio.Event()
            finished = asyncio.Event()
            terminal_error: List[tuple[str, str]] = []
            recv_error: List[BaseException] = []

            async def receiver() -> None:
                try:
                    async for raw in ws:
                        if isinstance(raw, bytes):
                            continue
                        try:
                            frame = json.loads(raw)
                        except Exception:
                            continue
                        if not isinstance(frame, dict):
                            continue
                        if self._transport is not None and self._transport.handle_frame(frame):
                            continue
                        if frame.get("type") == "billing.state":
                            if callable(self._on_billing_state):
                                try:
                                    self._on_billing_state(frame)
                                except Exception:
                                    pass
                            continue
                        header = frame.get("header") or {}
                        payload = frame.get("payload") or {}
                        event = header.get("event")
                        if event == "task-started":
                            started.set()
                            self._notify_state("listening")
                        elif event == "result-generated":
                            output = payload.get("output") or {}
                            sentence = output.get("sentence")
                            if isinstance(sentence, dict):
                                if sentence.get("heartbeat") is True:
                                    continue
                                text = str(sentence.get("text") or "").strip()
                                if text:
                                    is_final = bool(sentence.get("sentence_end")) or (
                                        sentence.get("end_time") is not None
                                        and sentence.get("sentence_end", True)
                                    )
                                    self._on_result(text, is_final, sentence)
                        elif event == "task-finished":
                            finished.set()
                            return
                        elif event == "task-failed":
                            code = str(header.get("error_code") or "task_failed")
                            message = str(header.get("error_message") or code)
                            terminal_error.append((code, message))
                            started.set()
                            finished.set()
                            return
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:
                    recv_error.append(exc)
                finally:
                    started.set()
                    finished.set()

            recv_task = asyncio.create_task(receiver())
            try:
                await asyncio.wait_for(started.wait(), timeout=10.0)
                if recv_error:
                    raise recv_error[0]
                if terminal_error:
                    code, message = terminal_error[0]
                    raise RuntimeError(f"{code}: {message}")
                if finished.is_set():
                    raise RuntimeError("WebSocket closed before task-started")

                q = self._send_queue
                while not self._stop_event.is_set() and not finished.is_set():
                    if q is None:
                        await asyncio.sleep(0.05)
                        continue
                    try:
                        kind, data = await asyncio.wait_for(q.get(), timeout=0.15)
                    except asyncio.TimeoutError:
                        continue

                    if kind == "__STOP__" or kind == "__FINISH_PAUSE__":
                        # Send 100ms silence padding so DashScope never errors on empty finish.
                        silence = b"\x00" * int(self._sample_rate * 0.1 * 2)
                        try:
                            if opus_encoder is not None:
                                for page in opus_encoder.encode_pages(silence):
                                    await ws.send(page)
                                eos = opus_encoder.finish()
                                if eos:
                                    await ws.send(eos)
                            else:
                                await ws.send(silence)
                            await ws.send(
                                json.dumps(self.build_finish_task_message(self._task_id), ensure_ascii=False)
                            )
                        except Exception:
                            pass
                        try:
                            await asyncio.wait_for(finished.wait(), timeout=2.0)
                        except asyncio.TimeoutError:
                            pass
                        return

                    if kind == "text" and data:
                        await ws.send(data)
                        continue

                    if kind == "audio" and data:
                        # Push dynamic context updates before the audio chunk if changed.
                        ctx = self._build_context_payload()
                        next_ctx_list = (
                            [m["content"][0]["text"] for m in ctx["context"]]
                            if ctx else []
                        )
                        if next_ctx_list != self._applied_context:
                            self._applied_context = next_ctx_list
                            await ws.send(
                                json.dumps(
                                    self.build_continue_context_message(
                                        self._task_id,
                                        ctx or {"context": []},
                                    ),
                                    ensure_ascii=False,
                                )
                            )
                        if opus_encoder is not None:
                            for page in opus_encoder.encode_pages(data):
                                await ws.send(page)
                        else:
                            await ws.send(data)
                        self._audio_sent_in_task = True
                if recv_error:
                    raise recv_error[0]
                if terminal_error:
                    code, message = terminal_error[0]
                    raise RuntimeError(f"{code}: {message}")
            finally:
                self._ws = None
                if opus_encoder is not None:
                    try:
                        opus_encoder.close()
                    except Exception:
                        pass
                if not recv_task.done():
                    recv_task.cancel()
                    try:
                        await recv_task
                    except BaseException:
                        pass
                elif not recv_task.cancelled():
                    try:
                        recv_task.exception()
                    except BaseException:
                        pass
