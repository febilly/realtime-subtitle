"""
主服务器入口文件 - 整合所有模块并启动服务
"""
import argparse
import signal
import sys
import asyncio
import threading
import socket
import os
import time
import queue
import secrets
from dotenv import load_dotenv
from aiohttp import web

# 加载 .env 文件中的环境变量
load_dotenv()


def _set_env_if_provided(name: str, value) -> None:
    if value is None:
        return
    os.environ[name] = str(value)


def _set_env_bool_if_provided(name: str, value) -> None:
    if value is None:
        return
    os.environ[name] = "1" if bool(value) else "0"


def parse_cli_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(add_help=True)

    parser.add_argument(
        '--debug',
        action='store_true',
        help='Enable WebView devtools and print outbound network requests in the console',
    )

    webview_group = parser.add_mutually_exclusive_group()
    webview_group.add_argument('--webview', dest='auto_open_webview', action='store_true', default=None,
                               help='Enable embedded WebView window')
    webview_group.add_argument('--no-webview', dest='auto_open_webview', action='store_false', default=None,
                               help='Disable embedded WebView; print URL only')

    lock_group = parser.add_mutually_exclusive_group()
    lock_group.add_argument('--lock-manual-controls', dest='lock_manual_controls', action='store_true', default=None,
                            help='Hide/disable manual controls in UI and reject related backend operations')
    lock_group.add_argument('--unlock-manual-controls', dest='lock_manual_controls', action='store_false', default=None,
                            help='Enable manual controls (default behavior when config allows)')

    lang_group = parser.add_mutually_exclusive_group()
    lang_group.add_argument('--use-system-language', dest='use_system_language', action='store_true', default=None,
                            help='Use OS language as translation target')
    lang_group.add_argument('--no-system-language', dest='use_system_language', action='store_false', default=None,
                            help='Do not use OS language; use --target-lang')

    parser.add_argument('--target-lang', dest='target_lang', default=None, help='Translation target language (ISO 639-1)')
    parser.add_argument('--target-lang-1', dest='target_lang_1', default=None)
    parser.add_argument('--target-lang-2', dest='target_lang_2', default=None)
    parser.add_argument(
        '--osc-send-text-mode',
        dest='osc_send_text_mode',
        choices=('smart', 'translation_only', 'source_only'),
        default=None,
        help='OSC text selection mode: smart | translation_only | source_only',
    )

    parser.add_argument('--server-host', dest='server_host', default=None)
    parser.add_argument('--server-port', dest='server_port', type=int, default=None)

    parser.add_argument(
        '--provider', dest='translation_provider', choices=('soniox', 'gemini', 'local'), default=None,
        help='Translation provider to use (otherwise read from TRANSLATION_PROVIDER / prompted at startup)',
    )

    # --- Shared local VAD / silence-sleep options ---
    sleep_group = parser.add_mutually_exclusive_group()
    sleep_group.add_argument(
        '--sleep-on-silence',
        dest='sleep_on_silence',
        action='store_true',
        default=None,
        help='Close the active provider stream after long local silence and reopen when speech resumes',
    )
    sleep_group.add_argument(
        '--no-sleep-on-silence',
        dest='sleep_on_silence',
        action='store_false',
        default=None,
        help='Disable long-silence stream sleeping for the active provider',
    )
    parser.add_argument('--sleep-idle-seconds', dest='sleep_idle_seconds', type=float, default=None)
    parser.add_argument('--sleep-pre-roll-seconds', dest='sleep_pre_roll_seconds', type=float, default=None)
    parser.add_argument('--sleep-speech-window-seconds', dest='sleep_speech_window_seconds', type=float, default=None)
    parser.add_argument('--sleep-speech-grace-seconds', dest='sleep_speech_grace_seconds', type=float, default=None)
    parser.add_argument('--sleep-vad-threshold', dest='sleep_vad_threshold', type=float, default=None)

    # --- Soniox-specific options ---
    parser.add_argument('--soniox-temp-key-url', dest='soniox_temp_key_url', default=None)
    parser.add_argument('--soniox-websocket-url', dest='soniox_websocket_url', default=None)
    soniox_sleep_group = parser.add_mutually_exclusive_group()
    soniox_sleep_group.add_argument(
        '--soniox-sleep-on-silence',
        dest='soniox_sleep_on_silence',
        action='store_true',
        default=None,
        help='Close the Soniox stream after long local silence and reopen when speech resumes',
    )
    soniox_sleep_group.add_argument(
        '--no-soniox-sleep-on-silence',
        dest='soniox_sleep_on_silence',
        action='store_false',
        default=None,
        help='Disable long-silence Soniox stream sleeping',
    )

    # --- Gemini-specific options ---
    parser.add_argument('--gemini-temp-key-url', dest='gemini_temp_key_url', default=None)
    parser.add_argument('--gemini-websocket-url', dest='gemini_websocket_url', default=None)
    parser.add_argument('--gemini-model', dest='gemini_model', default=None)
    gemini_sleep_group = parser.add_mutually_exclusive_group()
    gemini_sleep_group.add_argument(
        '--gemini-sleep-on-silence',
        dest='gemini_sleep_on_silence',
        action='store_true',
        default=None,
        help='Close the Gemini stream after long local silence and reopen when speech resumes',
    )
    gemini_sleep_group.add_argument(
        '--no-gemini-sleep-on-silence',
        dest='gemini_sleep_on_silence',
        action='store_false',
        default=None,
        help='Disable long-silence Gemini stream sleeping',
    )

    twitch_group = parser.add_mutually_exclusive_group()
    twitch_group.add_argument('--use-twitch-audio-stream', dest='use_twitch_audio_stream', action='store_true', default=None)
    twitch_group.add_argument('--no-twitch-audio-stream', dest='use_twitch_audio_stream', action='store_false', default=None)
    parser.add_argument('--twitch-channel', dest='twitch_channel', default=None)
    parser.add_argument('--twitch-stream-quality', dest='twitch_stream_quality', default=None)
    parser.add_argument('--ffmpeg-path', dest='ffmpeg_path', default=None)

    refine_toggle_group = parser.add_mutually_exclusive_group()
    refine_toggle_group.add_argument('--llm-refine', dest='llm_refine_default_mode', action='store_const', const='refine',
                                     default=None,
                                     help='Enable LLM refine by default (can be toggled in UI if unlocked)')
    refine_toggle_group.add_argument('--no-llm-refine', dest='llm_refine_default_mode', action='store_const', const='off',
                                     default=None,
                                     help='Disable LLM refine by default (can be toggled in UI if unlocked)')
    parser.add_argument(
        '--llm-refine-diff-mode',
        dest='llm_refine_diff_mode',
        choices=('off', 'additions', 'additions_deletions', 'two_lines'),
        default=None,
        help='Frontend visualization of refine edits: off | additions | additions_deletions | two_lines (no UI toggle)',
    )

    return parser.parse_known_args(argv)


def apply_cli_overrides_to_env(args: argparse.Namespace) -> None:
    _set_env_bool_if_provided('AUTO_OPEN_WEBVIEW', args.auto_open_webview)
    _set_env_bool_if_provided('LOCK_MANUAL_CONTROLS', args.lock_manual_controls)

    _set_env_bool_if_provided('USE_SYSTEM_LANGUAGE', args.use_system_language)
    _set_env_if_provided('TARGET_LANG', args.target_lang)
    _set_env_if_provided('TARGET_LANG_1', args.target_lang_1)
    _set_env_if_provided('TARGET_LANG_2', args.target_lang_2)
    _set_env_if_provided('OSC_SEND_TEXT_MODE', args.osc_send_text_mode)

    if args.target_lang is not None and args.use_system_language is None:
        os.environ['USE_SYSTEM_LANGUAGE'] = '0'

    _set_env_if_provided('SERVER_HOST', args.server_host)
    if args.server_port is not None:
        _set_env_if_provided('SERVER_PORT', int(args.server_port))

    _set_env_if_provided('TRANSLATION_PROVIDER', args.translation_provider)

    _set_env_bool_if_provided('SLEEP_ON_SILENCE', args.sleep_on_silence)
    _set_env_if_provided('SLEEP_IDLE_SECONDS', args.sleep_idle_seconds)
    _set_env_if_provided('SLEEP_PRE_ROLL_SECONDS', args.sleep_pre_roll_seconds)
    _set_env_if_provided('SLEEP_SPEECH_WINDOW_SECONDS', args.sleep_speech_window_seconds)
    _set_env_if_provided('SLEEP_SPEECH_GRACE_SECONDS', args.sleep_speech_grace_seconds)
    _set_env_if_provided('SLEEP_VAD_THRESHOLD', args.sleep_vad_threshold)

    _set_env_if_provided('SONIOX_TEMP_KEY_URL', args.soniox_temp_key_url)
    _set_env_if_provided('SONIOX_WEBSOCKET_URL', args.soniox_websocket_url)
    _set_env_bool_if_provided('SONIOX_SLEEP_ON_SILENCE', args.soniox_sleep_on_silence)

    _set_env_if_provided('GEMINI_TEMP_KEY_URL', args.gemini_temp_key_url)
    _set_env_if_provided('GEMINI_WEBSOCKET_URL', args.gemini_websocket_url)
    _set_env_if_provided('GEMINI_MODEL', args.gemini_model)
    _set_env_bool_if_provided('GEMINI_SLEEP_ON_SILENCE', args.gemini_sleep_on_silence)

    _set_env_bool_if_provided('USE_TWITCH_AUDIO_STREAM', args.use_twitch_audio_stream)
    _set_env_if_provided('TWITCH_CHANNEL', args.twitch_channel)
    _set_env_if_provided('TWITCH_STREAM_QUALITY', args.twitch_stream_quality)
    _set_env_if_provided('FFMPEG_PATH', args.ffmpeg_path)

    _set_env_if_provided('LLM_REFINE_DEFAULT_MODE', args.llm_refine_default_mode)
    _set_env_if_provided('LLM_REFINE_DIFF_MODE', args.llm_refine_diff_mode)


