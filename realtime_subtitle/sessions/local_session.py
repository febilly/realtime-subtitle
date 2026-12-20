"""On-device Qwen3-ASR + Hy-MT2 provider integrated with RealtimeSubtitle."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from typing import Optional

import realtime_subtitle.core.config as config
import realtime_subtitle.sessions.realtime_session_base as realtime_session_base
import realtime_subtitle.sessions.soniox_session as soniox_session
from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
from realtime_subtitle.local_inference.recognizer import LocalQwenRecognizer
from realtime_subtitle.local_inference.subtitle_pipeline import LocalSubtitlePipeline
from realtime_subtitle.hosted.local_relay import LocalRelayLink
from realtime_subtitle.sessions.soniox_session import SonioxSession
from realtime_subtitle.streaming_translation import HyMT2API
from realtime_subtitle.shared.hymt_languages import normalize_hymt_language

logger = logging.getLogger(__name__)
ipc_server = None


def bind_ipc_server(server) -> None:
    """Bind IPC to the inherited session display/logging implementation."""
    global ipc_server
    ipc_server = server
    realtime_session_base.ipc_server = server


class LocalInferenceSession(SonioxSession):
    """Drop-in session using local models and the existing subtitle protocol.

    ASR publishes sticky source rows immediately. Translation runs separately,
    with one revision chain per row and one shared local model.
    """

    # Qwen3-ASR + LLM is the only Listen path that applies terminology hints.
    TERMINOLOGY_ENABLED = True

    def __init__(self, logger_obj, broadcast_callback):
        super().__init__(logger_obj, broadcast_callback)
        self.target_lang_1 = config.canonicalize_target_lang(config.TARGET_LANG_1, "local") or "en"
        self.target_lang_2 = config.canonicalize_target_lang(config.TARGET_LANG_2, "local") or ("ja" if self.target_lang_1 == "en" else "en")
        self._recognizer: LocalQwenRecognizer | None = None
        self._remote_stream = None
        self._remote_row_first_seen: dict[str, float] = {}
        self._translator: HyMT2API | None = None
        self._subtitle_pipeline: LocalSubtitlePipeline | None = None
        self._local_live_rows: dict[str, dict] = {}
        self._local_stop_event: threading.Event | None = None
        self._startup_error: str | None = None
        self._inference_backend = getattr(config, "LOCAL_INFERENCE_BACKEND", "local")
        self._server_url = getattr(config, "LOCAL_INFERENCE_SERVER_URL", "")
        self._remote_timeout = getattr(config, "LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS", 10)
        self._translation_device = config.LOCAL_TRANSLATION_DEVICE
        # Hy-MT2 is this provider's built-in translation: 快速 shows it, 混合
        # refines it with the LLM at sentence end, 准确 skips it entirely and
        # translates with the LLM only (_suppress_soniox_translation).
        self._llm_refine_mode = "off"
        self._suppress_soniox_translation = False
        self._translation_disabled = False
        self._segment_mode = "punctuation"
        self._mt_lock = threading.Lock()
        self._mt_generation = 0
        # Hosted mode only: LLM-only relay session for the whole run (see
        # local_relay). Carries hosted LLM frames and session telemetry.
        self._relay_link: LocalRelayLink | None = None

    def _machine_translation_wanted(self) -> bool:
        mode = str(self.translation or "one_way").strip().lower()
        return mode != "none" and not self._translation_disabled and not self._suppress_soniox_translation

    def set_translation_target_lang(self, lang: str) -> tuple[bool, str]:
        normalized = config.canonicalize_target_lang(lang, "local")
        if not config.is_supported_language_code(normalized, "local"):
            return False, f"Unsupported translation target language: {lang}"
        self.translation_target_lang = normalized
        self._push_remote_config()
        return True, "ok"

    def set_target_langs(self, lang_a: str, lang_b: str) -> tuple[bool, str]:
        a = config.canonicalize_target_lang(lang_a, "local")
        b = config.canonicalize_target_lang(lang_b, "local")
        for original, code in ((lang_a, a), (lang_b, b)):
            if not config.is_supported_language_code(code, "local"):
                return False, f"Unsupported language: {original}"
        # Qwen detects spoken Chinese as zh, independently of its writing system.
        if config.normalize_language_code(a) == config.normalize_language_code(b):
            return False, "Two-way translation requires two different languages"
        self.target_lang_1, self.target_lang_2 = a, b
        self._push_remote_config()
        return True, "ok"

    def _remote_stream_config(self) -> dict:
        mode = str(self.translation or "one_way").strip().lower()
        target_lang = config.canonicalize_target_lang(self.get_translation_target_lang(), "local") or "zh"
        first, second = self.get_target_langs()
        return {
            "source_language": "auto",
            "translation": mode,
            "translation_target_lang": target_lang,
            "target_lang_1": config.canonicalize_target_lang(first, "local") or "en",
            "target_lang_2": config.canonicalize_target_lang(second, "local") or "ja",
            "translation_enabled": mode != "none" and not self._translation_disabled,
            "machine_translation": self._machine_translation_wanted(),
        }

    def _push_remote_config(self) -> None:
        stream = self._remote_stream
        if stream is not None:
            stream.update_config(self._remote_stream_config())

    def _osc_translation_language_for_comparison(self, source_tokens: list[dict]) -> str:
        """Share one per-utterance target across Hy-MT2, LLM and OSC output."""
        target = config.canonicalize_target_lang(self.get_translation_target_lang(), "local")
        if str(self.translation or "").strip().lower() != "two_way":
            return target
        first, second = self.get_target_langs()
        source = self._infer_source_language(source_tokens)
        if source == config.normalize_language_code(first):
            return second
        if source == config.normalize_language_code(second):
            return first
        return first

    def set_translation_mode(self, mode: str) -> tuple[bool, str, bool]:
        # Same mapping as soniox; the local switch never needs a restart because
        # Hy-MT2 is loaded or released in place below.
        disabled = str(mode or "").strip().lower() == "off"
        ok, normalized, _needs_restart = super().set_translation_mode("fast" if disabled else mode)
        if ok:
            self._translation_disabled = disabled
            self._suppress_soniox_translation = disabled or self._suppress_soniox_translation
            self._apply_machine_translation()
        return ok, "off" if ok and disabled else normalized, False

    def get_translation_mode(self) -> str:
        return "off" if self._translation_disabled else super().get_translation_mode()

    def _apply_machine_translation(self) -> None:
        """Load or release Hy-MT2 to match the current mode while running.

        Leaving 快速/混合 releases it at once: users pick 准确 to free VRAM, so
        a delayed unload would look like the switch did nothing.
        """
        if self._remote_stream is not None:
            self._push_remote_config()
            return
        pipeline = self._subtitle_pipeline
        if pipeline is None or self._local_stop_event is None:
            return
        wanted = self._machine_translation_wanted()
        pipeline.set_machine_translation(wanted)
        with self._mt_lock:
            self._mt_generation += 1
            generation = self._mt_generation
            translator = self._translator
            if not wanted:
                self._translator = None
        if not wanted:
            if translator is not None:
                translator.close()
            return
        if translator is not None:
            return
        threading.Thread(
            target=self._load_machine_translation, args=(generation,),
            name="LocalTranslationLoad", daemon=True,
        ).start()

    def reload_asr(self) -> None:
        """Reload the local ASR model in place when the selected model changes."""
        if self._inference_backend == "remote":
            return
        recognizer = self._recognizer
        if recognizer is None or self._local_stop_event is None:
            return
        recognizer.switch_asr_model(config.get_local_asr_model())

    def reload_machine_translation(self) -> None:
        """Reload the local translation model in place when the selected model changes."""
        if self._inference_backend == "remote":
            return
        pipeline = self._subtitle_pipeline
        if pipeline is None or self._local_stop_event is None:
            return
        wanted = self._machine_translation_wanted()
        with self._mt_lock:
            self._mt_generation += 1
            generation = self._mt_generation
            translator = self._translator
            self._translator = None
        if translator is not None:
            try:
                translator.close()
            except Exception:
                pass
        if not wanted:
            return
        threading.Thread(
            target=self._load_machine_translation, args=(generation,),
            name="LocalTranslationLoad", daemon=True,
        ).start()

    def _load_machine_translation(self, generation: int) -> None:
        try:
            self._check_models(True)
            translator = self._make_row_translator()
        except Exception as error:
            self._broadcast_local_error(error)
            return
        with self._mt_lock:
            current = generation == self._mt_generation and self._local_stop_event is not None
            if current:
                self._translator = translator
        if not current:
            # The mode changed again (or the run stopped) while loading.
            translator.close()

    def _start_relay_link(self) -> None:
        if not config.RELAY_MODE or not config.RELAY_TOKEN or self._relay_link is not None:
            return
        self.relay_run_id = uuid.uuid4().hex
        link = LocalRelayLink(self._handle_local_relay_frame, self._on_relay_link_state, self.relay_run_id)
        self._relay_link = link
        link.start()

    def _handle_local_relay_frame(self, data) -> None:
        if isinstance(data, dict):
            self._handle_relay_control_frame(data, self.loop)

    def _stop_relay_link(self) -> None:
        link, self._relay_link = self._relay_link, None
        if link is not None:
            session_id = getattr(link, "session_id", None) or self._active_relay_session_id
            self._detach_relay_feature_usage(link)
            if session_id and self.loop is not None and not self.loop.is_closed():
                try:
                    asyncio.run_coroutine_threadsafe(
                        self.broadcast_callback({
                            "type": "relay_stream_ended",
                            "session_id": session_id,
                            "provider": "local",
                            "billing_factor": 0.0,
                        }),
                        self.loop,
                    )
                except Exception:
                    pass
            if self._active_relay_session_id == session_id:
                self._active_relay_session_id = None
            link.stop()

    def _on_relay_link_state(self, connected: bool, terminal_tag: str | None) -> None:
        link = self._relay_link
        session_id = getattr(link, "session_id", None) if link is not None else self._active_relay_session_id
        if connected:
            self._attach_relay_feature_usage(link)
        else:
            self._detach_relay_feature_usage(link)
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        if not connected and session_id:
            try:
                asyncio.run_coroutine_threadsafe(
                    self.broadcast_callback({
                        "type": "relay_stream_ended",
                        "session_id": session_id,
                        "provider": "local",
                        "billing_factor": 0.0,
                    }),
                    loop,
                )
            except Exception:
                pass
        self._notify_relay_session(
            loop,
            "session_connected" if connected else "session_disconnected",
            session_id=session_id,
            billing_factor=0.0 if connected else None,
        )
        if terminal_tag:
            # Recognition keeps running; only hosted LLM translation is lost.
            self._broadcast_local_error(
                f"托管服务器连接已断开（{terminal_tag}），LLM 翻译不可用",
                code="relay_error",
            )

    def _hosted_llm_send(self, text: str) -> None:
        link = self._relay_link
        if link is None:
            raise RuntimeError("hosted relay is not connected")
        link.send(text)

    def _on_hosted_llm_disabled(self, reason: str) -> None:
        if self._translation_disabled:
            return
        was_accurate = self.get_translation_mode() == "accurate"
        if not was_accurate:
            # Falling back to 快速 means Hy-MT2 again; it loads in place, so the
            # UI must not be told to restart (that would reload the ASR model).
            self._suppress_soniox_translation = False
        super()._on_hosted_llm_disabled(reason)
        if was_accurate:
            # Accurate has no provider translation to fall back to. Disable
            # translation in place instead of loading Hy-MT2.
            self._translation_disabled = True
        self._apply_machine_translation()

    def _broadcast_local_error(self, error: Exception | str, *, code: str | None = None) -> None:
        message = str(error)
        error_code = code or (
            "local_remote_error" if self._inference_backend == "remote" else "local_inference_error"
        )
        logger.error("Local inference session error: %s", message)
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(
                self.broadcast_callback(
                    {"type": "error", "code": error_code, "message": message}
                ),
                loop,
            )
        except Exception:
            logger.debug("Failed to broadcast local inference error", exc_info=True)

    @staticmethod
    def _token(
        text: str,
        *,
        final: bool,
        language: str,
        source_language: str,
        translation: bool,
    ) -> dict:
        return {
            "text": text,
            "is_final": bool(final),
            "speaker": "0",
            "translation_status": "translation" if translation else "original",
            "language": language,
            "source_language": source_language,
        }

    def _on_recognition_result(self, text: str, is_final: bool, raw: dict | None) -> None:
        if self._subtitle_pipeline is None or self._local_stop_event is None:
            return
        if self._local_stop_event.is_set() and not is_final:
            return
        detected = normalize_hymt_language((raw or {}).get("language")) or "en"
        self._present_recognition(text, is_final, detected, raw)

    def _present_recognition(
        self, text: str, is_final: bool, source_lang: str, raw: dict | None = None,
    ) -> None:
        pipeline = self._subtitle_pipeline
        if not text or self.loop is None or pipeline is None:
            return
        target_lang = self._osc_translation_language_for_comparison([
            {"language": source_lang},
        ]) or "zh"
        mode = str(self.translation or "one_way").strip().lower()
        pipeline.update(
            text, is_final, source_lang, target_lang,
            translation_enabled=mode != "none" and not self._translation_disabled,
            semantic_suffix=(raw or {}).get("semantic_suffix_text") if is_final else None,
        )

    def _make_row_translator(self) -> HyMT2API:
        # Independent draft/history state; load_local_engine acquires the same
        # registry entry held by the prewarmed session translator.
        translator = HyMT2API(
            backend="local",
            local_device=self._translation_device,
        )
        translator.load_local_engine()
        return translator

    def _check_models(self, translation_enabled: bool, *, prepare_remote: bool = False) -> None:
        if self._inference_backend == "remote":
            from realtime_subtitle.local_inference.remote_client import normalize_server_url, probe_remote_server, remote_readiness_error
            if not normalize_server_url(self._server_url):
                raise RuntimeError("远程推理服务器地址为空")
            if prepare_remote:
                try:
                    status = probe_remote_server(self._server_url, timeout=self._remote_timeout)
                except TypeError as exc:
                    if "timeout" not in str(exc):
                        raise
                    status = probe_remote_server(self._server_url)
                error = remote_readiness_error(status, translation_enabled=translation_enabled)
                if error:
                    if "远程" not in error:
                        raise RuntimeError(f"无法连接远程推理服务器（{self._server_url}）：{error}")
                    raise RuntimeError(error)
            return
        status = get_all_local_models_status()
        asr_status = (
            status.get("asr_selected")
            or (status.get("asr") or {}).get("qwen3-asr")
            or {}
        )
        if not asr_status.get("ready"):
            asr_name = asr_status.get("display_name") or "Qwen3-ASR"
            issues = ", ".join(asr_status.get("runtime_issues") or [])
            raise RuntimeError(f"{asr_name} 未就绪" + (f"（缺少: {issues}）" if issues else ""))
        if translation_enabled:
            mt = (
                status.get("translation_selected")
                or (status.get("translation") or {}).get("hymt2")
                or {}
            )
            if not mt.get("ready"):
                mt_name = mt.get("display_name") or "Hy-MT2"
                issues = ", ".join(mt.get("runtime_issues") or [])
                if not mt.get("model_ready"):
                    if mt.get("downloadable", True):
                        raise RuntimeError(f"{mt_name} 翻译模型未下载；请在设置里下载，或改用准确模式")
                    install_dir = mt.get("install_dir") or ""
                    raise RuntimeError(
                        f"{mt_name} 本地翻译模型文件未找到（请将 GGUF 放入 {install_dir}），或切换模型/改用准确模式"
                    )
                raise RuntimeError(f"{mt_name} 未就绪" + (f"（缺少: {issues}）" if issues else ""))

    def _local_row_tokens(self, row: dict) -> list[dict]:
        source = self._token(
            row["source"], final=row["is_final"], language=row["source_language"],
            source_language=row["source_language"], translation=False,
        )
        source["llm_sentence_id"] = row["id"]
        tokens = [source]
        if row["translation"]:
            translated = self._token(
                row["translation"], final=row["is_final"], language=row["target_language"],
                source_language=row["source_language"], translation=True,
            )
            translated["llm_sentence_id"] = row["id"]
            tokens.append(translated)
        return tokens

    def _publish_local_frame(self, frame: dict) -> None:
        """Keep local row identities end-to-end; ordinary IPC tokens coexist."""
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        for row_id in frame.get("local_removed_segment_ids", []):
            self._local_live_rows.pop(row_id, None)
        for row in frame.get("local_segments", []):
            if row["is_final"]:
                self._local_live_rows.pop(row["id"], None)
            else:
                self._local_live_rows[row["id"]] = row
        with self._ipc_lock:
            if self._ipc_pending_final:
                frame["final_tokens"] = [self._minify_token({
                    "text": self._ipc_pending_final, "speaker": "0",
                    "translation_status": "original", "is_final": True,
                }, is_final=True)]
                self._ipc_pending_final = ""
            frame["non_final_tokens"] = ([self._minify_token({
                "text": self._ipc_ongoing_text, "speaker": "0",
                "translation_status": "original", "is_final": False,
            }, is_final=False)] if self._ipc_ongoing_text else [])
        asyncio.run_coroutine_threadsafe(self.broadcast_callback(frame), loop)
        if self.get_osc_translation_enabled():
            lines = []
            for row in sorted(self._local_live_rows.values(), key=lambda value: value["order"]):
                tokens = self._local_row_tokens(row)
                text = self._select_osc_text(row["translation"], row["source"], tokens[:1])
                if text:
                    lines.append(text)
            key = "\n".join(lines)
            if lines and self._osc_live_last_text_by_speaker.get("0") != key:
                self._osc_live_last_text_by_speaker["0"] = key
                soniox_session.osc_manager.send_preview_messages_with_history(lines, ongoing=True, speaker="0")

    def _finalize_local_row(self, row: dict) -> None:
        tokens = self._local_row_tokens(row)
        if not self.is_paused:
            self.logger.write_to_log(tokens)
        first_seen = row.get("first_seen_at")
        now = time.monotonic()
        run_start = getattr(self, "_run_start_monotonic", now)
        start_at = float(first_seen) if isinstance(first_seen, (int, float)) else now
        start_ms = max(0, int(round((start_at - run_start) * 1000)))
        end_ms = max(start_ms, int(round((now - run_start) * 1000)))
        if self.loop is not None and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(
                self._finalize_sentence_async(
                    "0",
                    tokens[:1],
                    tokens[1:],
                    row["id"],
                    timing_ms=(start_ms, end_ms),
                ),
                self.loop,
            )

    def _on_remote_frame(self, frame: dict) -> None:
        now = time.monotonic()
        for row_id in frame.get("local_removed_segment_ids", []):
            self._remote_row_first_seen.pop(row_id, None)
        segments = frame.get("local_segments")
        if isinstance(segments, list):
            normalized_segments = []
            for row in segments:
                if not isinstance(row, dict):
                    continue
                row_copy = dict(row)
                row_id = row_copy.get("id")
                if row_id:
                    row_copy["first_seen_at"] = self._remote_row_first_seen.setdefault(row_id, now)
                normalized_segments.append(row_copy)
            frame = {**frame, "local_segments": normalized_segments}
        self._publish_local_frame(frame)

    def _on_remote_final(self, row: dict) -> None:
        row_copy = dict(row)
        row_id = row_copy.get("id")
        first_seen = self._remote_row_first_seen.pop(row_id, None) if row_id else None
        row_copy["first_seen_at"] = first_seen if first_seen is not None else time.monotonic()
        self._finalize_local_row(row_copy)

    def _run_remote_stream_session(self, run_stop_event: threading.Event | None) -> None:
        from realtime_subtitle.local_inference.remote_client import RemoteSubtitleStreamClient

        remote_stream: RemoteSubtitleStreamClient | None = None
        try:
            machine_translation = self._machine_translation_wanted()
            self._check_models(machine_translation, prepare_remote=True)

            def _on_disconnect(_error: Exception | None) -> None:
                if run_stop_event is not None:
                    run_stop_event.set()

            remote_stream = RemoteSubtitleStreamClient(
                self._server_url,
                init_config={**self._remote_stream_config(), "segmentation_mode": "sentence"},
                on_frame=self._on_remote_frame,
                on_final=self._on_remote_final,
                on_error=self._broadcast_local_error,
                on_disconnect=_on_disconnect,
                timeout=self._remote_timeout,
            )
            remote_stream.start()
            self._remote_stream = remote_stream
            self.ws = remote_stream
            self._push_remote_config()
            self._start_audio_streamer(remote_stream)
            logger.info("Remote Opus subtitle stream session started (%s)", self._server_url)

            stop_event = self._local_stop_event
            while stop_event is not None and not stop_event.wait(0.2):
                self._record_star_usage(local_model=True)
        except Exception as error:
            self._startup_error = str(error)
            self._broadcast_local_error(error)
        finally:
            self._stop_audio_streamer()
            if remote_stream is not None:
                try:
                    remote_stream.stop()
                except Exception:
                    logger.exception("Failed to stop remote subtitle stream")
            self._remote_stream = None
            self._remote_row_first_seen.clear()
            self.ws = None
            if self._local_stop_event is run_stop_event:
                self._stop_relay_link()
            self._clear_stopped_local_state(run_stop_event)
            logger.info("Remote subtitle stream session stopped")

    def _run_local_session(self) -> None:
        run_stop_event = self._local_stop_event
        if self._inference_backend == "remote":
            self._run_remote_stream_session(run_stop_event)
            return
        recognizer: LocalQwenRecognizer | None = None
        try:
            machine_translation = self._machine_translation_wanted()
            self._check_models(machine_translation, prepare_remote=False)

            if machine_translation:
                # Held for the whole run so per-row translators share one
                # loaded engine; released early when switching to 准确.
                self._translator = self._make_row_translator()

            pipeline = LocalSubtitlePipeline(
                self._make_row_translator, self._publish_local_frame,
                self._finalize_local_row, self._broadcast_local_error,
            )
            self._subtitle_pipeline = pipeline
            # Also catches a mode switch that landed while the models loaded.
            self._apply_machine_translation()
            selected_asr = config.get_local_asr_model()
            recognizer = LocalQwenRecognizer(
                self._on_recognition_result,
                self._broadcast_local_error,
                source_language="auto",
                asr_model=selected_asr,
            )
            recognizer.start()
            self._recognizer = recognizer
            self.ws = recognizer
            self._start_audio_streamer(recognizer)
            logger.info("Local ASR session started (asr=%s, inference=local)", selected_asr)

            stop_event = self._local_stop_event
            while stop_event is not None and not stop_event.wait(0.2):
                self._record_star_usage(local_model=True)
        except Exception as error:
            self._startup_error = str(error)
            self._broadcast_local_error(error)
        finally:
            self._stop_audio_streamer()
            if recognizer is not None:
                try:
                    recognizer.stop()
                except Exception:
                    logger.exception("Failed to stop local Qwen recognizer")
            self._recognizer = None
            self.ws = None

            pipeline = self._subtitle_pipeline
            if pipeline is not None:
                pipeline.close()
            self._subtitle_pipeline = None

            with self._mt_lock:
                # Abandon any in-flight background load; it closes its own result.
                self._mt_generation += 1
                translator, self._translator = self._translator, None
            if translator is not None:
                translator.close()
            if self._local_stop_event is run_stop_event:
                self._stop_relay_link()
            self._clear_stopped_local_state(run_stop_event)
            logger.info("Local inference session stopped")

    def _clear_stopped_local_state(
        self, expected_stop_event: threading.Event | None
    ) -> None:
        """Clear one completed run without clobbering a newer session."""
        if self._local_stop_event is not expected_stop_event:
            return
        self._local_stop_event = None
        self.stop_event = None
        self.ws = None
        self.thread = None
        self._sentence_buffers.clear()
        self._pending_endpoint_speakers.clear()
        self._pairer.flush_all()
        self._pending_boundaries.clear()
        self._reset_osc_live_state()
        self._local_live_rows.clear()
        self._end_transcript_run()

    def start(
        self,
        api_key: Optional[str],
        audio_format: str,
        translation: str,
        loop: asyncio.AbstractEventLoop,
        translation_target_lang: Optional[str] = None,
    ) -> bool:
        thread = self.thread
        if thread is not None and thread.is_alive():
            return False
        self._inference_backend = getattr(config, "LOCAL_INFERENCE_BACKEND", "local")
        self._server_url = getattr(config, "LOCAL_INFERENCE_SERVER_URL", "")
        self._remote_timeout = getattr(config, "LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS", 10)
        self._translation_device = config.LOCAL_TRANSLATION_DEVICE
        requested_translation = str(translation or "one_way").strip().lower()
        self._check_models(requested_translation != "none" and not self._suppress_soniox_translation)
        if translation_target_lang is not None:
            ok, message = self.set_translation_target_lang(translation_target_lang)
            if not ok:
                raise ValueError(message)

        self.api_key = "local-on-device"
        self.audio_format = audio_format
        self.translation = requested_translation
        self.loop = loop
        self.is_paused = False
        self.last_sent_count = 0
        self._startup_error = None
        self._sentence_buffers.clear()
        self._pending_endpoint_speakers.clear()
        self._pairer.flush_all()
        self._pending_boundaries.clear()
        self._reset_osc_live_state()
        if not self._consume_preserve_transcript_run():
            self._run_start_monotonic = time.monotonic()
            self._begin_transcript_run()
        else:
            self._continue_transcript_run()
        if self.logger.enabled and self.logger.log_file is None:
            self.logger.init_log_file()
        self._local_stop_event = threading.Event()
        self.stop_event = self._local_stop_event
        self._ensure_vrchat_mute_listener()
        self._start_relay_link()
        self.thread = threading.Thread(
            target=self._run_local_session,
            name="LocalInferenceSession",
            daemon=True,
        )
        self.thread.start()
        return True

    def stop(self) -> None:
        stop_event = self._local_stop_event
        if stop_event is not None:
            stop_event.set()
        self._stop_relay_link()
        self._stop_audio_streamer()
        thread = self.thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=15.0)
        if thread is None or not thread.is_alive():
            self._clear_stopped_local_state(stop_event)
        else:
            # recognizer.stop() deliberately drains the serialized ASR/final
            # chain.  Keep its event and subtitle pipeline reachable until
            # the run thread finishes, even when a slow CPU final exceeds this
            # caller's bounded join.
            self._end_transcript_run()
            logger.warning(
                "Local inference session is still draining after 15 seconds; "
                "final state will be cleared by the run thread"
            )

    def pause(self) -> bool:
        if self.is_paused:
            return False
        self.is_paused = True
        self.stop()
        return True

    def resume(
        self,
        api_key: Optional[str] = None,
        audio_format: Optional[str] = None,
        translation: Optional[str] = None,
        loop: Optional[asyncio.AbstractEventLoop] = None,
        translation_target_lang: Optional[str] = None,
    ) -> bool:
        if not self.is_paused:
            return False
        return self.start(
            "local-on-device",
            audio_format or self.audio_format or "pcm_s16le",
            translation or self.translation or "one_way",
            loop or self.loop,
            translation_target_lang=translation_target_lang or self.translation_target_lang,
        )
