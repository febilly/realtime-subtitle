"""Dedicated Gemini Live microphone stream. Never uses the Listen session or its audio."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid

from realtime_subtitle.core import config
from realtime_subtitle.sessions import gemini_client
from realtime_subtitle.sessions.gemini_session import (
    _GEMINI_TRANSLATION_SETTLE_SECONDS,
    _GEMINI_UNTRANSLATED_SECONDS,
    normalize_gemini_text,
)
from realtime_subtitle.text.sentence_segmentation import is_sentence_ending_punctuation


logger = logging.getLogger(__name__)


class GeminiMicClient:
    def __init__(self, *, target, key_resolver, on_result, on_error, on_state, on_billing_state=None, transport=None):
        self.target = target
        self._key_resolver = key_resolver or gemini_client.get_api_key
        self._on_result = on_result
        self._on_error = on_error
        self._on_state = on_state
        self._on_billing_state = on_billing_state
        self._transport = transport
        self._hosted = bool(config.RELAY_MODE)
        self._run_id = uuid.uuid4().hex
        self._stream = None
        self._stop = threading.Event()
        self._active = threading.Event()
        self._turn_epoch = 0
        self._stream_epoch = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="GeminiMic")
        self._reset_turn()

    @property
    def relay_session_id(self):
        return getattr(self._stream, "relay_session_id", None)

    def _reset_turn(self):
        self._source = self._output = self._language = ""
        self._deadline = None

    def _emit(self, final):
        if self._source.strip():
            self._on_result(self._source.strip(), final, {
                "language": self._language, "native_target": self.target,
                "native_translation": self._output.strip(),
            })
        if final:
            self._reset_turn()

    def _flush_if_due(self):
        if (self._deadline is not None and time.monotonic() >= self._deadline
                and self._active.is_set() and not self._stop.is_set()
                and self._stream_epoch == self._turn_epoch):
            self._emit(True)

    def _connect(self):
        return gemini_client.connect_live(
            "hosted" if self._hosted else self._key_resolver(),
            "one_way" if self.target else "none", self.target or None,
            run_id=self._run_id, hosted=self._hosted,
        )

    def start(self, *, paused=False):
        if not paused:
            self._stream = self._connect()
            self._active.set()
        self._thread.start()

    def pause(self):
        self._active.clear()
        self._turn_epoch += 1

    def resume(self):
        self._active.set()

    def stop(self):
        self._stop.set()
        self._active.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def send(self, data):
        stream = self._stream
        if (self._active.is_set() and not self._stop.is_set() and stream is not None
                and self._stream_epoch == self._turn_epoch):
            try:
                stream.send(data)
                return
            except Exception:
                if isinstance(data, str):
                    raise
                # recv observes the same disconnect and owns the reconnect.
        if isinstance(data, str):
            raise RuntimeError("Gemini microphone stream is offline")

    def _receive(self, frame):
        if self._transport and self._transport.handle_frame(frame):
            return
        if isinstance(frame, dict) and frame.get("type") == "billing.state":
            if callable(self._on_billing_state):
                try:
                    self._on_billing_state(frame)
                except Exception:
                    pass
            return
        if frame.get("error"):
            raise RuntimeError("Gemini Live returned an error")
        content = frame.get("serverContent") or frame.get("server_content") or {}
        original = content.get("inputTranscription") or content.get("input_transcription") or {}
        translated = content.get("outputTranscription") or content.get("output_transcription") or {}
        if original.get("text"):
            lang = original.get("languageCode") or original.get("language_code")
            self._language = config.normalize_language_code(lang) or self._language
            self._source += normalize_gemini_text(original["text"], self._source[-1:], self._language)
        if self.target and translated.get("text"):
            self._output += normalize_gemini_text(translated["text"], self._output[-1:], self.target)
        final = bool(content.get("turnComplete") or content.get("turn_complete")
                     or frame.get("goAway") is not None or frame.get("go_away") is not None)
        if final:
            self._emit(True)
        elif original.get("text") or (self.target and translated.get("text")):
            # Live Translate may send only languageCode heartbeats in silence,
            # with no turnComplete. Only text advances the settling deadline.
            complete = is_sentence_ending_punctuation(self._source) and (
                not self.target or is_sentence_ending_punctuation(self._output)
            )
            self._deadline = time.monotonic() + (
                _GEMINI_TRANSLATION_SETTLE_SECONDS if complete else _GEMINI_UNTRANSLATED_SECONDS
            )
            self._emit(False)

    def _run(self):
        while True:
            self._active.wait()
            try:
                if self._stop.is_set():
                    return
                if self._stream is None:
                    self._stream_epoch = self._turn_epoch
                    self._on_state("connecting")
                    self._stream = self._connect()
                self._on_state("listening")
                while (self._active.is_set() and not self._stop.is_set()
                       and self._stream_epoch == self._turn_epoch):
                    self._flush_if_due()
                    try:
                        raw = self._stream.recv(timeout=0.25)
                    except TimeoutError:
                        continue
                    if (not self._active.is_set() or self._stop.is_set()
                            or self._stream_epoch != self._turn_epoch):
                        break
                    frame = json.loads(raw)
                    self._receive(frame)
                    if "goAway" in frame or "go_away" in frame:
                        break
            except Exception as exc:
                if not self._stop.is_set() and self._active.is_set():
                    close_code = getattr(exc, "code", None)
                    if close_code is None and hasattr(exc, "rcvd") and exc.rcvd is not None:
                        close_code = getattr(exc.rcvd, "code", None)
                    status_code = getattr(exc, "status_code", None)
                    msg = str(exc) or type(exc).__name__
                    low = msg.lower()
                    if (
                        close_code == 4001
                        or status_code == 402
                        or "4001" in low
                        or "exhausted" in low
                        or "insufficient" in low
                    ):
                        self._on_error("billing_exhausted", msg)
                        return
                    if (
                        close_code in (4003, 4004)
                        or status_code in (401, 403)
                        or "(401)" in low
                        or "(403)" in low
                        or "4003" in low
                        or any(tok in low for tok in ("unauthorized", "forbidden", "invalid api key", "invalidapi", "quota"))
                    ):
                        self._on_error("auth_or_balance", msg)
                        return
                    self._on_error("gemini_stream", f"Gemini Live: {type(exc).__name__}")
                    self._stop.wait(2)
            finally:
                stream, self._stream = self._stream, None
                self._reset_turn()
                if stream is not None:
                    try:
                        stream.close("mic_stop" if self._stop.is_set() else "mic_reconnect")
                    except Exception:
                        logger.debug("Failed to close Gemini microphone stream", exc_info=True)
                    sid = getattr(stream, "relay_session_id", None)
                    if sid and callable(self._on_billing_state):
                        self._on_billing_state({"type": "local.progress", "session_id": sid, "closed": True})