class ProviderManager:
    """Holds the active translation provider + API key as runtime state and
    performs in-process hot-switching (rebuild the session without restarting the
    process). The frontend localStorage is the source of truth for provider/key;
    env keys act as a read-only fallback. The program never writes .env.
    """

    def __init__(self, logger, ipc_server, osc_manager_obj, broadcast_callback):
        import realtime_subtitle.core.config as config

        self.config = config
        self.logger = logger
        self.ipc_server = ipc_server
        self.osc_manager = osc_manager_obj
        self.broadcast_callback = broadcast_callback
        self.web_server = None
        self.loop = None
        # Serializes every session stop/start (provider hot-switch, /restart,
        # pause/resume). Two overlapping lifecycles can each start a stream —
        # e.g. the startup relay setup rebuilding the session while /restart
        # restarts the old one — leaving two live streams broadcasting
        # interleaved frames (subtitles flicker between two hypotheses).
        self.lifecycle_lock = asyncio.Lock()

        # New random id per process; lets the frontend tell whether its
        # localStorage override has already been pushed to this backend instance.
        self.boot_id = secrets.token_hex(8)

        # Runtime key overrides pushed from the UI; None => fall back to env.
        self.runtime_keys = {"soniox": None, "gemini": None, "local": None}

        # Connection mode: "direct" (user's own provider key) or "relay" (hosted
        # subtitle-server). The relay token is the long-lived ss_ account key,
        # shared across providers; the UI login / localStorage override take
        # priority over the optional env fallback.
        self.mode = "direct"
        self.relay_token = config.SUBTITLE_SERVER_TOKEN or ""
        self.relay_epoch = 0

        self.provider = config.TRANSLATION_PROVIDER
        self.translation_mode = config.TRANSLATION_MODE
        # Unified 翻译模式 (fast/accurate/hybrid/refine) as last set from the UI.
        # None = never set; sessions keep their env-driven default. Must survive
        # apply_provider rebuilds — a fresh session otherwise silently reverts to
        # the default (准确 lost => soniox reopens with translation ON and bills
        # at the full rate).
        self.ui_translation_mode = None
        self.target_lang = config.TRANSLATION_TARGET_LANG
        self.target_lang_1 = config.canonicalize_target_lang(config.TARGET_LANG_1, self.provider) or "en"
        self.target_lang_2 = config.canonicalize_target_lang(config.TARGET_LANG_2, self.provider) or ("ja" if self.target_lang_1 == "en" else "en")
        self.audio_source = "twitch" if bool(getattr(config, "USE_TWITCH_AUDIO_STREAM", False)) else "system"
        self.microphone_device_id = str(getattr(config, "MICROPHONE_DEVICE_ID", "") or "").strip()
        self.output_device_id = str(getattr(config, "OUTPUT_DEVICE_ID", "") or "").strip()

        self.lock_manual_controls = bool(config.LOCK_MANUAL_CONTROLS)
        self.setup_required = False

        self._env_get_api_key = None
        self._session_mod = None
        self._ipc_started = False
        self.transcript_recorder = None

    # ----- provider module wiring -----
    def _provider_modules(self, provider):
        if provider == "local":
            import realtime_subtitle.sessions.local_session as session_mod
            from realtime_subtitle.sessions.local_session import LocalInferenceSession as SessionClass
            from realtime_subtitle.sessions.local_client import get_api_key
        elif provider == "gemini":
            import realtime_subtitle.sessions.gemini_session as session_mod
            from realtime_subtitle.sessions.gemini_session import GeminiSession as SessionClass
            from realtime_subtitle.sessions.gemini_client import get_api_key
        else:
            import realtime_subtitle.sessions.soniox_session as session_mod
            from realtime_subtitle.sessions.soniox_session import SonioxSession as SessionClass
            from realtime_subtitle.sessions.soniox_client import get_api_key
        return session_mod, SessionClass, get_api_key

    # ----- key helpers -----
    def env_key_present(self, provider) -> bool:
        from realtime_subtitle.core.provider_setup import provider_has_env_key
        return provider_has_env_key(provider)

    def key_source(self) -> str:
        if self.provider == "local":
            return "local"
        if self.mode == "relay":
            if self.relay_token:
                # Distinguish an env-pinned token from a UI/localStorage one so
                # the frontend knows whether it must push its saved token.
                return "env" if self.relay_token == (self.config.SUBTITLE_SERVER_TOKEN or "") and self.config.SUBTITLE_SERVER_TOKEN else "localstorage"
            return "none"
        if self.runtime_keys.get(self.provider):
            return "localstorage"
        if self.env_key_present(self.provider):
            return "env"
        return "none"

    def uses_temp_api_key(self, provider) -> bool:
        """Whether the active key for a provider is a dispenser-fetched temp key.

        A runtime override (localStorage) or a persistent env key counts as a
        real key; otherwise the key comes from the temp-key dispenser URL. Note
        this is NOT env_key_present(), which also treats a temp-key URL as a
        present key.
        """
        if provider == "local" or self.runtime_keys.get(provider):
            return False
        env_key = "GEMINI_API_KEY" if provider == "gemini" else "SONIOX_API_KEY"
        return not bool(os.environ.get(env_key, "").strip())

    def get_api_key(self) -> str:
        """Return the active key for the current provider (may raise if none).

        Used by web_server restart/resume handlers.
        """
        if self.provider == "local":
            return "local-on-device"
        if self.mode == "relay":
            if self.relay_token:
                return self.relay_token
            raise RuntimeError("Not signed in to the subtitle server")
        override = self.runtime_keys.get(self.provider)
        if override:
            return override
        if self._env_get_api_key is None:
            raise RuntimeError("No API key getter configured")
        return self._env_get_api_key()

    def _resolve_current_key(self):
        """Non-raising key resolution. Returns (key_or_none, error_or_none).

        In relay mode the active credential is the subtitle-server account token
        (shared across providers); the session uses it as the relay bearer.
        """
        if self.provider == "local":
            return "local-on-device", None
        if self.mode == "relay":
            if self.relay_token:
                return self.relay_token, None
            return None, "Not signed in to the subtitle server"
        override = self.runtime_keys.get(self.provider)
        if override:
            return override, None
        if self._env_get_api_key is None:
            return None, "No API key getter configured"
        try:
            return self._env_get_api_key(), None
        except Exception as error:
            return None, str(error)

    # ----- IPC lifecycle -----
    async def _sync_ipc(self, session_running: bool):
        from realtime_subtitle.core.config import IPC_ENABLED
        want = bool(IPC_ENABLED) and session_running
        if want and not self._ipc_started:
            try:
                await self.ipc_server.start()
                self._ipc_started = True
            except Exception as e:
                print(f"⚠️  Failed to start IPC server: {e}")
        elif not want and self._ipc_started:
            try:
                await self.ipc_server.stop()
            except Exception:
                pass
            self._ipc_started = False

    def _capture_audio_preferences(self, session=None) -> None:
        """Remember runtime audio choices before replacing a session."""
        if session is None and self.web_server is not None:
            session = getattr(self.web_server, "session", None)
        if session is None:
            return

        if hasattr(session, "get_audio_capture_settings"):
            self._audio_capture_settings = session.get_audio_capture_settings()

        if hasattr(session, "get_audio_source"):
            try:
                source = str(session.get_audio_source() or "").strip().lower()
                if source in ("system", "microphone", "mix", "twitch"):
                    self.audio_source = source
            except Exception:
                pass

        if hasattr(session, "get_microphone_device_id"):
            try:
                self.microphone_device_id = str(session.get_microphone_device_id() or "").strip()
            except Exception:
                pass

        if hasattr(session, "get_output_device_id"):
            try:
                self.output_device_id = str(session.get_output_device_id() or "").strip()
            except Exception:
                pass

    def _apply_ui_translation_mode(self, session) -> None:
        if self.ui_translation_mode and hasattr(session, "set_translation_mode"):
            try:
                res = session.set_translation_mode(self.ui_translation_mode)
                if isinstance(res, tuple) and res and res[0] is False:
                    if hasattr(session, "get_translation_mode"):
                        self.ui_translation_mode = session.get_translation_mode()
            except Exception as e:
                print(f"⚠️  Failed to re-apply translation mode: {e}")
                if hasattr(session, "get_translation_mode"):
                    self.ui_translation_mode = session.get_translation_mode()

    def _apply_audio_preferences(self, session) -> None:
        """Apply remembered audio choices to a freshly-created session."""
        if session is None:
            return

        capture = getattr(self, "_audio_capture_settings", None)
        if capture is None and hasattr(session, "get_audio_capture_settings"):
            # The session loaded the opt-in preferences before capture starts.
            self._capture_audio_preferences(session)
            return
        if capture is not None and hasattr(session, "set_audio_capture_settings"):
            session.set_audio_capture_settings(capture, validate_window=False)
            return

        if hasattr(session, "set_microphone_device_id"):
            try:
                session.set_microphone_device_id(self.microphone_device_id)
            except Exception as error:
                print(f"⚠️  Failed to restore microphone device selection: {error}")

        if hasattr(session, "set_output_device_id"):
            try:
                session.set_output_device_id(self.output_device_id)
            except Exception as error:
                print(f"⚠️  Failed to restore output device selection: {error}")

        source = str(self.audio_source or "").strip().lower()
        if source in ("system", "microphone", "mix") and hasattr(session, "set_audio_source"):
            try:
                session.set_audio_source(source)
            except Exception as error:
                print(f"⚠️  Failed to restore audio source selection: {error}")

    # ----- hot switch -----
    async def replace_relay_token(self, token: str, *, expected_epoch=None) -> bool:
        """Login callbacks can precede the UI provider switch. Drain the old identity first."""
        token = str(token).strip()
        async with self.lifecycle_lock:
            if expected_epoch is not None and expected_epoch != self.relay_epoch:
                return False
            if self.mode == "relay" and token != self.relay_token:
                result = await self._apply_provider_locked(
                    self.provider, mode="relay", relay_token=token, start_paused=True,
                )
                return not result.get("busy") and self.relay_token == token
            if token != self.relay_token:
                self.relay_epoch += 1
            self.relay_token = token
            self.config.set_relay_token(token)
            return True

    async def apply_provider(self, provider, **kwargs) -> dict:
        """Switch provider/key/mode (and optionally translation) in-process."""
        async with self.lifecycle_lock:
            return await self._apply_provider_locked(provider, **kwargs)

    async def _apply_provider_locked(
        self,
        provider,
        *,
        api_key=None,
        use_env=False,
        soniox_region=None,
        model=None,
        mode=None,
        relay_token=None,
        expected_relay_epoch=None,
        translation_mode=None,
        ui_translation_mode=None,
        target_lang=None,
        target_lang_1=None,
        target_lang_2=None,
        start_paused=False,
    ) -> dict:
        if expected_relay_epoch is not None and expected_relay_epoch != self.relay_epoch:
            return {"started": False, "busy": True, "error": "Account changed. Please retry."}
        # Stop old session before mutating provider/mode/key config so a
        # timed-out drain never leaves global state pointing at a provider
        # that failed to replace the live session.
        old_session = self.web_server.session if self.web_server else None
        self._capture_audio_preferences(old_session)
        if old_session is not None:
            try:
                from realtime_subtitle.sessions.lifecycle import stop_session
                stopped = await stop_session(old_session)
            except Exception as e:
                print(f"⚠️  Error stopping previous session: {e}")
                stopped = False
            if not stopped:
                message = "Previous recognition session is still shutting down; please retry."
                print(f"⚠️  Failed to switch provider: {message}")
                return {
                    "started": False,
                    "setup_required": self.setup_required,
                    "downgraded_two_way": False,
                    "busy": True,
                    "error": message,
                }

        speak = getattr(self.web_server, "speak_session", None)
        if (self.mode == "relay" and relay_token is not None
                and (not relay_token or self.relay_token != str(relay_token).strip())
                and speak is not None):
            # This includes local ASR with an authenticated LLM-only connection.
            if await speak.stop() is False:
                return {"started": False, "busy": True, "error": "Previous Speak session is still stopping."}

        provider = self.config.set_active_provider(provider)
        self.provider = provider

        # Connection mode: "direct" (own provider key) or "relay" (hosted).
        # The local provider recognizes on-device in both; in relay mode it
        # also keeps an LLM-only relay session (hosted LLM + telemetry).
        if provider == "local" and not self.config.RELAY_AVAILABLE:
            self.mode = "direct"
        elif mode is not None:
            m = str(mode).strip().lower()
            if m in ("direct", "relay"):
                self.mode = m
        if relay_token is not None:
            if not relay_token or self.relay_token != str(relay_token).strip():
                self.relay_epoch += 1
            self.relay_token = str(relay_token).strip()
        # Push relay state into config so the sessions connect appropriately.
        self.config.set_relay_mode(self.mode == "relay")
        self.config.set_relay_token(self.relay_token)
        if speak is not None and hasattr(speak, "sync_relay_mode"):
            try:
                await speak.sync_relay_mode()
            except Exception as e:
                print(f"⚠️  Error syncing Speak relay mode: {e}")

        # Soniox regional endpoint (us | eu | jp); only meaningful for Soniox.
        if provider == "soniox" and soniox_region is not None:
            self.config.set_soniox_region(soniox_region)
        # Recognition model of the provider (unknown names keep the current one).
        if model is not None and provider in ("soniox", "gemini"):
            self.config.set_provider_model(provider, model)

        if use_env:
            self.runtime_keys[provider] = None
        elif api_key is not None:
            self.runtime_keys[provider] = api_key

        # Keep the silence-sleep cost saver in sync with the active key type:
        # temporary (dispenser) keys keep the stream open; real keys may sleep.
        # In relay mode the account token behaves like a persistent real key
        # (and sleeping during silence also stops relay billing).
        uses_temp = False if self.mode == "relay" or provider == "local" else self.uses_temp_api_key(provider)
        self.config.set_uses_temp_api_key(provider, uses_temp)

        if translation_mode is not None:
            self.translation_mode = translation_mode
        if ui_translation_mode is not None:
            normalized_ui_mode = str(ui_translation_mode).strip().lower()
            if normalized_ui_mode in ("off", "fast", "accurate", "hybrid"):
                self.ui_translation_mode = (
                    "hybrid"
                    if provider != "local" and normalized_ui_mode == "off"
                    else normalized_ui_mode
                )
        if target_lang is not None:
            self.target_lang = target_lang
        if target_lang_1 is not None:
            self.target_lang_1 = target_lang_1
        if target_lang_2 is not None:
            self.target_lang_2 = target_lang_2

        # Gemini Live Translation has no two-way mode: downgrade to one-way and
        # use the first language as the target.
        downgraded_two_way = False
        if provider == "gemini" and self.translation_mode == "two_way":
            self.translation_mode = "one_way"
            if self.target_lang_1:
                self.target_lang = self.target_lang_1
            downgraded_two_way = True

        try:
            await asyncio.to_thread(self.logger.close_log_file)
        except Exception:
            pass

        # Build + wire new session.
        session_mod, SessionClass, env_get_api_key = self._provider_modules(provider)
        self._session_mod = session_mod
        self._env_get_api_key = env_get_api_key
        new_session = SessionClass(self.logger, self.broadcast_callback)

        try:
            new_session.set_translation_target_lang(self.target_lang)
        except Exception:
            pass
        if self.translation_mode == "two_way" and hasattr(new_session, "set_target_langs"):
            new_session.set_target_langs(self.target_lang_1, self.target_lang_2)
        # Re-apply the unified 翻译模式 BEFORE start so 准确 opens the stream with
        # soniox translation already disabled (correct billing factor, no
        # translation tokens) instead of needing another restart.
        self._apply_ui_translation_mode(new_session)
        self._apply_audio_preferences(new_session)

        if (
            self.web_server is not None
            and hasattr(self.web_server, "is_pack_enabled")
            and hasattr(new_session, "set_vrchat_pack_enabled")
        ):
            new_session.set_vrchat_pack_enabled(self.web_server.is_pack_enabled("vrchat"))

        if self.web_server is not None:
            self.web_server.session = new_session
            self.web_server.get_api_key = self.get_api_key
        recorder = self.transcript_recorder or (
            getattr(self.web_server, "transcript_recorder", None)
            if self.web_server is not None
            else None
        )
        if recorder is not None and hasattr(new_session, "set_transcript_recorder"):
            new_session.set_transcript_recorder(recorder)
        feature_usage = (
            getattr(self.web_server, "feature_usage", None)
            if self.web_server is not None
            else None
        )
        if feature_usage is not None and hasattr(new_session, "set_feature_usage_reporter"):
            new_session.set_feature_usage_reporter(feature_usage)
        if (
            self.web_server is not None
            and hasattr(self.web_server, "handle_usage_limit_pause")
            and hasattr(new_session, "set_usage_limit_callback")
        ):
            new_session.set_usage_limit_callback(self.web_server.handle_usage_limit_pause)
        self.ipc_server.set_session(new_session)
        import realtime_subtitle.sessions.realtime_session_base as realtime_session_base
        realtime_session_base.ipc_server = self.ipc_server
        if hasattr(session_mod, "bind_ipc_server"):
            session_mod.bind_ipc_server(self.ipc_server)
        self.osc_manager.set_speaker_labels_enabled(bool(self.config.ENABLE_SPEAKER_DIARIZATION))

        # A paused restore must not start any provider. For local mode this also
        # avoids loading weights until the user starts it.
        listen_active = (
            self.web_server.effective_listen_enabled()
            if self.web_server is not None and hasattr(self.web_server, "effective_listen_enabled")
            else getattr(self.web_server, "listen_enabled", True)
        )
        start_paused = not self.lock_manual_controls and (
            start_paused or not listen_active
            or getattr(self.web_server, "_global_paused", False) is True
        )
        new_session.is_paused = start_paused
        self.setup_required = False

        # Resolve key and start (or mark setup_required).
        key, error = (None, None) if start_paused else self._resolve_current_key()
        started = False
        if key and not start_paused:
            try:
                started_ok = await asyncio.to_thread(
                    new_session.start,
                    key,
                    "pcm_s16le",
                    self.translation_mode,
                    self.loop,
                    translation_target_lang=self.target_lang,
                )
                if started_ok is False:
                    raise RuntimeError("Recognition session failed to start")
                started = True
                self.setup_required = False
            except Exception as e:
                error = str(e)
                print(f"❌ Failed to start session: {e}")
        if not started and not start_paused:
            self.setup_required = True

        await self._sync_ipc(started)

        return {
            "started": started,
            "setup_required": self.setup_required,
            "downgraded_two_way": downgraded_two_way,
            "error": error,
        }

    @staticmethod
    def _saved_hosted_mode_pending() -> bool:
        """True when persisted UI settings already selected hosted mode with a token."""
        try:
            import json
            from realtime_subtitle.core import local_store

            raw = (local_store.load() or {}).get("subtitleServer.v1")
            if not isinstance(raw, str) or not raw.strip():
                return False
            saved = json.loads(raw)
            return (
                isinstance(saved, dict)
                and str(saved.get("mode") or "").strip().lower() == "relay"
                and bool(str(saved.get("token") or "").strip())
            )
        except Exception:
            return False

    async def seed_start(self):
        """Start cloud providers; leave restored local recognition paused."""
        if self.config.RELAY_AVAILABLE and self.provider != "local":
            env_key = os.environ.get(
                "GEMINI_API_KEY" if self.provider == "gemini" else "SONIOX_API_KEY",
                "",
            ).strip()
            relay_token = str(self.relay_token or "").strip()
            if relay_token:
                result = await self.apply_provider(
                    self.provider,
                    mode="relay",
                    relay_token=relay_token,
                    start_paused=False,
                )
            elif self._saved_hosted_mode_pending() or not env_key:
                # The hosted UI will restore the saved account or open login.
                # Do not start direct mode from local env keys or fetch a temp
                # key only to tear it down moments later.
                self.setup_required = True
                print("ℹ️  Hosted account not loaded yet; waiting for the saved sign-in.")
                return {
                    "started": False,
                    "setup_required": True,
                    "downgraded_two_way": False,
                    "error": None,
                }
            else:
                result = await self.apply_provider(
                    self.provider,
                    use_env=True,
                    start_paused=False,
                )
            if result["started"]:
                print(f"✅ Session started with provider '{self.provider}'")
            return result

        result = await self.apply_provider(
            self.provider, use_env=True, start_paused=self.provider == "local"
        )
        if result["started"]:
            print(f"✅ Session started with provider '{self.provider}'")
        elif self.provider == "local" and not result["setup_required"]:
            print("ℹ️  Local recognition is paused; click Start to load models and recognize speech.")
        else:
            print("ℹ️  No usable API key found; waiting for configuration via Settings panel.")
        return result


