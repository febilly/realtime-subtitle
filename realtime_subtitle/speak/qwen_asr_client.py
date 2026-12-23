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
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

import websockets

from .config import (
    DASHSCOPE_LANGUAGE_HINTS,
    QWEN_AUDIO3_MODEL,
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
# DashScope closes idle streaming ASR tasks after ~23s without audio. Park
# cleanly at 15s (leaving 8s margin for network jitter) and wake seamlessly on
# the next speech burst without dropping audio or re-calling the Worker.
DEFAULT_IDLE_PARK_SECONDS = 15.0
DEFAULT_VAD_MODEL = "near_meeting_16k"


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


def resolve_hosted_qwen_endpoint(*, run_id: str, model: str, stream_purpose: str = "speak") -> QwenEndpointInfo:
    """Request a short-lived relay ticket for Qwen ASR from subtitle-server."""
    from realtime_subtitle.core import config as core_config

    info = core_config.relay_connect_info("qwen", model=model, run_id=run_id, stream_purpose=stream_purpose)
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
        on_task_ended: Optional[Callable[[], None]] = None,
        endpoint_resolver: Optional[Callable[[str], QwenEndpointInfo]] = None,
        transport: Any = None,
        model: Optional[str] = None,
        sample_rate: int = 16000,
        source_language: str = "auto",
        max_sentence_silence_ms: int = 800,
        vad_model: str = DEFAULT_VAD_MODEL,
        hot_words: Optional[Iterable[Any]] = None,
        context_provider: Optional[Callable[[], List[str]]] = None,
        use_international: bool = False,
        use_opus: bool = True,
        idle_park_seconds: float = DEFAULT_IDLE_PARK_SECONDS,
        sleep_idle_seconds: Optional[float] = 120.0,
    ) -> None:
        self._on_result = on_result
        self._on_error = on_error
        self._on_state_change = on_state_change
        self._on_billing_state = on_billing_state
        self._on_task_ended = on_task_ended
        self._endpoint_resolver = endpoint_resolver
        self._transport = transport
        from realtime_subtitle.core import config as core_config

        self._model = QWEN_AUDIO3_MODEL if core_config.RELAY_MODE else (model or resolve_dashscope_model())
        self._sample_rate = int(sample_rate or 16000)
        self._source_language = str(source_language or "auto").strip()
        self._max_sentence_silence_ms = max(200, min(6000, int(max_sentence_silence_ms or 800)))
        self._vad_model = str(vad_model or "").strip()
        self._vocabulary = build_vocabulary(hot_words)
        self._context_provider = context_provider
        self._use_international = bool(use_international)
        self._use_opus = bool(use_opus)
        self._idle_park_seconds = max(0.0, float(idle_park_seconds))
        self._sleep_idle_seconds = self._normalize_sleep_idle(sleep_idle_seconds)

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
        self._pending_wake_audio: List[bytes] = []
        self._muted_task_ids: set[str] = set()

    @staticmethod
    def _normalize_sleep_idle(value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        if num != num or num <= 0:
            return None
        return max(5.0, min(600.0, num))

    def set_sleep_idle_seconds(self, seconds: Optional[float]) -> None:
        self._sleep_idle_seconds = self._normalize_sleep_idle(seconds)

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
        if self._vad_model:
            params["vad_model"] = self._vad_model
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

    def pause(self, *, finalize: bool = False) -> None:
        """Pause streaming (e.g. VRChat MuteSelf=True) and finalize active task."""
        if self._paused:
            return
        self._paused = True
        loop = self._loop
        if loop and not loop.is_closed() and self._send_queue is not None:
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, ("__FINISH_PAUSE__", bool(finalize)))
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

    def flush_utterance(self) -> None:
        """Ask DashScope to finalize the active task/utterance without closing the hosted relay WS."""
        if self._stop_event.is_set() or self._paused:
            return
        loop = self._loop
        if loop and not loop.is_closed() and self._send_queue is not None:
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, ("__FLUSH__", None))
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

    def _notify_task_ended(self) -> None:
        if self._on_task_ended is not None:
            try:
                self._on_task_ended()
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
                endpoint = await asyncio.to_thread(self._resolve_endpoint)
                if self._stop_event.is_set():
                    break
                self.relay_session_id = endpoint.session_id
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                msg = str(exc) or type(exc).__name__
                low = msg.lower()
                status_code = getattr(exc, "status_code", None)
                if (
                    status_code == 402
                    or "4001" in low
                    or "(402)" in low
                    or any(tok in low for tok in ("insufficient", "exhausted", "balance"))
                ):
                    self._on_error("billing_exhausted", msg)
                    return
                if "dashscope_api_key" in low or "api_key" in low and "not configured" in low:
                    self._on_error("missing_api_key", msg)
                    return
                if status_code in (401, 403) or "(401)" in low or "(403)" in low or any(
                    tok in low for tok in ("unauthorized", "forbidden", "invalid api key", "invalidapi", "quota")
                ):
                    self._on_error("auth_or_balance", msg)
                    return
                logger.warning("[Speak/Qwen] Endpoint resolve error (%s)", type(exc).__name__)
                self._on_error("connection_error", msg)
                await asyncio.sleep(min(backoff, 8.0))
                backoff = min(backoff * 1.8, 8.0)
                continue

            try:
                outcome = await self._run_single_connection(endpoint)
                backoff = 1.0
                if outcome == "stopped" or self._stop_event.is_set():
                    break
                if outcome == "standby":
                    await self._wait_until_audio_or_stopped()
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                msg = str(exc) or type(exc).__name__
                close_code = None
                rcvd = getattr(exc, "rcvd", None)
                if rcvd is not None:
                    close_code = getattr(rcvd, "code", None)
                if close_code is None:
                    close_code = getattr(exc, "code", None)
                logger.warning("[Speak/Qwen] WebSocket error (%s, close_code=%s)", type(exc).__name__, close_code)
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

    async def _wait_until_audio_or_stopped(self) -> None:
        """Stay quietly ready after an idle park/timeout until the user speaks again."""
        self._notify_state("listening")
        q = self._send_queue
        while not self._stop_event.is_set():
            if q is None:
                await asyncio.sleep(0.1)
                continue
            try:
                kind, data = await asyncio.wait_for(q.get(), timeout=0.2)
            except asyncio.TimeoutError:
                continue
            if kind == "__STOP__":
                return
            if kind == "audio" and data:
                self._pending_wake_audio.append(data)
                return

    async def _run_single_connection(self, endpoint: QwenEndpointInfo) -> str:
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
            socket_closed = asyncio.Event()
            task_finished_event = asyncio.Event()
            terminal_error: List[tuple[str, str]] = []
            recv_error: List[BaseException] = []
            idle_parked_by_server: List[bool] = [False]
            task_active = True

            def close_encoder() -> None:
                nonlocal opus_encoder
                if opus_encoder is not None:
                    try:
                        opus_encoder.close()
                    except Exception:
                        pass
                    opus_encoder = None

            async def park_active_task(*, send_finish: bool) -> None:
                nonlocal opus_encoder, task_active, sent_samples
                if not task_active:
                    return
                had_audio = self._audio_sent_in_task
                try:
                    if had_audio and opus_encoder is not None:
                        before = opus_encoder.encoded_samples
                        eos = opus_encoder.finish()
                        if eos:
                            await ws.send(eos)
                            sent_samples += opus_encoder.encoded_samples - before
                        opus_encoder = None
                    else:
                        close_encoder()
                    if send_finish and (had_audio or endpoint.hosted):
                        await ws.send(
                            json.dumps(self.build_finish_task_message(self._task_id), ensure_ascii=False)
                        )
                except Exception:
                    close_encoder()
                task_active = False
                self._audio_sent_in_task = False
                if had_audio:
                    report_audio(flush=True)

            async def start_new_task_pipelined() -> None:
                nonlocal opus_encoder, task_active
                close_encoder()
                self._task_id = uuid.uuid4().hex
                self._audio_sent_in_task = False
                task_finished_event.clear()
                opus_encoder = _create_ogg_opus_encoder(self._sample_rate) if self._use_opus else None
                fmt = "opus" if opus_encoder is not None else "pcm"
                next_run = self.build_run_task_message(self._task_id, audio_format=fmt)
                await ws.send(json.dumps(next_run, ensure_ascii=False))
                task_active = True

            # Match the relay's audio meter, including VAD padding but excluding
            # parked time. These progress events stay on the desktop.
            sent_samples = 0
            next_report = 0.0

            def report_audio(*, closed: bool = False, flush: bool = False) -> None:
                nonlocal next_report
                if not endpoint.session_id or not callable(self._on_billing_state):
                    return
                now = time.monotonic()
                if not closed and not flush and now < next_report:
                    return
                next_report = now + 1.0
                try:
                    self._on_billing_state({
                        "type": "local.progress", "session_id": endpoint.session_id,
                        "sent_seconds": sent_samples / self._sample_rate, "closed": closed,
                    })
                except Exception:
                    logger.debug("Could not publish local audio progress")

            async def send_audio_pcm(pcm: bytes) -> None:
                nonlocal sent_samples
                if opus_encoder is not None:
                    before = opus_encoder.encoded_samples
                    for page in opus_encoder.encode_pages(pcm):
                        await ws.send(page)
                    sent_samples += opus_encoder.encoded_samples - before
                else:
                    await ws.send(pcm)
                    sent_samples += len(pcm) // 2
                self._audio_sent_in_task = True
                report_audio()

            async def receiver() -> None:
                nonlocal task_active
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
                                    self._on_billing_state({
                                        **frame, "sent_seconds": sent_samples / self._sample_rate,
                                    })
                                except Exception:
                                    pass
                            continue
                        if frame.get("type") == "qwen.parked":
                            parked_tid = frame.get("task_id")
                            if not parked_tid or parked_tid == self._task_id:
                                close_encoder()
                                task_active = False
                                self._audio_sent_in_task = False
                                self._notify_task_ended()
                            continue
                        header = frame.get("header") or {}
                        payload = frame.get("payload") or {}
                        event = header.get("event")
                        tid = header.get("task_id")
                        if event == "task-started":
                            started.set()
                            self._notify_state("listening")
                        elif event == "result-generated":
                            if tid and tid in self._muted_task_ids:
                                continue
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
                                    if tid and tid != self._task_id and not is_final:
                                        continue
                                    enriched = dict(sentence)
                                    enriched["task_id"] = tid or self._task_id
                                    self._on_result(text, is_final, enriched)
                        elif event == "task-finished":
                            if not tid or tid == self._task_id:
                                task_finished_event.set()
                                self._notify_task_ended()
                            if endpoint.hosted:
                                continue
                            socket_closed.set()
                            return
                        elif event == "task-failed":
                            if endpoint.hosted and tid and tid != self._task_id:
                                continue
                            code = str(header.get("error_code") or "task_failed")
                            message = str(header.get("error_message") or code)
                            if code == "CLIENT_ERROR" and "timeout" in message.lower():
                                idle_parked_by_server[0] = True
                                self._notify_task_ended()
                                started.set()
                                socket_closed.set()
                                return
                            terminal_error.append((code, message))
                            started.set()
                            socket_closed.set()
                            return
                except asyncio.CancelledError:
                    raise
                except BaseException as exc:
                    recv_error.append(exc)
                finally:
                    started.set()
                    socket_closed.set()

            recv_task = asyncio.create_task(receiver())
            try:
                await asyncio.wait_for(started.wait(), timeout=10.0)
                if recv_error:
                    raise recv_error[0]
                if terminal_error:
                    code, message = terminal_error[0]
                    raise RuntimeError(f"{code}: {message}")
                if idle_parked_by_server[0]:
                    return "standby"
                if socket_closed.is_set():
                    raise RuntimeError("WebSocket closed before task-started")

                last_audio_at = time.monotonic()
                if self._pending_wake_audio:
                    queued_wake = list(self._pending_wake_audio)
                    self._pending_wake_audio.clear()
                    for chunk in queued_wake:
                        await send_audio_pcm(chunk)
                        last_audio_at = time.monotonic()

                q = self._send_queue
                while not self._stop_event.is_set() and not socket_closed.is_set():
                    if q is None:
                        await asyncio.sleep(0.05)
                        continue
                    try:
                        kind, data = await asyncio.wait_for(q.get(), timeout=0.15)
                    except asyncio.TimeoutError:
                        idle_elapsed = time.monotonic() - last_audio_at
                        if (
                            task_active
                            and self._idle_park_seconds > 0
                            and idle_elapsed >= self._idle_park_seconds
                        ):
                            had_audio = self._audio_sent_in_task
                            await park_active_task(send_finish=True)
                            if not endpoint.hosted:
                                if had_audio:
                                    try:
                                        await asyncio.wait_for(task_finished_event.wait(), timeout=2.0)
                                    except asyncio.TimeoutError:
                                        pass
                                return "standby"
                        if (
                            self._sleep_idle_seconds is not None
                            and idle_elapsed >= self._sleep_idle_seconds
                        ):
                            had_audio = self._audio_sent_in_task
                            if task_active:
                                await park_active_task(send_finish=True)
                                if had_audio and not endpoint.hosted:
                                    try:
                                        await asyncio.wait_for(task_finished_event.wait(), timeout=2.0)
                                    except asyncio.TimeoutError:
                                        pass
                            if endpoint.session_id and callable(self._on_billing_state):
                                try:
                                    self._on_billing_state({
                                        "type": "session_idle",
                                        "session_id": endpoint.session_id,
                                    })
                                except Exception:
                                    pass
                            return "standby"
                        continue

                    if kind == "__STOP__":
                        if task_active and self._audio_sent_in_task:
                            task_finished_event.clear()
                            await park_active_task(send_finish=True)
                            try:
                                await asyncio.wait_for(task_finished_event.wait(), timeout=2.0)
                            except asyncio.TimeoutError:
                                pass
                        return "stopped"

                    if kind == "__FINISH_PAUSE__":
                        finalize = bool(data)
                        had_audio = self._audio_sent_in_task
                        if not finalize and self._task_id:
                            self._muted_task_ids.add(self._task_id)
                            if len(self._muted_task_ids) > 32:
                                self._muted_task_ids.clear()
                                self._muted_task_ids.add(self._task_id)
                        await park_active_task(send_finish=True)
                        if endpoint.hosted:
                            # Keep the hosted VPS WS open across VRChat mute/unmute
                            # so unmuting wakes with zero Worker calls.
                            continue
                        if had_audio:
                            try:
                                await asyncio.wait_for(task_finished_event.wait(), timeout=2.0)
                            except asyncio.TimeoutError:
                                pass
                        return "stopped" if self._stop_event.is_set() else "reconnect"

                    if kind == "__RESUME__":
                        continue

                    if kind == "__FLUSH__":
                        if task_active and self._audio_sent_in_task:
                            task_finished_event.clear()
                            await park_active_task(send_finish=True)
                            if not endpoint.hosted:
                                try:
                                    await asyncio.wait_for(task_finished_event.wait(), timeout=2.0)
                                except asyncio.TimeoutError:
                                    pass
                                return "standby"
                        continue

                    if kind == "text" and data:
                        await ws.send(data)
                        if (
                            task_active
                            and self._idle_park_seconds > 0
                            and (time.monotonic() - last_audio_at) >= self._idle_park_seconds
                        ):
                            had_audio = self._audio_sent_in_task
                            await park_active_task(send_finish=True)
                            if not endpoint.hosted:
                                if had_audio:
                                    try:
                                        await asyncio.wait_for(task_finished_event.wait(), timeout=2.0)
                                    except asyncio.TimeoutError:
                                        pass
                                return "standby"
                        continue

                    if kind == "audio" and data:
                        if self._paused and not task_active:
                            continue
                        just_started = False
                        if not task_active:
                            await start_new_task_pipelined()
                            just_started = True
                        if not just_started:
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
                        await send_audio_pcm(data)
                        last_audio_at = time.monotonic()

                if idle_parked_by_server[0]:
                    return "standby"
                if recv_error:
                    exc = recv_error[0]
                    rcvd = getattr(exc, "rcvd", None)
                    close_code = getattr(rcvd, "code", None) if rcvd is not None else getattr(exc, "code", None)
                    close_reason = str(getattr(rcvd, "reason", "") if rcvd is not None else getattr(exc, "reason", ""))
                    if close_code == 1000 and "idle" in close_reason.lower():
                        return "standby"
                    raise exc
                if terminal_error:
                    code, message = terminal_error[0]
                    raise RuntimeError(f"{code}: {message}")
                if self._stop_event.is_set():
                    return "stopped"
                return "standby" if not task_active else "reconnect"
            finally:
                self._ws = None
                close_encoder()
                report_audio(closed=True)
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
