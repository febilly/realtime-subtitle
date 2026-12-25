"""
OSC (Open Sound Control) 管理模块
负责处理VRChat的OSC通信，包括接收静音消息和发送聊天框消息
"""
import asyncio
import json
import logging
import time
import threading
import os
import socket
import urllib.request
from typing import Callable, Optional
from dataclasses import dataclass
try:
    from vrchat_oscquery.common import dict_to_dispatcher, vrc_client
    import vrchat_oscquery.common as vrchat_osc_common
    from vrchat_oscquery.threaded import vrc_osc
    _oscquery_import_error = None
except OSError as exc:
    # vrchat_oscquery.common probes socket.connect(('1.1.1.1', 0)) at import
    # time, which fails when offline or inside restricted environments.
    dict_to_dispatcher = None
    vrchat_osc_common = None
    vrc_osc = None
    _oscquery_import_error = exc

    def vrc_client():
        from pythonosc.udp_client import SimpleUDPClient
        return SimpleUDPClient("127.0.0.1", 9000)
from realtime_subtitle.text.text_processor import (
    RTL_PDI,
    RTL_RLI,
    apply_arabic_reshaper_if_needed,
    is_rtl_isolate_wrapped,
)
from realtime_subtitle.outputs.osc_sensitive_filter import OscSensitiveWordFilter

__all__ = ["OSCManager", "osc_manager"]

logger = logging.getLogger(__name__)

# 定义发送到VRChat聊天框的最大文本长度
MAX_LENGTH = 144

# 翻译头部行（None 或空字符串表示禁用）
TRANSLATION_HEADER = ""

# 消息优先级
PRIORITY_HIGH = 1  # 最终确认的消息
PRIORITY_LOW = 2   # ongoing 消息

VRCHAT_MUTE_PATH = "/avatar/parameters/MuteSelf"
VRCHAT_OSCQUERY_SERVICE_TYPE = "_oscjson._tcp.local."
VRCHAT_OSCQUERY_NAME_PREFIX = "VRChat-Client-"
DEFAULT_OSC_UDP_FALLBACK_HOST = "127.0.0.1"
DEFAULT_OSC_UDP_FALLBACK_PORT = 9001
DEFAULT_OSC_UDP_FALLBACK_TIMEOUT_SECONDS = 6.0
DEFAULT_OSC_UDP_FALLBACK_RETRY_SECONDS = 15.0

@dataclass
class QueuedMessage:
    """待发送的消息实体"""
    text: str
    ongoing: bool
    priority: int
    timestamp: float
    can_send: Optional[Callable[[], bool]] = None
    listen_only: str = ""
    allow_empty: bool = False


@dataclass
class HistoryMessage:
    """历史消息实体，用于拼接发送

    - speaker: 说话人标签（Soniox 分离说话人时使用，渲染为 S{speaker}：前缀）
    - own: True 表示自己说的话（外部 yakutan IPC），用 >...< 标记，优先级高于 speaker
    - prefix: 可选显式行前缀（内置"翻译自己声音"与别人混排时使用 ">>> "）
    - msg_id: 已记录消息的稳定句柄，供 update_message_and_send 事后替换文本使用
    """
    text: str
    timestamp: float
    speaker: str = "?"
    own: bool = False
    msg_id: Optional[int] = None
    prefix: Optional[str] = None


