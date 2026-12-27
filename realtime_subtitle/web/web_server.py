"""
Web服务器模块 - 处理HTTP和WebSocket连接
"""
import json
import asyncio
import hashlib
import inspect
import os
import secrets
import logging
import math
import re
import time
import aiohttp
from aiohttp import web
from aiohttp import WSMsgType

import realtime_subtitle.core.config as config
from realtime_subtitle.core.config import (
    get_resource_path,
    LOCK_MANUAL_CONTROLS,
    ENABLE_CHROMA_THEME,
    LLM_REFINE_DEFAULT_MODE,
    LLM_REFINE_DIFF_MODE,
    TRANSLATION_MODE,
    get_capabilities,
    get_language_codes_ordered,
)
from realtime_subtitle.core.config import (
    is_llm_refine_available,
)

from realtime_subtitle.audio.audio_capture import (
    list_microphone_devices,
    list_output_devices,
    normalize_microphone_device_id,
    normalize_output_device_id,
)
from realtime_subtitle.llm.llm_client import close_llm_http_session
import realtime_subtitle.core.local_store as local_store
import realtime_subtitle.core.timed_notifications as timed_notifications
import realtime_subtitle.core.desktop_shortcut as desktop_shortcut
from realtime_subtitle.core.transcript_recorder import TranscriptRecorder
from realtime_subtitle.sessions.lifecycle import (
    resume_session_when_stopped,
    session_thread_is_alive,
    start_session_when_stopped,
    stop_session,
)
from realtime_subtitle.hosted.feature_usage import (
    FeatureUsageReporter,
    READING_LANG_TO_FEATURE,
)
from realtime_subtitle.outputs.osc_manager import osc_manager