# graceful_shutdown 的总时限：超过就强制退出进程。
SHUTDOWN_TIMEOUT_SECONDS = 8.0


class OverlayManager:
    """管理原生（PySide6）字幕悬浮窗子进程。

    与 pywebview 主窗口分属不同进程，避免两个 GUI 事件循环冲突。子进程通过
    WebSocket(`/ws`) 接收字幕，并用 REST(`/pause`,`/resume`) 控制识别。
    """

    RUN_FLAG = "--run-overlay"
    MODULE = "realtime_subtitle.outputs.overlay_window"

    def __init__(self, server_url: str, web_server=None, channel: str = "listen"):
        self.server_url = server_url
        self.web_server = web_server
        self.channel = "speak" if channel == "speak" else "listen"
        self._proc = None
        self.is_visible = False

    def is_open(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _build_command(self, hidden: bool = True) -> list[str]:
        # 悬浮窗进程据此监视主程序，主程序没了就自己退出（见 install_parent_watchdog）。
        args = [self.RUN_FLAG, "--url", self.server_url, "--parent-pid", str(os.getpid())]
        if self.channel != "listen":
            args.extend(["--channel", self.channel])
        if hidden:
            args.append("--hidden")
        if getattr(sys, "frozen", False):
            # PyInstaller：重新拉起自身可执行文件，由 main() 顶部分发到 overlay。
            return [sys.executable, *args]
        return [sys.executable, "-m", self.MODULE, *args]

    def open(self, hidden: bool = False) -> bool:
        if self.is_open():
            return True
        import subprocess

        kwargs = {}
        if os.name == "nt":
            # 不为悬浮窗弹出额外的控制台窗口。
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        try:
            # 源码模式用 -m 启动，子进程需要以仓库根目录为 cwd 才能 import realtime_subtitle。
            kwargs.setdefault("cwd", os.path.dirname(os.path.abspath(__file__)))
            self._proc = subprocess.Popen(self._build_command(hidden=hidden), **kwargs)
        except Exception as error:
            print(f"⚠️  Failed to launch subtitle overlay: {error}")
            self._proc = None
            raise
        # 主程序无论怎么退出（正常关闭、崩溃、任务管理器结束），Windows 都会连带
        # 结束悬浮窗进程，不会留在后台。
        from realtime_subtitle.outputs.child_job import bind_to_app_lifetime
        bind_to_app_lifetime(self._proc.pid)
        return True

    def prewarm(self):
        """Pre-warm the overlay process by starting it hidden."""
        try:
            self.open(hidden=True)
        except Exception as e:
            print(f"⚠️  Failed to pre-warm overlay: {e}")

    def close(self) -> bool:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        return False


class VrOverlayManager(OverlayManager):
    """管理 SteamVR 字幕悬浮窗子进程（vr_overlay.py）。

    子进程启动后自己等待 SteamVR（未运行时静默重试），并通过 POST /vr-overlay
    {"action": "report"} 回报是否已连上；显隐与位置模式经 WebSocket 下发。
    不预热：只有用户打开过 VR 字幕时才拉起进程。
    """

    RUN_FLAG = "--run-vr-overlay"
    MODULE = "realtime_subtitle.outputs.vr_overlay"

    def __init__(self, server_url: str, web_server=None, channel: str = "listen"):
        super().__init__(server_url, web_server=web_server, channel=channel)
        self.connected = False
        self.attach_mode = "body"

    @staticmethod
    def available() -> bool:
        import importlib.util
        try:
            return importlib.util.find_spec("openvr") is not None
        except Exception:
            return False


def run_server(app, sock):
    """在单独的线程中运行Web服务器"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        # 在非主线程运行时必须禁用信号处理（Linux 下否则会触发 set_wakeup_fd 报错）
        web.run_app(app, print=None, sock=sock, handle_signals=False)
    except Exception as e:
        print(f"Error in server thread: {e}")
    finally:
        sock.close()


def _configure_linux_webview_backend() -> None:
    """Prefer X11 (XWayland) for GTK pywebview on Linux when DISPLAY is set.

    Wayland's xdg_shell ignores Gtk.Window.set_keep_above(), which silently breaks
    always-on-top; XWayland honors _NET_WM_STATE_ABOVE.
    """
    if (
        sys.platform.startswith("linux")
        and "GDK_BACKEND" not in os.environ
        and os.environ.get("DISPLAY")
    ):
        os.environ["GDK_BACKEND"] = "x11"


def _linux_webview_window_size(base_width: int, base_height: int) -> tuple[int, int]:
    """Scale logical DIP window size to match Windows HiDPI sizing under GTK/X11.

    Unlike WinForms/pywebview on Windows, GTK under XWayland treats resize(w, h)
    in raw X11 pixels while WebKit2GTK still applies Xft.dpi (devicePixelRatio).
    """
    if not sys.platform.startswith("linux"):
        return base_width, base_height
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, Gtk

        ok, _ = Gtk.init_check([])
        if not ok:
            return base_width, base_height
        screen = Gdk.Screen.get_default()
        display = Gdk.Display.get_default()
        if screen is None or display is None:
            return base_width, base_height

        dpi = float(screen.get_resolution() or 0.0)
        if dpi <= 0.0:
            return base_width, base_height

        monitor = display.get_primary_monitor() or (
            display.get_monitor(0) if display.get_n_monitors() > 0 else None
        )
        scale_factor = max(1, int(monitor.get_scale_factor())) if monitor is not None else 1
        ratio = max(1.0, (dpi / 96.0) / scale_factor)
        width = int(round(base_width * ratio))
        height = int(round(base_height * ratio))

        if monitor is not None:
            geom = monitor.get_geometry()
            if geom.width > 0:
                width = min(width, max(base_width, int(geom.width * 0.9)))
            if geom.height > 0:
                height = min(height, max(base_height, int(geom.height * 0.9)))
        return width, height
    except Exception:
        return base_width, base_height


def _get_win32_zorder_api():
    """Return a private ctypes WinDLL('user32') configured with 64-bit-safe HWND signatures."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    return user32


def _sync_settings_form_topmost(cf, active: bool, main_on_top: bool, user32=None) -> None:
    """Keep Settings above a topmost main window only while active; drop behind other apps on blur."""
    if cf is None or getattr(cf, "IsDisposed", False):
        return
    try:
        if user32 is None:
            if os.name != "nt":
                return
            user32 = _get_win32_zorder_api()

        handle_obj = getattr(cf, "Handle", None)
        cf_hwnd = int(handle_obj.ToInt64()) if hasattr(handle_obj, "ToInt64") else int(handle_obj or 0)
        HWND_TOPMOST = -1
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        GWL_EXSTYLE = -20
        WS_EX_TOPMOST = 0x00000008
        GW_OWNER = 4

        if active:
            want_top = bool(main_on_top)
            if bool(cf.TopMost) != want_top:
                cf.TopMost = want_top
            if want_top and cf_hwnd:
                user32.SetWindowPos(
                    cf_hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
        else:
            fg = int(user32.GetForegroundWindow() or 0)
            if fg and cf_hwnd and int(user32.GetWindow(fg, GW_OWNER) or 0) == cf_hwnd:
                # Keep Settings topmost while its own modal dialog (e.g. confirm / picker) is active.
                return
            if bool(cf.TopMost):
                cf.TopMost = False
            if fg and cf_hwnd and fg != cf_hwnd:
                fg_ex = int(user32.GetWindowLongW(fg, GWL_EXSTYLE) or 0)
                if (fg_ex & WS_EX_TOPMOST) == 0:
                    # Place Settings directly behind the newly active normal window.
                    user32.SetWindowPos(
                        cf_hwnd, fg, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                    )
    except Exception:
        pass


def main():
    # PyInstaller's executable cannot be launched with ``python -m``.  Local
    # GPU probing uses this private child-process entry so Vulkan enumeration
    # stays isolated from the long-running subtitle server in frozen builds.
    if "--probe-local-gpus" in sys.argv:
        import json
        from realtime_subtitle.local_inference.gpu_devices import enumerate_gpu_devices

        print(json.dumps(enumerate_gpu_devices(), ensure_ascii=False))
        return

    # 当以 `--run-overlay` 启动时，进入原生字幕悬浮窗（独立 GUI 进程）。
    # 冻结成 exe 后由主程序重新拉起自身走到这里；源码模式下则用 -m 拉起 realtime_subtitle.outputs.overlay_window。
    if "--run-overlay" in sys.argv:
        from realtime_subtitle.outputs.overlay_window import main as overlay_main
        sys.exit(overlay_main())
    if "--run-vr-overlay" in sys.argv:
        from realtime_subtitle.outputs.vr_overlay import main as vr_overlay_main
        sys.exit(vr_overlay_main())
    if "--run-settings-window" in sys.argv:
        from realtime_subtitle.web.settings_window import main as settings_window_main
        sys.exit(settings_window_main())
    if "--run-cohere-asr-worker" in sys.argv:
        from realtime_subtitle.local_inference.cohere_asr_worker import main as cohere_worker_main
        sys.exit(cohere_worker_main())

    # Existing desktop shortcuts follow the currently running downloaded version.
    # This never creates a shortcut; creation remains an explicit post-login choice.
    try:
        from realtime_subtitle.core.desktop_shortcut import repair_existing_shortcuts
        shortcut_result = repair_existing_shortcuts()
        if shortcut_result.get("updated"):
            print(f"✅ Updated {shortcut_result['updated']} desktop shortcut(s) to this version")
    except Exception as error:
        print(f"⚠️  Failed to refresh desktop shortcut: {error}")

    args, _unknown = parse_cli_args(sys.argv[1:])
    apply_cli_overrides_to_env(args)

    if args.debug:
        from realtime_subtitle.core.network_debug import enable as enable_network_debug
        enable_network_debug()

    # 非交互式解析翻译 provider（soniox|gemini|local）。必须在导入 config 之前完成，
    # 以便 config 在求值时能读到 TRANSLATION_PROVIDER。
    from realtime_subtitle.core.provider_setup import resolve_provider
    provider = resolve_provider()

    import realtime_subtitle.core.config as config
    from realtime_subtitle.core.config import (
        SERVER_HOST, SERVER_PORT, AUTO_OPEN_WEBVIEW,
    )
    if AUTO_OPEN_WEBVIEW:
        # 没有 WebView2 时 pywebview 会退回 IE 内核，界面无法使用；先让用户装上再启动。
        from realtime_subtitle.core import webview2_runtime
        try:
            can_continue = (not webview2_runtime.needs_check()
                            or webview2_runtime.ensure_webview2_runtime())
        except Exception as error:
            print(f"⚠️  WebView2 Runtime check failed: {error}")
            can_continue = True
        if not can_continue:
            print("👋 WebView2 Runtime is required; exiting")
            sys.exit(0)
    # After config has loaded .env, so both sources are checked.
    from realtime_subtitle.core.legacy_env import warn_legacy_settings
    warn_legacy_settings(sys.argv[1:])
    from realtime_subtitle.core.logger import TranscriptLogger
    from realtime_subtitle.web.web_server import WebServer
    from realtime_subtitle.web.ipc_server import IPCServer
    from realtime_subtitle.outputs.osc_manager import osc_manager

    # 创建日志记录器
    logger = TranscriptLogger()

    # 创建Web服务器（会在创建session时传入）
    web_server = None
    window = None
    window_title = "Realtime Subtitle"
    window_commands: queue.SimpleQueue[tuple[str, object] | None] = queue.SimpleQueue()

    # broadcast 回调引用 web_server（在 ProviderManager 重建 session 后仍然有效，
    # 因为广播是 WebServer 的方法而非 session 的）。
    def broadcast_callback(data):
        if web_server:
            return web_server.broadcast_to_clients(data)
        return asyncio.sleep(0)  # 返回一个空的协程

    ipc_server = IPCServer()

    # 运行时 provider/key 状态管理器（支持热切换）。
    provider_manager = ProviderManager(logger, ipc_server, osc_manager, broadcast_callback)

    # 锁定手动控制且当前 provider 没有可用的 env key ⇒ 直接报错退出
    # （锁定模式下 UI 不能配置，配置只能来自环境变量）。
    if provider_manager.lock_manual_controls and provider != "local" and not provider_manager.env_key_present(provider):
        print("❌ LOCK_MANUAL_CONTROLS is enabled but no API key is configured for "
              f"provider '{provider}'.")
        print("   In locked mode the key can only come from the environment "
              f"(set {'GEMINI_API_KEY' if provider == 'gemini' else 'SONIOX_API_KEY'} "
              "or the corresponding TEMP_KEY_URL).")
        sys.exit(1)

    # 先创建一个占位 session 对象，供 WebServer 在尚未配置 key 时也能响应 /ui-config。
    _seed_mod, _SeedSession, _seed_getter = provider_manager._provider_modules(provider)
    session = _SeedSession(logger, broadcast_callback)
    provider_manager._session_mod = _seed_mod
    provider_manager._env_get_api_key = _seed_getter

    # OSC 输出是否带说话人标签：Soniox 分离说话人时启用，Gemini 关闭
    osc_manager.set_speaker_labels_enabled(bool(config.ENABLE_SPEAKER_DIARIZATION))

    # 创建Web服务器
    web_server = WebServer(session, logger)
    web_server.get_api_key = provider_manager.get_api_key
    web_server.provider_manager = provider_manager
    provider_manager.transcript_recorder = web_server.transcript_recorder
    if hasattr(session, "set_transcript_recorder"):
        session.set_transcript_recorder(web_server.transcript_recorder)

    ipc_server.set_session(session)
    ipc_server.is_others_sending_osc = web_server._is_others_sending_osc
    if getattr(web_server, "speak_session", None) is not None:
        ipc_server.add_foreign_speech_listener(web_server.speak_session.record_foreign_speech)
    import realtime_subtitle.sessions.realtime_session_base as realtime_session_base
    realtime_session_base.ipc_server = ipc_server
    if hasattr(_seed_mod, "bind_ipc_server"):
        _seed_mod.bind_ipc_server(ipc_server)
    web_server.ipc_server = ipc_server

    provider_manager.web_server = web_server

    def apply_window_on_top_fallback(on_top: bool) -> bool:
        """在 pywebview 动态置顶失败时，使用 Win32 兜底。"""
        if os.name != 'nt' or window is None:
            return False

        try:
            import ctypes

            user32 = ctypes.windll.user32

            hwnd = None
            native = getattr(window, 'native', None)
            handle = getattr(native, 'Handle', None) if native is not None else None
            if handle is not None:
                if hasattr(handle, 'ToInt64'):
                    hwnd = int(handle.ToInt64())
                elif hasattr(handle, 'ToInt32'):
                    hwnd = int(handle.ToInt32())

            if not hwnd:
                hwnd = user32.FindWindowW(None, window_title)
            if not hwnd:
                return False

            HWND_TOPMOST = -1
            HWND_NOTOPMOST = -2
            SWP_NOSIZE = 0x0001
            SWP_NOMOVE = 0x0002
            SWP_NOACTIVATE = 0x0010
            SWP_ASYNCWINDOWPOS = 0x4000

            insert_after = HWND_TOPMOST if bool(on_top) else HWND_NOTOPMOST
            flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS

            return bool(user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags))
        except Exception:
            return False

    def set_window_on_top(on_top: bool) -> bool:
        """请求动态切换 WebView 窗口置顶状态。"""
        if not AUTO_OPEN_WEBVIEW or window is None:
            return False

        try:
            window_commands.put_nowait(("on_top", bool(on_top)))
            return True
        except Exception:
            return False

    def set_window_theme(dark: bool) -> bool:
        """请求切换主窗口原生标题栏的深/浅色外观。"""
        if not AUTO_OPEN_WEBVIEW or window is None:
            return False

        try:
            window_commands.put_nowait(("theme", bool(dark)))
            return True
        except Exception:
            return False

    def open_settings_window(section: str = "listen", focus: str = "") -> bool:
        """请求打开或聚焦独立设置大窗口。"""
        if not AUTO_OPEN_WEBVIEW:
            return False
        sec = str(section or "listen")
        foc = str(focus or "")
        if os.name == "nt" and getattr(web_server, "settings_popup_mode", "") == "webview_direct":
            try:
                window_commands.put_nowait(("open_settings_direct", (sec, foc)))
                return True
            except Exception:
                pass
        mgr = getattr(web_server, "settings_window_manager", None)
        if mgr is None:
            return False
        return mgr.open(
            section=sec,
            focus=foc,
            on_top=False,
            debug=bool(args.debug),
        )

    web_server.set_window_on_top_callback(set_window_on_top)
    web_server.set_window_theme_callback(set_window_theme)
    if AUTO_OPEN_WEBVIEW:
        web_server.set_open_settings_callback(open_settings_window)

    def close_overlay() -> None:
        """退出前关闭原生字幕悬浮窗与设置子进程，避免遗留孤儿进程。"""
        for name in (
            "overlay_manager",
            "speak_overlay_manager",
            "vr_overlay_manager",
            "speak_vr_overlay_manager",
            "settings_window_manager",
        ):
            manager = getattr(web_server, name, None)
            if manager is not None:
                try:
                    manager.close()
                except Exception:
                    pass

    def graceful_shutdown() -> None:
        """优雅关闭所有连接和进程，防止遗留孤儿进程或断开异常。"""
        # 0. 关闭流程里任何一步卡住（会话停不下来、事件循环无响应）都不能让
        #    已经隐藏的主进程一直留在后台：超时后直接退出。悬浮窗先关掉，
        #    它们不依赖后面的清理。
        force_exit = threading.Timer(SHUTDOWN_TIMEOUT_SECONDS, lambda: os._exit(0))
        force_exit.daemon = True
        force_exit.start()
        close_overlay()

        # 1. 停止当前 API 会话（优雅关闭 API 端的 WebSocket 连接并停止音频流）
        session = getattr(web_server, "session", None)
        if session is not None:
            try:
                session.stop()
            except Exception as e:
                print(f"⚠️  Error stopping session during shutdown: {e}")

        # 2. 获取 aiohttp 服务器的主事件循环并清理异步任务
        loop = getattr(provider_manager, "loop", None)
        if loop and loop.is_running():
            async def async_cleanup():
                if web_server and getattr(web_server, "speak_session", None) is not None:
                    try:
                        await web_server.speak_session.stop()
                    except Exception:
                        pass
                # 优雅关闭所有前端 WebSocket 连接
                if web_server and hasattr(web_server, "websocket_clients"):
                    clients = list(web_server.websocket_clients)
                    for ws in clients:
                        try:
                            await ws.close(code=1001, message="Server shutting down")
                        except Exception:
                            pass
                # 优雅关闭 IPC 服务端及连接
                if ipc_server is not None:
                    try:
                        await ipc_server.stop()
                    except Exception:
                        pass

            future = asyncio.run_coroutine_threadsafe(async_cleanup(), loop)
            try:
                future.result(timeout=2.0)
            except Exception:
                pass

        # 3. 关闭原生字幕悬浮窗子进程
        close_overlay()

        # 4. 退出置顶控制队列
        try:
            window_commands.put_nowait(None)
        except Exception:
            pass

        # 5. 关闭日志文件
        try:
            logger.close_log_file()
        except Exception:
            pass

        # 6. 进程退出
        os._exit(0)

    def request_shutdown() -> None:
        """退出整个应用（重置设置后由前端触发）。"""
        print("\n👋 Reset requested, shutting down application...")
        graceful_shutdown()

    web_server.set_shutdown_callback(request_shutdown)

    # 设置信号处理，优雅退出
    def signal_handler(sig, frame):
        print("\n👋 Received termination signal, shutting down server...")
        graceful_shutdown()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    # 创建应用
    app = web_server.create_app()

    async def start_background_tasks(app_instance):
        loop = asyncio.get_event_loop()
        provider_manager.loop = loop
        if getattr(web_server, "speak_session", None) is not None:
            web_server.speak_session.loop = loop
        # 启动 seeding：用环境变量里的 key 起 session；没有就保持等待（前端弹设置面板）。
        seed_result = await provider_manager.seed_start()
        if (
            seed_result
            and seed_result.get("started")
            and hasattr(web_server, "restore_saved_speak_if_needed")
        ):
            await web_server.restore_saved_speak_if_needed()

    async def cleanup_background_tasks(app_instance):
        try:
            await ipc_server.stop()
        except Exception:
            pass

    app.on_startup.append(start_background_tasks)
    app.on_cleanup.append(cleanup_background_tasks)
    
    from realtime_subtitle.core.port_selection import (
        DEFAULT_SERVER_PORT,
        build_port_candidates,
        load_last_server_port,
        save_last_server_port,
        select_listening_socket,
    )

    if AUTO_OPEN_WEBVIEW:
        bind_host = "127.0.0.1"
    else:
        bind_host = SERVER_HOST if SERVER_HOST not in ("localhost", "127.0.0.1") else "0.0.0.0"

    uses_sticky_port = SERVER_PORT == DEFAULT_SERVER_PORT
    last_port = load_last_server_port() if uses_sticky_port else None
    port_candidates = build_port_candidates(SERVER_PORT, last_port=last_port)
    listener_socket, actual_port = select_listening_socket(bind_host, port_candidates)
    if uses_sticky_port:
        # A one-off --server-port run must not overwrite the sticky port.
        save_last_server_port(actual_port)
    web_server.actual_port = actual_port

    if SERVER_PORT and SERVER_PORT > 0 and SERVER_PORT != actual_port:
        print(f"⚠️  Port {SERVER_PORT} unavailable, switched to {actual_port}")

    def resolve_display_host() -> str:
        if AUTO_OPEN_WEBVIEW:
            return "127.0.0.1"
        if bind_host not in ("0.0.0.0", "127.0.0.1", "localhost"):
            return bind_host
        # Linux 上 hostname 可能解析成 127.0.1.1，浏览器访问不如 127.0.0.1 直观
        return "127.0.0.1"

    server_url = f"http://{resolve_display_host()}:{actual_port}"
    print(f"🚀 Server starting on {bind_host}:{actual_port}")

    # 原生字幕悬浮窗始终走本地回环地址连接，避免依赖 LAN host 解析。
    from realtime_subtitle.web.settings_window import SettingsWindowManager

    web_server.settings_window_manager = SettingsWindowManager(
        f"http://127.0.0.1:{actual_port}",
        web_server=web_server,
        repo_root=os.path.dirname(os.path.abspath(__file__)),
    )
    web_server.settings_popup_mode = "webview_direct" if (os.name == "nt" and AUTO_OPEN_WEBVIEW) else "subprocess"
    web_server.overlay_manager = OverlayManager(f"http://127.0.0.1:{actual_port}", web_server=web_server, channel="listen")
    if VrOverlayManager.available():
        web_server.vr_overlay_manager = VrOverlayManager(
            f"http://127.0.0.1:{actual_port}", web_server=web_server, channel="listen")

    debug = bool(args.debug)

    # 在新线程中启动 aiohttp 服务器
    server_thread = threading.Thread(target=run_server, args=(app, listener_socket))
    server_thread.daemon = True
    server_thread.start()

    # Pre-warm the overlay process by starting it hidden
    if not getattr(sys, "frozen", False) or "--run-overlay" not in sys.argv:
        web_server.overlay_manager.prewarm()

    if AUTO_OPEN_WEBVIEW:
        _configure_linux_webview_backend()
        try:
            import webview
        except ImportError:
            print("⚠️  pywebview/Qt backend not available; falling back to browser mode")
            print("🌐 Open this URL in your browser:")
            print(server_url)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                print("\n👋 Server closed by user")
            finally:
                logger.close_log_file()
                os._exit(0)
        from realtime_subtitle.core import local_store as _local_store
        _stored_ui = _local_store.load()
        web_server.window_theme_dark = str(_stored_ui.get("theme", "")).strip().lower() != "light"
        if "windowAlwaysOnTop" in _stored_ui:
            initial_on_top = str(_stored_ui.get("windowAlwaysOnTop", "false")).strip().lower() == "true"
        else:
            # New users default to always-on-top OFF; returning installs keep ON.
            initial_on_top = bool(_stored_ui)
        web_server.window_on_top_state = initial_on_top

        win_width, win_height = _linux_webview_window_size(350, 600)
        window = webview.create_window(
            window_title,
            server_url,
            width=win_width,
            height=win_height,
            resizable=True,
            on_top=initial_on_top,
            text_select=True,
            zoomable=True,
        )

        # 让原生悬浮窗复用本窗口已加载的 kuromoji / pinyin-pro / koroman，不必在 exe 里
        # 另打包一份词典。悬浮窗 -> /furigana -> 这里 evaluate_js -> 网页版注音逻辑。
        def _furigana_eval(text, lang="ja"):
            import json as _json
            try:
                arg = _json.dumps(text)
                lang_arg = _json.dumps(lang or "ja")
                js = ("(function(){try{return window.__overlayFurigana?"
                      f"window.__overlayFurigana({arg},{lang_arg}):"
                      "{ready:false,pairs:[]};}catch(e){return {ready:false,pairs:[]};}})()")
                return window.evaluate_js(js)
            except Exception:
                return None

        if web_server is not None:
            web_server.set_furigana_evaluator(_furigana_eval)

            def _transcript_save_dialog(default_dir: str, default_filename: str):
                try:
                    target_dir = str(default_dir or "").strip()
                    if target_dir:
                        os.makedirs(target_dir, exist_ok=True)
                    result = window.create_file_dialog(
                        webview.FileDialog.SAVE,
                        directory=target_dir,
                        save_filename=str(default_filename or "transcript.srt"),
                        file_types=("SubRip Subtitles (*.srt)", "Text Documents (*.txt)"),
                    )
                    if isinstance(result, (list, tuple)):
                        return result[0] if result else None
                    return result or None
                except Exception as error:
                    print(f"⚠️  Transcript save dialog failed: {error}")
                    return None

            def _transcript_folder_dialog(default_dir: str):
                try:
                    target_dir = str(default_dir or "").strip()
                    if target_dir:
                        os.makedirs(target_dir, exist_ok=True)
                    result = window.create_file_dialog(
                        webview.FileDialog.FOLDER,
                        directory=target_dir,
                    )
                    if isinstance(result, (list, tuple)):
                        return result[0] if result else None
                    return result or None
                except Exception as error:
                    print(f"⚠️  Transcript folder dialog failed: {error}")
                    return None

            web_server.set_transcript_dialog_callbacks(
                save_callback=_transcript_save_dialog,
                folder_callback=_transcript_folder_dialog,
            )

        if not debug and os.name == 'nt':
            try:
                import ctypes
                wh = ctypes.windll.kernel32.GetConsoleWindow()
                if wh:
                    ctypes.windll.user32.ShowWindow(wh, 0)
            except Exception:
                pass

        def on_closing():
            try:
                window.hide()
            except Exception:
                pass

            def background_shutdown():
                print("👋 Window closing, shutting down application in background...")
                graceful_shutdown()

            threading.Thread(target=background_shutdown, daemon=True).start()
            return False

        window.events.closing += on_closing

        def on_closed():
            print("👋 Window closed, shutting down application...")
            graceful_shutdown()

        window.events.closed += on_closed

        def process_window_commands(window_instance):
            last_applied = initial_on_top
            direct_settings = {
                "form": None,
                "wv": None,
                "dirty": False,
                "force_close": False,
                "host_form": None,
                "env": None,
                "section": "listen",
                "main_on_top": bool(initial_on_top),
                "theme_dark": bool(getattr(web_server, "window_theme_dark", True)),
            }

            _win32_zorder = _get_win32_zorder_api() if os.name == "nt" else None

            def _sync_settings_topmost_on_sta(cf, active: bool) -> None:
                _sync_settings_form_topmost(
                    cf, active=active, main_on_top=bool(direct_settings["main_on_top"]), user32=_win32_zorder
                )

            def _apply_dwm_dark_titlebar(hwnd: int, is_dark: bool) -> None:
                if os.name != "nt" or not hwnd:
                    return
                try:
                    import ctypes

                    val = ctypes.c_int(1 if is_dark else 0)
                    dwm = ctypes.windll.dwmapi
                    # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win10 2004+/Win11), fallback 19
                    if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val)) != 0:
                        dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
                    # Repaint the non-client frame so a live light/dark switch takes effect immediately.
                    user32 = ctypes.windll.user32
                    flags = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020
                    user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, flags)
                except Exception:
                    pass

            def _main_window_hwnd() -> int:
                if os.name != "nt":
                    return 0
                host_form = direct_settings.get("host_form")
                if host_form is not None:
                    try:
                        if not host_form.IsDisposed:
                            return int(host_form.Handle.ToInt64())
                    except Exception:
                        pass
                try:
                    import ctypes

                    return int(ctypes.windll.user32.FindWindowW(None, window_title) or 0)
                except Exception:
                    return 0

            def _apply_main_window_theme(dark: bool) -> None:
                direct_settings["theme_dark"] = bool(dark)
                _apply_dwm_dark_titlebar(_main_window_hwnd(), bool(dark))

            def _open_direct_settings_on_sta(section: str, focus: str = "") -> None:
                """Open or focus a lightweight WinForms + shared-Env WebView2 Settings window (~4ms show, <1ms close)."""
                import json as _json

                sec = str(section or "listen").strip().lower() or "listen"
                foc = str(focus or "").strip().lower()
                host_form = direct_settings["host_form"]
                env = direct_settings["env"]
                if host_form is None or env is None:
                    return

                direct_settings["section"] = sec
                direct_settings["focus"] = foc
                existing = direct_settings["form"]
                existing_wv = direct_settings["wv"]
                if existing is not None and not existing.IsDisposed:
                    try:
                        if existing.WindowState.ToString() == "Minimized":
                            import System.Windows.Forms as WinForms

                            existing.WindowState = WinForms.FormWindowState.Normal
                        _sync_settings_topmost_on_sta(existing, True)
                        existing.Show()
                        existing.Activate()
                        if existing_wv is not None and existing_wv.CoreWebView2 is not None:
                            nav_opts = _json.dumps({"focus": foc}) if foc else "{}"
                            existing_wv.CoreWebView2.ExecuteScriptAsync(
                                f"window.SettingsApp && window.SettingsApp.selectSection({_json.dumps(sec)}, {nav_opts});"
                            )
                        return
                    except Exception:
                        direct_settings["form"] = None
                        direct_settings["wv"] = None

                import json as _json
                import webbrowser
                import System.Windows.Forms as WinForms
                from System.Drawing import Color, Size
                from Microsoft.Web.WebView2.WinForms import WebView2

                scale = float(getattr(host_form, "_scale", 1.0) or 1.0)
                is_dark = bool(direct_settings.get("theme_dark", True))

                cf = WinForms.Form()
                cf.Text = "Realtime Subtitle - Settings"
                cf.StartPosition = WinForms.FormStartPosition.CenterScreen
                cf.Size = Size(int(860 * scale), int(620 * scale))
                cf.MinimumSize = Size(int(680 * scale), int(480 * scale))
                bg_color = Color.FromArgb(22, 24, 36) if is_dark else Color.FromArgb(244, 246, 251)
                cf.BackColor = bg_color
                cf.TopMost = bool(direct_settings["main_on_top"])
                try:
                    if getattr(host_form, "Icon", None) is not None:
                        cf.Icon = host_form.Icon
                except Exception:
                    pass

                try:
                    _apply_dwm_dark_titlebar(int(cf.Handle.ToInt64()), is_dark)
                except Exception:
                    pass

                cwv = WebView2()
                cwv.Dock = WinForms.DockStyle.Fill
                cwv.DefaultBackgroundColor = bg_color
                cwv.Visible = False
                cf.Controls.Add(cwv)

                direct_settings["form"] = cf
                direct_settings["wv"] = cwv
                direct_settings["dirty"] = False
                direct_settings["force_close"] = False
                initialized = [False]

                def _on_ready(_sender, ev_args):
                    if initialized[0]:
                        return
                    initialized[0] = True
                    if not ev_args.IsSuccess or cwv.CoreWebView2 is None:
                        cf.Close()
                        web_server.settings_popup_mode = "subprocess"
                        web_server.settings_window_manager.open(
                            section=direct_settings["section"],
                            focus=direct_settings.get("focus", ""),
                            on_top=False,
                            debug=debug,
                        )
                        return
                    core2 = cwv.CoreWebView2
                    try:
                        st = core2.Settings
                        st.AreBrowserAcceleratorKeysEnabled = bool(debug)
                        st.AreDefaultContextMenusEnabled = bool(debug)
                        st.AreDevToolsEnabled = bool(debug)
                        st.IsStatusBarEnabled = False
                        st.IsSwipeNavigationEnabled = False
                        st.IsWebMessageEnabled = True
                    except Exception:
                        pass

                    def _on_child_msg(_ms, ma):
                        try:
                            msg = str(ma.TryGetWebMessageAsString() or "")
                        except Exception:
                            return
                        if msg == "dirty:1":
                            direct_settings["dirty"] = True
                        elif msg == "dirty:0":
                            direct_settings["dirty"] = False
                        elif msg.startswith("theme:"):
                            dark_now = msg == "theme:dark"
                            try:
                                next_bg = Color.FromArgb(22, 24, 36) if dark_now else Color.FromArgb(244, 246, 251)
                                cf.BackColor = next_bg
                                cwv.DefaultBackgroundColor = next_bg
                                _apply_dwm_dark_titlebar(int(cf.Handle.ToInt64()), dark_now)
                            except Exception:
                                pass
                        elif msg == "ready":
                            try:
                                if not cwv.Visible:
                                    cwv.Visible = True
                            except Exception:
                                pass
                        elif msg == "close_now":
                            direct_settings["dirty"] = False
                            direct_settings["force_close"] = True
                            try:
                                cf.Hide()
                                cf.Close()
                            except Exception:
                                pass

                    def _on_child_new_win(_ns, na):
                        na.Handled = True
                        uri = str(na.Uri or "")
                        if uri.startswith(("http://", "https://")):
                            threading.Thread(target=webbrowser.open, args=(uri,), daemon=True).start()

                    core2.WebMessageReceived += _on_child_msg
                    core2.NewWindowRequested += _on_child_new_win
                    cf._on_child_msg = _on_child_msg
                    cf._on_child_new_win = _on_child_new_win

                    def _show_loaded_page(_sender, _args):
                        core2.NavigationCompleted -= _show_loaded_page
                        latest_section = direct_settings["section"]
                        latest_focus = direct_settings.get("focus", "")
                        nav_opts = _json.dumps({"focus": latest_focus}) if latest_focus else "{}"
                        core2.ExecuteScriptAsync(
                            f"window.SettingsApp?.selectSection({_json.dumps(latest_section)}, {nav_opts});"
                        )
                        cwv.Visible = True

                    core2.NavigationCompleted += _show_loaded_page
                    cf._show_loaded_page = _show_loaded_page
                    initial_focus = direct_settings.get("focus", "")
                    hash_frag = f"{direct_settings['section']}?focus={initial_focus}" if initial_focus else direct_settings["section"]
                    core2.Navigate(f"{server_url.rstrip('/')}/settings#{hash_frag}")

                def _on_closing(_sender, ev_args):
                    if direct_settings["dirty"] and not direct_settings["force_close"]:
                        ev_args.Cancel = True
                        if cwv.CoreWebView2 is not None:
                            cwv.CoreWebView2.ExecuteScriptAsync(
                                "window.SettingsApp && window.SettingsApp.requestClose && window.SettingsApp.requestClose();"
                            )
                        return
                    try:
                        cf.Hide()
                    except Exception:
                        pass

                def _on_closed(_sender, _ev_args):
                    if direct_settings["form"] is cf:
                        direct_settings["form"] = None
                        direct_settings["wv"] = None
                        direct_settings["dirty"] = False
                        direct_settings["force_close"] = False

                def _on_activated(_sender, _ev_args):
                    _sync_settings_topmost_on_sta(cf, True)

                def _on_deactivate(_sender, _ev_args):
                    _sync_settings_topmost_on_sta(cf, False)

                cwv.CoreWebView2InitializationCompleted += _on_ready
                cf.FormClosing += _on_closing
                cf.FormClosed += _on_closed
                cf.Activated += _on_activated
                cf.Deactivate += _on_deactivate
                cf._on_ready = _on_ready
                cf._on_closing = _on_closing
                cf._on_closed = _on_closed
                cf._on_activated = _on_activated
                cf._on_deactivate = _on_deactivate

                cf.Show()
                cf.Activate()
                _sync_settings_topmost_on_sta(cf, True)
                cwv.EnsureCoreWebView2Async(env)

            def _install_direct_settings_bridge() -> None:
                if os.name != "nt":
                    return
                try:
                    from webview.platforms import winforms
                    from System import Action

                    host_form = winforms.BrowserView.instances.get(window_instance.uid)
                    ec = getattr(host_form, "browser", None) if host_form is not None else None
                    wv = getattr(ec, "webview", None) if ec is not None else None
                    if host_form is None or wv is None:
                        web_server.settings_popup_mode = "subprocess"
                        return

                    def _bind():
                        core = getattr(wv, "CoreWebView2", None)
                        if core is None:
                            web_server.settings_popup_mode = "subprocess"
                            return
                        direct_settings["host_form"] = host_form
                        direct_settings["env"] = core.Environment

                        def _on_main_msg(_ms, ma):
                            try:
                                msg = str(ma.TryGetWebMessageAsString() or "")
                            except Exception:
                                return
                            if msg.startswith("open_settings:"):
                                sec = msg.split(":", 1)[1].strip() or "listen"
                                _open_direct_settings_on_sta(sec)
                            elif msg == "close_settings_force":
                                cf = direct_settings["form"]
                                if cf is not None and not cf.IsDisposed:
                                    direct_settings["dirty"] = False
                                    direct_settings["force_close"] = True
                                    cf.Hide()
                                    cf.Close()

                        core.WebMessageReceived += _on_main_msg
                        ec._realtime_subtitle_settings_msg = _on_main_msg
                        web_server.settings_popup_mode = "webview_direct"

                    host_form.Invoke(Action(_bind))
                except Exception:
                    web_server.settings_popup_mode = "subprocess"

            if os.name == "nt":
                if window_instance.events.before_load.wait(timeout=10):
                    _install_direct_settings_bridge()
                else:
                    web_server.settings_popup_mode = "subprocess"
                _apply_main_window_theme(bool(direct_settings.get("theme_dark", True)))

            while True:
                cmd = window_commands.get()
                if cmd is None:
                    return
                kind, payload = cmd
                if kind == "open_settings_direct":
                    host_form = direct_settings["host_form"]
                    if host_form is not None and not host_form.IsDisposed:
                        try:
                            from System import Action

                            if isinstance(payload, tuple):
                                sec = str(payload[0] or "listen")
                                foc = str(payload[1] or "")
                            else:
                                sec = str(payload or "listen")
                                foc = ""
                            host_form.BeginInvoke(Action(lambda s=sec, f=foc: _open_direct_settings_on_sta(s, f)))
                        except Exception:
                            pass
                    continue
                if kind == "theme":
                    dark_now = bool(payload)
                    direct_settings["theme_dark"] = dark_now
                    host_form = direct_settings.get("host_form")
                    applied = False
                    if os.name == "nt" and host_form is not None and not host_form.IsDisposed:
                        try:
                            from System import Action

                            host_form.BeginInvoke(Action(lambda v=dark_now: _apply_main_window_theme(v)))
                            applied = True
                        except Exception:
                            applied = False
                    if not applied:
                        _apply_main_window_theme(dark_now)
                    continue
                if kind == "on_top":
                    requested = bool(payload)

                    # On Windows, schedule Form.TopMost asynchronously on the WinForms
                    # STA thread (BeginInvoke never deadlocks like cross-thread Invoke
                    # and properly updates both WinForms state and WS_EX_TOPMOST).
                    # Settings only temporarily floats above the main window while focused.
                    if os.name == "nt":
                        direct_settings["main_on_top"] = requested
                        host_form = direct_settings["host_form"]
                        applied = False
                        if host_form is not None and not host_form.IsDisposed:
                            try:
                                from System import Action

                                def _apply_main_on_top_on_sta(v=requested, f=host_form):
                                    f.TopMost = v
                                    cf_open = direct_settings["form"]
                                    if cf_open is not None and not cf_open.IsDisposed:
                                        try:
                                            fg = int(_win32_zorder.GetForegroundWindow() or 0) if _win32_zorder else 0
                                            cf_hwnd = int(cf_open.Handle.ToInt64())
                                            _sync_settings_topmost_on_sta(cf_open, fg == cf_hwnd)
                                        except Exception:
                                            pass

                                host_form.BeginInvoke(Action(_apply_main_on_top_on_sta))
                                applied = True
                            except Exception:
                                applied = False
                        if not applied:
                            applied = apply_window_on_top_fallback(requested)
                    else:
                        if requested == last_applied:
                            continue
                        try:
                            window_instance.on_top = requested
                            applied = True
                        except Exception:
                            applied = False

                    if applied:
                        last_applied = requested

        try:
            start_kwargs = {"debug": debug, "private_mode": False}
            if sys.platform.startswith("linux") and not os.environ.get("PYWEBVIEW_GUI"):
                import importlib.util

                if (
                    importlib.util.find_spec("qtpy") is None
                    and importlib.util.find_spec("gi") is not None
                ):
                    start_kwargs["gui"] = "gtk"
            webview.start(process_window_commands, window, **start_kwargs)
        except KeyboardInterrupt:
            print("\n👋 Server closed by user")
        finally:
            try:
                window_commands.put_nowait(None)
            except Exception:
                pass
            close_overlay()
            if window:
                window.destroy()
            logger.close_log_file()
            os._exit(0)
    else:
        print("🌐 WebView disabled. Open this URL in your browser:")
        print(server_url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n👋 Server closed by user")
        finally:
            close_overlay()
            logger.close_log_file()
            os._exit(0)


if __name__ == "__main__":
    main()