class OSCManager:
    """OSC管理器单例类，负责OSC服务器和客户端的管理"""
    
    _instance = None
    _client = None
    
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super(OSCManager, cls).__new__(cls)
        return cls._instance
    
    def __init__(self, truncate_messages: Optional[bool] = None):
        if not hasattr(self, '_initialized'):
            self._initialized = True
            self._client = None
            self._mute_callback = None  # 静音状态变化的回调函数（向后兼容单回调）
            self._mute_listeners = []   # 多订阅者列表（听/说两条流水线同时监听 MuteSelf）
            self._mute_listeners_lock = threading.Lock()
            self._on_message_sent_callback = None
            self._oscquery_enabled = str(os.environ.get("OSC_QUERY_ENABLED", "1")).strip().lower() in ("1", "true", "yes", "on")
            self._oscquery_app_name = str(os.environ.get("OSCQUERY_APP_NAME", "DeafaultAppName")).strip() or "DeafaultAppName"
            self._mute_probe_enabled = str(os.environ.get("OSC_MUTE_PROBE_ENABLED", "1")).strip().lower() in ("1", "true", "yes", "on")
            try:
                self._mute_probe_timeout_seconds = float(os.environ.get("OSC_MUTE_PROBE_TIMEOUT_SECONDS", "3.0"))
            except (TypeError, ValueError):
                self._mute_probe_timeout_seconds = 3.0
            
            self._last_mute_value: Optional[bool] = None
            self._oscquery_lock = threading.Lock()
            self._oscquery_connected = False
            self._oscquery_httpd = None
            self._oscquery_starting = False
            self._oscquery_start_generation = 0
            self._mute_probe_task: Optional[asyncio.Task] = None
            self._osc_udp_fallback_enabled = str(
                os.environ.get("OSC_UDP_FALLBACK_ENABLED", "1")
            ).strip().lower() in ("1", "true", "yes", "on")
            self._osc_udp_fallback_host = DEFAULT_OSC_UDP_FALLBACK_HOST
            self._osc_udp_fallback_port = DEFAULT_OSC_UDP_FALLBACK_PORT
            self._osc_udp_fallback_timeout_seconds = DEFAULT_OSC_UDP_FALLBACK_TIMEOUT_SECONDS
            self._osc_udp_fallback_retry_seconds = DEFAULT_OSC_UDP_FALLBACK_RETRY_SECONDS
            self._osc_udp_fallback_server = None
            self._osc_udp_fallback_task: Optional[asyncio.Task] = None
            self._osc_udp_fallback_occupied_logged = False
            self._vrchat_linked_logged = False
            self._vrchat_zc = None
            self._vrchat_browser = None
            self._vrchat_services: set[str] = set()
            
            # 发送节流配置（仅保留一个待发消息）
            self._cooldown_seconds = 1.5  # 发送冷却时间（秒）
            self._last_send_time = 0.0  # 上次发送时间
            self._pending_message: Optional[QueuedMessage] = None
            self._speak_epoch = 0
            self._pending_timer: Optional[threading.Timer] = None
            self._state_lock = threading.Lock()
            self._truncate_enabled = True
            self._message_history: list[HistoryMessage] = []
            self._next_msg_id = 1
            self._history_ttl_seconds = 10.0
            self._header_line = TRANSLATION_HEADER
            # Whether to render per-speaker labels (S0/S1) in OSC output.
            # Enabled for diarizing providers (Soniox), disabled for Gemini.
            self._show_speaker_labels = True
            self._sensitive_filter_enabled = True
            self._sensitive_word_filter = OscSensitiveWordFilter()
            self._sensitive_filter_notice_callback = None
            self._sensitive_filter_notice_emitted = False
            self._sensitive_filter_notice_enabled = True
            self._sensitive_filter_notice_lock = threading.Lock()
            self._double_mute_clear_enabled = True
            self._double_mute_clear_window_seconds = 0.8
            self._last_mute_engaged_time: Optional[float] = None
            self._double_mute_clear_listeners = []
            
            self._emit("[OSC] OSC manager initialized")
        if truncate_messages is not None:
            self._truncate_enabled = bool(truncate_messages)

    def _emit(self, message: str, level: str = "info"):
        print(message)
        if level == "warning":
            logger.warning(message)
        elif level == "error":
            logger.error(message)
        elif level == "debug":
            logger.debug(message)
        else:
            logger.info(message)
    
    def set_mute_callback(self, callback):
        """
        设置静音状态变化的回调函数
        
        Args:
            callback: 回调函数，接收一个布尔参数 (mute_value)
                     当收到 MuteSelf=True 时调用 callback(True)
                     当收到 MuteSelf=False 时调用 callback(False)
        """
        self._mute_callback = callback
        self._emit("[OSC] Mute callback registered")
    
    def clear_mute_callback(self):
        """清除静音状态回调函数"""
        self._mute_callback = None
        self._emit("[OSC] Mute callback cleared")

    def add_mute_listener(self, callback) -> None:
        """Register an additional MuteSelf listener (e.g. Speak pipeline)."""
        if callback is None:
            return
        with self._mute_listeners_lock:
            if callback not in self._mute_listeners:
                self._mute_listeners.append(callback)

    def remove_mute_listener(self, callback) -> None:
        """Unregister a previously added MuteSelf listener."""
        with self._mute_listeners_lock:
            try:
                self._mute_listeners.remove(callback)
            except ValueError:
                pass

    def set_message_sent_callback(self, callback):
        """Register callback invoked after an OSC chatbox message is sent."""
        self._on_message_sent_callback = callback
    
    def get_udp_client(self):
        """获取OSC UDP客户端实例（用于发送消息）"""
        if self._client is None:
            self._client = vrc_client()
            self._emit("[OSC] UDP client created")
        return self._client

    def is_vrchat_connected(self) -> bool:
        """Return True once VRChat has connected and sent MuteSelf state."""
        return bool(self._oscquery_connected)

    def get_last_mute_value(self) -> Optional[bool]:
        """Return the last MuteSelf value received while VRChat is connected."""
        return self._last_mute_value

    def _on_vrchat_service_added(self, name: str) -> None:
        if str(name or "").startswith("VRChat-Client-"):
            self._vrchat_services.add(name)

    def _on_vrchat_service_removed(self, name: str) -> None:
        if name in self._vrchat_services:
            self._vrchat_services.discard(name)
            if not self._vrchat_services:
                self._handle_vrchat_disconnected()

    def _handle_vrchat_disconnected(self) -> None:
        with self._oscquery_lock:
            was_connected = self._oscquery_connected or self._last_mute_value is True
            self._oscquery_connected = False
            self._vrchat_linked_logged = False
            self._last_mute_value = None
            self._last_mute_engaged_time = None
        if was_connected:
            self._emit("[OSCQuery] VRChat disconnected; clearing MuteSelf state")
            self._notify_mute_callback(False)

    def _start_vrchat_presence_monitor(self) -> None:
        """Watch mDNS for VRChat-Client-* exit so disconnected sessions unmute mic."""
        if os.getenv("PYTEST_CURRENT_TEST"):
            return
        try:
            from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
        except Exception:
            return
        manager = self

        class _Listener(ServiceListener):
            def add_service(self, zc, type_, name):
                manager._on_vrchat_service_added(name)

            def remove_service(self, zc, type_, name):
                manager._on_vrchat_service_removed(name)

            def update_service(self, zc, type_, name):
                pass

        try:
            zc = Zeroconf()
            browser = ServiceBrowser(zc, "_oscjson._tcp.local.", _Listener())
            self._vrchat_zc = zc
            self._vrchat_browser = browser
        except Exception as error:
            logger.debug("VRChat presence monitor unavailable: %s", error)

    def _stop_vrchat_presence_monitor(self) -> None:
        browser, self._vrchat_browser = self._vrchat_browser, None
        zc, self._vrchat_zc = self._vrchat_zc, None
        self._vrchat_services.clear()
        if browser is not None:
            try:
                browser.cancel()
            except Exception:
                pass
        if zc is not None:
            try:
                zc.close()
            except Exception:
                pass

    def _invoke_mute_listener(self, listener, mute_value: bool):
        try:
            if asyncio.iscoroutinefunction(listener):
                try:
                    running_loop = asyncio.get_running_loop()
                    running_loop.create_task(listener(mute_value))
                except RuntimeError:
                    asyncio.run(listener(mute_value))
            else:
                listener(mute_value)
        except Exception as e:
            self._emit(f"[OSC] Error while invoking mute callback: {e}", level="error")

    def _notify_mute_callback(self, mute_value: bool):
        with self._mute_listeners_lock:
            extra = list(self._mute_listeners)
        if self._mute_callback is None and not extra:
            logger.debug("[OSC] Mute callback is not set; ignoring MuteSelf update")
            return
        if self._mute_callback is not None:
            self._invoke_mute_listener(self._mute_callback, mute_value)
        for listener in extra:
            self._invoke_mute_listener(listener, mute_value)
    
    def set_double_mute_clear_enabled(self, enabled: bool) -> None:
        self._double_mute_clear_enabled = bool(enabled)
        if not self._double_mute_clear_enabled:
            self._last_mute_engaged_time = None

    def get_double_mute_clear_enabled(self) -> bool:
        return bool(self._double_mute_clear_enabled)

    def _release_udp_fallback_locked(self):
        task = self._osc_udp_fallback_task
        self._osc_udp_fallback_task = None
        server = self._osc_udp_fallback_server
        self._osc_udp_fallback_server = None
        self._osc_udp_fallback_occupied_logged = False
        return task, server

    def _finish_release_udp_fallback(self, task, server, reason: str) -> None:
        if task is not None and not task.done():
            task.cancel()
        if server is not None:
            threading.Thread(
                target=self._shutdown_udp_fallback_server,
                args=(server,),
                daemon=True,
            ).start()
            self._emit(f"[OSC] Released UDP fallback port {self._osc_udp_fallback_host}:{self._osc_udp_fallback_port} ({reason})")

    def set_osc_udp_fallback_enabled(self, enabled: bool) -> None:
        enabled_bool = bool(enabled)
        reschedule_gen: Optional[int] = None
        with self._oscquery_lock:
            self._osc_udp_fallback_enabled = enabled_bool
            if enabled_bool:
                self._osc_udp_fallback_occupied_logged = False
                if (
                    self._oscquery_httpd is not None
                    and not self._oscquery_connected
                    and self._osc_udp_fallback_server is None
                ):
                    reschedule_gen = self._oscquery_start_generation
                task = None
                server = None
            else:
                task, server = self._release_udp_fallback_locked()
        if reschedule_gen is not None:
            self._schedule_udp_fallback_monitor(reschedule_gen)
            return
        self._finish_release_udp_fallback(task, server, "disabled by setting")

    def get_osc_udp_fallback_enabled(self) -> bool:
        return bool(self._osc_udp_fallback_enabled)

    def is_udp_fallback_active(self) -> bool:
        return self._osc_udp_fallback_server is not None

    @staticmethod
    def _is_vrchat_running() -> bool:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return False
        from realtime_subtitle.outputs.vrchat_env_check import is_vrchat_running

        return is_vrchat_running()

    @staticmethod
    def _get_udp_port_occupants(port: int) -> list[dict]:
        if os.getenv("PYTEST_CURRENT_TEST"):
            return []
        from realtime_subtitle.outputs.vrchat_env_check import get_udp_port_occupants

        return get_udp_port_occupants(port)

    @staticmethod
    def _shutdown_udp_fallback_server(server) -> None:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass

    def _create_udp_fallback_server(self, host: str, port: int):
        from pythonosc.dispatcher import Dispatcher
        from pythonosc.osc_server import ThreadingOSCUDPServer

        dispatcher = Dispatcher()
        dispatcher.map(VRCHAT_MUTE_PATH, self._handle_udp_fallback_mute_self)

        class _ExclusiveThreadingOSCUDPServer(ThreadingOSCUDPServer):
            allow_reuse_address = False

            def server_bind(self):
                if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                super().server_bind()

        server = _ExclusiveThreadingOSCUDPServer((host, int(port)), dispatcher)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def _try_start_udp_fallback_blocking(
        self,
        generation: int,
        reason: str,
    ) -> bool:
        """Bind 127.0.0.1:9001 for MuteSelf only when enabled, disconnected, and unoccupied."""
        with self._oscquery_lock:
            if not self._osc_udp_fallback_enabled:
                return False
            if self._oscquery_start_generation != generation:
                return False
            if self._oscquery_connected:
                return False
            if self._osc_udp_fallback_server is not None:
                return True
            host = self._osc_udp_fallback_host
            port = int(self._osc_udp_fallback_port)

        try:
            occupants = self._get_udp_port_occupants(port)
        except Exception:
            occupants = []
        if occupants:
            should_log = False
            with self._oscquery_lock:
                if not self._osc_udp_fallback_occupied_logged:
                    self._osc_udp_fallback_occupied_logged = True
                    should_log = True
            if should_log:
                names = ", ".join(
                    f"{e.get('name', '?')} (PID {e.get('pid', '?')})"
                    for e in occupants[:4]
                )
                self._emit(
                    f"[OSC] UDP fallback port {host}:{port} is already occupied by {names}; skipping",
                    level="warning",
                )
            return False

        try:
            server = self._create_udp_fallback_server(host, port)
        except OSError as error:
            should_log = False
            with self._oscquery_lock:
                if not self._osc_udp_fallback_occupied_logged:
                    self._osc_udp_fallback_occupied_logged = True
                    should_log = True
            if should_log:
                self._emit(
                    f"[OSC] UDP fallback port {host}:{port} unavailable: {error!r}",
                    level="warning",
                )
            return False
        except Exception as error:
            self._emit(
                f"[OSC] Failed to start UDP fallback server on {host}:{port}: {error!r}",
                level="warning",
            )
            return False

        stale = False
        with self._oscquery_lock:
            if (
                not self._osc_udp_fallback_enabled
                or self._oscquery_start_generation != generation
                or self._oscquery_connected
                or self._osc_udp_fallback_server is not None
            ):
                stale = True
            else:
                self._osc_udp_fallback_server = server
                self._osc_udp_fallback_occupied_logged = False
        if stale:
            self._shutdown_udp_fallback_server(server)
            return False

        self._emit(f"[OSC] UDP fallback server listening on {host}:{port} (reason={reason})")
        return True

    async def _udp_fallback_monitor_loop(self, generation: int) -> None:
        delay = max(0.05, float(self._osc_udp_fallback_timeout_seconds))
        retry = max(0.05, float(self._osc_udp_fallback_retry_seconds))
        while True:
            await asyncio.sleep(delay)
            with self._oscquery_lock:
                if not self._osc_udp_fallback_enabled:
                    return
                if self._oscquery_start_generation != generation:
                    return
                if self._oscquery_connected:
                    return
                if self._osc_udp_fallback_server is not None:
                    return
            try:
                running = await asyncio.to_thread(self._is_vrchat_running)
            except Exception:
                running = False
            if running:
                started = await asyncio.to_thread(
                    self._try_start_udp_fallback_blocking,
                    generation,
                    "oscquery_timeout",
                )
                if started:
                    return
            delay = retry

    def _schedule_udp_fallback_monitor(self, generation: int) -> None:
        if not self._osc_udp_fallback_enabled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        with self._oscquery_lock:
            if self._oscquery_start_generation != generation:
                return
            if self._oscquery_connected or self._osc_udp_fallback_server is not None:
                return
            existing = self._osc_udp_fallback_task
            if existing is not None and not existing.done():
                return
            task = loop.create_task(self._udp_fallback_monitor_loop(generation))
            self._osc_udp_fallback_task = task

        def _cleanup(done_task: asyncio.Task) -> None:
            with self._oscquery_lock:
                if self._osc_udp_fallback_task is done_task:
                    self._osc_udp_fallback_task = None
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                logger.debug("[OSC] UDP fallback monitor task failed: %r", exc)

        task.add_done_callback(_cleanup)

    def add_double_mute_clear_listener(self, callback) -> None:
        if not callable(callback):
            return
        with self._mute_listeners_lock:
            if callback not in self._double_mute_clear_listeners:
                self._double_mute_clear_listeners.append(callback)

    def remove_double_mute_clear_listener(self, callback) -> None:
        with self._mute_listeners_lock:
            try:
                self._double_mute_clear_listeners.remove(callback)
            except ValueError:
                pass

    def _notify_double_mute_clear_listeners(self) -> None:
        with self._mute_listeners_lock:
            listeners = list(self._double_mute_clear_listeners)
        for listener in listeners:
            try:
                listener()
            except Exception:
                logger.debug("[OSC] Double-mute clear listener failed", exc_info=True)

    def clear_chatbox(self) -> None:
        """Clear VRChat chatbox history and send an empty high-priority message."""
        with self._state_lock:
            self._speak_epoch += 1
            self._message_history.clear()
            self._cancel_pending_locked()
        self.send_text_sync("", ongoing=False, allow_empty=True)
        self._notify_double_mute_clear_listeners()
        self._emit("[OSC] Chatbox cleared")

    @staticmethod
    def _parse_mute_value(raw_value) -> Optional[bool]:
        if isinstance(raw_value, bool):
            return raw_value
        if isinstance(raw_value, (int, float)):
            return bool(raw_value)
        if isinstance(raw_value, str):
            normalized = raw_value.strip().lower()
            if normalized in ("true", "1", "on", "yes", "mute", "muted"):
                return True
            if normalized in ("false", "0", "off", "no", "unmute", "unmuted"):
                return False
        return None

    @staticmethod
    def _http_get_json(url: str, timeout: float):
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read()
        return json.loads(body.decode("utf-8", errors="replace"))

    @staticmethod
    def _find_oscquery_node(root, path: str):
        """Walk an OSCQuery tree (CONTENTS nesting) down to the node at `path`."""
        node = root
        for segment in path.strip("/").split("/"):
            if not isinstance(node, dict):
                return None
            contents = node.get("CONTENTS")
            if not isinstance(contents, dict):
                return None
            node = contents.get(segment)
        return node

    @classmethod
    def _extract_mute_from_node(cls, node) -> Optional[bool]:
        """Read a bool out of an OSCQuery node: VALUE first, TYPE tag as fallback."""
        if not isinstance(node, dict):
            return None

        values = node.get("VALUE")
        if isinstance(values, list) and values:
            parsed = cls._parse_mute_value(values[0])
            if parsed is not None:
                return parsed

        type_tag = node.get("TYPE")
        if type_tag == "T":
            return True
        if type_tag == "F":
            return False
        return None

    def _discover_vrchat_oscquery_endpoints(self, timeout: float) -> list[tuple[str, int]]:
        """Browse mDNS for VRChat's own OSCQuery HTTP service (blocking)."""
        if os.getenv("PYTEST_CURRENT_TEST"):
            return []
        try:
            from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
        except Exception:
            return []

        found: list[tuple[str, int]] = []
        found_lock = threading.Lock()
        done_event = threading.Event()
        info_timeout_ms = int(max(200, float(timeout) * 500))

        class _ProbeListener(ServiceListener):
            def add_service(self, zc, type_, name):
                if not str(name).startswith(VRCHAT_OSCQUERY_NAME_PREFIX):
                    return
                try:
                    info = zc.get_service_info(type_, name, timeout=info_timeout_ms)
                    if not info or not info.port:
                        return
                    addresses = info.parsed_addresses()
                    host_list = addresses if addresses else ["127.0.0.1"]
                    with found_lock:
                        for host in host_list:
                            pair = (host, int(info.port))
                            if pair not in found:
                                found.append(pair)
                    if found:
                        done_event.set()
                except Exception as error:
                    logger.debug("[OSCQuery] Failed to resolve %s: %r", name, error)

            def remove_service(self, zc, type_, name):
                pass

            def update_service(self, zc, type_, name):
                self.add_service(zc, type_, name)

        zc = None
        browser = None
        try:
            zc = Zeroconf()
            browser = ServiceBrowser(zc, VRCHAT_OSCQUERY_SERVICE_TYPE, _ProbeListener())
            done_event.wait(timeout=max(0.2, float(timeout)))
        except Exception as error:
            logger.debug("[OSCQuery] Failed to browse for VRChat: %r", error)
            return []
        finally:
            if browser is not None:
                try:
                    browser.cancel()
                except Exception:
                    pass
            if zc is not None:
                try:
                    zc.close()
                except Exception:
                    pass

        with found_lock:
            return list(found)

    def _fetch_mute_state_from_endpoint(
        self, host: str, port: int, timeout: float
    ) -> Optional[bool]:
        host_part = f"[{host}]" if ":" in host else host
        base_url = f"http://{host_part}:{port}"
        http_timeout = max(0.5, float(timeout))

        try:
            node = self._http_get_json(base_url + VRCHAT_MUTE_PATH, http_timeout)
        except Exception as error:
            logger.debug("[OSCQuery] Leaf query failed on %s: %r", base_url, error)
            node = None

        mute_value = self._extract_mute_from_node(node)
        if mute_value is not None:
            return mute_value

        # Fallback: query the root OSCQuery tree when the leaf endpoint is unavailable.
        try:
            root = self._http_get_json(base_url + "/", http_timeout)
        except Exception as error:
            logger.debug("[OSCQuery] Root query failed on %s: %r", base_url, error)
            return None
        return self._extract_mute_from_node(
            self._find_oscquery_node(root, VRCHAT_MUTE_PATH)
        )

    def _probe_mute_state_blocking(self, timeout: float) -> Optional[bool]:
        endpoints = self._discover_vrchat_oscquery_endpoints(timeout)
        if not endpoints:
            self._emit(
                "[OSCQuery] VRChat OSCQuery service not found; falling back to event-driven mute state",
                level="debug",
            )
            return None

        for host, port in endpoints:
            mute_value = self._fetch_mute_state_from_endpoint(host, port, timeout)
            if mute_value is not None:
                self._emit(f"[OSCQuery] Probed MuteSelf={mute_value} from {host}:{port}")
                return mute_value

        self._emit(
            "[OSCQuery] VRChat OSCQuery service found but MuteSelf value is unavailable",
            level="debug",
        )
        return None

    async def probe_initial_mute_state(
        self,
        timeout: Optional[float] = None,
        *,
        _generation: Optional[int] = None,
    ) -> Optional[bool]:
        """Query VRChat's own OSCQuery HTTP service once for the current MuteSelf value.

        Avoids waiting for the player to toggle their mic when starting mid-session.
        Only applies if no live MuteSelf event has arrived yet; silently gives up otherwise.
        """
        if not self._mute_probe_enabled:
            return None

        try:
            probe_timeout = float(
                timeout if timeout is not None else self._mute_probe_timeout_seconds
            )
        except (TypeError, ValueError):
            probe_timeout = 3.0
        probe_timeout = max(0.5, min(10.0, probe_timeout))

        with self._oscquery_lock:
            if _generation is not None and self._oscquery_start_generation != _generation:
                return None
            if self._last_mute_value is not None:
                return None

        try:
            mute_value = await asyncio.to_thread(
                self._probe_mute_state_blocking, probe_timeout
            )
        except Exception as error:
            self._emit(
                f"[OSCQuery] Failed to probe initial mute state: {error!r}",
                level="warning",
            )
            return None

        if mute_value is None:
            return None

        with self._oscquery_lock:
            if _generation is not None and self._oscquery_start_generation != _generation:
                self._emit(
                    "[OSCQuery] Discarded probed mute state; OSCQuery server restarted or stopped",
                    level="debug",
                )
                return None
            if self._last_mute_value is not None:
                self._emit(
                    "[OSCQuery] Discarded probed mute state; a live MuteSelf event arrived first",
                    level="debug",
                )
                return None
            self._last_mute_value = mute_value
            if not self._vrchat_linked_logged:
                self._vrchat_linked_logged = True
                self._oscquery_connected = True
            fb_task, fb_server = self._release_udp_fallback_locked()

        self._finish_release_udp_fallback(fb_task, fb_server, "OSCQuery connected via probe")
        self._emit(f"[OSCQuery] Applying probed initial MuteSelf={mute_value}")
        self._notify_mute_callback(mute_value)
        return mute_value

    def _schedule_mute_probe(self, generation: int) -> None:
        if not self._mute_probe_enabled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        with self._oscquery_lock:
            if self._oscquery_start_generation != generation:
                return
            if self._last_mute_value is not None:
                return
            existing = self._mute_probe_task
            if existing is not None and not existing.done():
                return
            task = loop.create_task(
                self.probe_initial_mute_state(_generation=generation)
            )
            self._mute_probe_task = task

        def _cleanup(done_task: asyncio.Task) -> None:
            with self._oscquery_lock:
                if self._mute_probe_task is done_task:
                    self._mute_probe_task = None
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                logger.debug("[OSCQuery] Initial mute probe task failed: %r", exc)

        task.add_done_callback(_cleanup)

    def inspect_vrchat_oscquery(self, timeout: float = 1.8) -> dict:
        """Synchronously inspect VRChat's OSCQuery service for actual OSC IP/port."""
        result = {"detected": False, "endpoints": [], "osc_ip": None, "osc_port": None}
        endpoints = self._discover_vrchat_oscquery_endpoints(timeout)
        if not endpoints:
            return result
        result["detected"] = True
        result["endpoints"] = endpoints
        http_timeout = max(0.5, float(timeout))
        for host, port in endpoints:
            host_part = f"[{host}]" if ":" in host else host
            url = f"http://{host_part}:{port}/?HOST_INFO"
            try:
                host_info = self._http_get_json(url, http_timeout)
            except Exception as error:
                logger.debug("[OSCQuery] HOST_INFO query failed on %s:%s: %r", host, port, error)
                continue
            if not isinstance(host_info, dict):
                continue
            try:
                osc_port = int(host_info.get("OSC_PORT"))
            except (TypeError, ValueError):
                continue
            result["osc_ip"] = host_info.get("OSC_IP") or None
            result["osc_port"] = osc_port
            break
        return result

    def _handle_oscquery_mute_self(self, address, *args):
        self._handle_mute_self(address, *args, _source="oscquery")

    def _handle_udp_fallback_mute_self(self, address, *args):
        self._handle_mute_self(address, *args, _source="udp_fallback")

    def _handle_mute_self(self, address, *args, _source: str = "oscquery"):
        """处理来自OSC的MuteSelf消息"""
        if not args:
            return
        mute_value = self._parse_mute_value(args[0])
        if mute_value is None:
            self._emit(
                f"[OSC] Unable to parse MuteSelf value: raw={args[0]!r}, type={type(args[0]).__name__}",
                level="warning",
            )
            return
        should_clear_chatbox = False
        log_linked = False
        fb_task = None
        fb_server = None
        duplicate = False
        with self._oscquery_lock:
            if _source == "oscquery":
                fb_task, fb_server = self._release_udp_fallback_locked()
            previous = self._last_mute_value
            self._last_mute_value = mute_value
            if previous == mute_value:
                duplicate = True
            else:
                if mute_value and self._double_mute_clear_enabled:
                    now = time.monotonic()
                    window = self._double_mute_clear_window_seconds
                    last = self._last_mute_engaged_time
                    if last is not None and (now - last) <= window:
                        self._last_mute_engaged_time = None
                        should_clear_chatbox = True
                    else:
                        self._last_mute_engaged_time = now
                if not self._vrchat_linked_logged:
                    self._vrchat_linked_logged = True
                    self._oscquery_connected = True
                    log_linked = True
        self._finish_release_udp_fallback(fb_task, fb_server, "OSCQuery connected")
        if duplicate:
            return
        if should_clear_chatbox:
            self._emit("[OSC] Double mute detected; clearing chatbox")
            self.clear_chatbox()
        if log_linked:
            source_label = "OSCQuery" if _source == "oscquery" else "OSC UDP fallback"
            self._emit(f"[{source_label}] Linked with VRChat (received first MuteSelf event)")
        self._notify_mute_callback(mute_value)
    
    async def start_server(self, app_name: Optional[str] = None):
        """Start OSCQuery service and wait for VRChat callbacks."""
        if not self._oscquery_enabled:
            self._emit("[OSC] OSCQuery is disabled by config; skipping startup", level="warning")
            return None

        already_running_probe_gen: Optional[int] = None
        with self._oscquery_lock:
            if app_name is not None:
                normalized_name = str(app_name).strip()
                if normalized_name:
                    self._oscquery_app_name = normalized_name
            if self._oscquery_httpd is not None or self._oscquery_starting:
                already_running = self._oscquery_httpd is not None
                gen = self._oscquery_start_generation
                need_probe = already_running and self._last_mute_value is None
                if need_probe:
                    already_running_probe_gen = gen
            else:
                self._oscquery_starting = True
                start_generation = self._oscquery_start_generation
                already_running_probe_gen = -1

        if already_running_probe_gen != -1:
            self._emit("[OSC] OSCQuery service is already running")
            if already_running_probe_gen is not None:
                self._schedule_mute_probe(already_running_probe_gen)
                self._schedule_udp_fallback_monitor(already_running_probe_gen)
            return None

        try:
            httpd = await asyncio.to_thread(self._start_oscquery_service_blocking)
        except Exception as error:
            should_fallback = False
            with self._oscquery_lock:
                if self._oscquery_start_generation == start_generation:
                    self._oscquery_starting = False
                    self._oscquery_httpd = None
                    should_fallback = self._osc_udp_fallback_enabled
            self._emit(f"[OSCQuery] Failed to publish OSCQuery service: {error!r}", level="error")
            if should_fallback:
                await asyncio.to_thread(
                    self._try_start_udp_fallback_blocking,
                    start_generation,
                    "oscquery_start_failed",
                )
            return None
        except BaseException:
            with self._oscquery_lock:
                if self._oscquery_start_generation == start_generation:
                    self._oscquery_starting = False
            raise

        stale = False
        should_stop_monitor = False
        with self._oscquery_lock:
            if self._oscquery_start_generation != start_generation:
                stale = True
                should_stop_monitor = self._oscquery_httpd is None and not self._oscquery_starting
            else:
                self._oscquery_httpd = httpd
                self._oscquery_starting = False
                self._vrchat_linked_logged = False
                self._oscquery_connected = False
                self._last_mute_value = None

        if stale:
            if should_stop_monitor:
                await asyncio.to_thread(self._stop_vrchat_presence_monitor)
            if httpd is not None:
                try:
                    await asyncio.to_thread(self._shutdown_oscquery_httpd, httpd)
                except Exception as error:
                    self._emit(f"[OSCQuery] Error while stopping stale service: {error}", level="warning")
            return None

        self._emit(f"[OSCQuery] Service published as '{self._oscquery_app_name}'. Waiting for VRChat to connect...")
        self._schedule_mute_probe(start_generation)
        self._schedule_udp_fallback_monitor(start_generation)
        return None

    @staticmethod
    def _shutdown_oscquery_httpd(httpd) -> None:
        httpd.shutdown()
        httpd.server_close()

    def _start_oscquery_service_blocking(self):
        global dict_to_dispatcher, vrchat_osc_common, vrc_osc, _oscquery_import_error
        if vrchat_osc_common is None or dict_to_dispatcher is None or vrc_osc is None:
            from vrchat_oscquery.common import dict_to_dispatcher as _dict_to_dispatcher
            import vrchat_oscquery.common as _vrchat_osc_common
            from vrchat_oscquery.threaded import vrc_osc as _vrc_osc
            dict_to_dispatcher = _dict_to_dispatcher
            vrchat_osc_common = _vrchat_osc_common
            vrc_osc = _vrc_osc
            _oscquery_import_error = None
        vrchat_osc_common.APP_HOST = "127.0.0.1"
        dispatcher = dict_to_dispatcher({VRCHAT_MUTE_PATH: self._handle_oscquery_mute_self})
        httpd = vrc_osc(self._oscquery_app_name, dispatcher, foreground=False)
        if getattr(vrc_osc, "__module__", "").startswith("vrchat_oscquery"):
            self._start_vrchat_presence_monitor()
        return httpd
    
    async def stop_server(self):
        """Stop OSCQuery service."""
        # 取消待处理消息
        with self._state_lock:
            if self._pending_timer is not None:
                self._pending_timer.cancel()
                self._pending_timer = None
            self._pending_message = None

        await asyncio.to_thread(self._stop_vrchat_presence_monitor)
        with self._oscquery_lock:
            self._oscquery_start_generation += 1
            self._oscquery_starting = False
            httpd = self._oscquery_httpd
            self._oscquery_httpd = None
            probe_task = self._mute_probe_task
            self._mute_probe_task = None
            fallback_task = self._osc_udp_fallback_task
            self._osc_udp_fallback_task = None
            fallback_server = self._osc_udp_fallback_server
            self._osc_udp_fallback_server = None
            self._osc_udp_fallback_occupied_logged = False
        if probe_task is not None and not probe_task.done():
            probe_task.cancel()
        if fallback_task is not None and not fallback_task.done():
            fallback_task.cancel()
        if fallback_server is not None:
            await asyncio.to_thread(self._shutdown_udp_fallback_server, fallback_server)
            self._emit("[OSC] UDP fallback server stopped")
        if httpd is not None:
            try:
                await asyncio.to_thread(self._shutdown_oscquery_httpd, httpd)
                self._emit("[OSCQuery] Service stopped")
            except Exception as error:
                self._emit(f"[OSCQuery] Error while stopping service: {error}", level="warning")
        self._handle_vrchat_disconnected()
    
    def _truncate_text(self, text: str, max_length: int = 144) -> str:
        """
        截断过长的文本，优先删除前面的句子，保留末尾的 max_length 个字符
        
        Args:
            text: 需要截断的文本
            max_length: 最大长度限制
            
        Returns:
            截断后的文本
        """
        if not getattr(self, "_truncate_enabled", True):
            return text

        if max_length <= 0:
            return ""

        if len(text) <= max_length:
            return text

        if self._contains_only_wrapped_rtl_lines(text):
            return self._truncate_wrapped_rtl_lines(text, max_length)

        # 句子结束标记
        SENTENCE_ENDERS = [
            '.', '?', '!', ',',           # Common
            '。', '？', '！', '，',        # CJK
            '…', '...', '‽',             # Stylistic & Special (includes 3-dot ellipsis)
            '։', '؟', ';', '،',           # Armenian, Arabic, Greek (as question mark), Arabic comma
            '।', '॥', '።', '။', '།',    # Indic, Ethiopic, Myanmar, Tibetan
            '、', '‚', '٫'               # Japanese enumeration comma, low comma, Arabic decimal separator
        ]

        # 当文本超长时，删除最前面的句子而不是截断末尾
        while len(text) > max_length:
            # 尝试找到第一个句子的结束位置
            first_sentence_end = -1
            for ender in SENTENCE_ENDERS:
                idx = text.find(ender)
                if idx != -1 and (first_sentence_end == -1 or idx < first_sentence_end):
                    first_sentence_end = idx

            if first_sentence_end != -1:
                # 删除第一个句子（包括标点符号后的空格）
                text = text[first_sentence_end + 1:].lstrip()
            else:
                # 如果没有找到标点符号，删除前面的字符直到长度合适
                text = text[len(text) - max_length:]
                break

        return text

    @staticmethod
    def _contains_only_wrapped_rtl_lines(text: str) -> bool:
        lines = [line for line in (text or "").split("\n") if line]
        return bool(lines) and all(is_rtl_isolate_wrapped(line) for line in lines)

    def _truncate_wrapped_rtl_lines(self, text: str, max_length: int) -> str:
        lines = [line for line in (text or "").split("\n") if line]
        if not lines or max_length <= 0:
            return ""

        def assemble(line_list):
            return "\n".join(line_list)

        while len(lines) > 1 and len(assemble(lines)) > max_length:
            lines.pop(0)

        combined = assemble(lines)
        if len(combined) <= max_length:
            return combined

        line_overhead = len(RTL_RLI) + len(RTL_PDI)
        if max_length <= line_overhead:
            return ""

        inner_text = lines[-1][len(RTL_RLI):-len(RTL_PDI)]
        inner_text = self._truncate_text(inner_text, max_length=max_length - line_overhead)
        if not inner_text:
            return ""
        return f"{RTL_RLI}{inner_text}{RTL_PDI}"

    @staticmethod
    def _prepare_text_for_osc(text: str, max_length: Optional[int] = None) -> str:
        """Apply OSC-only transforms while keeping panel/log text unchanged."""
        raw_text = text or ""
        processed_text = apply_arabic_reshaper_if_needed(raw_text, max_chars=max_length)
        if processed_text != raw_text:
            print(f"[TextPost] OSC发送原文：{raw_text}")
            print(f"[TextPost] OSC发送处理后：{processed_text} (repr={processed_text!r})")
        return processed_text

    def _prepare_outgoing_text_for_osc(self, text: str) -> str:
        max_length = MAX_LENGTH if getattr(self, "_truncate_enabled", True) else None
        if getattr(self, "_sensitive_filter_enabled", True):
            filtered_text = self._sensitive_word_filter.filter_text(text)
            if filtered_text != text:
                self._notify_sensitive_filter_triggered_once()
            text = filtered_text
        text = self._prepare_text_for_osc(text, max_length=max_length)
        if max_length is None:
            return text
        return self._truncate_text(text, max_length=max_length)

    def _prune_history_locked(self, now: float):
        """移除超过 TTL 的历史消息（需要在锁内调用）"""
        ttl = getattr(self, "_history_ttl_seconds", 10.0)
        self._message_history = [msg for msg in self._message_history if now - msg.timestamp <= ttl]

    def set_speaker_labels_enabled(self, enabled: bool) -> None:
        """启用/禁用 OSC 输出中的说话人标签（Soniox 启用，Gemini 禁用）。"""
        self._show_speaker_labels = bool(enabled)

    def set_sensitive_filter_enabled(self, enabled: bool) -> None:
        """Enable or disable filtering at the final OSC-only output boundary."""
        self._sensitive_filter_enabled = bool(enabled)

    def get_sensitive_filter_enabled(self) -> bool:
        return bool(getattr(self, "_sensitive_filter_enabled", True))

    def set_sensitive_filter_notice_enabled(self, enabled: bool) -> None:
        with self._sensitive_filter_notice_lock:
            self._sensitive_filter_notice_enabled = bool(enabled)

    def get_sensitive_filter_notice_enabled(self) -> bool:
        with self._sensitive_filter_notice_lock:
            return bool(getattr(self, "_sensitive_filter_notice_enabled", True))

    def set_sensitive_filter_notice_callback(self, callback) -> None:
        """Register a no-argument callback for the first filtered OSC message."""
        with self._sensitive_filter_notice_lock:
            self._sensitive_filter_notice_callback = callback

    def clear_sensitive_filter_notice_callback(self, callback=None) -> None:
        with self._sensitive_filter_notice_lock:
            if callback is None or self._sensitive_filter_notice_callback is callback:
                self._sensitive_filter_notice_callback = None

    def _notify_sensitive_filter_triggered_once(self) -> None:
        callback = None
        with self._sensitive_filter_notice_lock:
            if (
                not self._sensitive_filter_notice_enabled
                or self._sensitive_filter_notice_emitted
            ):
                return
            callback = self._sensitive_filter_notice_callback
            if callback is None:
                return
            self._sensitive_filter_notice_emitted = True
        try:
            callback()
        except Exception as error:
            logger.warning("[OSC Filter] Failed to notify the frontend: %s", error)

    def _format_speak_group(self, text: str, prefix: str) -> str:
        # Format from raw language lines so switching modes also updates
        # previous sentences and reclaims the space used by arrows.
        return "\n".join(prefix + line for line in text.split("\n"))

    def _format_line(self, msg: HistoryMessage, *, combined_with_others: bool = True) -> str:
        """根据消息来源格式化单行文本。

        优先级：显式 prefix（如内置自己说话混排时的 ">>> "）> 外部 yakutan own（>...<）
        > 说话人标签 S{speaker}： > 原文直出。
        """
        text = getattr(msg, "text", "") or ""
        prefix = getattr(msg, "prefix", None)
        if prefix is not None:
            return self._format_speak_group(text, prefix if combined_with_others else "")
        if getattr(msg, "own", False):
            return f">{text}<"
        speaker = (getattr(msg, "speaker", "") or "").strip()
        if getattr(self, "_show_speaker_labels", True) and speaker and speaker != "?":
            return f"S{speaker}：{text}"
        return text

    def _line_decoration_len(self, msg: HistoryMessage) -> int:
        """计算 _format_line 在原始文本外额外占用的字符数（用于截断预算）。"""
        prefix = getattr(msg, "prefix", None)
        if prefix:
            return len(prefix)
        if getattr(msg, "own", False):
            return 2  # >...<
        speaker = (getattr(msg, "speaker", "") or "").strip()
        if getattr(self, "_show_speaker_labels", True) and speaker and speaker != "?":
            return len(f"S{speaker}：")
        return 0

    def _truncate_multiline_with_budget(
        self, raw_lines: list[str], prefix: str, budget: int
    ) -> str:
        """Allocate budget across multiple lines (short lines first) and keep each line's tail."""
        lines = list(raw_lines)
        line_overhead = len(lines) * (len(prefix) + 1) - 1
        remaining_budget = max(0, budget - line_overhead)
        order = sorted(range(len(lines)), key=lambda i: len(lines[i]))
        for remaining, index in zip(range(len(lines), 0, -1), order):
            lines[index] = self._truncate_text(lines[index], max_length=remaining_budget // remaining)
            remaining_budget -= len(lines[index])
        formatted = "\n".join(prefix + line for line in lines)
        if len(formatted) > budget:
            return self._truncate_text(formatted, max_length=budget)
        return formatted

    def _message_line_prefix(self, msg: HistoryMessage, *, combined_with_others: bool) -> str:
        prefix = getattr(msg, "prefix", None)
        if prefix is not None:
            return prefix if combined_with_others else ""
        if getattr(msg, "own", False):
            return ""
        speaker = (getattr(msg, "speaker", "") or "").strip()
        if getattr(self, "_show_speaker_labels", True) and speaker and speaker != "?":
            return f"S{speaker}："
        return ""

    def _build_combined_history_from_messages(
        self, history: list[HistoryMessage], *, combined_with_others: bool = True,
    ) -> str:
        """基于给定消息列表组合文本（会就地调整传入列表）"""
        header = getattr(self, "_header_line", "") or ""
        header_enabled = bool(header)
        max_lines = 9

        # 构造行：own 用 >...< 标记，Soniox 说话人用 S{speaker}：前缀，其余无前缀
        lines = []
        if header_enabled:
            lines.append(header)

        for msg in history:
            lines.append(self._format_line(msg, combined_with_others=combined_with_others))

        def drop_oldest_line() -> bool:
            if not history:
                return False
            drop_index = 1 if header_enabled else 0
            if drop_index >= len(lines):
                return False
            oldest_msg = history[0]
            raw_lines = (getattr(oldest_msg, "text", "") or "").split("\n")
            if len(raw_lines) > 1:
                # Replace with a new HistoryMessage so preview copies never mutate confirmed history.
                updated_msg = HistoryMessage(
                    text="\n".join(raw_lines[1:]),
                    timestamp=oldest_msg.timestamp,
                    speaker=getattr(oldest_msg, "speaker", "?"),
                    own=getattr(oldest_msg, "own", False),
                    msg_id=getattr(oldest_msg, "msg_id", None),
                    prefix=getattr(oldest_msg, "prefix", None),
                )
                history[0] = updated_msg
                lines[drop_index] = self._format_line(
                    updated_msg, combined_with_others=combined_with_others
                )
            else:
                lines.pop(drop_index)
                history.pop(0)
            return True

        # 限制行数（保留最新），按单行从最老开始丢弃，头部和最新一条消息保留
        while len(history) > 1 and sum(1 + line.count("\n") for line in lines) > max_lines:
            if not drop_oldest_line():
                break

        def assemble(line_list):
            return "\n".join(line_list)

        combined = assemble(lines)
        if not combined:
            return ""

        # 超长时按单行从最老开始丢弃（原文和译文算不同行），不删除头部和最新一条消息
        while len(combined) > MAX_LENGTH and len(history) > 1:
            if not drop_oldest_line():
                break
            combined = assemble(lines)

        if len(combined) > MAX_LENGTH and len(lines) >= 1 and history:
            # 仅剩头部 + 最新一条（单行或其原文+译文等多行）仍然超长：
            # 仅在发送文本中按预算保留各行末尾，不修改内部保存的消息。
            latest_idx = len(lines) - 1
            budget = None
            if header_enabled and len(lines) > 1:
                header_overhead = len(lines[0]) + 1
                budget = max(0, MAX_LENGTH - header_overhead)
            elif not header_enabled:
                budget = MAX_LENGTH

            if budget is not None and getattr(self, "_truncate_enabled", True):
                msg = history[-1]
                raw_lines = (getattr(msg, "text", "") or "").split("\n")
                msg_prefix = self._message_line_prefix(
                    msg, combined_with_others=combined_with_others
                )
                if len(raw_lines) > 1:
                    lines[latest_idx] = self._truncate_multiline_with_budget(
                        raw_lines, msg_prefix, budget
                    )
                elif getattr(msg, "prefix", None) is None and getattr(msg, "own", False):
                    if budget >= 2:
                        truncated_inner = self._truncate_text(msg.text, max_length=budget - 2)
                        lines[latest_idx] = f">{truncated_inner}<"
                    else:
                        lines[latest_idx] = self._truncate_text(lines[latest_idx], max_length=budget)
                elif msg_prefix:
                    if budget >= len(msg_prefix):
                        truncated_inner = self._truncate_text(
                            msg.text, max_length=budget - len(msg_prefix)
                        )
                        lines[latest_idx] = f"{msg_prefix}{truncated_inner}"
                    else:
                        lines[latest_idx] = self._truncate_text(lines[latest_idx], max_length=budget)
                else:
                    lines[latest_idx] = self._truncate_text(msg.text, max_length=budget)
                combined = assemble(lines)

        return combined

    def _build_combined_history_locked(self) -> str:
        """组合历史消息，最多9行且超长时优先丢弃旧消息，始终保留头部（需要在锁内调用）"""
        return self._build_combined_history_from_messages(self._message_history)

    def _cancel_pending_locked(self) -> None:
        """在锁内取消挂起的节流定时器并清空待发消息。"""
        if self._pending_timer is not None:
            try:
                self._pending_timer.cancel()
            except Exception:
                pass
            self._pending_timer = None
        self._pending_message = None

    def cancel_pending(self) -> None:
        """取消挂起的节流定时器并清空待发消息（线程安全）。"""
        with self._state_lock:
            self._cancel_pending_locked()

    def cancel_pending_speak(self) -> None:
        with self._state_lock:
            self._speak_epoch += 1
            queued = self._pending_message
            if queued is not None and queued.can_send is not None:
                if queued.listen_only:
                    queued.text = queued.listen_only
                    queued.can_send = None
                else:
                    self._cancel_pending_locked()
            self._message_history = [m for m in self._message_history if m.prefix is None]

    def _mixed_send_options(self, history: list[HistoryMessage]) -> dict:
        """Snapshot the Listen-only version before releasing the history lock."""
        others = [msg for msg in history if msg.prefix is None]
        if len(others) == len(history):
            return {}
        epoch = self._speak_epoch
        return {
            "can_send": lambda: epoch == self._speak_epoch,
            "listen_only": self._build_combined_history_from_messages(others) if others else "",
        }

    def clear_history(self, source: Optional[str] = None):
        """清空历史消息（线程安全）。

        - source=None: 清空全部历史并取消挂起定时器（兼容旧调用）。
        - source="others": 仅清理 Listen（他人字幕）历史，保留 Speak 上下文。
        - source="speak": 仅清理 Speak 历史，保留他人字幕上下文。
        """
        with self._state_lock:
            if source is None:
                self._message_history.clear()
                self._cancel_pending_locked()
            elif source == "others":
                self._message_history = [
                    m for m in self._message_history
                    if getattr(m, "prefix", None) is not None or getattr(m, "own", False)
                ]
            elif source == "speak":
                self._message_history = [
                    m for m in self._message_history
                    if getattr(m, "prefix", None) is None and not getattr(m, "own", False)
                ]
            else:
                self._message_history.clear()
                self._cancel_pending_locked()

    def clear_others_history(self):
        """仅清理他人（Listen）字幕历史，保留 Speak 自己说话历史（线程安全）。"""
        self.clear_history(source="others")

    def add_message_and_send(self, text: str, ongoing: bool = False, speaker: Optional[str] = None, own: bool = False) -> Optional[int]:
        """记录消息并按历史拼接发送，自动清理过期消息。

        - speaker: Soniox 分离出的说话人索引（渲染为 S{speaker}：前缀）
        - own=True: 自己说的话（从 yakutan 接收），渲染为 >...<

        返回该条已记录消息的稳定句柄（msg_id），可传给 update_message_and_send
        事后替换其文本；消息为空未记录时返回 None。
        """
        return self._add_message_with_history(text, ongoing, speaker, own, record_history=True)

    def update_message_and_send(self, msg_id: Optional[int], text: str, ongoing: bool = False) -> bool:
        """替换先前 add_message_and_send 记录的某条消息的文本并重发整框。

        用于混合模式：先用快速草稿发出，LLM 改进返回后再把该条替换为最终译文。
        若该条已被 TTL 清理或行数裁剪挤出历史，则放弃更新，返回 False。
        """
        if msg_id is None:
            return False
        safe_text = (text or "").strip()
        if not safe_text:
            return False

        now = time.time()
        with self._state_lock:
            self._prune_history_locked(now)
            target = None
            for msg in self._message_history:
                if getattr(msg, "msg_id", None) == msg_id:
                    target = msg
                    break
            if target is None:
                return False
            target.text = safe_text
            combined = self._build_combined_history_locked()
            options = self._mixed_send_options(self._message_history)

        if combined:
            self.send_text_sync(combined, ongoing, **options)
        return True

    def add_external_message(self, text: str, ongoing: bool = False):
        # 外部（yakutan 同伴）消息：不加说话人前缀，也非自己说的话。
        self._add_message_with_history(text, ongoing, speaker=None, own=False, record_history=not ongoing)

    def _add_message_with_history(self, text: str, ongoing: bool, speaker: Optional[str], own: bool, record_history: bool) -> Optional[int]:
        safe_text = (text or "").strip()
        if not safe_text:
            return None

        speaker_label = (speaker or "").strip()
        speaker_label = speaker_label if speaker_label else "?"
        if len(speaker_label) > 3:
            speaker_label = speaker_label[:3]

        msg_id = None
        now = time.time()
        with self._state_lock:
            self._prune_history_locked(now)
            if record_history:
                msg_id = self._next_msg_id
                self._next_msg_id += 1
                self._message_history.append(HistoryMessage(text=safe_text, timestamp=now, speaker=speaker_label, own=own, msg_id=msg_id))
                combined = self._build_combined_history_locked()
                # Build may have pruned this message out (line/length caps); if so
                # the handle is dead, so don't hand it back as updatable.
                if not any(getattr(m, "msg_id", None) == msg_id for m in self._message_history):
                    msg_id = None
            else:
                preview_history = list(self._message_history)
                preview_history.append(HistoryMessage(text=safe_text, timestamp=now, speaker=speaker_label, own=own))
                combined = self._build_combined_history_from_messages(preview_history)
            options = self._mixed_send_options(self._message_history if record_history else preview_history)

        if combined:
            self.send_text_sync(combined, ongoing, **options)
        return msg_id

    def send_preview_message_with_history(self, text: str, ongoing: bool = True, speaker: Optional[str] = None, own: bool = False):
        """按与最终消息相同格式发送中间结果，但不写入历史记录"""
        self._add_message_with_history(text, ongoing, speaker, own, record_history=False)

    def add_speak_lines_and_send(
        self,
        lines,
        *,
        ongoing: bool = False,
        combined_with_others: bool = False,
        record_history: bool = True,
        own_prefix: str = ">>> ",
        can_send: Optional[Callable[[], bool]] = None,
    ) -> str:
        """Keep a sentence and all its language lines in one history entry."""
        safe_lines = [" ".join(str(line or "").splitlines()).strip() for line in lines]
        safe_lines = [line for line in safe_lines if line][:9]
        if not safe_lines:
            return ""

        text = "\n".join(safe_lines)
        now = time.time()
        with self._state_lock:
            self._prune_history_locked(now)
            history = self._message_history if record_history else list(self._message_history)
            if not combined_with_others:
                # Never replay Listen messages after Listen stops sending.
                history[:] = [m for m in history if m.prefix is not None]
            epoch = self._speak_epoch
            history.append(HistoryMessage(text=text, timestamp=now, prefix=own_prefix))
            combined = self._build_combined_history_from_messages(history, combined_with_others=combined_with_others)

        if combined:
            def allowed() -> bool:
                return epoch == self._speak_epoch and (can_send is None or can_send())

            self.send_text_sync(combined, ongoing, can_send=allowed)
        return combined

    def send_preview_messages_with_history(self, texts, ongoing: bool = True, speaker: Optional[str] = None, own: bool = False):
        """发送多行中间结果（每行一句），不写入历史记录。

        用于把"句号已出现但尚未 finalize"的完成句各自单独成行展示，同时这些行仍
        处于未确认的预览层，会随非 final 文本被修订而不断重发；只有 finalize 才通过
        add_message_and_send 落入已确认历史。
        """
        safe_texts = [(t or "").strip() for t in (texts or [])]
        safe_texts = [t for t in safe_texts if t]
        if not safe_texts:
            return

        speaker_label = (speaker or "").strip()
        speaker_label = speaker_label if speaker_label else "?"
        if len(speaker_label) > 3:
            speaker_label = speaker_label[:3]

        now = time.time()
        with self._state_lock:
            self._prune_history_locked(now)
            preview_history = list(self._message_history)
            for text in safe_texts:
                preview_history.append(HistoryMessage(text=text, timestamp=now, speaker=speaker_label, own=own))
            combined = self._build_combined_history_from_messages(preview_history)
            options = self._mixed_send_options(preview_history)

        if combined:
            self.send_text_sync(combined, ongoing, **options)
    
    def _schedule_pending_send_locked(self):
        """在锁内调用，安排发送待处理消息"""
        if self._pending_message is None:
            self._pending_timer = None
            return

        if self._pending_timer is not None:
            self._pending_timer.cancel()

        wait = self._cooldown_seconds - (time.time() - self._last_send_time)
        if wait <= 0:
            wait = 0.01  # 避免忙等待，稍作延迟

        timer = threading.Timer(wait, self._flush_pending_message)
        timer.daemon = True
        self._pending_timer = timer
        timer.start()

    def _flush_pending_message(self):
        """发送当前待处理的消息（如果冷却结束）"""
        with self._state_lock:
            message = self._pending_message
            if not message:
                self._pending_timer = None
                return

            elapsed = time.time() - self._last_send_time
            if elapsed < self._cooldown_seconds:
                # 冷却尚未结束，重新安排
                logger.debug("[OSC] Cooldown active; delaying pending message")
                self._schedule_pending_send_locked()
                return

            # 可以发送
            self._pending_message = None
            self._pending_timer = None
            self._last_send_time = time.time()

        self._deliver_queued(message)

    def _deliver_queued(self, message: QueuedMessage) -> None:
        if message.can_send is None or message.can_send():
            if message.text or message.allow_empty:
                self._send_message_immediately(message.text, message.ongoing)
        elif message.listen_only:
            self._send_message_immediately(message.listen_only, message.ongoing)
    
    def _send_message_immediately(self, text: str, ongoing: bool):
        """
        立即发送消息到VRChat聊天框（内部方法）
        
        Args:
            text: 要发送的文本
            ongoing: 是否正在输入中
        """
        try:
            client = self.get_udp_client()
            client.send_message("/chatbox/typing", ongoing)
            notify_sfx = (not ongoing) and bool(text)
            client.send_message("/chatbox/input", [text, True, notify_sfx])
            logger.info(f"[OSC] Sent chatbox message: '{text}' (ongoing={ongoing})")
            cb = getattr(self, "_on_message_sent_callback", None)
            if text and callable(cb):
                try:
                    cb()
                except Exception:
                    logger.debug("[OSC] Message-sent callback failed", exc_info=True)
        except Exception as e:
            logger.error(f"[OSC] Failed to send OSC message: {e}")
    
    def set_typing_sync(self, typing: bool):
        """
        设置 VRChat 聊天框的 typing 状态
        
        Args:
            typing: True 表示正在输入，False 表示停止输入
        """
        try:
            client = self.get_udp_client()
            client.send_message("/chatbox/typing", typing)
            logger.debug(f"[OSC] Set typing state: {typing}")
        except Exception as e:
            logger.error(f"[OSC] Failed to set typing state: {e}")
    
    def send_text_sync(
        self,
        text: str,
        ongoing: bool,
        *,
        can_send: Optional[Callable[[], bool]] = None,
        listen_only: str = "",
        allow_empty: bool = False,
    ):
        """发送文本到 VRChat（带冷却，最多保留一个待发消息）"""
        text = self._prepare_outgoing_text_for_osc(text)
        
        # 确定优先级
        priority = PRIORITY_LOW if ongoing else PRIORITY_HIGH

        message = QueuedMessage(
            text=text,
            ongoing=ongoing,
            priority=priority,
            can_send=can_send,
            listen_only=self._prepare_outgoing_text_for_osc(listen_only) if listen_only else "",
            allow_empty=bool(allow_empty),
            timestamp=time.time(),
        )

        send_now = None

        with self._state_lock:
            now = time.time()
            elapsed = now - self._last_send_time
            can_send_now = elapsed >= self._cooldown_seconds and self._pending_message is None

            if can_send_now:
                self._last_send_time = now
                send_now = message
            else:
                if self._pending_message is not None:
                    if priority == PRIORITY_LOW and self._pending_message.priority == PRIORITY_HIGH:
                        logger.debug("[OSC] Dropped low-priority message; high-priority pending exists")
                        return
                    logger.debug(
                        "[OSC] Replaced pending message priority %s -> %s",
                        self._pending_message.priority,
                        priority,
                    )
                else:
                    logger.debug("[OSC] Added pending message (priority=%s)", priority)

                self._pending_message = message
                self._schedule_pending_send_locked()

        if send_now is not None:
            self._deliver_queued(send_now)


# 创建全局单例实例
osc_manager = OSCManager()