logger = logging.getLogger("web_server")

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_OBS_SCRIPT_SRC_RE = re.compile(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_OBS_LINK_HREF_RE = re.compile(r"<link\b[^>]*\bhref\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)


def _extract_obs_asset_refs(html_text: str) -> list[str]:
    """Extract local CSS/JS asset paths referenced by obs.html."""
    cleaned = _HTML_COMMENT_RE.sub("", html_text)
    refs: list[str] = []
    seen: set[str] = set()
    for pattern in (_OBS_LINK_HREF_RE, _OBS_SCRIPT_SRC_RE):
        for raw_ref in pattern.findall(cleaned):
            ref = raw_ref.split("#", 1)[0].split("?", 1)[0].strip()
            if not ref:
                continue
            lowered = ref.lower()
            if lowered.startswith(("http://", "https://", "//", "data:")):
                continue
            rel = ref.lstrip("/").replace("\\", "/")
            if rel and rel not in seen:
                seen.add(rel)
                refs.append(rel)
    return refs


def compute_obs_build_version() -> str:
    """Compute a resource version string for the OBS page from CLIENT_VERSION and OBS assets."""
    raw_client_ver = getattr(config, "CLIENT_VERSION", "")
    client_ver = raw_client_ver.strip() if isinstance(raw_client_ver, str) else ""

    static_dir = os.path.abspath(get_resource_path("static"))
    obs_html_path = os.path.join(static_dir, "obs.html")
    hasher = hashlib.sha256()

    try:
        with open(obs_html_path, "rb") as f:
            html_bytes = f.read()
    except OSError:
        html_bytes = None

    if html_bytes is not None:
        hasher.update(b"obs.html\0")
        hasher.update(html_bytes)
        hasher.update(b"\0")
        html_text = html_bytes.decode("utf-8", errors="replace")
        for rel in _extract_obs_asset_refs(html_text):
            asset_path = os.path.abspath(os.path.join(static_dir, *rel.split("/")))
            try:
                if os.path.commonpath([static_dir, asset_path]) != static_dir:
                    continue
            except ValueError:
                continue
            hasher.update(rel.encode("utf-8"))
            hasher.update(b"\0")
            try:
                with open(asset_path, "rb") as af:
                    hasher.update(af.read())
            except OSError:
                hasher.update(b"<missing>")
            hasher.update(b"\0")
    else:
        hasher.update(b"obs.html:<missing>\0")

    digest = hasher.hexdigest()[:12]
    return f"{client_ver}-{digest}" if client_ver else digest

FEATURE_PACK_IDS = ("vrchat", "learning", "obs", "transcript")
LEARNING_LANGUAGES = ("ja", "zh", "ko")
OBS_FONT_SIZE_DEFAULT = 32
OBS_FONT_SIZE_MIN = 16
OBS_FONT_SIZE_MAX = 120
OBS_DISPLAY_MODES = ("both", "original", "translation")
OBS_FONT_FAMILIES = ("system", "microsoft_yahei", "simhei", "simsun", "kaiti", "noto_sans_cjk")
OBS_BG_MODES = ("none", "strip", "block")
OBS_FLOW_DIRECTIONS = ("down", "up")
OBS_ALIGNMENTS = ("left", "center", "right")
OBS_HEX_COLOR_RE = re.compile(r"^#[0-9a-f]{6}$", re.IGNORECASE)
OBS_SETTINGS_DEFAULTS = {
    "display_content": "both",
    "font_size": OBS_FONT_SIZE_DEFAULT,
    "translation_font_scale": 100,
    "font_family": "system",
    "bold": False,
    "show_lang_tag": True,
    "original_color": "#e5e7eb",
    "translation_color": "#e5e7eb",
    "outline_width": 0,
    "outline_color": "#000000",
    "drop_shadow": True,
    "bg_mode": "strip",
    "bg_color": "#000000",
    "bg_opacity": 59,
    "flow_direction": "down",
    "alignment": "left",
    "max_sentences": 0,
    "auto_hide_seconds": 0,
}
OBS_INT_SPECS = {
    "font_size": ("fontSize", OBS_FONT_SIZE_MIN, OBS_FONT_SIZE_MAX, OBS_FONT_SIZE_DEFAULT),
    "translation_font_scale": ("translationFontScale", 50, 150, 100),
    "outline_width": ("outlineWidth", 0, 8, 0),
    "bg_opacity": ("bgOpacity", 0, 100, 59),
    "max_sentences": ("maxSentences", 0, 10, 0),
    "auto_hide_seconds": ("autoHideSeconds", 0, 30, 0),
}
OBS_ENUM_SPECS = {
    "display_content": ("displayContent", OBS_DISPLAY_MODES, "both"),
    "font_family": ("fontFamily", OBS_FONT_FAMILIES, "system"),
    "bg_mode": ("bgMode", OBS_BG_MODES, "strip"),
    "flow_direction": ("flowDirection", OBS_FLOW_DIRECTIONS, "down"),
    "alignment": ("alignment", OBS_ALIGNMENTS, "left"),
}
OBS_BOOL_SPECS = {
    "bold": ("bold", False),
    "show_lang_tag": ("showLangTag", True),
    "drop_shadow": ("dropShadow", True),
}
OBS_COLOR_SPECS = {
    "original_color": ("originalColor", "#e5e7eb"),
    "translation_color": ("translationColor", "#e5e7eb"),
    "outline_color": ("outlineColor", "#000000"),
    "bg_color": ("bgColor", "#000000"),
}

@web.middleware
async def cache_bypass_middleware(request, handler):
    """Add no-cache headers to all non-WS responses."""
    response = await handler(request)
    if isinstance(response, web.StreamResponse):
        path = str(request.path or "")
        if path.startswith(("/kuromoji/", "/pinyin-pro/", "/koroman/")):
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
            response.headers.pop('Pragma', None)
            response.headers.pop('Expires', None)
        else:
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Expires'] = '0'
    return response



class WebServer:
    """Web服务器管理器"""
    
    def __init__(self, session, logger):
        self.session = session
        self.logger = logger
        self.websocket_clients = set()
        self.obs_ws_clients = set()
        self.app_runner = None
        self.api_key_error_message = None # 新增属性
        self.window_on_top_callback = None
        self.window_theme_callback = None
        self.shutdown_callback = None
        self.open_settings_callback = None
        self.window_on_top_state = True
        self.window_theme_dark = True
        self.transcript_save_dialog_callback = None
        self.transcript_folder_dialog_callback = None
        self.transcript_open_folder_callback = None
        self.clipboard_callback = None
        self.actual_port = None
        # 原生（PySide6）字幕悬浮窗进程管理器；由 server.py 注入。
        self.overlay_manager = None
        self.overlay_ws = None
        # 独立"我说的话"桌面悬浮窗进程管理器；由 server.py 注入。
        self.speak_overlay_manager = None
        self.speak_overlay_ws = None
        # SteamVR 字幕悬浮窗进程管理器；仅在 openvr 可用时由 server.py 注入。
        self.vr_overlay_manager = None
        self.vr_overlay_ws = None
        # 独立"我说的话"SteamVR 悬浮窗进程管理器；由 server.py 注入。
        self.speak_vr_overlay_manager = None
        self.speak_vr_overlay_ws = None
        self.ipc_server = None
        # Provider-specific API key getter; injected by server.py.
        self.get_api_key = None
        # Runtime provider/key manager (hot-switch); injected by server.py.
        self.provider_manager = None
        # Fallback session-lifecycle lock when no provider manager is wired.
        self._fallback_lifecycle_lock = asyncio.Lock()
        self._ipc_polling_task = None
        # Lazy aiohttp client for proxying REST calls to the subtitle-server.
        self._http = None
        self._public_settings_task = None
        self._public_settings_result = None
        self._public_settings_checked_at = 0.0
        self._ticket_notifications_task = None
        self._ticket_notifications_connected = False
        self._event_loop = None
        self._osc_sensitive_filter_notice_triggered = False
        self._osc_sensitive_filter_notice_delivered = False
        self._osc_sensitive_filter_notice_callback = self._on_osc_sensitive_filter_triggered
        stored_settings = local_store.load()
        osc_manager.set_sensitive_filter_enabled(
            str(stored_settings.get("oscSensitiveFilterEnabled", "true")).lower() == "true"
        )
        notice_disabled = (
            str(stored_settings.get("oscSensitiveFilterNoticeDisabled", "false")).lower()
            == "true"
        )
        osc_manager.set_sensitive_filter_notice_enabled(not notice_disabled)
        self._vrchat_other_settings = self._load_vrchat_other_settings(stored_settings)
        self._apply_vrchat_other_settings()
        self._env_check_task = None
        # A client process reports its version only on its first successful
        # startup account-validation GET /me request.
        self._client_version_reported = False
        self.use_bundled_cjk_fonts = False
        self.ui_language = self._normalize_ui_language(stored_settings.get("uiLanguage"))
        self.obs_build_version = compute_obs_build_version()
        self.feature_packs = self._load_initial_feature_packs(stored_settings)
        self.obs_settings = self._load_initial_obs_settings(stored_settings)
        self.feature_usage = FeatureUsageReporter(
            get_enabled_packs=self.get_feature_packs_state,
            get_active_stream_features=self._active_stream_features,
        )
        osc_manager.set_message_sent_callback(
            lambda: self.feature_usage.report_feature_used("osc")
        )
        self.transcript_recorder = TranscriptRecorder(
            stored_settings=stored_settings,
            on_status_changed=self._on_transcript_status_changed,
            on_auto_saved=lambda: self.feature_usage.report_feature_used("autosave"),
            on_exported=lambda: self.feature_usage.report_feature_used("export"),
        )
        self.transcript_recorder.set_pack_enabled(self.is_pack_enabled("transcript"))
        if session is not None and hasattr(session, "set_vrchat_pack_enabled"):
            session.set_vrchat_pack_enabled(self.is_pack_enabled("vrchat"))
        if self.is_pack_enabled("vrchat"):
            self._coerce_listen_audio_source_system_for_vrchat()
        if session is not None and hasattr(session, "set_transcript_recorder"):
            session.set_transcript_recorder(self.transcript_recorder)
        if session is not None and hasattr(session, "set_feature_usage_reporter"):
            session.set_feature_usage_reporter(self.feature_usage)
        if session is not None and hasattr(session, "set_usage_limit_callback"):
            session.set_usage_limit_callback(self.handle_usage_limit_pause)
        self._load_initial_soniox_usage_protection(stored_settings)
        self.learning_languages, self._learning_languages_initialized = (
            self._load_initial_learning_languages(stored_settings)
        )
        self._frontend_frame_log = None
        if os.getenv("FRONTEND_FRAME_LOG") == "1" and not os.getenv("PYTEST_CURRENT_TEST"):
            try:
                os.makedirs(os.path.join("logs", "frontend-frames"), exist_ok=True)
                frame_name = f"frames_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}_{time.time_ns()}_{secrets.token_hex(4)}.jsonl"
                self._frontend_frame_log = open(
                    os.path.join("logs", "frontend-frames", frame_name), "x", encoding="utf-8"
                )
            except Exception:
                pass
        # Pending hosted-login handshakes keyed by a one-time state nonce. Each
        # entry: {"status": "pending"|"done"|"error", "result": {...}, "ts": float}.
        # The web page bounces the login code back to /account/login-callback and
        # the frontend polls /account/login-poll to complete sign-in.
        self._login_states = {}
        from realtime_subtitle.speak import SpeakSession

        self.listen_enabled = bool(LOCK_MANUAL_CONTROLS) or str(
            (stored_settings or {}).get("listenEnabled", "true")
        ).strip().lower() != "false"
        self._saved_vrchat_speak_enabled = str(
            (stored_settings or {}).get("vrchatSpeakEnabled", "false")
        ).strip().lower() == "true"
        self._speak_startup_restore_pending = bool(
            self._saved_vrchat_speak_enabled and not LOCK_MANUAL_CONTROLS
        )
        self._global_paused = False
        self._usage_limit_pause_kind: str | None = None
        # A cloud Listen provider never submits local_config at startup.
        # Restore the shared deployment before Speak can open its microphone.
        try:
            saved = json.loads(stored_settings.get("providerSettings.v1") or "{}")
            local = saved.get("localConfig")
            if isinstance(local, dict) and not LOCK_MANUAL_CONTROLS:
                self._apply_local_config(local)
        except (ValueError, TypeError, AttributeError):
            logger.warning("Ignoring invalid saved inference settings")
        # Restore saved BYOK overrides (DashScope + LLM) before sessions start.
        try:
            raw_byok = stored_settings.get("byokConfig.v1") if isinstance(stored_settings, dict) else None
            if isinstance(raw_byok, str) and raw_byok.strip() and not LOCK_MANUAL_CONTROLS:
                parsed_byok = json.loads(raw_byok)
                if isinstance(parsed_byok, dict):
                    self._apply_byok_config(parsed_byok)
        except Exception:
            logger.warning("Ignoring invalid saved BYOK settings")
        self.speak_session = SpeakSession(
            self.broadcast_to_clients,
            osc_mgr=osc_manager,
            gemini_key_resolver=self._speak_gemini_key,
            is_others_sending_osc=self._is_others_sending_osc,
            transcript_recorder=self.transcript_recorder,
            can_send_osc=lambda: self.is_pack_enabled("vrchat"),
            feature_usage=self.feature_usage,
        )
        raw_speak = stored_settings.get("speakSettings.v1") if isinstance(stored_settings, dict) else None
        if isinstance(raw_speak, str) and raw_speak.strip():
            try:
                parsed_speak = json.loads(raw_speak)
                if isinstance(parsed_speak, dict):
                    # Restore saved preferences without auto-opening the mic before startup sync.
                    restored = dict(parsed_speak)
                    restored["enabled"] = False
                    if restored.get("asr_provider") in ("local", "remote"):
                        restored["asr_provider"] = config.LOCAL_INFERENCE_BACKEND
                    saved_local_mode = str(stored_settings.get("localTranslationUiMode") or "").strip().lower()
                    if saved_local_mode in ("fast", "hybrid", "accurate", "off"):
                        restored["local_translation_mode"] = saved_local_mode
                    self.speak_session.config.apply_patch(restored)
            except Exception:
                pass

    def _speak_gemini_key(self):
        from realtime_subtitle.sessions.gemini_client import get_api_key

        # Never pass a relay account token to the provider-key connection.
        key = getattr(self.provider_manager, "runtime_keys", {}).get("gemini")
        if key is None:
            try:
                settings = json.loads(local_store.load().get("providerSettings.v1") or "{}")
                key = (settings.get("keys") or {}).get("gemini")
            except (ValueError, TypeError, AttributeError):
                pass
        return key or get_api_key()

    def _persist_vrchat_speak_enabled(self, enabled: bool) -> None:
        self._saved_vrchat_speak_enabled = bool(enabled)
        try:
            local_store.merge(updates={
                "vrchatSpeakEnabled": "true" if self._saved_vrchat_speak_enabled else "false"
            })
        except Exception:
            logger.warning("Could not persist Speak switch", exc_info=True)

    async def restore_saved_speak_if_needed(self) -> bool:
        """Restore a previously enabled Speak session once after startup auth/config is ready."""
        if not self._speak_startup_restore_pending:
            return False
        self._speak_startup_restore_pending = False
        return await self._restore_speak()

    async def _restore_speak(self) -> bool:
        if LOCK_MANUAL_CONTROLS or self._global_paused:
            return False
        if not self.is_pack_enabled("vrchat"):
            return False
        speak = getattr(self, "speak_session", None)
        if speak is None or speak.config.enabled:
            return False
        if getattr(self, "offline_mode", False) and speak.config.asr_provider != "local":
            return False
        try:
            await self._ensure_listen_audio_source_system_for_vrchat()
            async with self._session_lifecycle_lock():
                if self._global_paused or not self.is_pack_enabled("vrchat") or speak.config.enabled:
                    return False
                if getattr(self, "offline_mode", False) and speak.config.asr_provider != "local":
                    return False
                if speak.get_status_payload()["paused"]:
                    await speak.set_paused(False)
                await speak.toggle(True)
                return bool(speak.config.enabled)
        except Exception as err:
            logger.warning("Could not restore Speak state: %s", err)
            return False

    def effective_listen_enabled(self) -> bool:
        """Whether the Listen/unified recognition stream should be active.

        When the VRChat feature pack is off, there is only a single unified
        audio stream which is always enabled without mutating the saved
        VRChat-mode ``self.listen_enabled`` preference.
        """
        if not self.is_pack_enabled("vrchat"):
            return True
        return bool(self.listen_enabled)

    def _recognition_paused(self):
        return self._global_paused or (
            self.effective_listen_enabled() and bool(getattr(self.session, "is_paused", False))
            and not (self.speak_session and self.speak_session.config.enabled)
        )

    def set_window_on_top_callback(self, callback):
        self.window_on_top_callback = callback

    def set_window_theme_callback(self, callback):
        self.window_theme_callback = callback

    def _is_others_sending_osc(self) -> bool:
        """True when Listen is actively sending others' subtitles to VRChat chatbox."""
        if not self.is_pack_enabled("vrchat"):
            return False
        if not self.listen_enabled or self._global_paused:
            return False
        if self.session is None or bool(getattr(self.session, "is_paused", False)):
            return False
        getter = getattr(self.session, "get_osc_translation_enabled", None)
        if callable(getter):
            return bool(getter())
        return bool(getattr(self.session, "osc_translation_enabled", False))

    async def _sync_ipc_osc_state(self) -> None:
        """Broadcast the effective Listen OSC state to connected IPC peers."""
        if self.ipc_server is not None and hasattr(self.ipc_server, "broadcast_osc_state"):
            try:
                await self.ipc_server.broadcast_osc_state()
            except Exception as exc:
                logger.warning("[IPC] Failed to broadcast OSC state: %s", exc)

    def _coerce_listen_audio_source_system_for_vrchat(self) -> bool:
        """In VRChat split mode, Speak owns the microphone; keep Listen on system audio.

        Updates both the live session settings and persisted audio preferences
        (when ``remember`` is enabled) so legacy or non-VRChat ``mix``/``microphone``
        selections do not linger across launches or feature-pack toggles.
        """
        session = self.session
        if session is None:
            return False
        current_source = None
        if hasattr(session, "get_audio_source"):
            try:
                current_source = session.get_audio_source()
            except Exception:
                current_source = None

        changed = False
        if (
            hasattr(session, "get_audio_capture_settings")
            and hasattr(session, "set_audio_capture_settings")
        ):
            try:
                current_settings = session.get_audio_capture_settings()
            except Exception:
                current_settings = None
            if isinstance(current_settings, dict):
                needs_coerce = (
                    current_settings.get("microphone_enabled") is True
                    or current_settings.get("desktop_enabled") is False
                    or current_source in ("microphone", "mix")
                )
                if not needs_coerce:
                    return False
                updated = dict(current_settings)
                updated["desktop_enabled"] = True
                updated["microphone_enabled"] = False
                ok, _msg = session.set_audio_capture_settings(
                    updated,
                    persist=bool(updated.get("remember")),
                    validate_window=False,
                )
                changed = bool(ok)
                if (
                    hasattr(session, "get_audio_source")
                    and hasattr(session, "set_audio_source")
                    and session.get_audio_source() in ("microphone", "mix")
                ):
                    ok_src, _msg_src = session.set_audio_source("system")
                    changed = changed or bool(ok_src)
            elif current_source in ("microphone", "mix") and hasattr(session, "set_audio_source"):
                ok, _msg = session.set_audio_source("system")
                changed = bool(ok)
        elif current_source in ("microphone", "mix") and hasattr(session, "set_audio_source"):
            ok, _msg = session.set_audio_source("system")
            changed = bool(ok)

        if changed and self.provider_manager is not None:
            if hasattr(self.provider_manager, "_capture_audio_preferences"):
                self.provider_manager._capture_audio_preferences(session)
            else:
                self.provider_manager.audio_source = "system"
        return changed

    async def _ensure_listen_audio_source_system_for_vrchat(self) -> None:
        """In VRChat split mode, Speak owns the microphone; keep Listen on system audio."""
        if self._coerce_listen_audio_source_system_for_vrchat():
            await self.broadcast_to_clients({"type": "audio_source_changed"})

    def set_open_settings_callback(self, callback):
        self.open_settings_callback = callback

    def set_shutdown_callback(self, callback):
        self.shutdown_callback = callback

    def set_transcript_dialog_callbacks(
        self,
        *,
        save_callback=None,
        folder_callback=None,
        open_folder_callback=None,
    ):
        self.transcript_save_dialog_callback = save_callback
        self.transcript_folder_dialog_callback = folder_callback
        if open_folder_callback is not None:
            self.transcript_open_folder_callback = open_folder_callback

    def transcript_dialogs_available(self) -> bool:
        return callable(getattr(self, "transcript_save_dialog_callback", None))

    def set_clipboard_callback(self, callback):
        self.clipboard_callback = callback

    def desktop_window_available(self) -> bool:
        return bool(
            self.transcript_dialogs_available()
            or callable(getattr(self, "clipboard_callback", None))
        )

    def has_obs_client(self) -> bool:
        return len(getattr(self, "obs_ws_clients", ()) or ()) > 0

    def obs_client_count(self) -> int:
        return len(getattr(self, "obs_ws_clients", ()) or ())

    def _active_stream_features(self) -> list[str]:
        active: list[str] = []
        if self.has_obs_client():
            active.append("obs")
        overlay_manager = getattr(self, "overlay_manager", None)
        if overlay_manager is not None and bool(getattr(overlay_manager, "is_visible", False)):
            if (
                (callable(getattr(overlay_manager, "is_open", None)) and overlay_manager.is_open())
                or getattr(self, "overlay_ws", None) is not None
            ):
                active.append("desktop_overlay")
        vr_manager = getattr(self, "vr_overlay_manager", None)
        if vr_manager is not None and bool(getattr(vr_manager, "is_visible", False)):
            if callable(getattr(vr_manager, "is_open", None)) and vr_manager.is_open():
                active.append("vr_overlay")
            elif bool(getattr(vr_manager, "connected", False)):
                active.append("vr_overlay")
        return active

    def _on_transcript_status_changed(self, status: dict) -> None:
        """Thread-safe bridge from synchronous TranscriptRecorder updates to WebSocket broadcast."""
        loop = self._event_loop
        if loop is None or loop.is_closed():
            return
        frame = {"type": "transcript_status", **status}
        try:
            loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self.broadcast_to_clients(frame))
            )
        except RuntimeError:
            pass
        
    async def _start_ipc_status_polling(self, app):
        self._ipc_polling_task = asyncio.create_task(self._poll_ipc_status())
        
    async def _stop_ipc_status_polling(self, app):
        if self._ipc_polling_task:
            self._ipc_polling_task.cancel()
            try:
                await self._ipc_polling_task
            except asyncio.CancelledError:
                pass

    async def _start_osc_sensitive_filter_notifications(self, app):
        self._event_loop = asyncio.get_running_loop()
        osc_manager.set_sensitive_filter_notice_callback(
            self._osc_sensitive_filter_notice_callback
        )

    async def _stop_osc_sensitive_filter_notifications(self, app):
        osc_manager.clear_sensitive_filter_notice_callback(
            self._osc_sensitive_filter_notice_callback
        )
        self._event_loop = None

    def _on_osc_sensitive_filter_triggered(self):
        """Thread-safe bridge from the synchronous OSC sender to aiohttp."""
        self._osc_sensitive_filter_notice_triggered = True
        loop = self._event_loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(
            lambda: asyncio.create_task(self._deliver_osc_sensitive_filter_notice())
        )

    async def _deliver_osc_sensitive_filter_notice(self):
        if (
            not self._osc_sensitive_filter_notice_triggered
            or self._osc_sensitive_filter_notice_delivered
        ):
            return False
        obs_clients = getattr(self, "obs_ws_clients", ()) or ()
        regular_clients = [
            client for client in self.websocket_clients
            if client is not self.overlay_ws
            and client is not self.vr_overlay_ws
            and client not in obs_clients
        ]
        if not regular_clients:
            return False

        # Reserve delivery before awaiting so a simultaneous connection/trigger
        # cannot enqueue the startup-only notice twice.
        self._osc_sensitive_filter_notice_delivered = True
        message = json.dumps({"type": "osc_sensitive_filter_triggered"})
        results = await asyncio.gather(
            *[client.send_str(message) for client in regular_clients],
            return_exceptions=True,
        )
        delivered = any(not isinstance(result, BaseException) for result in results)
        if not delivered:
            self._osc_sensitive_filter_notice_delivered = False
        return delivered
                
    async def _poll_ipc_status(self):
        last_status = None
        while True:
            try:
                connected = False
                if self.ipc_server is not None:
                    connected = len(self.ipc_server._clients) > 0
                
                if last_status != connected:
                    last_status = connected
                    await self.broadcast_to_clients({
                        "type": "ipc_status",
                        "connected": connected
                    })
            except Exception as e:
                self.logger.error(f"Error polling IPC status: {e}")
            try:
                await self._check_vr_overlay_process()
            except Exception as e:
                self.logger.error(f"Error checking VR overlay process: {e}")
            await asyncio.sleep(2)

    VR_OVERLAY_RESPAWN_INTERVAL = 5.0

    async def _check_vr_overlay_process(self):
        """VR 字幕开着但子进程没了（SteamVR 退出时把它杀掉、或 SteamVR 崩溃连带）：
        重新拉起，让它继续静默等待 SteamVR 下次启动。"""
        manager = self.vr_overlay_manager
        if manager is None or not manager.is_visible or manager.is_open():
            return False
        now = time.monotonic()
        last = getattr(self, "_vr_overlay_last_respawn", None)
        if last is not None and now - last < self.VR_OVERLAY_RESPAWN_INTERVAL:
            return False
        self._vr_overlay_last_respawn = now
        manager.connected = False
        manager.open(hidden=True)
        await self.broadcast_to_clients(self._vr_overlay_state_frame())
        return True

    async def ipc_status_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        connected = False
        if self.ipc_server is not None:
            connected = len(self.ipc_server._clients) > 0
        return web.json_response({"connected": connected})

    async def api_key_status_handler(self, request):
        """返回API Key状态"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        status = "ok" if self.api_key_error_message is None else "error"
        return web.json_response({"status": status, "message": self.api_key_error_message})
    
    async def broadcast_to_clients(self, data: dict):
        """向所有连接的客户端广播数据"""
        if data.get("type") == "server_notice":
            try:
                notice_id = self._remember_timed_notice(data.get("notice"))
            except OSError:
                config._queue_relay_notices([data.get("notice")])
                logger.warning("Failed to retain server reminder; will retry", exc_info=True)
                notice_id = None
            data = {**data, "notice_id": notice_id}
        if self._frontend_frame_log:
            try:
                self._frontend_frame_log.write(json.dumps(data, ensure_ascii=False) + "\n")
                self._frontend_frame_log.flush()
            except Exception:
                try:
                    self._frontend_frame_log.close()
                except Exception:
                    pass
                self._frontend_frame_log = None
        if self.websocket_clients:
            # 创建消息
            message = json.dumps(data)
            # 向所有客户端发送
            await asyncio.gather(
                *[client.send_str(message) for client in self.websocket_clients],
                return_exceptions=True
            )
    
    async def websocket_handler(self, request):
        """WebSocket处理函数"""
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        
        # 识别是否是悬浮窗 / OBS 客户端
        client_type = request.query.get("client")
        obs_clients = getattr(self, "obs_ws_clients", None)
        if obs_clients is None:
            obs_clients = set()
            self.obs_ws_clients = obs_clients
        if client_type == "overlay":
            self.overlay_ws = ws
            print("Overlay window client connected via WebSocket.")
        elif client_type == "speak_overlay":
            self.speak_overlay_ws = ws
            print("Speak overlay window client connected via WebSocket.")
        elif client_type == "vr_overlay":
            self.vr_overlay_ws = ws
            print("VR overlay client connected via WebSocket.")
        elif client_type == "speak_vr_overlay":
            self.speak_vr_overlay_ws = ws
            print("Speak VR overlay client connected via WebSocket.")
        elif client_type == "obs":
            obs_clients.add(ws)
            print("OBS browser source client connected via WebSocket.")
            self.feature_usage.report_feature_used("obs")

        # 添加到客户端列表
        if self._event_loop is None:
            self._event_loop = asyncio.get_running_loop()
        self.websocket_clients.add(ws)
        print(f"Client connected. Total clients: {len(self.websocket_clients)}")

        if client_type not in ("overlay", "speak_overlay", "vr_overlay", "speak_vr_overlay", "obs"):
            await self._deliver_osc_sensitive_filter_notice()
        
        try:
            connected = False
            if self.ipc_server is not None:
                connected = len(self.ipc_server._clients) > 0
            await ws.send_str(json.dumps({"type": "ipc_status", "connected": connected}))
            
            # 发送当前悬浮窗显隐状态给新连入的客户端
            is_visible = False
            if self.overlay_manager is not None:
                is_visible = getattr(self.overlay_manager, "is_visible", False)
            await ws.send_str(json.dumps({"type": "overlay_visibility", "visible": is_visible}))
            speak_overlay_visible = bool(
                self.speak_overlay_manager is not None
                and getattr(self.speak_overlay_manager, "is_visible", False)
            )
            await ws.send_str(json.dumps({"type": "speak_overlay_visibility", "visible": speak_overlay_visible}))
            if self.vr_overlay_manager is not None:
                await ws.send_str(json.dumps(self._vr_overlay_state_frame()))
                await ws.send_str(json.dumps(self._vr_overlay_config_frame()))
            if self.speak_vr_overlay_manager is not None:
                await ws.send_str(json.dumps(self._speak_vr_overlay_state_frame()))
                await ws.send_str(json.dumps(self._speak_vr_overlay_config_frame()))
            if getattr(self, "speak_session", None) is not None:
                await ws.send_str(json.dumps({
                    "type": "speak_config",
                    "config": self.speak_session.config.to_dict(),
                }))
                await ws.send_str(json.dumps(self.speak_session.get_status_payload()))
                for recent_frame in list(self.speak_session._recent_utterances)[-5:]:
                    await ws.send_str(json.dumps(recent_frame))

            # 发送当前识别暂停状态给新连入的客户端
            paused_now = self._recognition_paused()
            pause_frame = {
                "type": "recognition_paused",
                "paused": paused_now,
                "listen_enabled": self.listen_enabled,
                "speak_enabled": self.speak_session.config.enabled,
            }
            if paused_now and self._usage_limit_pause_kind:
                pause_frame["reason"] = "usage_limit"
                pause_frame["limit_kind"] = self._usage_limit_pause_kind
            await ws.send_str(json.dumps(pause_frame))

            await ws.send_str(json.dumps({
                "type": "subtitle_font_preference",
                "use_bundled_cjk_fonts": bool(self.use_bundled_cjk_fonts and self.check_custom_font_exists()),
            }))
            await ws.send_str(json.dumps({
                "type": "ui_language",
                "language": self.ui_language,
            }))
            await ws.send_str(json.dumps({
                "type": "feature_packs",
                "packs": self.get_feature_packs_state(),
            }))
            if client_type == "obs":
                await ws.send_str(json.dumps(self._obs_build_frame()))
            await ws.send_str(json.dumps(self._obs_settings_frame()))
            await ws.send_str(json.dumps({
                "type": "learning_languages",
                "languages": self.get_learning_languages_state(),
                "initialized": bool(getattr(self, "_learning_languages_initialized", False)),
            }))
            await ws.send_str(json.dumps({
                "type": "transcript_status",
                **self.transcript_recorder.get_status(),
            }))
            await ws.send_str(json.dumps({
                "type": "ticket_notifications_ready",
                "connected": self._ticket_notifications_connected,
            }))

            manager = self.provider_manager
            if manager is not None:
                if getattr(self.session, "_relay_session_active", False):
                    if manager.mode == "relay":
                        connected_frame = {"type": "session_connected"}
                        active_sid = getattr(self.session, "_active_relay_session_id", None)
                        if active_sid:
                            connected_frame["session_id"] = active_sid
                        connected_frame["provider"] = config.TRANSLATION_PROVIDER
                        billing_factor = getattr(self.session, "_active_relay_billing_factor", None)
                        if isinstance(billing_factor, (int, float)):
                            connected_frame["billing_factor"] = float(billing_factor)
                        await ws.send_str(json.dumps(connected_frame))
                else:
                    last_disconnect = getattr(self.session, "last_disconnect_payload", None)
                    if last_disconnect is not None:
                        await ws.send_str(json.dumps(last_disconnect))
        except Exception as e:
            self.logger.error(f"Failed to send initial IPC status to client: {e}")

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        frame = json.loads(msg.data)
                    except Exception:
                        frame = None
                    if isinstance(frame, dict) and frame.get("type") == "feature_used":
                        feature = str(frame.get("feature") or "").strip().lower()
                        if feature in READING_LANG_TO_FEATURE.values():
                            self.feature_usage.report_feature_used(feature)
                elif msg.type == WSMsgType.ERROR:
                    print(f'WebSocket connection closed with exception {ws.exception()}')
        except Exception as e:
            print(f"WebSocket error: {e}")
        finally:
            if client_type == "overlay":
                if getattr(self, "overlay_ws", None) == ws:
                    self.overlay_ws = None
                    print("Overlay window client disconnected.")
            elif client_type == "speak_overlay":
                if getattr(self, "speak_overlay_ws", None) == ws:
                    self.speak_overlay_ws = None
                    print("Speak overlay window client disconnected.")
            elif client_type == "vr_overlay":
                if getattr(self, "vr_overlay_ws", None) == ws:
                    self.vr_overlay_ws = None
                    print("VR overlay client disconnected.")
            elif client_type == "speak_vr_overlay":
                if getattr(self, "speak_vr_overlay_ws", None) == ws:
                    self.speak_vr_overlay_ws = None
                    print("Speak VR overlay client disconnected.")
            elif client_type == "obs":
                obs_clients.discard(ws)
                print("OBS browser source client disconnected.")
            # 从客户端列表移除
            self.websocket_clients.discard(ws)
            print(f"Client disconnected. Total clients: {len(self.websocket_clients)}")
        
        return ws
    
    async def health_handler(self, request):
        """健康检查端点 - 用于浏览器定期检测服务器是否存活"""
        return web.json_response({"status": "ok"})

    def _remember_timed_notice(self, notice):
        if not isinstance(notice, dict) or notice.get("id") not in config.RELAY_NOTICES_SUPPORTED:
            return None
        return timed_notifications.remember_server_notice(notice)

    async def timed_notifications_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"message": "localhost only"}, status=403)
        try:
            # A relay connection can have returned its notices before the UI
            # opens or before the recognition-session broadcast occurs.
            pending = config.take_relay_notices()
            for index, notice in enumerate(pending):
                try:
                    self._remember_timed_notice(notice)
                except OSError:
                    config._queue_relay_notices(pending[index:])
                    raise
            if request.method == "POST":
                payload = await request.json()
                if not isinstance(payload, dict):
                    raise ValueError("Invalid payload")
                if payload.get("disable_star") is True:
                    timed_notifications.disable_star()
                    return web.json_response({"ok": True})
                kind = payload.get("kind")
                notice_id = payload.get("notice_id")
                result = timed_notifications.claim(kind, notice_id=notice_id)
                return web.json_response(result)
            state = timed_notifications.snapshot()
            return web.json_response(state)
        except (ValueError, TypeError):
            return web.json_response({"message": "Invalid timed notification request"}, status=400)
        except OSError:
            logger.warning("Failed to persist timed notification state", exc_info=True)
            return web.json_response({"message": "Notification storage unavailable"}, status=503)

    async def local_store_get_handler(self, request):
        """返回跨实例共享的浏览器设置（localStorage 镜像）。

        每个实例都连自己的后端，但后端读写的是同一个共享文件，因此第二个
        实例（不同端口/origin）也能拿到第一个实例保存的设置与登录信息。
        """
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        try:
            return web.json_response({"store": local_store.load()})
        except Exception as e:
            logger.warning(f"Failed to read local store: {e}")
            return web.json_response({"status": "error", "message": str(e)}, status=500)

    async def local_store_post_handler(self, request):
        """写入共享设置：{set:{k:v}, remove:[k], clear:bool}。"""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid payload"}, status=400)

        try:
            if payload.get("clear"):
                store = local_store.clear()
                return web.json_response({"status": "ok", "store": store})

            updates = payload.get("set")
            removals = payload.get("remove")
            if updates is not None and not isinstance(updates, dict):
                return web.json_response({"status": "error", "message": "'set' must be an object"}, status=400)
            if removals is not None and not isinstance(removals, list):
                return web.json_response({"status": "error", "message": "'remove' must be an array"}, status=400)
            changed_announcement_reads = []
            if updates:
                tracked = [
                    str(k) for k in updates.keys()
                    if isinstance(k, str) and k.startswith("announcementReads:v1:")
                ]
                if tracked:
                    before = local_store.load()
                    for k in tracked:
                        next_val = "" if updates[k] is None else str(updates[k])
                        if before.get(k) != next_val:
                            changed_announcement_reads.append((k, next_val))
            store = local_store.merge(updates=updates, removals=removals)
            for k, next_val in changed_announcement_reads:
                await self.broadcast_to_clients({
                    "type": "announcement_reads_updated",
                    "key": k,
                    "value": next_val,
                })
            return web.json_response({"status": "ok", "store": store})
        except Exception as e:
            logger.warning(f"Failed to update local store: {e}")
            return web.json_response({"status": "error", "message": str(e)}, status=500)

    def _supports_segment_mode(self) -> bool:
        return hasattr(self.session, "get_segment_mode")

    @staticmethod
    def _selected_asr_status(models: dict) -> dict:
        selected = models.get("asr_selected")
        if isinstance(selected, dict):
            return selected
        asr = models.get("asr") or {}
        if isinstance(asr, dict):
            if "qwen3-asr" in asr and isinstance(asr["qwen3-asr"], dict):
                return asr["qwen3-asr"]
            for value in asr.values():
                if isinstance(value, dict):
                    return value
        return {}

    @staticmethod
    def _selected_translation_status(models: dict) -> dict:
        selected = models.get("translation_selected")
        if isinstance(selected, dict):
            return selected
        translation = models.get("translation") or {}
        if isinstance(translation, dict):
            if "hymt2" in translation and isinstance(translation["hymt2"], dict):
                return translation["hymt2"]
            for value in translation.values():
                if isinstance(value, dict):
                    return value
        return {}

    async def ui_config_handler(self, request):
        """前端 UI 配置下发"""
        # Read provider-dependent values dynamically so runtime hot-switches are
        # reflected immediately.
        provider = config.TRANSLATION_PROVIDER
        manager = self.provider_manager
        capabilities = get_capabilities(provider)
        # In hosted mode the LLM tuning (availability, context window, timeout) is
        # delivered by the server; refresh it so the fields below reflect it.
        if config.RELAY_MODE:
            await self._refresh_hosted_llm_config()
        speak_state = await self._speak_full_state_async()
        payload = {
            "offline_mode": bool(getattr(self, "offline_mode", False)),
            "recognition_paused": self._recognition_paused(),
            "listen_enabled": bool(self.listen_enabled),
            "speak_enabled": bool(getattr(self, "speak_session", None) and self.speak_session.config.enabled),
            "global_paused": bool(self._global_paused),
            "provider": provider,
            "providers": ["soniox", "gemini", "local"],
            "capabilities": capabilities,
            "languages": get_language_codes_ordered(provider),
            "provider_languages": {
                name: get_language_codes_ordered(name) for name in config.PROVIDER_CAPABILITIES
            },
            "soniox_diarization_available": config._compute_enable_speaker_diarization("soniox"),
            "lock_manual_controls": bool(LOCK_MANUAL_CONTROLS),
            "enable_chroma_theme": bool(ENABLE_CHROMA_THEME),
            "translation_target_lang": self.session.get_translation_target_lang(),
            "llm_refine_available": bool(is_llm_refine_available()),
            "llm_refine_mode": self.session.get_llm_refine_mode(),
            "llm_refine_default_mode": str(LLM_REFINE_DEFAULT_MODE or "off"),
            # How refine edits are visualized on the frontend:
            # off | additions | additions_deletions | two_lines
            "llm_refine_diff_mode": str(LLM_REFINE_DIFF_MODE or "off"),
            "llm_refine_context_min_count": int(config.llm_context_bounds()[0]),
            "llm_refine_context_max_count": int(config.llm_context_bounds()[1]),
            # Unified 翻译模式: 快速(fast) / 准确(accurate) / 混合(hybrid). 混合 shows
            # the STT draft immediately and refines it in place.
            "translation_ui_mode": (self.session.get_translation_mode() if hasattr(self.session, "get_translation_mode") else "fast"),
            # Server-delivered STT billing factor for soniox 准确 mode (built-in
            # translation off); the client mirrors it in its live cost estimate.
            "soniox_no_translation_factor": float(config.HOSTED_SONIOX_NO_TRANSLATION_FACTOR),
            "speaker_diarization_enabled": bool(config.ENABLE_SPEAKER_DIARIZATION),
            "hide_speaker_labels": bool(config.HIDE_SPEAKER_LABELS),
            "interrupt_repair_supported": bool(
                provider == "soniox" and config.ENABLE_SPEAKER_DIARIZATION
            ),
            "interrupt_repair_enabled": bool(config.SONIOX_INTERRUPT_REPAIR_ENABLED),
            "sleep_on_silence_enabled": config.get_sleep_on_silence_enabled(provider),
            "sleep_idle_seconds": int(round(config.get_sleep_idle_seconds())),
            "soniox_max_session_seconds": int(config.SONIOX_MAX_SESSION_SECONDS),
            "soniox_max_same_lang_seconds": int(config.SONIOX_MAX_SAME_LANG_SECONDS),
            "osc_sensitive_filter_enabled": osc_manager.get_sensitive_filter_enabled(),
            "osc_sensitive_filter_notice_disabled": (
                not osc_manager.get_sensitive_filter_notice_enabled()
            ),
            "vrchat_other_settings": self.get_vrchat_other_settings(),
            "soniox_region": config.SONIOX_REGION,
            "soniox_custom_url": bool(config.SONIOX_CUSTOM_URL),
            "provider_models": self._provider_models_payload(),
            # Subtitle-server relay (hosted mode) availability. The server URL is
            # read only from .env and is never editable in the UI. Always expose
            # the official main URL to the UI/login/browser even when backend
            # traffic is routed through a relay mirror.
            "relay_available": bool(config.RELAY_AVAILABLE),
            "server_url": config.SUBTITLE_SERVER_URL,
            "server_official_url": config.SUBTITLE_SERVER_URL,
            "credits_purchase_url": "",
            "first_redeem_bonus_credits": 0,
            "client_version": config.CLIENT_VERSION,
            "client_latest_version": "",
            "client_minimum_version": "",
            "client_update_url": "",
            "client_update_notes": "",
            "client_update_notes_i18n": None,
            "custom_font_available": self.check_custom_font_exists(),
            "transcript_desktop_available": bool(
                self._is_loopback_request(request) and self.transcript_dialogs_available()
            ),
            "transcript_status": (
                self.transcript_recorder.get_status()
                if getattr(self, "transcript_recorder", None) is not None
                else {"has_entries": False, "entry_count": 0, "pack_enabled": False}
            ),
            "transcript_settings": (
                self.transcript_recorder.get_settings()
                if getattr(self, "transcript_recorder", None) is not None
                else {"auto_save": False, "format": "srt", "directory": ""}
            ),
            "obs_desktop_available": bool(
                self._is_loopback_request(request) and self.desktop_window_available()
            ),
            "obs_settings": self.get_obs_settings(),
            "obs_url": self._obs_url_for_request(request),
            "is_remote_client": not self._is_loopback_request(request),
            "system_hour12": (
                config.system_prefers_12_hour_clock()
                if self._is_loopback_request(request)
                else None
            ),
            "settings_window_available": bool(
                self._is_loopback_request(request) and callable(getattr(self, "open_settings_callback", None))
            ),
            "settings_popup_mode": (
                str(getattr(self, "settings_popup_mode", "subprocess"))
                if self._is_loopback_request(request)
                else "none"
            ),
            "window_on_top": bool(getattr(self, "window_on_top_state", True)),
            "feature_packs": self.get_feature_packs_state(),
            "speak": speak_state,
        }

        if getattr(self, "offline_mode", False):
            from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
            models = await asyncio.to_thread(get_all_local_models_status)
            payload["offline_models"] = {
                "asr": bool(self._selected_asr_status(models).get("ready")),
                "translation": bool(self._selected_translation_status(models).get("ready")),
            }
            payload["llm_refine_available"] = False

        if config.RELAY_AVAILABLE and not getattr(self, "offline_mode", False):
            status, public_settings = await self._get_public_settings()
            payload["hosted_reachable"] = status == 200
            if status != 200:
                from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
                models = await asyncio.to_thread(get_all_local_models_status)
                payload["offline_models"] = {
                    "asr": bool(self._selected_asr_status(models).get("ready")),
                    "translation": bool(self._selected_translation_status(models).get("ready")),
                }
            if status == 200 and isinstance(public_settings, dict):
                payload["credits_purchase_url"] = str(
                    public_settings.get("credits_purchase_url") or ""
                ).strip()
                try:
                    payload["first_redeem_bonus_credits"] = max(
                        0, float(public_settings.get("first_redeem_bonus_credits") or 0)
                    )
                except (TypeError, ValueError):
                    payload["first_redeem_bonus_credits"] = 0
                payload["client_latest_version"] = str(
                    public_settings.get("client_latest_version") or ""
                ).strip()
                payload["client_minimum_version"] = str(
                    public_settings.get("client_minimum_version") or ""
                ).strip()
                payload["client_update_url"] = str(
                    public_settings.get("client_update_url")
                    or public_settings.get("client_download_url")
                    or ""
                ).strip()
                payload["client_update_notes_i18n"] = public_settings.get("client_update_notes_i18n")
                payload["client_update_notes"] = str(
                    public_settings.get("client_update_notes") or ""
                ).strip()

        if manager is not None:
            payload.update({
                "boot_id": manager.boot_id,
                "setup_required": bool(manager.setup_required),
                "key_source": manager.key_source(),
                "env_key_present": {
                    "soniox": manager.env_key_present("soniox"),
                    "gemini": manager.env_key_present("gemini"),
                    "local": True,
                },
                "mode": manager.mode,
                "logged_in": bool(manager.relay_token),
                "translation_mode": manager.translation_mode,
                "target_lang_1": manager.target_lang_1,
                "target_lang_2": manager.target_lang_2,
            })
        else:
            payload.update({
                "boot_id": "",
                "setup_required": False,
                "key_source": "env",
                "env_key_present": {"soniox": False, "gemini": False, "local": True},
                "mode": "direct",
                "logged_in": False,
                "translation_mode": str(getattr(self.session, "translation", None) or TRANSLATION_MODE),
                "target_lang_1": self.session.get_target_langs()[0],
                "target_lang_2": self.session.get_target_langs()[1],
            })

        # Segment mode is a Soniox-only capability.
        if self._supports_segment_mode():
            payload["segment_mode"] = self.session.get_segment_mode()
        return web.json_response(payload)

    # 未知来源值只告警一次，避免每次请求刷屏。
    _warned_unknown_remotes: set = set()

    def _session_lifecycle_lock(self) -> asyncio.Lock:
        """The one lock serializing session stop/start across /restart,
        pause/resume and the provider manager's hot-switch."""
        manager = self.provider_manager
        lock = getattr(manager, "lifecycle_lock", None) if manager is not None else None
        return lock if isinstance(lock, asyncio.Lock) else self._fallback_lifecycle_lock

    @staticmethod
    def _is_loopback_request(request) -> bool:
        """Whether the request originates from localhost (loopback)."""
        remote = str(getattr(request, "remote", "") or "")
        if remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"):
            return True
        # aiohttp may report None for in-process/test transports.
        if remote in ("", "None"):
            cls = WebServer
            if remote not in cls._warned_unknown_remotes:
                cls._warned_unknown_remotes.add(remote)
                print(f"⚠️  Request with unknown remote address treated as loopback ({remote!r})")
            return True
        return False

    async def setup_handler(self, request):
        """配置/切换 provider + API key（前端设置面板），在进程内热切换。"""
        manager = self.provider_manager
        if manager is None:
            return web.json_response({"status": "error", "message": "Setup unavailable"}, status=503)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Configuration is locked by server config"},
                status=403,
            )
        if not self._is_loopback_request(request):
            return web.json_response(
                {"status": "error", "message": "Setup is only allowed from localhost"},
                status=403,
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid payload"}, status=400)

        provider = str(payload.get("provider") or "").strip().lower()
        if provider not in ("soniox", "gemini", "local"):
            return web.json_response({"status": "error", "message": "Invalid provider"}, status=400)

        offline = getattr(self, "offline_mode", False) or payload.get("offline_mode") is True
        if offline:
            if provider != "local":
                return web.json_response({"status": "error", "message": "Offline mode requires local recognition"}, status=409)
            if not getattr(self, "offline_mode", False):
                from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
                models = await asyncio.to_thread(get_all_local_models_status)
                if not self._selected_asr_status(models).get("ready"):
                    return web.json_response({"status": "error", "message": "Local ASR model unavailable"}, status=400)
                manager.ui_translation_mode = (
                    "fast" if self._selected_translation_status(models).get("ready") else "off"
                )
                if manager.translation_mode == "none":
                    manager.translation_mode = "one_way"
            if payload.get("local_config") is not None and not isinstance(payload["local_config"], dict):
                return web.json_response({"status": "error", "message": "Invalid local_config"}, status=400)
            payload["mode"] = "direct"
            payload["local_config"] = {**(payload.get("local_config") or {}), "backend": "local"}
            # Enter offline mode without starting, and preserve a paused local
            # session when saving settings. Only the main Start button resumes it.
            payload["start_paused"] = (
                not getattr(self, "offline_mode", False)
                or bool(getattr(getattr(self, "session", None), "is_paused", True))
            )

        if provider == "local":
            local_config = payload.get("local_config")
            if local_config is not None and not isinstance(local_config, dict):
                return web.json_response(
                    {"status": "error", "message": "Invalid local_config"}, status=400
                )
            local_config = local_config or {}
            try:
                WebServer._apply_local_config(local_config)
            except (ValueError, TypeError) as error:
                return web.json_response({"status": "error", "message": str(error)}, status=400)

        if "sleep_on_silence" in payload:
            if not isinstance(payload.get("sleep_on_silence"), bool):
                return web.json_response(
                    {"status": "error", "message": "Invalid sleep_on_silence value"},
                    status=400,
                )
            config.set_sleep_on_silence_enabled(payload["sleep_on_silence"])

        # Connection mode: "direct" (own provider key) or "relay" (hosted).
        mode = str(payload.get("mode") or "").strip().lower()
        if mode not in ("direct", "relay"):
            mode = "direct"
        if provider == "local" and not config.RELAY_AVAILABLE:
            mode = "direct"

        # Soniox regional endpoint (us | eu | jp); ignored for other providers.
        soniox_region = str(payload.get("soniox_region") or "").strip().lower() or None
        if soniox_region is not None and soniox_region not in config.SONIOX_REGION_URLS:
            soniox_region = None

        # Recognition model of the chosen provider; omitted keeps the current one.
        model = str(payload.get("model") or "").strip() or None

        apply_extra_kwargs = {}
        if payload.get("target_lang") is not None:
            requested_target_lang = config.canonicalize_language_code(payload.get("target_lang"))
            if not config.is_supported_language_code(requested_target_lang):
                return web.json_response(
                    {"status": "error", "message": f"Unsupported translation target language: {payload.get('target_lang')}"},
                    status=400,
                )
            apply_extra_kwargs["target_lang"] = requested_target_lang
        if payload.get("ui_translation_mode") is not None:
            requested_ui_mode = str(payload.get("ui_translation_mode") or "").strip().lower()
            if requested_ui_mode not in ("off", "fast", "accurate", "hybrid"):
                return web.json_response(
                    {"status": "error", "message": "Invalid translation mode"},
                    status=400,
                )
            apply_extra_kwargs["ui_translation_mode"] = requested_ui_mode

        if mode == "relay":
            if not config.RELAY_AVAILABLE:
                return web.json_response(
                    {"status": "error", "message": "Subtitle server not configured"}, status=400
                )
            # Validation can finish after a logout or a different login.
            epoch = getattr(manager, "relay_epoch", None)
            # The relay token (ss_ account key) may come from the request or from
            # a prior login already held in memory.
            token = str(payload.get("token") or payload.get("api_key") or "").strip()
            if not token:
                token = manager.relay_token
            if token:
                ok, error, _account, auth_failed = await self._validate_relay_token(token)
                if not ok and auth_failed:
                    # The server actively rejected the token: the user must
                    # sign in again.
                    return web.json_response(
                        {"status": "error", "message": error or "Token validation failed",
                         "setup_required": True, "boot_id": manager.boot_id},
                        status=400,
                    )
                if not ok and payload.get("startup") is True:
                    from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
                    models = await asyncio.to_thread(get_all_local_models_status)
                    return web.json_response(
                        {"status": "error", "message": error or "Hosted server unavailable", "hosted_unreachable": True,
                         "offline_models": {"asr": bool(self._selected_asr_status(models).get("ready")),
                                            "translation": bool(self._selected_translation_status(models).get("ready"))}},
                        status=503,
                    )
                # On a transient validation failure (server unreachable / 5xx)
                # we keep the saved token and proceed, so a brief server outage
                # at startup doesn't log the user out.
            result = await manager.apply_provider(
                provider, mode="relay", relay_token=token, expected_relay_epoch=epoch, soniox_region=soniox_region,
                model=model,
                start_paused=payload.get("start_paused") is True,
                **apply_extra_kwargs,
            )
            if result.get("busy"):
                return web.json_response(
                    {"status": "error", "message": result.get("error") or "Previous recognition session is still shutting down; please retry.",
                     "boot_id": manager.boot_id},
                    status=503,
                )
            if token and not result.get("setup_required"):
                await self._refresh_hosted_llm_config()
            if payload.get("startup") is True and not result.get("setup_required"):
                await self.restore_saved_speak_if_needed()
            if not result.get("started") and result.get("error"):
                if provider == "local":
                    return web.json_response(
                        {"status": "error", "message": result.get("error"), "boot_id": manager.boot_id},
                        status=400,
                    )
                if not token:
                    return web.json_response(
                        {"status": "error", "message": result.get("error"),
                         "boot_id": manager.boot_id, "setup_required": True},
                        status=400,
                    )
            return self._setup_response(manager, result)

        # ----- direct mode (user's own provider key) -----
        api_key = payload.get("api_key")
        if api_key is not None:
            api_key = str(api_key).strip()
            if not api_key:
                api_key = None

        # Validate the key (if provided) before activating it.
        if api_key is not None:
            ok, error = await asyncio.to_thread(
                self._validate_provider_key, provider, api_key, soniox_region=soniox_region
            )
            if not ok:
                return web.json_response(
                    {"status": "error", "message": error or "API key validation failed"},
                    status=400,
                )

        result = await manager.apply_provider(
            provider, mode="direct", api_key=api_key, use_env=(api_key is None),
            soniox_region=soniox_region,
            model=model,
            start_paused=payload.get("start_paused") is True,
            **apply_extra_kwargs,
        )
        if result.get("busy"):
            return web.json_response(
                {"status": "error", "message": result.get("error") or "Previous recognition session is still shutting down; please retry.",
                 "boot_id": manager.boot_id},
                status=503,
            )
        if offline and not result.get("error"):
            self.offline_mode = True
            speak = getattr(self, "speak_session", None)
            if speak and speak.config.enabled and speak.config.asr_provider != "local":
                await speak.toggle(False)
        if payload.get("startup") is True and not result.get("setup_required"):
            await self.restore_saved_speak_if_needed()
        if not result.get("started") and result.get("error") and api_key is None:
            # No key provided and env had none either.
            return web.json_response(
                {"status": "error", "message": result.get("error"), "boot_id": manager.boot_id},
                status=400,
            )

        return self._setup_response(manager, result)

    @staticmethod
    def _setup_response(manager, result):
        return web.json_response({
            "status": "ok",
            "boot_id": manager.boot_id,
            "provider": manager.provider,
            "mode": manager.mode,
            "logged_in": bool(manager.relay_token) if manager.mode == "relay" else None,
            "translation_mode": manager.translation_mode,
            "setup_required": bool(manager.setup_required),
            "downgraded_two_way": bool(result.get("downgraded_two_way")),
            "soniox_region": config.SONIOX_REGION,
            "soniox_custom_url": bool(config.SONIOX_CUSTOM_URL),
            "provider_models": WebServer._provider_models_payload(),
        })

    @staticmethod
    def _provider_models_payload():
        """Active and selectable recognition model per provider, for the UI."""
        return {
            provider: {
                "current": config.get_provider_model(provider),
                "default": config.default_provider_model(provider),
                "options": config.provider_model_options(provider),
            }
            for provider in ("soniox", "gemini")
        }

    async def use_env_handler(self, request):
        """从环境变量读取 key（清除内存 override 并热切换）。"""
        manager = self.provider_manager
        if manager is None:
            return web.json_response({"status": "error", "message": "Setup unavailable"}, status=503)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Configuration is locked by server config"},
                status=403,
            )
        if not self._is_loopback_request(request):
            return web.json_response(
                {"status": "error", "message": "Setup is only allowed from localhost"},
                status=403,
            )

        try:
            payload = await request.json()
        except Exception:
            payload = {}

        provider = str((payload or {}).get("provider") or config.TRANSLATION_PROVIDER).strip().lower()
        if provider not in ("soniox", "gemini", "local"):
            return web.json_response({"status": "error", "message": "Invalid provider"}, status=400)

        soniox_region = str((payload or {}).get("soniox_region") or "").strip().lower() or None
        if soniox_region is not None and soniox_region not in config.SONIOX_REGION_URLS:
            soniox_region = None

        result = await manager.apply_provider(provider, use_env=True, soniox_region=soniox_region)
        return web.json_response({
            "status": "ok",
            "boot_id": manager.boot_id,
            "provider": manager.provider,
            "translation_mode": manager.translation_mode,
            "setup_required": bool(manager.setup_required),
            "downgraded_two_way": bool(result.get("downgraded_two_way")),
            "soniox_region": config.SONIOX_REGION,
            "soniox_custom_url": bool(config.SONIOX_CUSTOM_URL),
        })

    @staticmethod
    def _validate_provider_key(
        provider: str, api_key: str, *, soniox_region: str | None = None
    ) -> tuple[bool, str | None]:
        try:
            if provider == "local":
                return True, None
            if provider == "gemini":
                from realtime_subtitle.core.gemini_key_setup import validate_gemini_api_key
                return validate_gemini_api_key(api_key)
            from realtime_subtitle.core.soniox_key_setup import validate_soniox_api_key
            # Validate against the selected regional endpoint when provided.
            websocket_url = config.SONIOX_REGION_URLS.get(soniox_region) if soniox_region else None
            return validate_soniox_api_key(api_key, websocket_url, model=config.SONIOX_MODEL)
        except Exception as error:
            return False, str(error)

    def _is_local_session_running(self) -> bool:
        if config.TRANSLATION_PROVIDER != "local":
            return False
        session = self.session
        return bool(
            session_thread_is_alive(session)
            and not getattr(session, "is_paused", False)
        )

    @staticmethod
    def _apply_local_config(settings):
        return config.set_local_inference_config(**{
            key: settings[key] for key in (
                "backend", "server_url", "remote_timeout_seconds", "asr_device",
                "asr_model", "encoder_device", "translation_device", "translation_model",
                "vad_silence_duration", "incremental_max_update_interval",
            ) if key in settings
        })

    async def local_inference_config_handler(self, request):
        denied = self._check_local_management_access(request)
        if denied is not None:
            return denied
        try:
            settings = await request.json()
            if not isinstance(settings, dict):
                raise ValueError("Invalid local_config")
            if getattr(self, "offline_mode", False) and settings.get("backend") == "remote":
                raise ValueError("Offline mode requires local inference")
            applied = self._apply_local_config(settings)
        except (ValueError, TypeError) as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)
        return web.json_response({"status": "ok", "config": applied})

    def _local_inference_config_payload(self) -> dict:
        return {
            "backend": config.LOCAL_INFERENCE_BACKEND,
            "server_url": config.LOCAL_INFERENCE_SERVER_URL,
            "remote_timeout_seconds": config.LOCAL_INFERENCE_REMOTE_TIMEOUT_SECONDS,
            "asr_device": config.LOCAL_INFERENCE_DEVICE,
            "asr_model": config.get_local_asr_model(),
            "encoder_device": config.LOCAL_QWEN_ENCODER_DEVICE,
            "translation_device": config.LOCAL_TRANSLATION_DEVICE,
            "translation_model": config.get_local_translation_model(),
            "vad_silence_duration": config.LOCAL_VAD_SILENCE_DURATION,
            "incremental_max_update_interval": config.LOCAL_INCREMENTAL_MAX_UPDATE_INTERVAL,
        }

    def _check_local_management_access(self, request):
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Configuration is locked by server config"},
                status=403,
            )
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        return None

    async def local_inference_status_handler(self, request):
        """Return model/runtime/device state without loading either model."""
        from realtime_subtitle.local_inference.gpu_devices import probe_gpu_devices, resolve_device
        from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
        from realtime_subtitle.streaming_translation import get_local_engine_runtime_status

        refresh = str(request.query.get("refresh_devices") or "").lower() in ("1", "true", "yes")
        devices = await asyncio.to_thread(probe_gpu_devices, refresh=refresh)
        # The GPU the ASR setting resolves to (None for CPU / no enumeration),
        # so the download dialog checks the card the models will load on.
        n_gpu_layers, main_gpu, _ = resolve_device(config.LOCAL_INFERENCE_DEVICE, devices=devices)
        selected_device = None
        if n_gpu_layers:
            selected_device = next((d for d in devices if int(d["index"]) == main_gpu), None)
        # Model status walks the model directory and runtime status takes the
        # engine registry lock; keep both off the event loop while a session
        # is starting/stopping.
        try:
            models_status = await asyncio.to_thread(get_all_local_models_status)
            runtime_status = await asyncio.to_thread(get_local_engine_runtime_status)
        except Exception as error:
            logger.warning("Local inference status unavailable: %s: %s", type(error).__name__, error)
            return web.json_response(
                {"status": "error", "message": "Local inference status unavailable"},
                status=503,
            )
        return web.json_response({
            "status": "ok",
            "models": models_status,
            "desktop_folder_picker_available": bool(
                self._is_loopback_request(request)
                and callable(getattr(self, "transcript_folder_dialog_callback", None))
            ),
            "runtime": {
                "translation": runtime_status,
                "session_running": self._is_local_session_running(),
            },
            "devices": devices,
            "selected_device": selected_device,
            "remote_status": None,
            "config": self._local_inference_config_payload(),
        })

    async def local_inference_probe_handler(self, request):
        """Explicit, bounded WebSocket health check; never changes settings."""
        if LOCK_MANUAL_CONTROLS or not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "Local configuration only"}, status=403)
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid payload")
            from realtime_subtitle.local_inference.remote_client import normalize_server_url, probe_remote_server, remote_readiness_error
            url = normalize_server_url(payload.get("server_url"))
            if not url:
                raise ValueError("远程推理服务器地址为空")
            raw_translation = payload.get("translation_enabled", True)
            if raw_translation is None:
                translation_enabled = True
            elif isinstance(raw_translation, bool):
                translation_enabled = raw_translation
            else:
                raise ValueError("translation_enabled must be a boolean")
            raw_timeout = payload.get("timeout")
            if raw_timeout is None:
                timeout = 10
            elif isinstance(raw_timeout, bool):
                raise ValueError("探测超时须在 1–60 秒之间")
            else:
                timeout = float(raw_timeout)
                if not math.isfinite(timeout) or not (1.0 <= timeout <= 60.0):
                    raise ValueError("探测超时须在 1–60 秒之间")
        except (ValueError, TypeError) as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)
        result = await asyncio.to_thread(probe_remote_server, url, timeout=timeout)
        error = remote_readiness_error(result, translation_enabled=translation_enabled)
        result = {**result, "ready": not bool(error)}
        if error:
            result["error"] = error
        return web.json_response({"status": "ok", "server_url": url, "remote_status": result})

    async def local_inference_download_handler(self, request):
        """Download any supported local ASR or translation model and the llama runtime."""
        denied = self._check_local_management_access(request)
        if denied is not None:
            return denied
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        component = str((payload or {}).get("component") or "qwen3-asr").strip().lower()
        from realtime_subtitle.local_inference.model_manager import (
            DownloadBusy,
            DownloadCancelled,
            ModelNotDownloadable,
            TRANSLATION_MODEL_SPECS,
            get_all_local_models_status,
            normalize_asr_model,
            normalize_translation_model,
            run_download,
        )
        canonical = normalize_asr_model(component) or normalize_translation_model(component)
        if canonical is None or (
            normalize_asr_model(canonical) is None and canonical not in TRANSLATION_MODEL_SPECS
        ):
            return web.json_response(
                {"status": "error", "message": f"Unknown component: {component}"}, status=400,
            )
        try:
            await asyncio.to_thread(run_download, canonical)
            return web.json_response({
                "status": "ok",
                "models": get_all_local_models_status(),
                "config": self._local_inference_config_payload(),
            })
        except ModelNotDownloadable as error:
            return web.json_response(
                {"status": "error", "code": "model_not_downloadable", "message": str(error)},
                status=400,
            )
        except DownloadBusy:
            return web.json_response(
                {"status": "error", "code": "download_busy", "message": "Another model download is running"},
                status=409,
            )
        except DownloadCancelled:
            return web.json_response(
                {"status": "error", "code": "download_cancelled", "message": "Download cancelled"},
                status=409,
            )
        except Exception as error:
            return web.json_response(
                {"status": "error", "message": str(error)}, status=500
            )

    async def local_inference_download_progress_handler(self, request):
        from realtime_subtitle.local_inference.model_manager import get_download_progress
        return web.json_response({"status": "ok", "download": get_download_progress()})

    async def local_inference_download_cancel_handler(self, request):
        if LOCK_MANUAL_CONTROLS or not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        from realtime_subtitle.local_inference.model_manager import cancel_download
        return web.json_response({"status": "ok", "cancelled": cancel_download()})

    async def local_inference_legacy_cleanup_handler(self, request):
        if LOCK_MANUAL_CONTROLS or not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        from realtime_subtitle.local_inference.model_manager import get_all_local_models_status, remove_legacy_files
        result = await asyncio.to_thread(remove_legacy_files)
        return web.json_response({"status": "ok", **result, "models": get_all_local_models_status()})

    async def local_inference_delete_model_handler(self, request):
        """Delete downloaded weights for one local model or legacy files."""
        denied = self._check_local_management_access(request)
        if denied is not None:
            return denied
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        component = str((payload or {}).get("component") or "").strip().lower()
        if not component:
            return web.json_response({"status": "error", "message": "Missing component"}, status=400)
        from realtime_subtitle.local_inference.model_manager import (
            DownloadBusy,
            TRANSLATION_MODEL_SPECS,
            delete_local_model,
            get_all_local_models_status,
            get_selected_asr_model,
            get_selected_translation_model,
            normalize_asr_model,
            normalize_translation_model,
        )
        if component == "legacy":
            canonical = "legacy"
            is_asr_component = False
        else:
            asr_canonical = normalize_asr_model(component)
            if asr_canonical is not None:
                canonical = asr_canonical
                is_asr_component = True
            else:
                canonical = normalize_translation_model(component) or ""
                is_asr_component = False
                if canonical not in TRANSLATION_MODEL_SPECS:
                    return web.json_response(
                        {"status": "error", "message": f"Unknown component: {component}"}, status=400,
                    )

        if canonical != "legacy" and self._is_local_session_running():
            active_asr = get_selected_asr_model()
            active_mt = get_selected_translation_model()
            if canonical == active_asr or canonical == active_mt:
                return web.json_response(
                    {
                        "status": "error",
                        "code": "model_in_use",
                        "message": "Stop local recognition before deleting an active model",
                    },
                    status=409,
                )

        try:
            result = await asyncio.to_thread(delete_local_model, canonical)
        except DownloadBusy:
            return web.json_response(
                {"status": "error", "code": "download_busy", "message": "Another model download is running"},
                status=409,
            )
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

        if is_asr_component and config.LOCAL_ASR_MODEL == canonical:
            config.set_local_inference_config(asr_model="")
        if canonical in TRANSLATION_MODEL_SPECS and config.LOCAL_TRANSLATION_MODEL == canonical:
            config.set_local_inference_config(translation_model="")

        return web.json_response({
            "status": "ok",
            **result,
            "models": get_all_local_models_status(),
            "config": self._local_inference_config_payload(),
        })

    async def local_inference_select_model_handler(self, request):
        """Select which local ASR and/or translation model to use."""
        denied = self._check_local_management_access(request)
        if denied is not None:
            return denied
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid payload")
            asr_model_id = str(payload.get("asr_model") or "").strip()
            translation_model_id = str(payload.get("translation_model") or "").strip()
            if not asr_model_id and not translation_model_id:
                raise ValueError("Missing asr_model or translation_model")
            updated = config.set_local_inference_config(
                asr_model=asr_model_id or None,
                translation_model=translation_model_id or None,
            )
        except (ValueError, TypeError) as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)

        if (
            asr_model_id
            and config.TRANSLATION_PROVIDER == "local"
            and self._is_local_session_running()
            and hasattr(self.session, "reload_asr")
        ):
            try:
                self.session.reload_asr()
            except Exception as error:
                logger.warning("Failed to reload local ASR model in place: %s", error)
        if asr_model_id and getattr(self, "speak_session", None) is not None and hasattr(self.speak_session, "reload_asr"):
            try:
                self.speak_session.reload_asr()
            except Exception as error:
                logger.warning("Failed to reload Speak local ASR model in place: %s", error)

        if (
            translation_model_id
            and config.TRANSLATION_PROVIDER == "local"
            and self._is_local_session_running()
            and hasattr(self.session, "reload_machine_translation")
        ):
            try:
                self.session.reload_machine_translation()
            except Exception as error:
                logger.warning("Failed to reload local translation model in place: %s", error)
        if (
            translation_model_id
            and getattr(self, "speak_session", None) is not None
            and hasattr(self.speak_session, "reload_machine_translation")
        ):
            try:
                self.speak_session.reload_machine_translation()
            except Exception as error:
                logger.warning("Failed to reload Speak local translation model in place: %s", error)

        from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
        return web.json_response({
            "status": "ok",
            "config": updated,
            "models": get_all_local_models_status(),
        })

    async def local_inference_pick_models_dir_handler(self, request):
        """Open native Folder dialog and return the chosen path without mutating MODELS_DIR."""
        denied = self._check_local_management_access(request)
        if denied is not None:
            return denied
        folder_callback = getattr(self, "transcript_folder_dialog_callback", None)
        if not callable(folder_callback):
            return web.json_response(
                {"status": "error", "message": "Desktop folder dialog unavailable"},
                status=403,
            )
        from realtime_subtitle.local_inference.model_manager import nearest_existing_models_dir

        default_dir = str(nearest_existing_models_dir())
        loop = asyncio.get_running_loop()
        try:
            chosen = await loop.run_in_executor(
                None,
                folder_callback,
                default_dir,
            )
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

        if isinstance(chosen, (list, tuple)):
            chosen = chosen[0] if chosen else None
        chosen_dir = str(chosen or "").strip()
        return web.json_response({
            "status": "ok",
            "cancelled": not bool(chosen_dir),
            "directory": chosen_dir or None,
        })

    async def local_inference_set_models_dir_handler(self, request):
        """Change MODELS_DIR without moving existing files."""
        denied = self._check_local_management_access(request)
        if denied is not None:
            return denied
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid payload")
            directory = str(payload.get("directory") or "").strip()
            if not directory:
                raise ValueError("Missing directory")
        except (ValueError, TypeError) as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)

        from realtime_subtitle.local_inference.model_manager import (
            DownloadBusy,
            get_all_local_models_status,
            set_models_dir,
        )
        try:
            result = await asyncio.to_thread(set_models_dir, directory)
        except DownloadBusy:
            return web.json_response(
                {"status": "error", "code": "download_busy", "message": "Another model download is running"},
                status=409,
            )
        except (ValueError, RuntimeError) as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)
        except OSError as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

        return web.json_response({
            "status": "ok",
            **result,
            "models": get_all_local_models_status(),
            "config": self._local_inference_config_payload(),
        })

    async def local_inference_move_models_dir_handler(self, request):
        """Move managed local model files into a new directory and switch MODELS_DIR."""
        denied = self._check_local_management_access(request)
        if denied is not None:
            return denied
        if self._is_local_session_running():
            return web.json_response(
                {
                    "status": "error",
                    "code": "session_running",
                    "message": "Stop local recognition before moving the model directory",
                },
                status=409,
            )
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid payload")
            directory = str(payload.get("directory") or "").strip()
            if not directory:
                raise ValueError("Missing directory")
        except (ValueError, TypeError) as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)

        from realtime_subtitle.local_inference.model_manager import (
            DownloadBusy,
            get_all_local_models_status,
            move_models_dir,
        )
        try:
            result = await asyncio.to_thread(move_models_dir, directory)
        except DownloadBusy:
            return web.json_response(
                {"status": "error", "code": "download_busy", "message": "Another model download is running"},
                status=409,
            )
        except (ValueError, RuntimeError) as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)
        except OSError as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

        return web.json_response({
            "status": "ok",
            **result,
            "models": get_all_local_models_status(),
            "config": self._local_inference_config_payload(),
        })

    async def local_inference_open_models_dir_handler(self, request):
        """Open the configured local models directory in the OS file explorer."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        from realtime_subtitle.local_inference.model_manager import get_models_dir

        target_dir = str(get_models_dir())
        try:
            open_callback = getattr(self, "transcript_open_folder_callback", None)
            if callable(open_callback):
                await asyncio.to_thread(os.makedirs, target_dir, exist_ok=True)
                await asyncio.to_thread(open_callback, target_dir)
            else:
                await asyncio.to_thread(self._open_directory_in_os, target_dir)
            return web.json_response({"status": "ok", "directory": target_dir})
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    # ===================== Subtitle-server relay (hosted) =====================

    async def _get_http_session(self):
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession()
        return self._http

    async def _start_ticket_notifications(self, app):
        self._ticket_notifications_task = asyncio.create_task(self._ticket_notification_loop())

    async def _stop_ticket_notifications(self, app):
        if self._ticket_notifications_task:
            self._ticket_notifications_task.cancel()
            try:
                await self._ticket_notifications_task
            except asyncio.CancelledError:
                pass
            self._ticket_notifications_task = None
        self._ticket_notifications_connected = False

    async def _ticket_notification_loop(self):
        """Forward authenticated subtitle-server ticket events to local UI sockets."""
        retry_seconds = 1
        while True:
            token = self._relay_token()
            if (not config.RELAY_AVAILABLE or not token
                    or getattr(config, "SIMULATE_HOSTED_OFFLINE", False) is True
                    or getattr(self, "offline_mode", False)):
                self._ticket_notifications_connected = False
                retry_seconds = 1
                await asyncio.sleep(1)
                continue

            await self._await_server_route()
            http_url = config.relay_rest_url("/me/tickets/events")
            ws_url = ("wss://" + http_url[len("https://"):]) if http_url.startswith("https://") else (
                "ws://" + http_url[len("http://"):]
            )
            try:
                session = await self._get_http_session()
                async with session.ws_connect(
                    ws_url,
                    headers={"Authorization": f"Bearer {token}"},
                    heartbeat=30,
                    autoping=True,
                ) as upstream:
                    self._ticket_notifications_connected = True
                    retry_seconds = 1
                    await self.broadcast_to_clients({"type": "ticket_notifications_ready", "connected": True})
                    while not upstream.closed:
                        if token != self._relay_token():
                            await upstream.close(code=1000, message=b"Account changed")
                            break
                        try:
                            message = await upstream.receive(timeout=5)
                        except asyncio.TimeoutError:
                            continue
                        if message.type == WSMsgType.TEXT:
                            try:
                                event = json.loads(message.data)
                            except Exception:
                                continue
                            if isinstance(event, dict) and event.get("type") == "ticket_changed":
                                await self.broadcast_to_clients(event)
                        elif message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning(f"Ticket notification WebSocket disconnected: {error}")
            finally:
                self._ticket_notifications_connected = False

            await asyncio.sleep(retry_seconds)
            retry_seconds = min(30, retry_seconds * 2)

    async def _server_request(
        self,
        method,
        path,
        *,
        json_body=None,
        token=None,
        timeout=15,
        include_client_version=False,
    ):
        """Proxy a REST call to the configured subtitle-server.

        Returns (status, data). FastAPI errors arrive as {"detail": ...}.
        """
        if not config.RELAY_AVAILABLE:
            return 503, {"detail": "Subtitle server not configured"}
        if getattr(config, "SIMULATE_HOSTED_OFFLINE", False) is True:
            return 502, {"detail": "Hosted server connection unavailable (SIMULATE_HOSTED_OFFLINE)"}
        await self._await_server_route()
        url = config.relay_rest_url(path)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if include_client_version and token:
            headers[config.CLIENT_VERSION_HEADER] = str(config.CLIENT_VERSION).strip()
        try:
            session = await self._get_http_session()
            async with session.request(
                method, url, json=json_body, headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                try:
                    data = await resp.json()
                except Exception:
                    data = {"detail": (await resp.text())[:500]}
                return resp.status, data
        except Exception as e:
            if isinstance(e, (aiohttp.ClientConnectionError, asyncio.TimeoutError)):
                config.report_server_network_failure()
            return 502, {"detail": str(e)}

    async def _await_server_route(self):
        """Wait (off the event loop) for the startup official-vs-mirror race."""
        if config.server_router() is None:
            return
        await asyncio.get_running_loop().run_in_executor(None, config.wait_server_route)

    async def _validate_relay_token(self, token):
        """Validate an ss_ account token via GET /me.

        Returns (ok, error, account, auth_failed). ``auth_failed`` is True only
        when the server actively rejects the token (401/403) — i.e. the user
        really needs to sign in again. A transient failure (server unreachable
        or 5xx) returns auth_failed=False so callers can keep the saved token
        instead of forcing a needless re-login.
        """
        if not token:
            return False, "Missing token", None, True
        report_client_version = not self._client_version_reported
        status, data = await self._server_request(
            "GET",
            "/me",
            token=token,
            include_client_version=report_client_version,
        )
        if status == 200 and isinstance(data, dict):
            if report_client_version:
                self._client_version_reported = True
            return True, None, data, False
        if status in (401, 403):
            return False, "Invalid or unauthorized token", None, True
        msg = data.get("detail") if isinstance(data, dict) else None
        return False, msg or f"Server error {status}", None, False

    def _relay_token(self):
        manager = self.provider_manager
        return (manager.relay_token if manager else "") or ""

    async def _fetch_public_settings(self):
        status, data = await self._server_request(
            "GET", "/public/settings", timeout=5
        )
        self._public_settings_result = (status, data)
        self._public_settings_checked_at = time.monotonic()
        return status, data

    def _schedule_public_settings_refresh(self):
        if not config.RELAY_AVAILABLE:
            return None
        task = getattr(self, "_public_settings_task", None)
        if task is None or task.done():
            task = asyncio.create_task(
                self._fetch_public_settings(),
                name="hosted-public-settings",
            )
            self._public_settings_task = task
        return task

    async def _get_public_settings(self):
        """Return hosted public settings, deduplicating startup requests.

        The app startup hook starts this fetch while the WebView is still
        loading, so the first /ui-config normally consumes an already-finished
        request instead of starting a fresh network round trip on the UI path.
        """
        result = getattr(self, "_public_settings_result", None)
        checked_at = getattr(self, "_public_settings_checked_at", 0.0)
        if (
            result is not None
            and time.monotonic() - checked_at < 60
        ):
            return result
        task = self._schedule_public_settings_refresh()
        if task is None:
            return 503, {"detail": "Subtitle server not configured"}
        return await task

    async def account_login_code_handler(self, request):
        """Redeem a one-time login code generated on the user web page. On
        success, remember the token so /account/* works immediately."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        code = str((payload or {}).get("code") or "").strip()
        if not code:
            return web.json_response({"status": "error", "message": "Missing code"}, status=400)
        epoch = getattr(self.provider_manager, "relay_epoch", None)
        status, data = await self._server_request("POST", "/auth/login-code", json_body={"code": code})
        if (
            status == 200 and isinstance(data, dict)
            and data.get("success") and data.get("api_key")
            and self.provider_manager is not None
        ):
            if not await self.provider_manager.replace_relay_token(data["api_key"], expected_epoch=epoch):
                return web.json_response({"status": "error", "message": "Previous session is still stopping"}, status=503)
        return web.json_response(data, status=status)

    def _prune_login_states(self):
        """Drop login handshakes older than 10 minutes."""
        cutoff = time.monotonic() - 600
        stale = [k for k, v in self._login_states.items() if v.get("ts", 0) < cutoff]
        for k in stale:
            self._login_states.pop(k, None)

    async def account_login_begin_handler(self, request):
        """Start a hosted-login handshake: mint a one-time state nonce that the
        web page must echo back via /account/login-callback. Prevents an
        arbitrary web page from injecting an unsolicited login code."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        self._prune_login_states()
        state = secrets.token_urlsafe(24)
        self._login_states[state] = {"status": "pending", "result": None, "ts": time.monotonic()}
        return web.json_response({"state": state})

    async def account_login_callback_handler(self, request):
        """Landing point the web page redirects the browser to after VRChat
        verification. Exchanges the one-time login code and stashes the result
        for the polling frontend, then shows a friendly close-me page."""
        if not self._is_loopback_request(request):
            return web.Response(text="localhost only", status=403)
        self._prune_login_states()
        state = str(request.query.get("state") or "").strip()
        code = str(request.query.get("code") or "").strip()
        entry = self._login_states.get(state)
        lang = "zh" if str(request.headers.get("Accept-Language", "")).lower().startswith("zh") else "en"
        if not entry or entry.get("status") == "done":
            return web.Response(text=self._login_callback_page(lang, False), content_type="text/html")
        if not code:
            entry["status"] = "error"
            entry["result"] = {"message": "Missing code"}
            entry["ts"] = time.monotonic()
            return web.Response(text=self._login_callback_page(lang, False), content_type="text/html")
        epoch = getattr(self.provider_manager, "relay_epoch", None)
        status, data = await self._server_request("POST", "/auth/login-code", json_body={"code": code})
        if (
            status == 200 and isinstance(data, dict)
            and data.get("success") and data.get("api_key")
        ):
            if self._login_states.get(state) is not entry:
                return web.Response(text=self._login_callback_page(lang, False), content_type="text/html", status=409)
            if self.provider_manager is not None and not await self.provider_manager.replace_relay_token(
                data["api_key"], expected_epoch=epoch,
            ):
                entry.update(status="error", result={"message": "Previous session is still stopping"}, ts=time.monotonic())
                return web.Response(text=self._login_callback_page(lang, False), content_type="text/html", status=503)
            entry["status"] = "done"
            entry["result"] = {
                "api_key": data.get("api_key"),
                "display_name": data.get("display_name"),
                "trust_rank": data.get("trust_rank"),
            }
            entry["ts"] = time.monotonic()
            return web.Response(
                text=self._login_callback_page(lang, True, self._dashboard_url()),
                content_type="text/html",
            )
        entry["status"] = "error"
        entry["result"] = data if isinstance(data, dict) else {"message": "Login failed"}
        entry["ts"] = time.monotonic()
        return web.Response(text=self._login_callback_page(lang, False), content_type="text/html")

    async def account_login_poll_handler(self, request):
        """Frontend polls this after opening the web page; returns the handshake
        result once the browser has bounced the login code back."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        state = str(request.query.get("state") or "").strip()
        entry = self._login_states.get(state)
        if not entry:
            return web.json_response({"status": "unknown"})
        if entry.get("status") == "done":
            result = entry.get("result") or {}
            self._login_states.pop(state, None)
            return web.json_response({"status": "done", **result})
        if entry.get("status") == "error":
            result = entry.get("result") or {}
            self._login_states.pop(state, None)
            return web.json_response({"status": "error", **result})
        return web.json_response({"status": "pending"})

    @staticmethod
    def _dashboard_url():
        base = str(config.SUBTITLE_SERVER_URL or "").rstrip("/")
        return (base + "/app/#/") if base else ""

    @staticmethod
    def _login_callback_page(lang, ok, dashboard_url=""):
        if lang == "zh":
            title = "登录成功" if ok else "登录未完成"
            body = "已完成登录，请返回应用。可以关闭此页面。" if ok else "登录未能完成，请返回应用重试。"
            dash = "进入用户管理页"
        else:
            title = "Signed in" if ok else "Sign-in incomplete"
            body = "You're signed in. Return to the app; you can close this page." if ok else "Sign-in did not complete. Return to the app and try again."
            dash = "Open account dashboard"
        button = ""
        if ok and dashboard_url:
            button = (
                f"<a href=\"{dashboard_url}\" "
                "style=\"display:inline-block;margin-top:1.25rem;padding:.5rem 1rem;"
                "border:1px solid #3a3f4b;border-radius:8px;color:#e8eaed;"
                f"text-decoration:none;font-size:.9rem\">{dash}</a>"
            )
        return (
            "<!doctype html><html><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{title}</title></head>"
            "<body style=\"font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;"
            "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;"
            "background:#0f1115;color:#e8eaed;text-align:center\">"
            f"<div><h1 style=\"font-size:1.25rem;margin:0 0 .5rem\">{title}</h1>"
            f"<p style=\"opacity:.75;margin:0\">{body}</p>{button}</div></body></html>"
        )

    async def account_announcements_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"detail": "localhost only"}, status=403)
        cfg = globals().get("config")
        if cfg is not None and not getattr(cfg, "RELAY_AVAILABLE", True):
            return web.json_response({"announcements": []}, status=200, headers={"Cache-Control": "no-store"})
        # Announcement format version 2 (size, color); the server rewrites anything newer.
        status, data = await self._server_request("GET", "/public/announcements?format=2")
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    async def account_registration_info_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        status, data = await self._server_request("GET", "/auth/registration-info")
        return web.json_response(data, status=status)

    async def account_status_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        manager = self.provider_manager
        token = self._relay_token()
        payload = {
            "relay_available": bool(config.RELAY_AVAILABLE),
            "server_url": config.SUBTITLE_SERVER_URL,
            "server_official_url": config.SUBTITLE_SERVER_URL,
            "mode": manager.mode if manager else "direct",
            "logged_in": bool(token),
            "display_name": None,
            "trust_rank": None,
            "first_redeem_bonus_credits": 0,
            "first_redeem_bonus_eligible": False,
        }
        if token and config.RELAY_AVAILABLE:
            status, data = await self._server_request("GET", "/me", token=token)
            if status == 200 and isinstance(data, dict):
                payload["display_name"] = data.get("display_name")
                payload["trust_rank"] = data.get("trust_rank")
                try:
                    payload["first_redeem_bonus_credits"] = max(
                        0, float(data.get("first_redeem_bonus_credits") or 0)
                    )
                except (TypeError, ValueError):
                    payload["first_redeem_bonus_credits"] = 0
                payload["first_redeem_bonus_eligible"] = bool(
                    data.get("first_redeem_bonus_eligible")
                    and payload["first_redeem_bonus_credits"] > 0
                )
            elif status in (401, 403):
                payload["logged_in"] = False
        return web.json_response(payload)

    @staticmethod
    def _active_relay_model(provider):
        return config.relay_model_name(provider)

    @staticmethod
    def _billing_model_entry(models, model):
        """The billing entry for ``model`` in a server API's model list.

        The server bills every allowed model of an API on one shared row, so
        when it does not list ``model`` yet (an older server that has not
        allowed a new model) the API's first entry still has the right price.
        """
        models = [m for m in (models or []) if isinstance(m, dict)]
        for entry in models:
            if entry.get("model_name") == model:
                return entry
        return models[0] if models else None

    async def account_balance_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)

        provider = request.query.get("provider", config.TRANSLATION_PROVIDER)
        if provider not in ("soniox", "gemini", "qwen", "local"):
            provider = config.TRANSLATION_PROVIDER
        model = self._active_relay_model(provider)

        # /billing/summary gives prepaid balance + subscription used/remaining +
        # free used-today/remaining in one call.
        s_sum, summary = await self._server_request("GET", "/billing/summary?view=desktop", token=token)
        if s_sum != 200:
            return web.json_response(summary, status=s_sum)

        def _extract_provider_slice(target_provider: str, target_model: str | None):
            slice_prepaid = None
            slice_subs = []
            slice_pps = 0.0 if target_provider == "local" else 1.0
            slice_free = None
            found = False
            for api in summary.get("apis", []):
                if api.get("name") == target_provider or api.get("provider") == target_provider:
                    found = True
                    if api.get("prepaid_balance") is not None:
                        slice_prepaid = api.get("prepaid_balance")
                    listed = {
                        m.get("model_name") for m in (api.get("models") or [])
                        if isinstance(m, dict) and m.get("model_name")
                    }
                    shared = listed if target_model in listed else {target_model}
                    slice_subs = [
                        pool for pool in (api.get("subscriptions") or [])
                        if not pool.get("model_name") or pool.get("model_name") in shared
                    ]
                    entry = self._billing_model_entry(api.get("models"), target_model)
                    if entry is not None:
                        slice_pps = entry.get("price_per_second", 1.0)
                        slice_free = entry.get("free")
                    break
            return found, slice_prepaid, slice_subs, float(slice_pps), slice_free

        prepaid = summary.get("prepaid_balance")
        _found, api_prepaid, subscriptions, price_per_second, free = _extract_provider_slice(provider, model)
        if api_prepaid is not None:
            prepaid = api_prepaid

        gemini_model = self._active_relay_model("gemini")
        gemini_found, _gp, gemini_subs, gemini_pps, gemini_free = _extract_provider_slice("gemini", gemini_model)

        provider_summaries = {}
        for api in summary.get("apis", []):
            p_name = str(api.get("provider") or api.get("name") or "").strip().lower()
            if not p_name or p_name in provider_summaries:
                continue
            p_model = self._active_relay_model(p_name)
            p_found, _pp, p_subs, p_pps, p_free = _extract_provider_slice(p_name, p_model)
            if p_found:
                provider_summaries[p_name] = {
                    "provider": p_name,
                    "model": p_model,
                    "subscriptions": p_subs,
                    "free": p_free,
                    "price_per_second": float(p_pps),
                }

        payload = {
            "provider": provider,
            "model": model,
            "prepaid_balance": prepaid,
            "subscriptions": subscriptions,
            "llm_subscription": summary.get("llm_subscription") or {"pools": []},
            "price_per_second": float(price_per_second),
            "free": free,
            "first_redeem_bonus_credits": summary.get("first_redeem_bonus_credits") or 0,
            "first_redeem_bonus_eligible": bool(summary.get("first_redeem_bonus_eligible")),
        }
        if provider_summaries:
            payload["provider_summaries"] = provider_summaries
        if gemini_found:
            payload["gemini_summary"] = {
                "provider": "gemini",
                "model": gemini_model,
                "subscriptions": gemini_subs,
                "free": gemini_free,
                "price_per_second": float(gemini_pps),
            }
        if isinstance(summary.get("unsettled_session_ids"), list):
            payload["unsettled_session_ids"] = summary["unsettled_session_ids"]
        if summary.get("active_sessions") is not None:
            payload["active_sessions"] = summary["active_sessions"]
        return web.json_response(payload)

    async def account_pricing_handler(self, request):
        """Per-provider unit price of the active relay model, for the Settings UI.

        Uses the public /billing/policies endpoint (no token needed) so the
        Settings panel can show each provider's price before a session starts.
        """
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        status, pol = await self._server_request("GET", "/billing/policies")
        pricing = {}
        if status == 200 and isinstance(pol, dict):
            for provider in ("soniox", "gemini"):
                model = self._active_relay_model(provider)
                for p in pol.get("policies", []):
                    if p.get("name") == provider or p.get("provider") == provider:
                        m = self._billing_model_entry(p.get("models"), model)
                        if m is not None:
                            pps = float(m.get("price_rate", 1.0)) * float(m.get("price_multiplier", 1.0))
                            entry = {"model": model, "price_per_second": pps}
                            # Free pools (daily/weekly/monthly) the model offers,
                            # so the Settings UI can show each configured quota.
                            if m.get("free_pools"):
                                entry["free_pools"] = m["free_pools"]
                            pricing[provider] = entry
                        break
        return web.json_response({"pricing": pricing})

    async def account_usage_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        limit = request.query.get("limit", "50")
        status, data = await self._server_request("GET", f"/me/usage?limit={limit}", token=token)
        return web.json_response(data, status=status)

    async def account_invite_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        status, data = await self._server_request("GET", "/me/invite", token=token)
        return web.json_response(data, status=status)

    async def account_web_login_url_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        status, data = await self._server_request("POST", "/me/web-login-code", token=token)
        if status != 200 or not isinstance(data, dict) or not data.get("web_login_code"):
            return web.json_response(data, status=status)
        base = f"{str(config.SUBTITLE_SERVER_URL or '').rstrip('/')}/app/"
        from urllib.parse import quote
        url = f"{base}#/login?web_login_code={quote(str(data['web_login_code']))}"
        next_path = str(request.query.get("next") or "").strip()
        if next_path in {"/invite", "/tickets"}:
            url += f"&next={quote(next_path, safe='')}"
        return web.json_response({"url": url, "expires_at": data.get("expires_at")})

    async def account_tickets_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        status, data = await self._server_request("GET", "/me/tickets", token=token)
        return web.json_response(data, status=status)

    async def account_ticket_unread_summary_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        status, data = await self._server_request("GET", "/me/tickets/unread-summary", token=token)
        return web.json_response(data, status=status)

    async def account_ticket_detail_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        ticket_id = str(request.match_info.get("ticket_id") or "").strip()
        if not ticket_id:
            return web.json_response({"status": "error", "message": "Missing ticket ID"}, status=400)
        from urllib.parse import quote
        status, data = await self._server_request(
            "GET", f"/me/tickets/{quote(ticket_id, safe='')}", token=token
        )
        return web.json_response(data, status=status)

    async def account_redeem_preview_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        code = str((payload or {}).get("code") or "").strip()
        if not code:
            return web.json_response({"status": "error", "message": "Missing code"}, status=400)
        status, data = await self._server_request(
            "POST", "/redeem/preview", json_body={"code": code}, token=token
        )
        return web.json_response(data, status=status)

    async def account_redeem_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not config.RELAY_AVAILABLE:
            return web.json_response({"status": "error", "message": "Subtitle server not configured"}, status=503)
        token = self._relay_token()
        if not token:
            return web.json_response({"status": "error", "message": "Not signed in"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        code = str((payload or {}).get("code") or "").strip()
        if not code:
            return web.json_response({"status": "error", "message": "Missing code"}, status=400)
        status, data = await self._server_request(
            "POST", "/redeem", json_body={"code": code}, token=token
        )
        return web.json_response(data, status=status)

    async def account_logout_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        manager = self.provider_manager
        if manager is None:
            return web.json_response({"status": "error", "message": "Setup unavailable"}, status=503)
        # Clear the token and stop any running relay session.
        result = await manager.apply_provider(manager.provider, mode="relay", relay_token="", start_paused=True)
        if result.get("busy") or manager.relay_token:
            return web.json_response({"status": "error", "message": result.get("error") or "Logout failed"}, status=503)
        self._login_states.clear()
        return web.json_response({"status": "ok", "boot_id": manager.boot_id})

    async def segment_mode_get_handler(self, request):
        """获取当前断句模式（仅支持断句的 provider）"""
        if not self._supports_segment_mode():
            return web.json_response({"status": "error", "message": "Segment mode not supported"}, status=404)
        return web.json_response({"mode": self.session.get_segment_mode()})

    async def segment_mode_set_handler(self, request):
        """设置断句模式（会广播给所有前端）"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not self._supports_segment_mode():
            return web.json_response({"status": "error", "message": "Segment mode not supported"}, status=404)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Segment mode switching is disabled"},
                status=403,
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)

        mode = payload.get("mode") if isinstance(payload, dict) else None
        ok, message = self.session.set_segment_mode(mode)
        if not ok:
            return web.json_response({"status": "error", "message": message}, status=400)
        return web.json_response({"status": "ok", "mode": mode})

    def _supports_speaker_labels(self) -> bool:
        return config.TRANSLATION_PROVIDER == "soniox" and bool(config.ENABLE_SPEAKER_DIARIZATION)

    async def speaker_labels_get_handler(self, request):
        """获取字幕说话人标签显示状态（仅 Soniox 支持）。"""
        supported = self._supports_speaker_labels()
        hide_labels = bool(config.HIDE_SPEAKER_LABELS)
        return web.json_response({
            "status": "ok",
            "supported": supported,
            "enabled": bool(supported and not hide_labels),
            "hide_speaker_labels": hide_labels,
        })

    async def speaker_labels_set_handler(self, request):
        """设置字幕说话人标签显示状态（会广播给所有前端）。"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not self._supports_speaker_labels():
            return web.json_response({"status": "error", "message": "Speaker labels not supported"}, status=404)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Speaker label switching is disabled by server config"},
                status=403,
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)
        if "hide_speaker_labels" in payload:
            hide_labels = bool(payload.get("hide_speaker_labels"))
        elif "enabled" in payload:
            hide_labels = not bool(payload.get("enabled"))
        else:
            return web.json_response({"status": "error", "message": "Missing speaker labels field"}, status=400)

        config.HIDE_SPEAKER_LABELS = hide_labels
        data = {
            "type": "speaker_labels_changed",
            "enabled": not hide_labels,
            "hide_speaker_labels": hide_labels,
        }
        await self.broadcast_to_clients(data)
        response = dict(data)
        response["status"] = "ok"
        return web.json_response(response)

    async def sleep_on_silence_get_handler(self, request):
        """Return the user-facing auto-sleep preference, idle timeout, and current effect."""
        provider = config.TRANSLATION_PROVIDER
        effective = (
            config.GEMINI_SLEEP_ON_SILENCE
            if provider == "gemini"
            else config.SONIOX_SLEEP_ON_SILENCE
        )
        return web.json_response({
            "status": "ok",
            "enabled": config.get_sleep_on_silence_enabled(provider),
            "idle_seconds": int(round(config.get_sleep_idle_seconds())),
            "effective": bool(effective),
        })

    async def sleep_on_silence_set_handler(self, request):
        """Hot-apply auto sleep enabled state and/or idle timeout without rebuilding the session."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Auto sleep switching is disabled by server config"},
                status=403,
            )
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid payload"}, status=400)
        has_enabled = "enabled" in payload
        has_idle = "idle_seconds" in payload
        if not has_enabled and not has_idle:
            return web.json_response(
                {"status": "error", "message": "Missing or invalid 'enabled' field"},
                status=400,
            )
        if has_enabled and not isinstance(payload.get("enabled"), bool):
            return web.json_response(
                {"status": "error", "message": "Missing or invalid 'enabled' field"},
                status=400,
            )
        if has_idle:
            raw_idle = payload.get("idle_seconds")
            if isinstance(raw_idle, bool):
                return web.json_response(
                    {"status": "error", "message": "Invalid 'idle_seconds' field"},
                    status=400,
                )
            try:
                idle_val = float(raw_idle)
                if idle_val != idle_val or idle_val < 0:
                    raise ValueError("negative")
            except (TypeError, ValueError):
                return web.json_response(
                    {"status": "error", "message": "Invalid 'idle_seconds' field"},
                    status=400,
                )
            if idle_val == 0:
                enabled = config.set_sleep_on_silence_enabled(False)
            else:
                config.set_sleep_idle_seconds(idle_val)
                enabled = config.set_sleep_on_silence_enabled(
                    payload["enabled"] if has_enabled else True
                )
        else:
            enabled = config.set_sleep_on_silence_enabled(payload["enabled"])
        provider = config.TRANSLATION_PROVIDER
        effective = (
            config.GEMINI_SLEEP_ON_SILENCE
            if provider == "gemini"
            else config.SONIOX_SLEEP_ON_SILENCE
        )
        return web.json_response({
            "status": "ok",
            "enabled": enabled,
            "idle_seconds": int(round(config.get_sleep_idle_seconds())),
            "effective": bool(effective),
        })

    def _supports_interrupt_repair(self) -> bool:
        return (
            config.TRANSLATION_PROVIDER == "soniox"
            and bool(config.ENABLE_SPEAKER_DIARIZATION)
        )

    async def interrupt_repair_get_handler(self, request):
        """Return the hot-applied interrupted-sentence repair preference."""
        return web.json_response({
            "status": "ok",
            "supported": self._supports_interrupt_repair(),
            "enabled": bool(config.SONIOX_INTERRUPT_REPAIR_ENABLED),
        })

    async def interrupt_repair_set_handler(self, request):
        """Hot-apply interrupted-sentence repair without restarting Soniox."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not self._supports_interrupt_repair():
            return web.json_response(
                {"status": "error", "message": "Interrupted sentence repair not supported"},
                status=404,
            )
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Interrupted sentence repair switching is disabled by server config"},
                status=403,
            )
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)
        if not isinstance(payload, dict) or not isinstance(payload.get("enabled"), bool):
            return web.json_response(
                {"status": "error", "message": "Missing or invalid 'enabled' field"},
                status=400,
            )

        config.SONIOX_INTERRUPT_REPAIR_ENABLED = payload["enabled"]
        return web.json_response({
            "status": "ok",
            "supported": True,
            "enabled": bool(config.SONIOX_INTERRUPT_REPAIR_ENABLED),
        })

    def _load_initial_soniox_usage_protection(self, stored_settings: dict | None) -> None:
        if LOCK_MANUAL_CONTROLS or not isinstance(stored_settings, dict):
            return
        raw = stored_settings.get("sonioxUsageProtection.v1")
        if not isinstance(raw, str) or not raw.strip():
            return
        try:
            parsed = json.loads(raw)
        except Exception:
            logger.warning("Ignoring invalid saved Soniox usage-protection settings")
            return
        if not isinstance(parsed, dict):
            return
        raw_session = parsed.get("max_session_seconds")
        if raw_session is None and "max_session_minutes" in parsed:
            mins = parsed.get("max_session_minutes")
            raw_session = mins * 60 if isinstance(mins, (int, float)) and not isinstance(mins, bool) else mins
        raw_same_lang = parsed.get("max_same_lang_seconds")
        if raw_same_lang is None and "max_same_lang_minutes" in parsed:
            mins = parsed.get("max_same_lang_minutes")
            raw_same_lang = mins * 60 if isinstance(mins, (int, float)) and not isinstance(mins, bool) else mins
        max_session = config.normalize_soniox_usage_limit_seconds(
            raw_session,
            config.SONIOX_MAX_SESSION_SECONDS,
            min_minutes=config.SONIOX_MAX_SESSION_MIN_MINUTES,
        )
        max_same_lang = config.normalize_soniox_usage_limit_seconds(
            raw_same_lang,
            config.SONIOX_MAX_SAME_LANG_SECONDS,
            min_minutes=config.SONIOX_MAX_SAME_LANG_MIN_MINUTES,
        )
        config.set_soniox_usage_protection_config(
            max_session_seconds=max_session,
            max_same_lang_seconds=max_same_lang,
        )

    async def soniox_usage_protection_get_handler(self, request):
        """Return Soniox usage-protection limits in seconds (0 = unlimited)."""
        return web.json_response({
            "status": "ok",
            **config.get_soniox_usage_protection_config(),
        })

    async def soniox_usage_protection_set_handler(self, request):
        """Hot-apply and persist Soniox usage-protection limits."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Usage protection settings are disabled by server config"},
                status=403,
            )
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid payload"}, status=400)

        has_session = "max_session_seconds" in payload or "max_session_minutes" in payload
        has_same_lang = "max_same_lang_seconds" in payload or "max_same_lang_minutes" in payload
        if not has_session and not has_same_lang:
            return web.json_response(
                {"status": "error", "message": "Missing usage protection fields"},
                status=400,
            )
        session_val = None
        if "max_session_seconds" in payload:
            session_val = payload.get("max_session_seconds")
        elif "max_session_minutes" in payload:
            raw_m = payload.get("max_session_minutes")
            session_val = raw_m * 60 if isinstance(raw_m, (int, float)) and not isinstance(raw_m, bool) else raw_m

        same_lang_val = None
        if "max_same_lang_seconds" in payload:
            same_lang_val = payload.get("max_same_lang_seconds")
        elif "max_same_lang_minutes" in payload:
            raw_m = payload.get("max_same_lang_minutes")
            same_lang_val = raw_m * 60 if isinstance(raw_m, (int, float)) and not isinstance(raw_m, bool) else raw_m

        try:
            updated = config.set_soniox_usage_protection_config(
                max_session_seconds=session_val if has_session else None,
                max_same_lang_seconds=same_lang_val if has_same_lang else None,
            )
        except ValueError as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)

        try:
            local_store.merge(updates={"sonioxUsageProtection.v1": json.dumps(updated)})
        except Exception as error:
            logger.warning("Failed to persist Soniox usage-protection settings: %s", error)

        return web.json_response({"status": "ok", **updated})

    async def handle_usage_limit_pause(self, limit_kind: str) -> None:
        """Globally pause recognition when a Soniox usage-protection limit is hit."""
        kind = str(limit_kind or "max_session").strip().lower()
        if kind not in ("max_session", "max_same_lang"):
            kind = "max_session"
        async with self._session_lifecycle_lock():
            self._global_paused = True
            self._usage_limit_pause_kind = kind
            if self.session is not None:
                self.session.is_paused = True
                await stop_session(self.session)
                if hasattr(self.session, "reset_usage_protection"):
                    self.session.reset_usage_protection()
            if self.provider_manager is not None:
                await self.provider_manager._sync_ipc(False)
            if getattr(self, "speak_session", None) is not None and self.speak_session.config.enabled:
                await self.speak_session.set_paused(True)
        await self._sync_ipc_osc_state()

        await self.broadcast_to_clients({
            "type": "recognition_paused",
            "paused": True,
            "reason": "usage_limit",
            "limit_kind": kind,
            "listen_enabled": bool(self.listen_enabled),
            "speak_enabled": bool(getattr(self, "speak_session", None) and self.speak_session.config.enabled),
        })

    async def llm_refine_get_handler(self, request):
        """获取 LLM 改进开关状态"""
        mode = self.session.get_llm_refine_mode()
        return web.json_response({
            "mode": mode,
            "available": bool(is_llm_refine_available()),
        })

    async def llm_refine_set_handler(self, request):
        """设置 LLM 改进开关"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "LLM refine toggle is disabled by server config"},
                status=403,
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON"}, status=400)

        mode = payload.get("mode") if isinstance(payload, dict) else None

        if not mode:
            return web.json_response({"status": "error", "message": "Missing 'mode' field"}, status=400)

        ok, message = self.session.set_llm_refine_mode(str(mode))
        if not ok:
            return web.json_response({"status": "error", "message": message}, status=400)

        return web.json_response({
            "status": "ok",
            "mode": self.session.get_llm_refine_mode(),
        })

    async def _refresh_hosted_llm_config(self, force: bool = False) -> None:
        """Fetch the server-delivered hosted LLM tuning (relay mode) and cache it
        into `config` so the session and /ui-config reflect it. Cached ~60s per
        token to avoid refetching on every UI poll."""
        if not config.RELAY_AVAILABLE or not config.RELAY_MODE:
            return
        token = self._relay_token()
        if not token:
            # Logged out: the hosted LLM is gone too, don't keep the last answer.
            config.HOSTED_LLM_AVAILABLE = False
            self._hosted_llm_cfg_token = None
            return
        if (not force
                and getattr(self, "_hosted_llm_cfg_token", None) == token
                and getattr(self, "_hosted_llm_cfg_ts", 0.0) > (time.time() - 60)):
            return
        status, data = await self._server_request("GET", "/billing/llm-config", token=token, timeout=5)
        if status == 200 and isinstance(data, dict):
            config.set_hosted_llm_config(data)
            self._hosted_llm_cfg_token = token
            self._hosted_llm_cfg_ts = time.time()

    async def translation_mode_set_handler(self, request):
        """Set the unified 翻译模式 (fast/accurate/hybrid/refine)."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "forbidden"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "locked"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        mode = str((payload or {}).get("mode") or "").strip().lower()
        if getattr(self, "offline_mode", False) and mode not in ("off", "fast"):
            return web.json_response({"status": "error", "message": "Translation mode unavailable offline"}, status=400)
        if getattr(self, "offline_mode", False) and mode == "fast":
            from realtime_subtitle.local_inference.model_manager import get_all_local_models_status
            models = get_all_local_models_status()
            if not self._selected_translation_status(models).get("ready"):
                return web.json_response({"status": "error", "message": "Local translation model unavailable"}, status=400)
        # A settings save can change provider and translation mode together.
        # Keep the mode for the upcoming rebuild without touching the old
        # provider's stream. This matters when leaving local mode, whose "off"
        # mode has no equivalent in the other providers.
        requested_provider = str((payload or {}).get("provider") or "").strip().lower()
        if (
            requested_provider in ("soniox", "gemini", "local")
            and requested_provider != config.TRANSLATION_PROVIDER
        ):
            if mode not in ("off", "fast", "accurate", "hybrid"):
                return web.json_response({"status": "error", "message": "Invalid translation mode"}, status=400)
            if requested_provider != "local" and mode == "off":
                mode = "hybrid"
            if self.provider_manager is not None:
                self.provider_manager.ui_translation_mode = mode
            if requested_provider == "local" and getattr(self, "speak_session", None) is not None:
                await self.speak_session.apply_config({"local_translation_mode": mode})
            return web.json_response({"status": "ok", "mode": mode, "needs_restart": False})
        if not hasattr(self.session, "set_translation_mode"):
            return web.json_response({"status": "error", "message": "unsupported"}, status=400)
        ok, message, needs_restart = self.session.set_translation_mode(mode)
        if not ok:
            return web.json_response({"status": "error", "message": message}, status=400)
        # Remember on the manager so apply_provider (session rebuilds on
        # provider/key/mode switches) re-applies it — otherwise 准确 is silently
        # lost and soniox reopens with translation ON at the full billing rate.
        if self.provider_manager is not None:
            self.provider_manager.ui_translation_mode = message
        if (
            config.TRANSLATION_PROVIDER == "local"
            and getattr(self, "speak_session", None) is not None
        ):
            await self.speak_session.apply_config({"local_translation_mode": message})
        return web.json_response({
            "status": "ok",
            "mode": self.session.get_translation_mode(),
            "needs_restart": bool(needs_restart),
        })

    async def restart_handler(self, request):
        """重启识别端点（也用于运行时切换翻译模式 / 双向语言对）"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        is_auto = False
        requested_target_lang = None
        requested_mode = None
        requested_lang_1 = None
        requested_lang_2 = None
        try:
            payload = await request.json()
            if isinstance(payload, dict):
                is_auto = bool(payload.get("auto"))
                if payload.get("target_lang") is not None:
                    requested_target_lang = payload.get("target_lang")
                if payload.get("translation_mode") is not None:
                    requested_mode = str(payload.get("translation_mode")).strip().lower()
                if payload.get("target_lang_1") is not None:
                    requested_lang_1 = payload.get("target_lang_1")
                if payload.get("target_lang_2") is not None:
                    requested_lang_2 = payload.get("target_lang_2")
        except Exception:
            # 兼容旧客户端：无 body 时视为手动
            is_auto = False

        if LOCK_MANUAL_CONTROLS and not is_auto:
            return web.json_response(
                {"status": "error", "message": "Manual restart is disabled by server config"},
                status=403
            )

        if requested_mode is not None and requested_mode not in ("none", "one_way", "two_way"):
            return web.json_response(
                {"status": "error", "message": f"Invalid translation_mode: {requested_mode}"},
                status=400,
            )

        # Gemini Live Translation only supports a single target language.
        if requested_mode == "two_way" and config.TRANSLATION_PROVIDER == "gemini":
            return web.json_response(
                {"status": "error", "message": "Gemini does not support two-way translation"},
                status=400,
            )

        # Serialized with the provider hot-switch and pause/resume, so two
        # overlapping lifecycles can never leave two live streams.
        async with self._session_lifecycle_lock():
            get_api_key = self.get_api_key

            print(f"\n[Server] Received {'auto ' if is_auto else ''}restart request...")

            if requested_target_lang is not None:
                ok, message = self.session.set_translation_target_lang(requested_target_lang)
                if not ok:
                    return web.json_response({"status": "error", "message": message}, status=400)

            if requested_mode == "two_way":
                lang_a = requested_lang_1 if requested_lang_1 is not None else self.session.get_target_langs()[0]
                lang_b = requested_lang_2 if requested_lang_2 is not None else self.session.get_target_langs()[1]
                if hasattr(self.session, "set_target_langs"):
                    ok, message = self.session.set_target_langs(lang_a, lang_b)
                    if not ok:
                        return web.json_response({"status": "error", "message": message}, status=400)

            # Determine the translation mode to (re)start with.
            if requested_mode is not None:
                translation_mode = requested_mode
            elif self.provider_manager is not None:
                translation_mode = self.provider_manager.translation_mode
            else:
                translation_mode = str(getattr(self.session, "translation", None) or TRANSLATION_MODE)

            # Keep the manager state in sync so subsequent hot-switches preserve it.
            if self.provider_manager is not None:
                self.provider_manager.translation_mode = translation_mode
                self.provider_manager.target_lang = self.session.get_translation_target_lang()
                if hasattr(self.session, "get_target_langs"):
                    l1, l2 = self.session.get_target_langs()
                    self.provider_manager.target_lang_1 = l1
                    self.provider_manager.target_lang_2 = l2

            # Save the new targets even while stopped. Reconnects and manual
            # restarts must never turn an explicitly disabled input back on.
            if not self.effective_listen_enabled() or self._global_paused:
                self.session.translation = translation_mode
                if not is_auto:
                    speak = getattr(self, "speak_session", None)
                    if speak is not None:
                        clear_recent = getattr(speak, "clear_recent_utterances", None)
                        if callable(clear_recent):
                            clear_recent()
                        elif hasattr(speak, "_recent_utterances"):
                            speak._recent_utterances.clear()
                    await self.broadcast_to_clients({
                        "type": "clear",
                        "message": "Recognition restarting...",
                    })
                return web.json_response({"status": "ok", "paused": self._recognition_paused()})

            if (is_auto and config.TRANSLATION_PROVIDER == "local"
                    and getattr(self.session, "is_paused", False)):
                self.session.translation = translation_mode
                return web.json_response({"status": "ok", "paused": True})

            # 先停止当前的Soniox会话。stop() 内部 join 会话线程（最长 3s）和音频线程
            # （最长 1.5s），同步执行会冻结整个 aiohttp 事件循环（所有 HTTP/WS 请求
            # 停滞），因此放到线程池里等待。
            if is_auto and hasattr(self.session, "mark_preserve_transcript_run_once"):
                self.session.mark_preserve_transcript_run_once()
            try:
                stopped = await stop_session(self.session)
            except Exception as error:
                print(f"[Server] Failed to stop recognition session: {error}")
                return web.json_response({"status": "error", "message": str(error)}, status=500)
            if not stopped:
                message = "Recognition session is still shutting down; please retry."
                print(f"[Server] Failed to restart: {message}")
                return web.json_response({"status": "error", "message": message}, status=503)

            # 关闭当前日志文件（同步文件 IO，同样移出事件循环）
            await asyncio.to_thread(self.logger.close_log_file)
        
            if is_auto:
                await self.broadcast_to_clients({
                    "type": "clear",
                    "message": "Recognition reconnecting...",
                    "preserve_existing": True,
                })
            else:
                speak = getattr(self, "speak_session", None)
                if speak is not None:
                    clear_recent = getattr(speak, "clear_recent_utterances", None)
                    if callable(clear_recent):
                        clear_recent()
                    elif hasattr(speak, "_recent_utterances"):
                        speak._recent_utterances.clear()
                # 向所有客户端发送清空指令
                await self.broadcast_to_clients({
                    "type": "clear",
                    "message": "Recognition restarting..."
                })

                # 给客户端一点时间处理clear消息
                await asyncio.sleep(0.3)

                # 关闭所有现有的WebSocket连接
                print(f"[Server] Closing {len(self.websocket_clients)} WebSocket connections...")
                clients_to_close = list(self.websocket_clients)
                for client in clients_to_close:
                    try:
                        await client.close()
                    except Exception as e:
                        print(f"[Server] Error closing client connection: {e}")
                self.websocket_clients.clear()
        
            # 启动新的Soniox会话
            try:
                print("[Server] Starting new recognition session...")
                api_key = get_api_key()
                audio_format = "pcm_s16le"

                loop = asyncio.get_event_loop()
                # start() may run local model readiness checks or race with the
                # previous run thread finishing its drain; keep both off the
                # event loop and retry while that thread exits.
                started = await start_session_when_stopped(
                    self.session,
                    api_key,
                    audio_format,
                    translation_mode,
                    loop,
                    translation_target_lang=self.session.get_translation_target_lang(),
                )
                if not started:
                    message = "Recognition session could not start; please retry."
                    print(f"[Server] Failed to restart: {message}")
                    return web.json_response({"status": "error", "message": message}, status=503)

                # Keep IPC in sync with the restarted session state.
                if self.provider_manager is not None:
                    try:
                        await self.provider_manager._sync_ipc(True)
                    except Exception:
                        pass

                print("[Server] New session started successfully")
                return web.json_response({"status": "ok", "message": "Recognition restarted", "paused": False})
            except Exception as e:
                print(f"[Server] Failed to restart: {e}")
                return web.json_response({"status": "error", "message": str(e)}, status=500)

    async def osc_translation_get_handler(self, request):
        """查询翻译结果 OSC 发送开关状态"""
        enabled = self.session.get_osc_translation_enabled()
        return web.json_response({"enabled": enabled})

    async def osc_translation_set_handler(self, request):
        """设置翻译结果 OSC 发送开关"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "OSC translation toggle is disabled by server config"},
                status=403
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        enabled = bool(payload.get("enabled")) if isinstance(payload, dict) else False
        self.session.set_osc_translation_enabled(enabled)
        if enabled:
            self._schedule_vrchat_env_check()
        return web.json_response({"enabled": self.session.get_osc_translation_enabled()})

    _VRCHAT_OTHER_SETTING_KEYS = (
        "double_mute_clear_enabled",
        "enable_arabic_reshaper",
        "osc_udp_fallback_enabled",
        "env_check_vrchat_running",
        "env_check_udp_port_conflict",
        "env_check_vrchat_osc",
        "env_check_accelerator",
    )

    @classmethod
    def _default_vrchat_other_settings(cls) -> dict:
        return {key: True for key in cls._VRCHAT_OTHER_SETTING_KEYS}

    @classmethod
    def _load_vrchat_other_settings(cls, stored_settings: dict) -> dict:
        defaults = cls._default_vrchat_other_settings()
        raw = stored_settings.get("vrchatOtherSettings.v1") if isinstance(stored_settings, dict) else None
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = {}
        elif isinstance(raw, dict):
            parsed = raw
        else:
            parsed = {}
        if isinstance(parsed, dict):
            for key in cls._VRCHAT_OTHER_SETTING_KEYS:
                if isinstance(parsed.get(key), bool):
                    defaults[key] = parsed[key]
        return defaults

    def _apply_vrchat_other_settings(self) -> None:
        settings = self._vrchat_other_settings
        if hasattr(osc_manager, "set_double_mute_clear_enabled"):
            osc_manager.set_double_mute_clear_enabled(bool(settings.get("double_mute_clear_enabled", True)))
        if hasattr(osc_manager, "set_osc_udp_fallback_enabled"):
            osc_manager.set_osc_udp_fallback_enabled(bool(settings.get("osc_udp_fallback_enabled", True)))
        config.ENABLE_ARABIC_RESHAPER = bool(settings.get("enable_arabic_reshaper", True))

    def get_vrchat_other_settings(self) -> dict:
        return dict(getattr(self, "_vrchat_other_settings", self._default_vrchat_other_settings()))

    def _schedule_vrchat_env_check(self) -> None:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return
        if not self.is_pack_enabled("vrchat"):
            return
        settings = self.get_vrchat_other_settings()
        if not any(
            settings.get(k, True)
            for k in (
                "env_check_vrchat_running",
                "env_check_udp_port_conflict",
                "env_check_vrchat_osc",
                "env_check_accelerator",
            )
        ):
            return
        existing = getattr(self, "_env_check_task", None)
        if existing is not None and not existing.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._env_check_task = loop.create_task(self._run_and_broadcast_vrchat_env_check())
        except RuntimeError:
            pass

    async def _run_and_broadcast_vrchat_env_check(self) -> list:
        from realtime_subtitle.outputs.vrchat_env_check import run_vrchat_env_checks

        settings = self.get_vrchat_other_settings()
        target_port = int(getattr(config, "OSC_SEND_PORT", None) or getattr(config, "OSC_SERVER_PORT", None) or 9000)
        warnings = await asyncio.to_thread(
            run_vrchat_env_checks,
            osc_manager,
            target_port=target_port,
            check_vrchat_running=bool(settings.get("env_check_vrchat_running", True)),
            check_udp_port_conflict=bool(settings.get("env_check_udp_port_conflict", True)),
            check_vrchat_osc=bool(settings.get("env_check_vrchat_osc", True)),
            check_accelerator=bool(settings.get("env_check_accelerator", True)),
        )
        if warnings:
            obs_clients = getattr(self, "obs_ws_clients", ()) or ()
            regular_clients = [
                client for client in list(self.websocket_clients)
                if client is not self.overlay_ws
                and client is not self.vr_overlay_ws
                and client is not self.speak_overlay_ws
                and client is not self.speak_vr_overlay_ws
                and client not in obs_clients
            ]
            if regular_clients:
                payload = json.dumps({"type": "vrchat_env_warning", "warnings": warnings}, ensure_ascii=False)
                await asyncio.gather(
                    *[client.send_str(payload) for client in regular_clients],
                    return_exceptions=True,
                )
        return warnings

    async def vrchat_other_settings_get_handler(self, request):
        return web.json_response({"status": "ok", "settings": self.get_vrchat_other_settings()})

    async def vrchat_other_settings_set_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Payload must be an object"}, status=400)
        if not hasattr(self, "_vrchat_other_settings"):
            self._vrchat_other_settings = self._default_vrchat_other_settings()
        for key in self._VRCHAT_OTHER_SETTING_KEYS:
            if key in payload:
                if not isinstance(payload[key], bool):
                    return web.json_response({"status": "error", "message": f"{key} must be a boolean"}, status=400)
                self._vrchat_other_settings[key] = payload[key]
        self._apply_vrchat_other_settings()
        try:
            local_store.merge(updates={"vrchatOtherSettings.v1": json.dumps(self._vrchat_other_settings)})
        except Exception:
            pass
        return web.json_response({"status": "ok", "settings": self.get_vrchat_other_settings()})

    async def vrchat_env_check_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if not self.is_pack_enabled("vrchat"):
            return web.json_response({"status": "ok", "warnings": []})
        warnings = await self._run_and_broadcast_vrchat_env_check()
        return web.json_response({"status": "ok", "warnings": warnings})

    async def osc_sensitive_filter_get_handler(self, request):
        """Return whether outbound OSC sensitive-phrase filtering is enabled."""
        return web.json_response({"enabled": osc_manager.get_sensitive_filter_enabled()})

    async def osc_sensitive_filter_set_handler(self, request):
        """Toggle filtering at the OSC-only output boundary."""
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "OSC sensitive word filter is locked by server config"},
                status=403,
            )
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict) or "enabled" not in payload:
            return web.json_response({"status": "error", "message": "Missing enabled field"}, status=400)
        if not isinstance(payload["enabled"], bool):
            return web.json_response({"status": "error", "message": "enabled must be a boolean"}, status=400)

        osc_manager.set_sensitive_filter_enabled(payload["enabled"])
        return web.json_response({
            "status": "ok",
            "enabled": osc_manager.get_sensitive_filter_enabled(),
        })

    async def osc_sensitive_filter_notice_get_handler(self, request):
        """Return whether the first-match OSC filter notice is suppressed."""
        return web.json_response({
            "disabled": not osc_manager.get_sensitive_filter_notice_enabled(),
        })

    async def osc_sensitive_filter_notice_set_handler(self, request):
        """Enable or suppress the startup-only OSC filter notice."""
        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "OSC sensitive word filter notice is locked by server config"},
                status=403,
            )
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict) or "disabled" not in payload:
            return web.json_response({"status": "error", "message": "Missing disabled field"}, status=400)
        if not isinstance(payload["disabled"], bool):
            return web.json_response({"status": "error", "message": "disabled must be a boolean"}, status=400)

        disabled = payload["disabled"]
        osc_manager.set_sensitive_filter_notice_enabled(not disabled)
        if disabled and not self._osc_sensitive_filter_notice_delivered:
            self._osc_sensitive_filter_notice_triggered = False
        return web.json_response({"status": "ok", "disabled": disabled})

    async def pause_handler(self, request):
        """暂停识别端点"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Pause is disabled by server config"},
                status=403
            )

        print("\n[Server] Received pause request...")
        # pause() -> stop() 会同步 join 会话/音频线程（最长约 4.5s），
        # 移出事件循环避免阻塞其他请求。
        async with self._session_lifecycle_lock():
            self._global_paused = True
            self._usage_limit_pause_kind = None
            paused = await asyncio.to_thread(self.session.pause)
            if self.provider_manager is not None:
                await self.provider_manager._sync_ipc(False)
            if getattr(self, "speak_session", None) is not None and self.speak_session.config.enabled:
                await self.speak_session.set_paused(True)
        await self._sync_ipc_osc_state()

        # 广播暂停状态给所有 WebSocket 客户端
        await self.broadcast_to_clients({
            "type": "recognition_paused",
            "paused": True,
            "listen_enabled": bool(self.listen_enabled),
            "speak_enabled": bool(getattr(self, "speak_session", None) and self.speak_session.config.enabled),
        })

        if paused:
            message = "Recognition paused"
        else:
            message = "Recognition already paused"

        return web.json_response({"status": "ok", "message": message})
    
    async def resume_handler(self, request):
        """恢复识别端点"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Resume is disabled by server config"},
                status=403
            )

        speak_on = bool(getattr(self, "speak_session", None) and self.speak_session.config.enabled)
        listen_active = self.effective_listen_enabled()
        if not listen_active and not speak_on:
            return web.json_response(
                {"status": "error", "code": "both_disabled", "message": "Both Listen and Speak switches are off"},
                status=409,
            )

        print("\n[Server] Received resume request...")
        async with self._session_lifecycle_lock():
            self._global_paused = False
            self._usage_limit_pause_kind = None
            if speak_on:
                await self.speak_session.set_paused(False)

            # When the Listen switch is off, keep Listen stopped
            # and only resume Speak.
            if not listen_active:
                await self.broadcast_to_clients({
                    "type": "recognition_paused",
                    "paused": False,
                    "listen_enabled": False,
                    "speak_enabled": speak_on,
                })
                return web.json_response({"status": "ok", "message": "Speak resumed"})

            get_api_key = self.get_api_key

            if not self.session.is_paused:
                # 即使已经运行，也确保状态同步
                await self.broadcast_to_clients({
                    "type": "recognition_paused",
                    "paused": False,
                    "listen_enabled": bool(self.listen_enabled),
                    "speak_enabled": speak_on,
                })
                return web.json_response({"status": "ok", "message": "Recognition already running"})

            try:
                api_key = get_api_key()
            except RuntimeError as error:
                print(f"[Server] Resume failed: {error}")
                return web.json_response({"status": "error", "message": str(error)}, status=500)

            loop = asyncio.get_event_loop()
            # Resume in the mode the user last applied (e.g. two_way via
            # /restart), not the boot-time env default.
            if self.provider_manager is not None:
                resume_translation = self.provider_manager.translation_mode
            else:
                resume_translation = getattr(self.session, "translation", None) or TRANSLATION_MODE
            try:
                resumed = await resume_session_when_stopped(
                    self.session,
                    api_key=api_key,
                    audio_format="pcm_s16le",
                    translation=resume_translation,
                    loop=loop,
                )
            except Exception as error:
                print(f"[Server] Resume failed: {error}")
                return web.json_response({"status": "error", "message": str(error)}, status=500)
            if resumed and self.provider_manager is not None:
                await self.provider_manager._sync_ipc(True)
            await self._sync_ipc_osc_state()

            # 广播恢复状态给所有 WebSocket 客户端
            await self.broadcast_to_clients({
                "type": "recognition_paused",
                "paused": False,
                "listen_enabled": bool(self.listen_enabled),
                "speak_enabled": speak_on,
            })

            if resumed:
                return web.json_response({"status": "ok", "message": "Recognition resumed"})

            # resume 请求失败但仍处于暂停状态，返回错误
            return web.json_response({"status": "error", "message": "Failed to resume recognition"}, status=500)

    async def listen_enabled_get_handler(self, request):
        return web.json_response({"status": "ok", "enabled": bool(self.listen_enabled)})

    async def listen_enabled_post_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Manual controls are locked"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        enabled = bool(payload.get("enabled")) if isinstance(payload, dict) and "enabled" in payload else (not self.listen_enabled)
        if not enabled and not self.is_pack_enabled("vrchat"):
            return self._vrchat_disabled_response()
        if enabled and self.is_pack_enabled("vrchat"):
            await self._ensure_listen_audio_source_system_for_vrchat()
        async with self._session_lifecycle_lock():
            if not enabled:
                await asyncio.to_thread(self.session.pause)
                if self.provider_manager is not None:
                    await self.provider_manager._sync_ipc(False)
            elif not self._global_paused and self.session.is_paused:
                try:
                    resumed = await resume_session_when_stopped(
                        self.session,
                        api_key=self.get_api_key(),
                        audio_format="pcm_s16le",
                        translation=(self.provider_manager.translation_mode if self.provider_manager is not None
                                     else getattr(self.session, "translation", None) or TRANSLATION_MODE),
                        loop=asyncio.get_running_loop(),
                    )
                    if not resumed:
                        raise RuntimeError("Failed to resume recognition")
                except Exception as err:
                    logger.warning("Failed to resume listen on toggle: %s", err)
                    return web.json_response({"status": "error", "message": str(err)}, status=500)
                if self.provider_manager is not None:
                    await self.provider_manager._sync_ipc(True)
            self.listen_enabled = enabled
            try:
                local_store.merge(updates={"listenEnabled": "true" if enabled else "false"})
            except Exception:
                logger.warning("Could not persist Listen switch", exc_info=True)
        await self._sync_ipc_osc_state()
        await self.broadcast_to_clients({
            "type": "listen_enabled",
            "paused": self._recognition_paused(),
            "enabled": bool(self.listen_enabled),
        })
        return web.json_response({"status": "ok", "enabled": bool(self.listen_enabled)})

    async def get_audio_source_handler(self, request):
        """获取当前音频源"""
        source = self.session.get_audio_source()
        payload = {"status": "ok", "source": source}
        if self._is_loopback_request(request) and hasattr(self.session, "get_audio_capture_settings"):
            payload["settings"] = self.session.get_audio_capture_settings()
            streamer = getattr(self.session, "audio_streamer", None)
            payload["capture_error"] = getattr(streamer, "capture_error", "")
            settings = payload["settings"]
            if (streamer is None and settings.get("desktop_enabled")
                    and settings.get("desktop_mode") == "window" and settings.get("window")):
                # Report a missing saved target even before recognition starts.
                import realtime_subtitle.audio.window_audio as window_audio
                try:
                    target = await asyncio.to_thread(window_audio.resolve_window, settings["window"], restore=True)
                except Exception as error:
                    logger.warning("Failed to resolve saved audio window: %s: %s", type(error).__name__, error)
                    target = None
                if not target:
                    payload["capture_error"] = "Selected audio window is unavailable"
        return web.json_response(payload)

    async def audio_windows_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        import realtime_subtitle.audio.window_audio as window_audio
        try:
            windows = await asyncio.to_thread(window_audio.list_windows)
        except Exception as error:
            logger.warning("Failed to enumerate audio windows: %s: %s", type(error).__name__, error)
            windows = []
        return web.json_response({"available": window_audio.supported(), "windows": windows})

    async def set_audio_source_handler(self, request):
        """切换音频源"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Audio source switching is disabled by server config"},
                status=403
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if isinstance(payload, dict) and "settings" in payload:
            incoming_settings = payload["settings"]
            if self.is_pack_enabled("vrchat") and isinstance(incoming_settings, dict):
                incoming_settings = {
                    **incoming_settings,
                    "desktop_enabled": True,
                    "microphone_enabled": False,
                }
            success, message = self.session.set_audio_capture_settings(incoming_settings, persist=True)
            if success and self.provider_manager is not None:
                self.provider_manager._capture_audio_preferences(self.session)
            if success:
                # Device IDs and window titles are only available via the loopback GET.
                await self.broadcast_to_clients({"type": "audio_source_changed"})
            return web.json_response({"status": "ok" if success else "error", "message": message,
                                      "source": self.session.get_audio_source(),
                                      "settings": self.session.get_audio_capture_settings()},
                                     status=200 if success else 400)

        if not isinstance(payload, dict) or "source" not in payload:
            return web.json_response({"status": "error", "message": "Missing 'source' field"}, status=400)

        source = payload.get("source")
        if not isinstance(source, str):
            return web.json_response({"status": "error", "message": "'source' must be a string"}, status=400)

        source = source.strip().lower()
        if source not in ("system", "microphone", "mix"):
            return web.json_response({"status": "error", "message": "Invalid audio source"}, status=400)

        if self.is_pack_enabled("vrchat") and source in ("microphone", "mix"):
            source = "system"

        success, message = self.session.set_audio_source(source)
        if success and self.provider_manager is not None:
            try:
                self.provider_manager.audio_source = self.session.get_audio_source()
            except Exception:
                self.provider_manager.audio_source = source
        if success:
            await self.broadcast_to_clients({"type": "audio_source_changed"})
        status_code = 200 if success else 400
        response = {
            "status": "ok" if success else "error",
            "message": message,
            "source": self.session.get_audio_source()
        }
        return web.json_response(response, status=status_code)

    def _microphone_payload(self) -> dict:
        data = list_microphone_devices()
        selected_id = ""
        if hasattr(self.session, "get_microphone_device_id"):
            selected_id = normalize_microphone_device_id(self.session.get_microphone_device_id())
        valid_ids = {str(item.get("id") or "") for item in data.get("devices", []) if isinstance(item, dict)}
        if data.get("available") and selected_id and selected_id not in valid_ids:
            selected_id = ""
            if hasattr(self.session, "set_microphone_device_id"):
                self.session.set_microphone_device_id("")
            if self.provider_manager is not None:
                self.provider_manager.microphone_device_id = ""
        data["selected_id"] = selected_id
        return data

    async def microphones_handler(self, request):
        """List available microphone devices for the settings UI."""
        payload = await asyncio.to_thread(self._microphone_payload)
        payload["status"] = "ok"
        return web.json_response(payload)

    def _output_device_payload(self) -> dict:
        data = list_output_devices()
        selected_id = ""
        if hasattr(self.session, "get_output_device_id"):
            selected_id = normalize_output_device_id(self.session.get_output_device_id())
        valid_ids = {str(item.get("id") or "") for item in data.get("devices", []) if isinstance(item, dict)}
        if data.get("available") and selected_id and selected_id not in valid_ids:
            selected_id = ""
            if hasattr(self.session, "set_output_device_id"):
                self.session.set_output_device_id("")
            if self.provider_manager is not None:
                self.provider_manager.output_device_id = ""
        data["selected_id"] = selected_id
        return data

    async def output_devices_handler(self, request):
        payload = await asyncio.to_thread(self._output_device_payload)
        payload["status"] = "ok"
        return web.json_response(payload)

    async def output_device_set_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Output device switching is disabled by server config"}, status=403
            )
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        device_id = normalize_output_device_id(payload.get("id"))
        devices = self._output_device_payload().get("devices") or []
        known_ids = {str(device.get("id") or "") for device in devices if isinstance(device, dict)}
        if known_ids and device_id and device_id not in known_ids:
            device_id = ""  # A stale persisted choice always falls back to current default.
        if not hasattr(self.session, "set_output_device_id"):
            return web.json_response({"status": "error", "message": "Output device switching is unavailable"}, status=503)
        success, message = self.session.set_output_device_id(device_id)
        if success and self.provider_manager is not None:
            self.provider_manager.output_device_id = device_id
        return web.json_response({
            "status": "ok" if success else "error", "message": message,
            "id": self.session.get_output_device_id(),
        }, status=200 if success else 400)

    async def microphone_device_get_handler(self, request):
        """Get the selected microphone device."""
        payload = self._microphone_payload()
        payload["status"] = "ok"
        return web.json_response(payload)

    async def microphone_device_set_handler(self, request):
        """Set the selected microphone device."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Microphone device switching is disabled by server config"},
                status=403,
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        device_id = normalize_microphone_device_id(payload.get("id"))
        if device_id:
            devices = self._microphone_payload().get("devices") or []
            known_ids = {str(device.get("id") or "") for device in devices if isinstance(device, dict)}
            if known_ids and device_id not in known_ids:
                device_id = ""  # A stale persisted choice always falls back to current default.

        if not hasattr(self.session, "set_microphone_device_id"):
            return web.json_response(
                {"status": "error", "message": "Microphone device switching is unavailable"},
                status=503,
            )

        success, message = self.session.set_microphone_device_id(device_id)
        if success and self.provider_manager is not None:
            try:
                self.provider_manager.microphone_device_id = normalize_microphone_device_id(
                    self.session.get_microphone_device_id()
                )
            except Exception:
                self.provider_manager.microphone_device_id = device_id
        status_code = 200 if success else 400
        return web.json_response({
            "status": "ok" if success else "error",
            "message": message,
            "id": self.session.get_microphone_device_id(),
        }, status=status_code)

    async def window_on_top_get_handler(self, request):
        return web.json_response({
            "status": "ok",
            "on_top": bool(getattr(self, "window_on_top_state", True)),
            "available": callable(getattr(self, "window_on_top_callback", None)),
        })

    async def window_on_top_handler(self, request):
        """切换窗口始终置顶状态（仅 WebView 模式有效）"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict) or "on_top" not in payload:
            return web.json_response({"status": "error", "message": "Missing 'on_top' field"}, status=400)

        on_top = bool(payload.get("on_top"))
        self.window_on_top_state = on_top

        if not callable(self.window_on_top_callback):
            return web.json_response({"status": "ignored", "on_top": on_top, "message": "Window on-top control unavailable"})

        try:
            applied = bool(self.window_on_top_callback(on_top))
            await self.broadcast_to_clients({"type": "window_on_top", "on_top": on_top})
            return web.json_response({"status": "ok", "on_top": on_top, "applied": applied})
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    async def window_theme_get_handler(self, request):
        return web.json_response({
            "status": "ok",
            "dark": bool(getattr(self, "window_theme_dark", True)),
        })

    async def window_theme_handler(self, request):
        """Toggle the native main-window title bar between dark and light."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if "dark" in payload:
            dark = bool(payload.get("dark"))
        elif isinstance(payload.get("theme"), str):
            dark = payload.get("theme").strip().lower() != "light"
        else:
            return web.json_response({"status": "error", "message": "Missing 'dark' field"}, status=400)

        self.window_theme_dark = dark
        if not callable(getattr(self, "window_theme_callback", None)):
            return web.json_response({"status": "ignored", "dark": dark})
        try:
            applied = bool(self.window_theme_callback(dark))
            return web.json_response({"status": "ok", "dark": dark, "applied": applied})
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    async def open_settings_handler(self, request):
        """Open or focus the dedicated desktop Settings window (loopback only)."""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Settings disabled by server config"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        section = str((payload.get("section") if isinstance(payload, dict) else "") or "listen").strip().lower()
        if section not in ("listen", "speak", "output", "obs", "transcript", "models", "packs", "account", "announcements", "about"):
            section = "listen"
        focus = str((payload.get("focus") if isinstance(payload, dict) else "") or "").strip().lower()
        if focus not in ("max_session", "max_same_lang"):
            focus = ""
        target_hash = f"{section}?focus={focus}" if focus else section
        cb = getattr(self, "open_settings_callback", None)
        if callable(cb):
            try:
                if focus:
                    try:
                        opened = bool(cb(section, focus=focus))
                    except TypeError:
                        opened = bool(cb(section))
                else:
                    opened = bool(cb(section))
                if opened:
                    nav_frame = {"type": "settings_navigate", "section": section}
                    if focus:
                        nav_frame["focus"] = focus
                    await self.broadcast_to_clients(nav_frame)
                return web.json_response({
                    "status": "ok",
                    "opened": opened,
                    "section": section,
                    "focus": focus,
                    "url": f"/settings#{target_hash}",
                })
            except Exception as error:
                logger.warning("Failed to open native settings window: %s", error)
        return web.json_response({
            "status": "ok",
            "opened": False,
            "section": section,
            "focus": focus,
            "url": f"/settings#{target_hash}",
        })

    async def settings_open_login_handler(self, request):
        if LOCK_MANUAL_CONTROLS or not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "forbidden"}, status=403)
        if not config.RELAY_AVAILABLE or getattr(self, "offline_mode", False):
            return web.json_response({"status": "error", "message": "Hosted mode unavailable"}, status=409)
        await self.broadcast_to_clients({"type": "settings_open_login"})
        return web.json_response({"status": "ok"})

    async def settings_unsaved_discarded_handler(self, request):
        if LOCK_MANUAL_CONTROLS or not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "forbidden"}, status=403)
        await self.broadcast_to_clients({"type": "settings_unsaved_discarded"})
        return web.json_response({"status": "ok"})

    async def speak_config_get_handler(self, request):
        if getattr(self, "speak_session", None) is None:
            return web.json_response({"status": "error", "message": "Speak session unavailable"}, status=503)
        state = await self._speak_full_state_async()
        return web.json_response({"status": "ok", **state})

    @staticmethod
    def _vrchat_disabled_response():
        return web.json_response({
            "status": "error", "code": "vrchat_pack_disabled",
            "message": "VRChat feature pack is disabled",
        }, status=409)

    async def speak_config_post_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Manual controls are locked"}, status=403)
        if getattr(self, "speak_session", None) is None:
            return web.json_response({"status": "error", "message": "Speak session unavailable"}, status=503)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
        if getattr(self, "offline_mode", False):
            if patch.get("asr_provider", "local") != "local" or "gemini_api_key" in patch:
                return web.json_response({
                    "status": "error", "message": "Offline mode requires local recognition",
                }, status=409)
            patch["asr_provider"] = "local"
        if "gemini_api_key" in patch and self.provider_manager is not None:
            key = str(patch.pop("gemini_api_key") or "").strip()
            if key:
                ok, error = await asyncio.to_thread(self._validate_provider_key, "gemini", key)
                if not ok:
                    return web.json_response({"status": "error", "message": error}, status=400)
            # Empty means explicitly cleared. The saved settings still contain
            # the old key until the browser receives this response.
            self.provider_manager.runtime_keys["gemini"] = key
        if self.speak_session.get_status_payload()["paused"] != self._global_paused:
            await self.speak_session.set_paused(self._global_paused)
        # Key validation and pause synchronization may have yielded to a pack change.
        if patch.get("enabled") and not self.is_pack_enabled("vrchat"):
            return self._vrchat_disabled_response()
        if patch.get("enabled"):
            await self._ensure_listen_audio_source_system_for_vrchat()
        state = await self.speak_session.apply_config(patch)
        if "enabled" in patch:
            self._persist_vrchat_speak_enabled(self.speak_session.config.enabled)
            if self.speak_session.config.enabled:
                self._schedule_vrchat_env_check()
        return web.json_response({"status": "ok", **state})

    async def speak_toggle_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Manual controls are locked"}, status=403)
        if getattr(self, "speak_session", None) is None:
            return web.json_response({"status": "error", "message": "Speak session unavailable"}, status=503)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        enabled = bool(payload.get("enabled")) if isinstance(payload, dict) and "enabled" in payload else (not self.speak_session.config.enabled)
        if self.speak_session.get_status_payload()["paused"] != self._global_paused:
            await self.speak_session.set_paused(self._global_paused)
        if enabled and not self.is_pack_enabled("vrchat"):
            return self._vrchat_disabled_response()
        if enabled:
            await self._ensure_listen_audio_source_system_for_vrchat()
        if enabled and getattr(self, "offline_mode", False):
            state = await self.speak_session.apply_config({"enabled": True, "asr_provider": "local"})
        else:
            state = await self.speak_session.toggle(enabled)
        self._persist_vrchat_speak_enabled(self.speak_session.config.enabled)
        if self.speak_session.config.enabled:
            self._schedule_vrchat_env_check()
        return web.json_response({"status": "ok", **state})

    async def speak_target_language_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Manual controls are locked"}, status=403)
        if getattr(self, "speak_session", None) is None:
            return web.json_response({"status": "error", "message": "Speak session unavailable"}, status=503)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        lang = str((payload.get("target_language") if isinstance(payload, dict) else "") or "").strip()
        if not lang:
            return web.json_response({"status": "error", "message": "Missing target_language"}, status=400)
        state = await self.speak_session.set_target_language(lang)
        return web.json_response({"status": "ok", **state})

    async def speak_status_handler(self, request):
        if getattr(self, "speak_session", None) is None:
            return web.json_response({"status": "error", "message": "Speak session unavailable"}, status=503)
        state = await self._speak_full_state_async()
        return web.json_response({"status": "ok", **state})

    async def desktop_shortcut_get_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        try:
            return web.json_response(desktop_shortcut.get_shortcut_status())
        except desktop_shortcut.DesktopShortcutError as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    async def desktop_shortcut_post_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict) or payload.get("action") != "create":
            return web.json_response({"status": "error", "message": "Invalid shortcut action"}, status=400)
        try:
            result = desktop_shortcut.create_desktop_shortcut()
            status = 200 if result.get("created") else 503
            return web.json_response(result, status=status)
        except desktop_shortcut.DesktopShortcutError as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    def get_custom_font_path(self) -> str | None:
        import sys
        if getattr(sys, 'frozen', False):
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            return os.path.join(exe_dir, "NotoSansCJK-Regular.ttc")
        else:
            return os.path.join(os.getcwd(), "NotoSansCJK-Regular.ttc")

    def check_custom_font_exists(self) -> bool:
        font_path = self.get_custom_font_path()
        return font_path is not None and os.path.exists(font_path)

    async def custom_font_file_handler(self, request):
        """Serve the custom font file if it exists, fallback to static version, or return 404."""
        font_path = self.get_custom_font_path()
        if font_path and os.path.exists(font_path):
            return web.FileResponse(font_path)
        
        # Fallback to static folder version
        static_font_path = get_resource_path(os.path.join('static', 'fonts', 'NotoSansCJK-Regular.ttc'))
        if os.path.exists(static_font_path):
            return web.FileResponse(static_font_path)
        
        return web.HTTPNotFound()

    @staticmethod
    def _normalize_ui_language(value) -> str:
        raw = str(value or "").strip().lower()
        return raw if raw in ("en", "zh", "ja", "ko", "ru", "es", "pt") else "auto"

    async def ui_language_get_handler(self, request):
        """Return the saved UI language preference ('auto' or language code)."""
        return web.json_response({"language": self.ui_language})

    async def ui_language_post_handler(self, request):
        """Update UI language preference, persist it, and broadcast to connected clients."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        language = self._normalize_ui_language(payload.get("language"))
        self.ui_language = language
        try:
            local_store.merge(updates={"uiLanguage": language})
        except Exception as e:
            logger.warning(f"Failed to persist uiLanguage: {e}")

        await self.broadcast_to_clients({
            "type": "ui_language",
            "language": language,
        })
        return web.json_response({"status": "ok", "language": language})

    async def subtitle_font_get_handler(self, request):
        """Return the current subtitle font preference for native overlay clients."""
        return web.json_response({
            "use_bundled_cjk_fonts": bool(self.use_bundled_cjk_fonts and self.check_custom_font_exists()),
        })

    async def subtitle_font_post_handler(self, request):
        """Update subtitle font preference and broadcast it to connected windows."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        enabled = bool(payload.get("use_bundled_cjk_fonts"))
        if enabled and not self.check_custom_font_exists():
            enabled = False

        self.use_bundled_cjk_fonts = enabled
        await self.broadcast_to_clients({
            "type": "subtitle_font_preference",
            "use_bundled_cjk_fonts": enabled,
        })
        return web.json_response({"status": "ok", "use_bundled_cjk_fonts": enabled})

    async def subtitle_font_download_handler(self, request):
        """Start downloading Noto Sans CJK when the local font file is missing."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        from realtime_subtitle.core import font_download as font_downloader

        try:
            outcome = font_downloader.start_download(self.get_custom_font_path())
        except font_downloader.FontDownloadBusy as error:
            return web.json_response(
                {"status": "error", "code": "download_busy", "message": str(error)},
                status=409,
            )
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)
        progress = font_downloader.get_progress()
        progress["available"] = self.check_custom_font_exists()
        return web.json_response({
            "status": "ok",
            "already": outcome == "already",
            "download": progress,
        })

    async def subtitle_font_download_progress_handler(self, request):
        from realtime_subtitle.core import font_download as font_downloader

        progress = font_downloader.get_progress()
        progress["available"] = self.check_custom_font_exists()
        return web.json_response({"status": "ok", "download": progress})

    async def subtitle_font_download_cancel_handler(self, request):
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        from realtime_subtitle.core import font_download as font_downloader

        return web.json_response({
            "status": "ok",
            "cancelled": font_downloader.cancel_download(),
        })

    def _load_initial_feature_packs(self, stored_settings):
        default_upgrade = {
            "vrchat": True,
            "learning": True,
            "obs": False,
            "transcript": False,
        }
        default_new = {pack_id: False for pack_id in FEATURE_PACK_IDS}
        raw = stored_settings.get("featurePacks.v1") if isinstance(stored_settings, dict) else None
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    is_upgrade = bool(parsed.get("isUpgrade"))
                    confirmed = bool(parsed.get("confirmed"))
                    fallback = default_upgrade if (is_upgrade and not confirmed) else default_new
                    enabled = parsed.get("enabled") if isinstance(parsed.get("enabled"), dict) else {}
                    return {
                        pack_id: bool(enabled[pack_id]) if isinstance(enabled.get(pack_id), bool) else fallback[pack_id]
                        for pack_id in FEATURE_PACK_IDS
                    }
            except Exception:
                pass
        if isinstance(stored_settings, dict) and len(stored_settings) > 0:
            return dict(default_upgrade)
        return dict(default_new)

    def get_feature_packs_state(self):
        packs = getattr(self, "feature_packs", None)
        if isinstance(packs, dict):
            return dict(packs)
        return {pack_id: False for pack_id in FEATURE_PACK_IDS}

    def is_pack_enabled(self, pack_id):
        packs = getattr(self, "feature_packs", None)
        return bool(packs.get(pack_id, False)) if isinstance(packs, dict) else False

    async def feature_packs_get_handler(self, request):
        """Return the current enabled state of feature packs."""
        return web.json_response({"status": "ok", "packs": self.get_feature_packs_state()})

    async def feature_packs_post_handler(self, request):
        """Update enabled state of feature packs and broadcast it to connected windows."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if "packs" in payload:
            raw_packs = payload.get("packs")
        else:
            raw_packs = {k: v for k, v in payload.items() if k != "learning_languages"}
        if not isinstance(raw_packs, dict) or not raw_packs:
            return web.json_response({"status": "error", "message": "Invalid packs payload"}, status=400)

        unknown_keys = [k for k in raw_packs if k not in FEATURE_PACK_IDS]
        if unknown_keys:
            return web.json_response(
                {"status": "error", "message": f"Unknown feature pack(s): {', '.join(map(str, unknown_keys))}"},
                status=400,
            )
        invalid_values = [k for k, v in raw_packs.items() if not isinstance(v, bool)]
        if invalid_values:
            return web.json_response(
                {"status": "error", "message": f"Invalid feature pack value(s): {', '.join(invalid_values)}"},
                status=400,
            )

        explicit_confirmed = payload.get("confirmed")
        try:
            existing_raw = local_store.load().get("featurePacks.v1")
            stored_record = json.loads(existing_raw) if isinstance(existing_raw, str) else {}
            if not isinstance(stored_record, dict):
                stored_record = {}
        except Exception:
            stored_record = {}

        # A startup sync from an unconfirmed window must never mark the record
        # confirmed or overwrite a choice already confirmed in another window.
        if explicit_confirmed is False and stored_record.get("confirmed") is True:
            return web.json_response({"status": "ok", "packs": self.get_feature_packs_state()})

        was_vrchat = self.is_pack_enabled("vrchat")
        for pack_id, enabled in raw_packs.items():
            self.feature_packs[pack_id] = enabled

        packs_state = self.get_feature_packs_state()
        stored_record["version"] = 1
        if explicit_confirmed is False:
            stored_record["confirmed"] = False
            if isinstance(payload.get("isUpgrade"), bool) and "isUpgrade" not in stored_record:
                stored_record["isUpgrade"] = payload["isUpgrade"]
        else:
            stored_record["confirmed"] = True
        stored_record["enabled"] = dict(packs_state)
        try:
            local_store.merge(updates={"featurePacks.v1": json.dumps(stored_record)})
        except Exception:
            pass
        now_vrchat = bool(packs_state.get("vrchat"))
        # The dedicated Speak stream is only available with the VRChat pack.
        # Turning VRChat pack off/on must preserve the saved Listen and Speak
        # toggle states for when VRChat pack is re-enabled.
        speak = getattr(self, "speak_session", None)
        if was_vrchat and not now_vrchat:
            if speak is not None:
                self._persist_vrchat_speak_enabled(speak.config.enabled)
                if speak.config.enabled:
                    await speak.toggle(False)
            # In unified mode (VRChat pack off), recognition is always enabled
            # unless globally paused — resume without touching saved listen_enabled.
            if (
                not self.listen_enabled
                and not self._global_paused
                and self.session is not None
                and getattr(self.session, "is_paused", False)
            ):
                async with self._session_lifecycle_lock():
                    try:
                        resumed = await resume_session_when_stopped(
                            self.session,
                            api_key=self.get_api_key(),
                            audio_format="pcm_s16le",
                            translation=(
                                self.provider_manager.translation_mode
                                if self.provider_manager is not None
                                else getattr(self.session, "translation", None) or TRANSLATION_MODE
                            ),
                            loop=asyncio.get_running_loop(),
                        )
                        if resumed and self.provider_manager is not None:
                            await self.provider_manager._sync_ipc(True)
                    except Exception as err:
                        logger.warning("Could not auto-resume unified stream on VRChat pack off: %s", err)
        elif now_vrchat:
            # In VRChat split mode: keep Listen off microphone so Speak owns mic,
            # and restore saved Listen & Speak states when re-entering split mode.
            await self._ensure_listen_audio_source_system_for_vrchat()
            if not was_vrchat:
                if (
                    not self.listen_enabled
                    and self.session is not None
                    and not getattr(self.session, "is_paused", True)
                ):
                    async with self._session_lifecycle_lock():
                        await asyncio.to_thread(self.session.pause)
                        if self.provider_manager is not None:
                            await self.provider_manager._sync_ipc(False)
                if self._saved_vrchat_speak_enabled:
                    await self._restore_speak()
        elif not now_vrchat and speak is not None and speak.config.enabled:
            await speak.toggle(False)
        self.transcript_recorder.set_pack_enabled(packs_state.get("transcript", False))
        if self.session is not None and hasattr(self.session, "set_vrchat_pack_enabled"):
            self.session.set_vrchat_pack_enabled(packs_state.get("vrchat", False))
        if was_vrchat != now_vrchat:
            await self._sync_ipc_osc_state()
        self.feature_usage.report_packs_changed()
        await self.broadcast_to_clients({
            "type": "feature_packs",
            "packs": packs_state,
        })
        if isinstance(payload.get("learning_languages"), dict):
            self._update_learning_languages(payload["learning_languages"])
            await self.broadcast_to_clients({
                "type": "learning_languages",
                "languages": self.get_learning_languages_state(),
                "initialized": True,
            })
        return web.json_response({"status": "ok", "packs": packs_state})

    def _load_initial_learning_languages(self, stored_settings):
        default_state = {lang: True for lang in LEARNING_LANGUAGES}
        raw = stored_settings.get("learningLanguages.v1") if isinstance(stored_settings, dict) else None
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    has_any = any(isinstance(parsed.get(lang), bool) for lang in LEARNING_LANGUAGES)
                    if has_any:
                        return {
                            lang: bool(parsed[lang]) if isinstance(parsed.get(lang), bool) else True
                            for lang in LEARNING_LANGUAGES
                        }, True
            except Exception:
                pass
        return default_state, False

    def _update_learning_languages(self, raw_langs):
        for lang in LEARNING_LANGUAGES:
            if lang in raw_langs and isinstance(raw_langs[lang], bool):
                self.learning_languages[lang] = raw_langs[lang]
        self._learning_languages_initialized = True

    def get_learning_languages_state(self):
        return dict(self.learning_languages)

    def is_learning_language_enabled(self, lang):
        return bool(self.learning_languages.get(lang, False))

    async def learning_languages_get_handler(self, request):
        """Return the current enabled state of per-language learning annotations."""
        return web.json_response({
            "status": "ok",
            "languages": self.get_learning_languages_state(),
            "initialized": bool(getattr(self, "_learning_languages_initialized", False)),
        })

    async def learning_languages_post_handler(self, request):
        """Update per-language learning annotation toggles and broadcast to connected windows."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        raw_langs = payload.get("languages") if "languages" in payload else payload
        if not isinstance(raw_langs, dict):
            return web.json_response({"status": "error", "message": "Invalid languages payload"}, status=400)

        self._update_learning_languages(raw_langs)
        langs_state = self.get_learning_languages_state()
        try:
            local_store.merge(updates={"learningLanguages.v1": json.dumps(langs_state)})
        except Exception:
            pass
        await self.broadcast_to_clients({
            "type": "learning_languages",
            "languages": langs_state,
            "initialized": True,
        })
        return web.json_response({
            "status": "ok",
            "languages": langs_state,
            "initialized": True,
        })

    async def transcript_status_get_handler(self, request):
        """Return current transcript buffer status (count, has_entries, pack_enabled, run_active)."""
        return web.json_response({
            "status": "ok",
            **self.transcript_recorder.get_status(),
        })

    async def transcript_settings_get_handler(self, request):
        """Return transcript auto-save settings and desktop dialog availability."""
        return web.json_response({
            "status": "ok",
            "settings": self.transcript_recorder.get_settings(),
            "desktop_available": bool(
                self._is_loopback_request(request) and self.transcript_dialogs_available()
            ),
        })

    async def transcript_settings_post_handler(self, request):
        """Update transcript auto-save settings (auto_save, format, directory)."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        auto_save = None
        if "auto_save" in payload or "autoSave" in payload:
            raw_auto = payload.get("auto_save", payload.get("autoSave"))
            if not isinstance(raw_auto, bool):
                return web.json_response({"status": "error", "message": "'auto_save' must be a boolean"}, status=400)
            auto_save = raw_auto

        fmt = None
        if "format" in payload and payload.get("format") is not None:
            fmt = str(payload.get("format"))

        directory = None
        if "directory" in payload and payload.get("directory") is not None:
            directory = str(payload.get("directory"))

        try:
            updated = await asyncio.to_thread(
                self.transcript_recorder.update_settings,
                auto_save=auto_save,
                format=fmt,
                directory=directory,
            )
            return web.json_response({"status": "ok", "settings": updated})
        except ValueError as error:
            return web.json_response({"status": "error", "message": str(error)}, status=400)
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    async def transcript_export_handler(self, request):
        """Open native Save As dialog and export the current run's transcript."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not self.transcript_dialogs_available():
            return web.json_response(
                {"status": "error", "message": "Desktop save dialog unavailable"},
                status=403,
            )

        if not self.transcript_recorder.has_entries():
            return web.json_response(
                {"status": "error", "message": "No transcript entries to export"},
                status=400,
            )

        requested_fmt = None
        try:
            payload = await request.json()
            if isinstance(payload, dict) and payload.get("format"):
                raw_fmt = str(payload.get("format")).strip().lower()
                if raw_fmt in ("srt", "txt"):
                    requested_fmt = raw_fmt
        except Exception:
            pass

        settings = self.transcript_recorder.get_settings()
        suggested_name = self.transcript_recorder.suggest_export_filename(requested_fmt)
        loop = asyncio.get_running_loop()
        try:
            chosen = await loop.run_in_executor(
                None,
                self.transcript_save_dialog_callback,
                settings["directory"],
                suggested_name,
            )
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

        if isinstance(chosen, (list, tuple)):
            chosen = chosen[0] if chosen else None
        chosen_path = str(chosen or "").strip()
        if not chosen_path:
            return web.json_response({"status": "cancelled"})

        try:
            result = await asyncio.to_thread(
                self.transcript_recorder.export_to_file,
                chosen_path,
                requested_fmt,
            )
            return web.json_response({"status": "ok", **result})
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    async def transcript_folder_handler(self, request):
        """Open native Folder dialog and update transcript save directory."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not callable(self.transcript_folder_dialog_callback):
            return web.json_response(
                {"status": "error", "message": "Desktop folder dialog unavailable"},
                status=403,
            )

        settings = self.transcript_recorder.get_settings()
        loop = asyncio.get_running_loop()
        try:
            chosen = await loop.run_in_executor(
                None,
                self.transcript_folder_dialog_callback,
                settings["directory"],
            )
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

        if isinstance(chosen, (list, tuple)):
            chosen = chosen[0] if chosen else None
        chosen_dir = str(chosen or "").strip()
        if not chosen_dir:
            return web.json_response({
                "status": "ok",
                "cancelled": True,
                "settings": settings,
            })

        try:
            updated = await asyncio.to_thread(
                self.transcript_recorder.update_settings,
                directory=chosen_dir,
            )
            return web.json_response({
                "status": "ok",
                "cancelled": False,
                "directory": updated["directory"],
                "settings": updated,
            })
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    @staticmethod
    def _open_directory_in_os(target_dir: str) -> None:
        import subprocess
        import sys

        os.makedirs(target_dir, exist_ok=True)
        if os.name == "nt":
            os.startfile(target_dir)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target_dir])
        else:
            subprocess.Popen(["xdg-open", target_dir])

    async def transcript_open_folder_handler(self, request):
        """Open the configured transcript directory in the OS file explorer."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        target_dir = self.transcript_recorder.get_settings()["directory"]
        try:
            open_callback = getattr(self, "transcript_open_folder_callback", None)
            if callable(open_callback):
                await asyncio.to_thread(os.makedirs, target_dir, exist_ok=True)
                await asyncio.to_thread(open_callback, target_dir)
            else:
                await asyncio.to_thread(self._open_directory_in_os, target_dir)
            return web.json_response({"status": "ok", "directory": target_dir})
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    @staticmethod
    def _normalize_obs_int(value, minimum: int, maximum: int, default: int) -> int:
        if isinstance(value, bool) or value is None or value == "":
            return default
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(numeric):
            return default
        return max(minimum, min(maximum, int(round(numeric))))

    @staticmethod
    def _normalize_obs_font_size(value) -> int:
        return WebServer._normalize_obs_int(value, OBS_FONT_SIZE_MIN, OBS_FONT_SIZE_MAX, OBS_FONT_SIZE_DEFAULT)

    @staticmethod
    def _normalize_obs_enum(value, valid_values, default: str) -> str:
        if not isinstance(value, str):
            return default
        normalized = value.strip().lower()
        return normalized if normalized in valid_values else default

    @staticmethod
    def _normalize_obs_display_content(value) -> str:
        return WebServer._normalize_obs_enum(value, OBS_DISPLAY_MODES, "both")

    @staticmethod
    def _normalize_obs_bool(value, default: bool) -> bool:
        return value if isinstance(value, bool) else default

    @staticmethod
    def _normalize_obs_hex_color(value, default: str) -> str:
        if not isinstance(value, str):
            return default
        trimmed = value.strip()
        return trimmed.lower() if OBS_HEX_COLOR_RE.match(trimmed) else default

    @staticmethod
    def _pick_obs_field(source: dict, snake_key: str, camel_key: str):
        if snake_key in source:
            return True, source[snake_key]
        if camel_key in source:
            return True, source[camel_key]
        return False, None

    def _normalize_obs_settings(self, raw) -> dict:
        source = raw if isinstance(raw, dict) else {}
        result = dict(OBS_SETTINGS_DEFAULTS)

        for snake_key, (camel_key, minimum, maximum, default) in OBS_INT_SPECS.items():
            present, raw_val = self._pick_obs_field(source, snake_key, camel_key)
            if present:
                result[snake_key] = self._normalize_obs_int(raw_val, minimum, maximum, default)

        for snake_key, (camel_key, valid_values, default) in OBS_ENUM_SPECS.items():
            present, raw_val = self._pick_obs_field(source, snake_key, camel_key)
            if present:
                result[snake_key] = self._normalize_obs_enum(raw_val, valid_values, default)

        for snake_key, (camel_key, default) in OBS_BOOL_SPECS.items():
            present, raw_val = self._pick_obs_field(source, snake_key, camel_key)
            if present:
                result[snake_key] = self._normalize_obs_bool(raw_val, default)

        for snake_key, (camel_key, default) in OBS_COLOR_SPECS.items():
            present, raw_val = self._pick_obs_field(source, snake_key, camel_key)
            if present:
                result[snake_key] = self._normalize_obs_hex_color(raw_val, default)

        return result

    def _load_initial_obs_settings(self, stored_settings) -> dict:
        raw = stored_settings.get("obsSettings.v1") if isinstance(stored_settings, dict) else None
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return self._normalize_obs_settings(parsed)
            except Exception:
                pass
        elif isinstance(raw, dict):
            return self._normalize_obs_settings(raw)
        return self._normalize_obs_settings(None)

    def get_obs_settings(self) -> dict:
        return self._normalize_obs_settings(getattr(self, "obs_settings", None))

    def _obs_build_frame(self) -> dict:
        return {
            "type": "obs_build",
            "build": self.obs_build_version,
        }

    def _obs_settings_frame(self) -> dict:
        return {
            "type": "obs_settings",
            "settings": self.get_obs_settings(),
        }

    def _obs_url_for_request(self, request) -> str:
        port = getattr(self, "actual_port", None)
        if isinstance(port, int) and not isinstance(port, bool) and port > 0:
            return f"http://127.0.0.1:{port}/obs"
        url_port = None
        url_obj = getattr(request, "url", None)
        if url_obj is not None:
            url_port = getattr(url_obj, "port", None)
        if not url_port:
            host = str(getattr(request, "host", "") or "").strip()
            if host.startswith("["):
                closing = host.find("]")
                if closing != -1 and len(host) > closing + 2 and host[closing + 1] == ":":
                    candidate = host[closing + 2:]
                    if candidate.isdigit():
                        url_port = int(candidate)
            elif ":" in host:
                candidate = host.rsplit(":", 1)[1]
                if candidate.isdigit():
                    url_port = int(candidate)
        if isinstance(url_port, int) and url_port > 0:
            return f"http://127.0.0.1:{url_port}/obs"
        return "http://127.0.0.1/obs"

    def _copy_text_to_clipboard(self, text: str) -> None:
        callback = getattr(self, "clipboard_callback", None)
        if callable(callback):
            callback(text)
            return

        import subprocess
        import sys

        if os.name == "nt":
            import ctypes

            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            user32.OpenClipboard.argtypes = [ctypes.c_void_p]
            user32.OpenClipboard.restype = ctypes.c_bool
            user32.CloseClipboard.argtypes = []
            user32.CloseClipboard.restype = ctypes.c_bool
            user32.EmptyClipboard.argtypes = []
            user32.EmptyClipboard.restype = ctypes.c_bool
            user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
            user32.SetClipboardData.restype = ctypes.c_void_p
            kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.restype = ctypes.c_bool
            kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
            kernel32.GlobalFree.restype = ctypes.c_void_p

            if not user32.OpenClipboard(None):
                raise RuntimeError("Failed to open Windows clipboard")
            h_mem = None
            try:
                user32.EmptyClipboard()
                encoded = text.encode("utf-16-le") + b"\x00\x00"
                h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
                if not h_mem:
                    raise RuntimeError("Failed to allocate clipboard memory")
                ptr = kernel32.GlobalLock(h_mem)
                if not ptr:
                    raise RuntimeError("Failed to lock clipboard memory")
                try:
                    ctypes.memmove(ptr, encoded, len(encoded))
                finally:
                    kernel32.GlobalUnlock(h_mem)
                if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                    raise RuntimeError("Failed to set clipboard data")
                h_mem = None  # Ownership transferred to clipboard.
            finally:
                if h_mem:
                    kernel32.GlobalFree(h_mem)
                user32.CloseClipboard()
            return

        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return

        for cmd in (
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), check=True)
                return
            except FileNotFoundError:
                continue
        raise RuntimeError("No clipboard utility available")

    async def obs_handler(self, request):
        """Serve the standalone transparent OBS browser source page."""
        obs_path = get_resource_path(os.path.join('static', 'obs.html'))
        return web.FileResponse(
            obs_path,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    async def obs_settings_get_handler(self, request):
        """Return current OBS subtitle overlay settings and OBS URL."""
        return web.json_response({
            "status": "ok",
            "settings": self.get_obs_settings(),
            "desktop_available": bool(
                self._is_loopback_request(request) and self.desktop_window_available()
            ),
            "obs_url": self._obs_url_for_request(request),
        })

    async def obs_settings_post_handler(self, request):
        """Update OBS subtitle overlay settings and broadcast to connected clients."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        current = self.get_obs_settings()

        for snake_key, (camel_key, minimum, maximum, _) in OBS_INT_SPECS.items():
            present, raw_val = self._pick_obs_field(payload, snake_key, camel_key)
            if not present:
                continue
            if isinstance(raw_val, bool) or raw_val is None or raw_val == "":
                return web.json_response({"status": "error", "message": f"'{snake_key}' must be numeric"}, status=400)
            try:
                numeric_val = float(raw_val)
            except (TypeError, ValueError):
                return web.json_response({"status": "error", "message": f"'{snake_key}' must be numeric"}, status=400)
            if not math.isfinite(numeric_val):
                return web.json_response({"status": "error", "message": f"'{snake_key}' must be numeric"}, status=400)
            current[snake_key] = max(minimum, min(maximum, int(round(numeric_val))))

        for snake_key, (camel_key, valid_values, _) in OBS_ENUM_SPECS.items():
            present, raw_val = self._pick_obs_field(payload, snake_key, camel_key)
            if not present:
                continue
            if not isinstance(raw_val, str):
                return web.json_response(
                    {"status": "error", "message": f"'{snake_key}' must be a string"},
                    status=400,
                )
            normalized_val = raw_val.strip().lower()
            if normalized_val not in valid_values:
                return web.json_response(
                    {"status": "error", "message": f"Invalid '{snake_key}' value"},
                    status=400,
                )
            current[snake_key] = normalized_val

        for snake_key, (camel_key, _) in OBS_BOOL_SPECS.items():
            present, raw_val = self._pick_obs_field(payload, snake_key, camel_key)
            if not present:
                continue
            if not isinstance(raw_val, bool):
                return web.json_response(
                    {"status": "error", "message": f"'{snake_key}' must be a boolean"},
                    status=400,
                )
            current[snake_key] = raw_val

        for snake_key, (camel_key, _) in OBS_COLOR_SPECS.items():
            present, raw_val = self._pick_obs_field(payload, snake_key, camel_key)
            if not present:
                continue
            if not isinstance(raw_val, str) or not OBS_HEX_COLOR_RE.match(raw_val.strip()):
                return web.json_response(
                    {"status": "error", "message": f"'{snake_key}' must be a #rrggbb hex color"},
                    status=400,
                )
            current[snake_key] = raw_val.strip().lower()

        self.obs_settings = current
        await self.broadcast_to_clients(self._obs_settings_frame())
        return web.json_response({"status": "ok", "settings": dict(current)})

    async def clipboard_post_handler(self, request):
        """Copy text to the OS clipboard for loopback desktop main window fallback."""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        # Require a JSON content type: a cross-site "simple" POST (text/plain form)
        # cannot set it without a CORS preflight, so other web pages cannot write
        # the user's clipboard through this endpoint.
        content_type = str(getattr(request, "content_type", "") or "").lower()
        if content_type != "application/json":
            return web.json_response({"status": "error", "message": "JSON content type required"}, status=415)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        text = payload.get("text")
        if not isinstance(text, str) or not text:
            return web.json_response({"status": "error", "message": "'text' must be a non-empty string"}, status=400)

        try:
            await asyncio.to_thread(self._copy_text_to_clipboard, text)
            return web.json_response({"status": "ok"})
        except Exception as error:
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    def set_furigana_evaluator(self, evaluator):
        """注入一个 (text, lang)->dict 的回调，用主窗口已加载的注音模块处理。

        由 server.py 在创建 pywebview 窗口后设置：内部调用 window.evaluate_js
        执行 window.__overlayFurigana(text, lang)。浏览器兜底模式（无主窗口）下不设置，
        悬浮窗注音请求会拿到 ready:false 并降级为纯文本。
        """
        self.furigana_evaluator = evaluator

    async def furigana_handler(self, request):
        """原生悬浮窗的注音代理：转交主窗口 kuromoji/pinyin-pro/koroman，返回 [[surface, reading|null], ...]。"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        evaluator = getattr(self, "furigana_evaluator", None)
        if evaluator is None:
            return web.json_response({"ready": False, "pairs": []})
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        text = (payload.get("text") if isinstance(payload, dict) else None) or ""
        lang = (payload.get("lang") if isinstance(payload, dict) else None) or "ja"
        if not text:
            return web.json_response({"ready": True, "pairs": []})
        try:
            loop = asyncio.get_event_loop()
            # evaluate_js 会阻塞到主窗口 GUI 线程返回结果，放到执行器线程里跑，避免卡事件循环。
            def _invoke():
                try:
                    sig = inspect.signature(evaluator)
                    params = list(sig.parameters.values())
                    accepts_two = (
                        len(params) >= 2
                        or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
                    )
                except (TypeError, ValueError):
                    accepts_two = True
                return evaluator(text, lang) if accepts_two else evaluator(text)

            result = await loop.run_in_executor(None, _invoke)
        except Exception:
            result = None
        if not isinstance(result, dict):
            return web.json_response({"ready": False, "pairs": []})
        return web.json_response({
            "ready": bool(result.get("ready")),
            "pairs": result.get("pairs") or [],
        })

    async def overlay_get_handler(self, request):
        """查询原生字幕悬浮窗当前是否打开。"""
        manager = self.overlay_manager
        if manager is None:
            return web.json_response({"status": "ok", "available": False, "open": False})
        return web.json_response({
            "status": "ok",
            "available": True,
            "open": bool(manager.is_open() and manager.is_visible),
        })

    async def overlay_post_handler(self, request):
        """打开/关闭/切换原生字幕悬浮窗。

        请求体：{"action": "toggle" | "open" | "close"}（缺省为 toggle）。
        """
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Overlay control is disabled by server config"},
                status=403,
            )

        manager = self.overlay_manager
        if manager is None:
            return web.json_response(
                {"status": "ignored", "available": False, "message": "Overlay unavailable"}
            )

        try:
            payload = await request.json()
        except Exception:
            payload = {}
        action = (payload.get("action") if isinstance(payload, dict) else None) or "toggle"

        try:
            if action == "open":
                is_visible = True
            elif action == "close":
                is_visible = False
            else:  # toggle
                is_visible = not getattr(manager, "is_visible", False)

            manager.is_visible = is_visible

            # Ensure the process is alive (spawn it if it died or hasn't started)
            if not manager.is_open():
                manager.open(hidden=True)

            if is_visible:
                self.feature_usage.report_feature_used("desktop_overlay")

            # Broadcast new visibility state to all websocket clients
            await self.broadcast_to_clients({"type": "overlay_visibility", "visible": is_visible})

            return web.json_response({"status": "ok", "available": True, "open": bool(is_visible)})
        except Exception as error:
            self.logger.error(f"Failed to handle overlay request: {error}")
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    async def speak_overlay_get_handler(self, request):
        """查询独立"我说的话"桌面悬浮窗状态。"""
        manager = getattr(self, "speak_overlay_manager", None)
        if manager is None:
            return web.json_response({"status": "ok", "available": False, "open": False})
        return web.json_response({
            "status": "ok",
            "available": True,
            "open": bool(manager.is_open() and manager.is_visible),
        })

    async def speak_overlay_post_handler(self, request):
        """打开/关闭/切换独立"我说的话"桌面悬浮窗。"""
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Overlay control is disabled"}, status=403)
        manager = getattr(self, "speak_overlay_manager", None)
        if manager is None:
            return web.json_response({"status": "ignored", "available": False, "message": "Speak overlay unavailable"})
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        action = (payload.get("action") if isinstance(payload, dict) else None) or "toggle"
        try:
            if action == "open":
                is_visible = True
            elif action == "close":
                is_visible = False
            else:
                is_visible = not getattr(manager, "is_visible", False)
            manager.is_visible = is_visible
            if is_visible and not manager.is_open():
                manager.open(hidden=True)
            await self.broadcast_to_clients({"type": "speak_overlay_visibility", "visible": is_visible})
            return web.json_response({"status": "ok", "available": True, "open": bool(is_visible)})
        except Exception as error:
            self.logger.error(f"Failed to handle speak overlay request: {error}")
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    def _speak_vr_overlay_state_frame(self) -> dict:
        manager = getattr(self, "speak_vr_overlay_manager", None)
        visible = bool(manager is not None and manager.is_visible)
        alive = bool(manager is not None and manager.is_open())
        return {
            "type": "speak_vr_overlay_visibility",
            "visible": visible,
            "connected": bool(visible and alive and manager.connected),
        }

    def _speak_vr_overlay_config_frame(self) -> dict:
        manager = getattr(self, "speak_vr_overlay_manager", None)
        return {
            "type": "speak_vr_overlay_config",
            "attach_mode": getattr(manager, "attach_mode", "body"),
        }

    async def speak_vr_overlay_get_handler(self, request):
        manager = getattr(self, "speak_vr_overlay_manager", None)
        if manager is None:
            return web.json_response({"status": "ok", "available": False, "open": False})
        frame = self._speak_vr_overlay_state_frame()
        return web.json_response({
            "status": "ok",
            "available": True,
            "open": frame["visible"],
            "connected": frame["connected"],
            "attach_mode": manager.attach_mode,
        })

    async def speak_vr_overlay_post_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        manager = getattr(self, "speak_vr_overlay_manager", None)
        if manager is None:
            return web.json_response({"status": "ignored", "available": False, "message": "Speak VR overlay unavailable"})
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        action = payload.get("action") or "toggle"
        if action == "report":
            manager.connected = bool(payload.get("connected"))
            await self.broadcast_to_clients(self._speak_vr_overlay_state_frame())
            return web.json_response({"status": "ok"})
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Overlay control is disabled"}, status=403)
        try:
            if action == "config":
                mode = str(payload.get("attach_mode") or "").strip().lower()
                if mode not in self.VR_ATTACH_MODES:
                    return web.json_response({"status": "error", "message": "Invalid attach_mode"}, status=400)
                manager.attach_mode = mode
                await self.broadcast_to_clients(self._speak_vr_overlay_config_frame())
                return web.json_response({"status": "ok", "attach_mode": mode})
            if action == "reset_position":
                await self.broadcast_to_clients({"type": "speak_vr_overlay_reset_position"})
                return web.json_response({"status": "ok"})
            if action == "open":
                is_visible = True
            elif action == "close":
                is_visible = False
            else:
                is_visible = not (manager.is_visible and manager.is_open())
            manager.is_visible = is_visible
            if not is_visible:
                manager.connected = False
            elif not manager.is_open():
                manager.connected = False
                manager.open(hidden=True)
            frame = self._speak_vr_overlay_state_frame()
            await self.broadcast_to_clients(frame)
            return web.json_response({
                "status": "ok",
                "available": True,
                "open": frame["visible"],
                "connected": frame["connected"],
            })
        except Exception as error:
            self.logger.error(f"Failed to handle speak VR overlay request: {error}")
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    VR_ATTACH_MODES = ("world", "head", "body")

    def _vr_overlay_state_frame(self) -> dict:
        manager = self.vr_overlay_manager
        visible = bool(manager is not None and manager.is_visible)
        alive = bool(manager is not None and manager.is_open())
        return {
            "type": "vr_overlay_visibility",
            "visible": visible,
            # 已连上 SteamVR 并在显示；开着但 SteamVR 未运行时为 False（悬浮窗在静默等待）
            "connected": bool(visible and alive and manager.connected),
        }

    def _vr_overlay_config_frame(self) -> dict:
        manager = self.vr_overlay_manager
        return {
            "type": "vr_overlay_config",
            "attach_mode": getattr(manager, "attach_mode", "body"),
        }

    async def vr_overlay_get_handler(self, request):
        """查询 SteamVR 字幕悬浮窗状态。"""
        manager = self.vr_overlay_manager
        if manager is None:
            return web.json_response({"status": "ok", "available": False, "open": False})
        frame = self._vr_overlay_state_frame()
        return web.json_response({
            "status": "ok",
            "available": True,
            "open": frame["visible"],
            "connected": frame["connected"],
            "attach_mode": manager.attach_mode,
        })

    async def vr_overlay_post_handler(self, request):
        """控制 SteamVR 字幕悬浮窗。

        请求体 {"action": ...}：
          * "toggle" | "open" | "close"：开关（缺省为 toggle）
          * "config"：{"attach_mode": "world" | "head" | "body"} 位置模式
          * "reset_position"：把悬浮窗放回视线正前方
          * "report"：VR 子进程回报 {"connected": bool}
        """
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        manager = self.vr_overlay_manager
        if manager is None:
            return web.json_response(
                {"status": "ignored", "available": False, "message": "VR overlay unavailable"}
            )

        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        action = payload.get("action") or "toggle"

        if action == "report":
            manager.connected = bool(payload.get("connected"))
            await self.broadcast_to_clients(self._vr_overlay_state_frame())
            if manager.connected and bool(getattr(manager, "is_visible", False)):
                self.feature_usage.report_feature_used("vr_overlay")
            return web.json_response({"status": "ok"})

        if LOCK_MANUAL_CONTROLS:
            return web.json_response(
                {"status": "error", "message": "Overlay control is disabled by server config"},
                status=403,
            )

        try:
            if action == "config":
                mode = str(payload.get("attach_mode") or "").strip().lower()
                if mode not in self.VR_ATTACH_MODES:
                    return web.json_response(
                        {"status": "error", "message": "Invalid attach_mode"}, status=400)
                manager.attach_mode = mode
                await self.broadcast_to_clients(self._vr_overlay_config_frame())
                return web.json_response({"status": "ok", "attach_mode": mode})

            if action == "reset_position":
                await self.broadcast_to_clients({"type": "vr_overlay_reset_position"})
                return web.json_response({"status": "ok"})

            if action == "open":
                is_visible = True
            elif action == "close":
                is_visible = False
            else:  # toggle
                is_visible = not (manager.is_visible and manager.is_open())

            manager.is_visible = is_visible
            if not is_visible:
                manager.connected = False
            elif not manager.is_open():
                # 子进程连上 WebSocket 后会收到当前显隐与位置模式
                manager.connected = False
                manager.open(hidden=True)

            if is_visible:
                self.feature_usage.report_feature_used("vr_overlay")

            frame = self._vr_overlay_state_frame()
            if action == "close" and payload.get("source") == "vr_overlay":
                frame["closed_from_overlay"] = True
            await self.broadcast_to_clients(frame)
            return web.json_response({
                "status": "ok",
                "available": True,
                "open": frame["visible"],
                "connected": frame["connected"],
            })
        except Exception as error:
            self.logger.error(f"Failed to handle VR overlay request: {error}")
            return web.json_response({"status": "error", "message": str(error)}, status=500)

    async def shutdown_handler(self, request):
        """请求退出应用（前端“重置所有设置并退出”调用）。"""
        if not self._is_loopback_request(request):
            remote = getattr(request, "remote", None)
            path = getattr(request, "path", "<unknown>")
            logger.warning(f"Rejected non-loopback request to {path} from remote: {remote}")
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)

        if not callable(self.shutdown_callback):
            return web.json_response({"status": "ignored", "message": "Shutdown unavailable"})
        # 先返回响应，再延迟退出，避免连接被强制中断导致前端报错。
        asyncio.get_event_loop().call_later(0.3, self.shutdown_callback)
        return web.json_response({"status": "ok"})

    def _apply_byok_config(self, payload: dict) -> dict:
        """Apply runtime UI overrides for BYOK credentials and endpoints."""
        if not isinstance(payload, dict):
            return self._build_byok_config_payload()
        from realtime_subtitle.speak.config import set_dashscope_runtime_config

        manager = self.provider_manager
        if manager is not None:
            if "soniox_api_key" in payload:
                val = str(payload.get("soniox_api_key") or "").strip()
                manager.runtime_keys["soniox"] = val or None
            if "gemini_api_key" in payload:
                val = str(payload.get("gemini_api_key") or "").strip()
                manager.runtime_keys["gemini"] = val or None
        if "soniox_region" in payload and not config.SONIOX_CUSTOM_URL:
            region = str(payload.get("soniox_region") or "").strip().lower()
            if region in config.SONIOX_REGION_URLS:
                config.set_soniox_region(region)

        ds_kwargs = {}
        if "dashscope_api_key" in payload:
            ds_kwargs["api_key"] = str(payload.get("dashscope_api_key") or "").strip()
        if "dashscope_ws_url" in payload:
            ds_kwargs["ws_url"] = str(payload.get("dashscope_ws_url") or "").strip()
        if "dashscope_model" in payload:
            ds_kwargs["model"] = str(payload.get("dashscope_model") or "").strip()
        if ds_kwargs:
            set_dashscope_runtime_config(**ds_kwargs)

        llm_kwargs = {}
        if "llm_api_key" in payload:
            llm_kwargs["api_key"] = str(payload.get("llm_api_key") or "").strip()
        if "llm_base_url" in payload:
            llm_kwargs["base_url"] = str(payload.get("llm_base_url") or "").strip()
        if "llm_model" in payload:
            llm_kwargs["model"] = str(payload.get("llm_model") or "").strip()
        if "llm_prompt_suffix" in payload:
            llm_kwargs["prompt_suffix"] = str(payload.get("llm_prompt_suffix") or "").strip()
        if "llm_temperature" in payload:
            llm_kwargs["temperature"] = payload.get("llm_temperature")
        if "llm_extra_headers" in payload:
            llm_kwargs["extra_headers"] = payload.get("llm_extra_headers")
        if "llm_extra_json" in payload:
            llm_kwargs["extra_json"] = payload.get("llm_extra_json")
        if llm_kwargs:
            config.set_llm_runtime_config(**llm_kwargs)

        return self._build_byok_config_payload()

    def _build_byok_config_payload(self) -> dict:
        """Return BYOK overrides, non-secret env fallbacks, and service readiness."""
        from realtime_subtitle.core.provider_setup import provider_has_env_key
        from realtime_subtitle.speak.config import (
            get_dashscope_env_status,
            get_dashscope_runtime_overrides,
            resolve_dashscope_api_key,
            resolve_speak_cloud_llm_config,
        )

        manager = self.provider_manager
        soniox_override = (manager.runtime_keys.get("soniox") or "") if manager is not None else ""
        gemini_override = (manager.runtime_keys.get("gemini") or "") if manager is not None else ""
        ds_overrides = get_dashscope_runtime_overrides()
        ds_env = get_dashscope_env_status()
        llm_overrides = config.get_llm_runtime_overrides()
        llm_env = config.get_llm_env_status()
        soniox_env_present = provider_has_env_key("soniox")
        gemini_env_present = provider_has_env_key("gemini")
        llm_effective = resolve_speak_cloud_llm_config()
        llm_ready = bool(
            (llm_overrides["api_key"] or llm_env["api_key_present"])
            and (llm_overrides["base_url"] or llm_env["base_url"])
            and (llm_overrides["model"] or llm_env["model"] or (config.LLM_MODEL or "").strip())
        )
        return {
            "overrides": {
                "soniox_api_key": soniox_override,
                "soniox_region": config.SONIOX_REGION,
                "gemini_api_key": gemini_override,
                "dashscope_api_key": ds_overrides["api_key"],
                "dashscope_ws_url": ds_overrides["ws_url"],
                "dashscope_model": ds_overrides["model"],
                "llm_api_key": llm_overrides["api_key"],
                "llm_base_url": llm_overrides["base_url"],
                "llm_model": llm_overrides["model"],
                "llm_prompt_suffix": llm_overrides["prompt_suffix"],
                "llm_temperature": (
                    "" if llm_overrides["temperature"] is None else str(llm_overrides["temperature"])
                ),
                "llm_extra_headers": (
                    json.dumps(llm_overrides["extra_headers"], ensure_ascii=False)
                    if llm_overrides["extra_headers"]
                    else ""
                ),
                "llm_extra_json": (
                    json.dumps(llm_overrides["extra_json"], ensure_ascii=False)
                    if llm_overrides["extra_json"]
                    else ""
                ),
            },
            "env": {
                "soniox_api_key_present": soniox_env_present,
                "soniox_custom_url": bool(config.SONIOX_CUSTOM_URL),
                "soniox_websocket_url": config.SONIOX_WEBSOCKET_URL if config.SONIOX_CUSTOM_URL else "",
                "gemini_api_key_present": gemini_env_present,
                "dashscope_api_key_present": bool(ds_env["api_key_present"]),
                "dashscope_ws_url": ds_env["ws_url"],
                "dashscope_model": ds_env["model"],
                "llm_api_key_present": bool(llm_env["api_key_present"]),
                "llm_base_url": llm_env["base_url"],
                "llm_model": llm_env["model"],
                "llm_prompt_suffix": llm_env["prompt_suffix"],
                "llm_temperature": "" if llm_env["temperature"] is None else str(llm_env["temperature"]),
                "llm_extra_headers": (
                    json.dumps(llm_env["extra_headers"], ensure_ascii=False)
                    if llm_env["extra_headers"]
                    else ""
                ),
                "llm_extra_json": (
                    json.dumps(llm_env["extra_json"], ensure_ascii=False)
                    if llm_env["extra_json"]
                    else ""
                ),
            },
            "ready": {
                "soniox": bool(soniox_override or soniox_env_present),
                "gemini": bool(gemini_override or gemini_env_present),
                "dashscope": bool(resolve_dashscope_api_key()),
                "llm": bool(llm_ready or llm_effective["ready"]),
            },
        }

    async def byok_config_get_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        return web.json_response({"status": "ok", **self._build_byok_config_payload()})

    async def byok_config_post_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        if LOCK_MANUAL_CONTROLS:
            return web.json_response({"status": "error", "message": "Manual controls are locked"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        prev_overrides = config.get_llm_runtime_overrides()
        prev_llm_available = bool(config.is_llm_refine_available())
        try:
            result = self._apply_byok_config(payload)
        except (ValueError, TypeError) as err:
            return web.json_response({"status": "error", "message": str(err)}, status=400)
        new_llm_available = bool(config.is_llm_refine_available())
        needs_restart = False
        if (
            new_llm_available != prev_llm_available
            and hasattr(self.session, "get_translation_mode")
            and self.session.get_translation_mode() == "accurate"
        ):
            if hasattr(self.session, "_apply_machine_translation"):
                self.session._apply_machine_translation()
            elif hasattr(self.session, "_translation_suppressed_effectively"):
                needs_restart = True
        speak = getattr(self, "speak_session", None)
        if (speak is not None and speak.config.enabled and not config.RELAY_MODE
                and prev_overrides != config.get_llm_runtime_overrides()):
            await speak.refresh_byok_translators()
        return web.json_response({
            "status": "ok",
            **result,
            "llm_refine_available": new_llm_available,
            "needs_restart": needs_restart,
        })

    async def _test_dashscope_key(
        self,
        api_key: str,
        *,
        use_international: bool = False,
        ws_url: str = "",
        model: str = "",
    ) -> tuple[bool, str | None]:
        import uuid as _uuid
        import websockets
        from realtime_subtitle.speak.config import (
            resolve_dashscope_model,
            resolve_dashscope_ws_url,
        )

        url = ws_url.strip() or resolve_dashscope_ws_url(use_international=use_international)
        selected_model = model.strip() or resolve_dashscope_model()
        task_id = _uuid.uuid4().hex
        run_task = {
            "header": {
                "action": "run-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": {
                "task_group": "audio",
                "task": "asr",
                "function": "recognition",
                "model": selected_model,
                "parameters": {
                    "format": "pcm",
                    "sample_rate": 16000,
                },
                "input": {},
            },
        }
        finish_task = {
            "header": {
                "action": "finish-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": {"input": {}},
        }
        try:
            async with websockets.connect(
                url,
                additional_headers={"Authorization": f"Bearer {api_key}"},
                open_timeout=10,
                close_timeout=3,
            ) as ws:
                await ws.send(json.dumps(run_task))
                raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                data = json.loads(raw) if isinstance(raw, str) else {}
                header = data.get("header") if isinstance(data, dict) else {}
                event = str((header or {}).get("event") or "").strip().lower()
                if event == "task-failed":
                    msg = (header or {}).get("error_message") or (header or {}).get("error_code") or "DashScope authentication failed"
                    return False, str(msg)
                try:
                    await ws.send(json.dumps(finish_task))
                except Exception:
                    pass
                return True, None
        except Exception as exc:
            return False, str(exc)

    async def test_api_key_handler(self, request):
        if not self._is_loopback_request(request):
            return web.json_response({"status": "error", "message": "localhost only"}, status=403)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"status": "error", "message": "Invalid JSON payload"}, status=400)

        service = str(payload.get("service") or "").strip().lower()
        use_env = bool(payload.get("use_env"))
        t0 = time.perf_counter()

        if service == "soniox":
            env_key = os.environ.get("SONIOX_API_KEY", "").strip()
            if use_env:
                key = env_key
            else:
                key = str(payload.get("api_key") or "").strip()
                if not key:
                    key = env_key
                if not key and self.provider_manager is not None:
                    key = str(self.provider_manager.runtime_keys.get("soniox") or "").strip()
            if not key:
                return web.json_response({"status": "error", "service": service, "message": "Soniox API key is not configured"}, status=400)
            region = str(payload.get("soniox_region") or "").strip().lower() or config.SONIOX_REGION
            ok, err = await asyncio.to_thread(self._validate_provider_key, "soniox", key, soniox_region=region)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if not ok:
                return web.json_response({"status": "error", "service": service, "message": err or "Validation failed"}, status=400)
            return web.json_response({"status": "ok", "service": service, "latency_ms": latency_ms})

        if service == "gemini":
            env_key = os.environ.get("GEMINI_API_KEY", "").strip()
            if use_env:
                key = env_key
            else:
                key = str(payload.get("api_key") or "").strip()
                if not key:
                    key = env_key
                if not key and self.provider_manager is not None:
                    key = str(self.provider_manager.runtime_keys.get("gemini") or "").strip()
            if not key:
                return web.json_response({"status": "error", "service": service, "message": "Gemini API key is not configured"}, status=400)
            ok, err = await asyncio.to_thread(self._validate_provider_key, "gemini", key)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if not ok:
                return web.json_response({"status": "error", "service": service, "message": err or "Validation failed"}, status=400)
            return web.json_response({"status": "ok", "service": service, "latency_ms": latency_ms})

        if service == "dashscope":
            from realtime_subtitle.speak.config import resolve_dashscope_api_key

            env_key = (
                os.environ.get("DASHSCOPE_API_KEY", "").strip()
                or os.environ.get("QWEN_API_KEY", "").strip()
            )
            if use_env:
                key = env_key
            else:
                key = str(payload.get("api_key") or "").strip() or env_key or resolve_dashscope_api_key()
            if not key:
                return web.json_response({"status": "error", "service": service, "message": "DashScope API key is not configured"}, status=400)
            use_intl = bool(
                payload.get("use_international")
                if "use_international" in payload
                else (self.speak_session.config.use_international_endpoint if getattr(self, "speak_session", None) else False)
            )
            ws_url = str(payload.get("ws_url") or "").strip()
            model = str(payload.get("model") or "").strip()
            ok, err = await self._test_dashscope_key(
                key, use_international=use_intl, ws_url=ws_url, model=model
            )
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if not ok:
                return web.json_response({"status": "error", "service": service, "message": err or "Validation failed"}, status=400)
            return web.json_response({"status": "ok", "service": service, "latency_ms": latency_ms})

        if service == "llm":
            from realtime_subtitle.llm.llm_client import LlmConfig, chat_completion

            env_raw = (
                os.environ.get("LLM_API_KEYS", "").strip()
                or os.environ.get("LLM_API_KEY", "").strip()
            )
            env_keys = config._parse_llm_api_keys(env_raw) if env_raw else []
            if use_env:
                keys = env_keys
            else:
                raw_key = str(payload.get("api_key") or "").strip()
                keys = config._parse_llm_api_keys(raw_key) if raw_key else (env_keys or config.get_llm_api_keys())
            api_key = keys[0] if keys else ""
            base_url = str(payload.get("base_url") or "").strip() or (config.LLM_BASE_URL or "").strip()
            model = str(payload.get("model") or "").strip() or (config.LLM_MODEL or "").strip()
            if not api_key or not base_url or not model:
                return web.json_response(
                    {"status": "error", "service": service, "message": "LLM API key, Base URL, and Model are required"},
                    status=400,
                )
            try:
                extra_headers = (
                    config._coerce_optional_json_dict(payload.get("extra_headers"), "LLM_REQUEST_HEADERS")
                    if "extra_headers" in payload and str(payload.get("extra_headers") or "").strip()
                    else (config.LLM_REQUEST_HEADERS or None)
                )
                extra_json = (
                    config._coerce_optional_json_dict(payload.get("extra_json"), "LLM_REQUEST_JSON")
                    if "extra_json" in payload and str(payload.get("extra_json") or "").strip()
                    else (config.LLM_REQUEST_JSON or None)
                )
            except ValueError as err:
                return web.json_response({"status": "error", "service": service, "message": str(err)}, status=400)
            try:
                await chat_completion(
                    LlmConfig(
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        extra_headers=extra_headers,
                        extra_json=extra_json,
                    ),
                    [{"role": "user", "content": "Reply OK"}],
                    temperature=0.0,
                    max_tokens=8,
                    timeout_seconds=15.0,
                )
            except Exception as err:
                return web.json_response({"status": "error", "service": service, "message": str(err)}, status=400)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return web.json_response({"status": "ok", "service": service, "latency_ms": latency_ms})

        return web.json_response({"status": "error", "message": "Unknown service"}, status=400)

    async def _speak_full_state_async(self):
        speak = getattr(self, "speak_session", None)
        if speak is None:
            return None
        # get_full_state() computes local-model readiness by walking the model
        # directory; keep that off the event loop so the app stays responsive.
        return await asyncio.to_thread(speak.get_full_state)

    async def _build_fast_settings_initial_data(self, request) -> dict:
        """Build an in-memory snapshot for settings.html so the first paint
        already renders the final tabs and controls. Blocking readiness probes
        run in a worker thread."""
        speak_state = await self._speak_full_state_async()
        provider = config.TRANSLATION_PROVIDER
        manager = self.provider_manager
        ui_cfg = {
            "offline_mode": bool(getattr(self, "offline_mode", False)),
            "recognition_paused": self._recognition_paused(),
            "listen_enabled": bool(self.listen_enabled),
            "speak_enabled": bool(getattr(self, "speak_session", None) and self.speak_session.config.enabled),
            "global_paused": bool(self._global_paused),
            "provider": provider,
            "providers": ["soniox", "gemini", "local"],
            "capabilities": get_capabilities(provider),
            "languages": get_language_codes_ordered(provider),
            "provider_languages": {
                name: get_language_codes_ordered(name) for name in config.PROVIDER_CAPABILITIES
            },
            "soniox_diarization_available": config._compute_enable_speaker_diarization("soniox"),
            "lock_manual_controls": bool(LOCK_MANUAL_CONTROLS),
            "enable_chroma_theme": bool(ENABLE_CHROMA_THEME),
            "translation_target_lang": self.session.get_translation_target_lang(),
            "llm_refine_available": bool(is_llm_refine_available()),
            "translation_ui_mode": (
                self.session.get_translation_mode() if hasattr(self.session, "get_translation_mode") else "fast"
            ),
            "speaker_diarization_enabled": bool(config.ENABLE_SPEAKER_DIARIZATION),
            "hide_speaker_labels": bool(config.HIDE_SPEAKER_LABELS),
            "interrupt_repair_supported": bool(provider == "soniox" and config.ENABLE_SPEAKER_DIARIZATION),
            "interrupt_repair_enabled": bool(config.SONIOX_INTERRUPT_REPAIR_ENABLED),
            "sleep_on_silence_enabled": config.get_sleep_on_silence_enabled(provider),
            "sleep_idle_seconds": int(round(config.get_sleep_idle_seconds())),
            "soniox_max_session_seconds": int(config.SONIOX_MAX_SESSION_SECONDS),
            "soniox_max_same_lang_seconds": int(config.SONIOX_MAX_SAME_LANG_SECONDS),
            "osc_sensitive_filter_enabled": osc_manager.get_sensitive_filter_enabled(),
            "osc_sensitive_filter_notice_disabled": not osc_manager.get_sensitive_filter_notice_enabled(),
            "vrchat_other_settings": self.get_vrchat_other_settings(),
            "soniox_region": config.SONIOX_REGION,
            "soniox_custom_url": bool(config.SONIOX_CUSTOM_URL),
            "provider_models": self._provider_models_payload(),
            "relay_available": bool(config.RELAY_AVAILABLE),
            "server_url": config.SUBTITLE_SERVER_URL,
            "server_official_url": config.SUBTITLE_SERVER_URL,
            "client_version": config.CLIENT_VERSION,
            "custom_font_available": self.check_custom_font_exists(),
            "transcript_desktop_available": bool(self.transcript_dialogs_available()),
            "transcript_settings": (
                self.transcript_recorder.get_settings()
                if getattr(self, "transcript_recorder", None) is not None
                else {"auto_save": False, "format": "srt", "directory": ""}
            ),
            "obs_desktop_available": bool(self.desktop_window_available()),
            "obs_settings": self.get_obs_settings(),
            "obs_url": self._obs_url_for_request(request),
            "window_on_top": bool(getattr(self, "window_on_top_state", True)),
            "boot_id": manager.boot_id if manager is not None else "",
            "setup_required": bool(manager.setup_required) if manager is not None else False,
            "key_source": manager.key_source() if manager is not None else "env",
            "env_key_present": {
                "soniox": manager.env_key_present("soniox") if manager is not None else False,
                "gemini": manager.env_key_present("gemini") if manager is not None else False,
                "local": True,
            },
            "mode": manager.mode if manager is not None else "direct",
            "logged_in": bool(manager.relay_token) if manager is not None else False,
        }
        if self._supports_segment_mode():
            ui_cfg["segment_mode"] = self.session.get_segment_mode()

        audio_source = {"status": "ok", "source": self.session.get_audio_source()}
        if hasattr(self.session, "get_audio_capture_settings"):
            audio_source["settings"] = self.session.get_audio_capture_settings()

        ov_mgr = self.overlay_manager
        vr_mgr = self.vr_overlay_manager
        vr_frame = self._vr_overlay_state_frame() if vr_mgr is not None else {"visible": False, "connected": False}

        return {
            "uiConfig": ui_cfg,
            "audioSource": audio_source,
            "speak": speak_state,
            "byok": self._build_byok_config_payload(),
            "packs": self.get_feature_packs_state(),
            "oscEnabled": bool(
                self.session.get_osc_translation_enabled()
                if hasattr(self.session, "get_osc_translation_enabled")
                else False
            ),
            "overlay": {
                "available": ov_mgr is not None,
                "open": bool(ov_mgr is not None and ov_mgr.is_open() and ov_mgr.is_visible),
            },
            "vrOverlay": {
                "available": vr_mgr is not None,
                "open": bool(vr_frame.get("visible")),
                "attach_mode": getattr(vr_mgr, "attach_mode", "body") if vr_mgr is not None else "body",
            },
            "learning": {
                "initialized": bool(getattr(self, "_learning_languages_initialized", False)),
                "languages": self.get_learning_languages_state(),
            },
            "byok": self._build_byok_config_payload(),
        }

    async def settings_page_handler(self, request):
        """Serve the dedicated desktop Settings window HTML (loopback only)."""
        if LOCK_MANUAL_CONTROLS or not self._is_loopback_request(request):
            raise web.HTTPFound("/")
        settings_path = get_resource_path(os.path.join('static', 'settings.html'))
        with open(settings_path, 'r', encoding='utf-8') as f:
            html = f.read()
        initial_config = {
            "relay_available": bool(config.RELAY_AVAILABLE),
            "server_url": config.current_server_url(),
            "server_official_url": config.SUBTITLE_SERVER_URL,
            "lock_manual_controls": bool(LOCK_MANUAL_CONTROLS),
            "is_remote_client": False,
        }
        try:
            initial_settings = await self._build_fast_settings_initial_data(request)
            initial_settings_json = json.dumps(initial_settings, ensure_ascii=False)
        except Exception as error:
            # Never fail the Settings page itself with HTTP 500 while a session
            # lifecycle or config update is in flight: serve the shell and let
            # the page hydrate from the regular JSON endpoints instead.
            logger.warning(
                "Settings initial data unavailable (%s: %s); serving shell without it",
                type(error).__name__, error,
            )
            initial_settings_json = "null"
        boot_script = (
            "<script>window.__INITIAL_UI_CONFIG__="
            + json.dumps(initial_config, ensure_ascii=False)
            + ";window.__INITIAL_SETTINGS_DATA__="
            + initial_settings_json
            + ";</script>"
        )
        if "</head>" in html:
            html = html.replace("</head>", f"    {boot_script}\n</head>", 1)
        return web.Response(
            text=html,
            content_type='text/html',
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    async def index_handler(self, request):
        """静态文件处理"""
        index_path = get_resource_path(os.path.join('static', 'index.html'))
        with open(index_path, 'r', encoding='utf-8') as f:
            html = f.read()
            is_loopback = self._is_loopback_request(request)
            ov_mgr = self.overlay_manager
            vr_mgr = self.vr_overlay_manager
            vr_frame = self._vr_overlay_state_frame() if vr_mgr is not None else {"visible": False, "connected": False}
            initial_config = {
                "relay_available": bool(config.RELAY_AVAILABLE),
                "server_url": config.SUBTITLE_SERVER_URL,
                "server_official_url": config.SUBTITLE_SERVER_URL,
                "lock_manual_controls": bool(LOCK_MANUAL_CONTROLS),
                "is_remote_client": not is_loopback,
                "settings_window_available": bool(
                    is_loopback and callable(getattr(self, "open_settings_callback", None))
                ),
                "overlay_available": bool(is_loopback and ov_mgr is not None),
                "overlay_open": bool(ov_mgr is not None and ov_mgr.is_open() and ov_mgr.is_visible),
                "vr_overlay_available": bool(is_loopback and vr_mgr is not None),
                "vr_overlay_open": bool(vr_frame.get("visible")),
                "vr_overlay_connected": bool(vr_frame.get("connected")),
                "obs_desktop_available": bool(is_loopback and self.desktop_window_available()),
                "transcript_desktop_available": bool(is_loopback and self.transcript_dialogs_available()),
                "feature_packs": self.get_feature_packs_state(),
                "listen_enabled": bool(self.listen_enabled),
                "speak_enabled": bool(getattr(self, "speak_session", None) and self.speak_session.config.enabled),
            }
            boot_script = (
                "<script>"
                "window.__INITIAL_UI_CONFIG__="
                + json.dumps(initial_config, ensure_ascii=False)
                + ";</script>"
            )
            if "</head>" in html:
                html = html.replace("</head>", f"    {boot_script}\n</head>", 1)
            return web.Response(
                text=html,
                content_type='text/html',
                headers={
                    "Cache-Control": "no-store, no-cache, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )
    
    def create_app(self):
        """创建aiohttp应用"""
        app = web.Application(middlewares=[cache_bypass_middleware])

        async def _prefetch_hosted_settings(app_instance):
            # Race the official site against the relay mirrors right away.
            config.start_server_route()
            self._schedule_public_settings_refresh()

        async def _cleanup_hosted_settings(app_instance):
            task = getattr(self, "_public_settings_task", None)
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        app.on_startup.append(_prefetch_hosted_settings)
        app.on_cleanup.append(_cleanup_hosted_settings)
        app.on_startup.append(self._start_ipc_status_polling)
        app.on_cleanup.append(self._stop_ipc_status_polling)
        app.on_startup.append(self._start_osc_sensitive_filter_notifications)
        app.on_cleanup.append(self._stop_osc_sensitive_filter_notifications)
        app.on_startup.append(self._start_ticket_notifications)
        app.on_cleanup.append(self._stop_ticket_notifications)

        async def _cleanup_llm_session(app_instance):
            try:
                await close_llm_http_session()
            except Exception:
                # Best-effort cleanup.
                pass

        app.on_cleanup.append(_cleanup_llm_session)

        async def _cleanup_http_session(app_instance):
            try:
                if self._http is not None and not self._http.closed:
                    await self._http.close()
            except Exception:
                pass

        app.on_cleanup.append(_cleanup_http_session)

        # 路由设置
        app.router.add_get('/', self.index_handler)
        app.router.add_get('/settings', self.settings_page_handler)
        app.router.add_post('/open-settings', self.open_settings_handler)
        app.router.add_post('/settings/open-login', self.settings_open_login_handler)
        app.router.add_post('/settings/unsaved-discarded', self.settings_unsaved_discarded_handler)
        app.router.add_get('/ws', self.websocket_handler)
        app.router.add_get('/health', self.health_handler)
        app.router.add_get('/local-store', self.local_store_get_handler)
        app.router.add_get('/timed-notifications', self.timed_notifications_handler)
        app.router.add_post('/timed-notifications', self.timed_notifications_handler)
        app.router.add_post('/local-store', self.local_store_post_handler)
        app.router.add_get('/ui-config', self.ui_config_handler)
        app.router.add_get('/byok-config', self.byok_config_get_handler)
        app.router.add_post('/byok-config', self.byok_config_post_handler)
        app.router.add_post('/api/test-key', self.test_api_key_handler)
        app.router.add_get('/api/ipc_status', self.ipc_status_handler)
        app.router.add_get('/segment-mode', self.segment_mode_get_handler)
        app.router.add_post('/segment-mode', self.segment_mode_set_handler)
        app.router.add_get('/speaker-labels', self.speaker_labels_get_handler)
        app.router.add_post('/speaker-labels', self.speaker_labels_set_handler)
        app.router.add_get('/sleep-on-silence', self.sleep_on_silence_get_handler)
        app.router.add_post('/sleep-on-silence', self.sleep_on_silence_set_handler)
        app.router.add_get('/interrupt-repair', self.interrupt_repair_get_handler)
        app.router.add_post('/interrupt-repair', self.interrupt_repair_set_handler)
        app.router.add_get('/soniox-usage-protection', self.soniox_usage_protection_get_handler)
        app.router.add_post('/soniox-usage-protection', self.soniox_usage_protection_set_handler)
        app.router.add_get('/llm-refine', self.llm_refine_get_handler)
        app.router.add_post('/llm-refine', self.llm_refine_set_handler)
        app.router.add_post('/translation-mode', self.translation_mode_set_handler)
        app.router.add_get('/api-key-status', self.api_key_status_handler) # 新增路由
        app.router.add_post('/setup', self.setup_handler)
        app.router.add_post('/use-env', self.use_env_handler)
        app.router.add_post('/local-inference/config', self.local_inference_config_handler)
        app.router.add_get('/local-inference/status', self.local_inference_status_handler)
        app.router.add_post('/local-inference/probe', self.local_inference_probe_handler)
        app.router.add_post('/local-inference/download', self.local_inference_download_handler)
        app.router.add_get('/local-inference/download/progress', self.local_inference_download_progress_handler)
        app.router.add_post('/local-inference/download/cancel', self.local_inference_download_cancel_handler)
        app.router.add_post('/local-inference/legacy-cleanup', self.local_inference_legacy_cleanup_handler)
        app.router.add_post('/local-inference/models/delete', self.local_inference_delete_model_handler)
        app.router.add_post('/local-inference/models/select', self.local_inference_select_model_handler)
        app.router.add_post('/local-inference/models-dir/pick', self.local_inference_pick_models_dir_handler)
        app.router.add_post('/local-inference/models-dir', self.local_inference_set_models_dir_handler)
        app.router.add_post('/local-inference/models-dir/move', self.local_inference_move_models_dir_handler)
        app.router.add_post('/local-inference/models-dir/open', self.local_inference_open_models_dir_handler)
        # Subtitle-server relay (hosted mode) account endpoints.
        app.router.add_post('/account/login-code', self.account_login_code_handler)
        app.router.add_post('/account/login-begin', self.account_login_begin_handler)
        app.router.add_get('/account/login-callback', self.account_login_callback_handler)
        app.router.add_get('/account/login-poll', self.account_login_poll_handler)
        app.router.add_get('/account/announcements', self.account_announcements_handler)
        app.router.add_get('/account/registration-info', self.account_registration_info_handler)
        app.router.add_get('/account/status', self.account_status_handler)
        app.router.add_get('/account/balance', self.account_balance_handler)
        app.router.add_get('/account/pricing', self.account_pricing_handler)
        app.router.add_get('/account/usage', self.account_usage_handler)
        app.router.add_get('/account/invite', self.account_invite_handler)
        app.router.add_get('/account/web-login-url', self.account_web_login_url_handler)
        app.router.add_get('/account/tickets', self.account_tickets_handler)
        app.router.add_get('/account/tickets/unread-summary', self.account_ticket_unread_summary_handler)
        app.router.add_get('/account/tickets/{ticket_id}', self.account_ticket_detail_handler)
        app.router.add_post('/account/redeem/preview', self.account_redeem_preview_handler)
        app.router.add_post('/account/redeem', self.account_redeem_handler)
        app.router.add_post('/account/logout', self.account_logout_handler)
        app.router.add_post('/restart', self.restart_handler)
        app.router.add_post('/pause', self.pause_handler)
        app.router.add_post('/resume', self.resume_handler)
        app.router.add_get('/listen/enabled', self.listen_enabled_get_handler)
        app.router.add_post('/listen/enabled', self.listen_enabled_post_handler)
        app.router.add_get('/osc-translation', self.osc_translation_get_handler)
        app.router.add_post('/osc-translation', self.osc_translation_set_handler)
        app.router.add_get('/osc-sensitive-filter', self.osc_sensitive_filter_get_handler)
        app.router.add_post('/osc-sensitive-filter', self.osc_sensitive_filter_set_handler)
        app.router.add_get('/osc-sensitive-filter-notice', self.osc_sensitive_filter_notice_get_handler)
        app.router.add_post('/osc-sensitive-filter-notice', self.osc_sensitive_filter_notice_set_handler)
        app.router.add_get('/vrchat-other-settings', self.vrchat_other_settings_get_handler)
        app.router.add_post('/vrchat-other-settings', self.vrchat_other_settings_set_handler)
        app.router.add_post('/vrchat-env-check', self.vrchat_env_check_handler)
        app.router.add_get('/audio-source', self.get_audio_source_handler)
        app.router.add_post('/audio-source', self.set_audio_source_handler)
        app.router.add_get('/audio-windows', self.audio_windows_handler)
        app.router.add_get('/microphones', self.microphones_handler)
        app.router.add_get('/output-devices', self.output_devices_handler)
        app.router.add_post('/output-device', self.output_device_set_handler)
        app.router.add_get('/microphone-device', self.microphone_device_get_handler)
        app.router.add_post('/microphone-device', self.microphone_device_set_handler)
        app.router.add_get('/subtitle-font', self.subtitle_font_get_handler)
        app.router.add_post('/subtitle-font', self.subtitle_font_post_handler)
        app.router.add_get('/ui-language', self.ui_language_get_handler)
        app.router.add_post('/ui-language', self.ui_language_post_handler)
        app.router.add_post('/subtitle-font/download', self.subtitle_font_download_handler)
        app.router.add_get('/subtitle-font/download/progress', self.subtitle_font_download_progress_handler)
        app.router.add_post('/subtitle-font/download/cancel', self.subtitle_font_download_cancel_handler)
        app.router.add_get('/feature-packs', self.feature_packs_get_handler)
        app.router.add_post('/feature-packs', self.feature_packs_post_handler)
        app.router.add_get('/learning-languages', self.learning_languages_get_handler)
        app.router.add_post('/learning-languages', self.learning_languages_post_handler)
        app.router.add_get('/obs', self.obs_handler)
        app.router.add_get('/obs-settings', self.obs_settings_get_handler)
        app.router.add_post('/obs-settings', self.obs_settings_post_handler)
        app.router.add_post('/clipboard', self.clipboard_post_handler)
        app.router.add_get('/transcript/status', self.transcript_status_get_handler)
        app.router.add_get('/transcript/settings', self.transcript_settings_get_handler)
        app.router.add_post('/transcript/settings', self.transcript_settings_post_handler)
        app.router.add_post('/transcript/export', self.transcript_export_handler)
        app.router.add_post('/transcript/folder', self.transcript_folder_handler)
        app.router.add_post('/transcript/open-folder', self.transcript_open_folder_handler)
        app.router.add_get('/window-on-top', self.window_on_top_get_handler)
        app.router.add_post('/window-on-top', self.window_on_top_handler)
        app.router.add_get('/window-theme', self.window_theme_get_handler)
        app.router.add_post('/window-theme', self.window_theme_handler)
        app.router.add_get('/speak/config', self.speak_config_get_handler)
        app.router.add_post('/speak/config', self.speak_config_post_handler)
        app.router.add_post('/speak/toggle', self.speak_toggle_handler)
        app.router.add_post('/speak/target-language', self.speak_target_language_handler)
        app.router.add_get('/speak/status', self.speak_status_handler)
        app.router.add_get('/desktop-shortcut', self.desktop_shortcut_get_handler)
        app.router.add_post('/desktop-shortcut', self.desktop_shortcut_post_handler)
        app.router.add_get('/overlay', self.overlay_get_handler)
        app.router.add_post('/overlay', self.overlay_post_handler)
        app.router.add_get('/speak-overlay', self.speak_overlay_get_handler)
        app.router.add_post('/speak-overlay', self.speak_overlay_post_handler)
        app.router.add_get('/vr-overlay', self.vr_overlay_get_handler)
        app.router.add_post('/vr-overlay', self.vr_overlay_post_handler)
        app.router.add_get('/speak-vr-overlay', self.speak_vr_overlay_get_handler)
        app.router.add_post('/speak-vr-overlay', self.speak_vr_overlay_post_handler)
        app.router.add_post('/furigana', self.furigana_handler)
        app.router.add_post('/shutdown', self.shutdown_handler)
        app.router.add_get('/fonts/NotoSansCJK-Regular.ttc', self.custom_font_file_handler)
        
        # 静态文件服务 - 放在最后以避免覆盖API路由
        # 将 static 目录下的文件映射到根路径
        app.router.add_static('/', path=get_resource_path('static'), name='static')
        
        return app
