"""
Gemini Live API客户端模块 - 处理与Gemini Live Translation服务的连接和音频流

Reference: https://ai.google.dev/gemini-api/docs/live-api/live-translate
"""
import os
import json
import base64
import threading
import requests
from websockets.sync.client import connect as sync_connect

from realtime_subtitle.core.config import (
    GEMINI_WEBSOCKET_URL,
    GEMINI_TEMP_KEY_URL,
    GEMINI_ECHO_TARGET_LANGUAGE,
    TARGET_LANG_1,
)

SETUP_COMPLETE_TIMEOUT_SECONDS = 15.0

# Known placements of the transcription/translation fields in the setup message.
# The first one that the server accepts is cached for subsequent streams.
SETUP_LAYOUTS = ("setup_level", "all_setup_level", "generation_config")
_working_setup_layout: str | None = None

_warned_two_way = False


def _get_temp_key_request_headers() -> dict | None:
    """Read optional temp-key request headers from .env via environment variable.

    Expected format:
    GEMINI_TEMP_KEY_HEADERS={"Authorization":"Bearer xxx","X-Token":"yyy"}
    """
    raw = os.environ.get("GEMINI_TEMP_KEY_HEADERS", "").strip()
    if not raw:
        return None

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Invalid GEMINI_TEMP_KEY_HEADERS JSON: {e}")

    if not isinstance(parsed, dict):
        raise RuntimeError("GEMINI_TEMP_KEY_HEADERS must be a JSON object")

    headers = {}
    for key, value in parsed.items():
        header_name = str(key).strip()
        header_value = str(value).strip()
        if header_name and header_value:
            headers[header_name] = header_value

    return headers or None


def get_api_key() -> str:
    """
    获取API Key
    1. 先尝试从环境变量 GEMINI_API_KEY 加载
    2. 如果没有，则请求临时key（GEMINI_TEMP_KEY_URL，例如返回 ephemeral token 的服务）
    """
    api_key = os.environ.get("GEMINI_API_KEY")

    if api_key:
        print("✅ Using API Key from environment variable")
        return api_key

    if not GEMINI_TEMP_KEY_URL:
        raise RuntimeError("GEMINI_API_KEY is not configured in environment or settings")

    print("⏳ API Key not found in environment, fetching temporary key...")
    try:
        headers = _get_temp_key_request_headers()
        request_kwargs = {"timeout": 5}
        if headers:
            request_kwargs["headers"] = headers

        response = requests.get(GEMINI_TEMP_KEY_URL, **request_kwargs)
        response.raise_for_status()

        temp_key = response.text.strip()

        if temp_key:
            print("✅ Successfully obtained temporary API Key")
            return temp_key
        else:
            raise RuntimeError("Temporary key response is empty")

    except requests.RequestException as e:
        raise RuntimeError(f"Failed to fetch temporary API Key: {e}")
    except Exception as e:
        raise RuntimeError(f"Failed to parse temporary API Key: {e}")


def get_setup_message(
    translation: str,
    translation_target_lang: str | None = None,
    layout: str = "setup_level",
    *,
    model: str | None = None,
) -> dict:
    """构建Gemini Live API的setup消息。

    translation:
    - "none": 仅使用输入语音转写（输出转写在会话层被忽略）
    - "one_way": 翻译到 translation_target_lang
    - "two_way": Gemini Live Translation 仅支持单一目标语言；打印一次性警告后
      降级为 one_way，目标语言取 TARGET_LANG_1，其余行为与 one_way 一致
      （echo 恒为 false，见 GEMINI_ECHO_TARGET_LANGUAGE）
    """
    from realtime_subtitle.core.config import (
        TRANSLATION_TARGET_LANG,
        canonicalize_language_code,
        is_supported_language_code,
        to_gemini_language_code,
    )
    global _warned_two_way

    target_lang = TRANSLATION_TARGET_LANG
    echo_target_language = bool(GEMINI_ECHO_TARGET_LANGUAGE)

    if translation == "none":
        # The live-translate model always runs as a translator; we still need a
        # valid translationConfig, but the session layer drops output transcripts.
        pass
    elif translation in ("one_way", "two_way"):
        # Gemini Live Translation supports only a single target language. For
        # two_way we print a one-time warning and then fall back to one-way into
        # TARGET_LANG_1; apart from the warning and the fixed target, behavior is
        # identical to one_way (echo is fixed off via GEMINI_ECHO_TARGET_LANGUAGE).
        if translation == "two_way":
            if not _warned_two_way:
                print(
                    "⚠️  Gemini Live Translation does not support two-way translation; "
                    f"falling back to one-way into TARGET_LANG_1='{TARGET_LANG_1}'."
                )
                _warned_two_way = True
            effective_target = TARGET_LANG_1
        else:
            effective_target = translation_target_lang

        if effective_target is not None:
            canonical = canonicalize_language_code(effective_target)
            if not is_supported_language_code(canonical, "gemini"):
                raise ValueError(f"Unsupported translation target language: {effective_target}")
            target_lang = canonical
    else:
        raise ValueError(f"Unsupported translation: {translation}")

    translation_config = {
        "targetLanguageCode": to_gemini_language_code(target_lang),
        "echoTargetLanguage": echo_target_language,
    }

    import realtime_subtitle.core.config as _config

    effective_model = str(model or _config.GEMINI_MODEL or "").strip()
    if effective_model.startswith("models/"):
        effective_model = effective_model[len("models/"):]
    setup = {
        # Read at call time: the model can be switched at runtime (or overridden per stream).
        "model": f"models/{effective_model}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
        },
    }

    # Field placement differs between docs and the live v1beta schema, so we
    # support multiple layouts (see connect_live, which tries them in order).
    if layout == "setup_level":
        # BidiGenerateContentSetup level (matches the standard Live API schema)
        setup["inputAudioTranscription"] = {}
        setup["outputAudioTranscription"] = {}
        setup["generationConfig"]["translationConfig"] = translation_config
    elif layout == "all_setup_level":
        setup["inputAudioTranscription"] = {}
        setup["outputAudioTranscription"] = {}
        setup["translationConfig"] = translation_config
    elif layout == "generation_config":
        # Layout shown in the live-translate WebSocket docs example
        setup["generationConfig"]["inputAudioTranscription"] = {}
        setup["generationConfig"]["outputAudioTranscription"] = {}
        setup["generationConfig"]["translationConfig"] = translation_config
    else:
        raise ValueError(f"Unknown setup layout: {layout}")

    return {"setup": setup}


class GeminiLiveStream:
    """Gemini Live API WebSocket连接的轻量包装。

    暴露与旧Soniox流相同的接口（send/recv/close），以便音频路由、
    静音填充等组件无需修改即可复用：
    - send(bytes)  -> 托管模式发送100 ms Opus二进制批次；自带key模式发送PCM JSON
    - send(str)    -> 原样发送（JSON控制消息）
    - finalize()   -> 发送 audioStreamEnd，让服务端尽快吐出剩余转写
    - recv/close   -> 透传
    """

    def __init__(self, ws, sample_rate: int = 16000, *, opus: bool = False, opus_batch: bool = True):
        self._ws = ws
        self._sample_rate = int(sample_rate)
        self._lock = threading.Lock()
        self._encoder = None
        self._binary_opus = bool(opus and opus_batch)
        if opus:
            from realtime_subtitle.audio.opus_audio import GeminiOpusBatchEncoder, RawOpusEncoder
            encoder_type = GeminiOpusBatchEncoder if opus_batch else RawOpusEncoder
            self._encoder = encoder_type(self._sample_rate)
        self._mime_type = ("audio/opus;rate=16000;channels=1" if opus
                           else f"audio/pcm;rate={self._sample_rate}")

    def _send_audio(self, data):
        if self._binary_opus:
            # One 100 ms OPB1 batch per binary message. Upgrade the decoder
            # relay first; it also accepts old JSON/Base64 and raw Opus packets.
            self._ws.send(data)
            return
        self._ws.send(json.dumps({"realtimeInput": {"audio": {
            "data": base64.b64encode(data).decode("ascii"), "mimeType": self._mime_type,
        }}}))

    def send(self, payload) -> None:
        with self._lock:
            if isinstance(payload, (bytes, bytearray, memoryview)):
                data = bytes(payload)
                if self._encoder is not None:
                    for packet in self._encoder.encode(data):
                        self._send_audio(packet)
                elif data:
                    self._send_audio(data)
                return
            self._ws.send(payload)

    def finalize(self) -> None:
        """Drain audio before finalizing an old stream (sleep/stop/rollover)."""
        with self._lock:
            if self._encoder is not None:
                for packet in self._encoder.finish():
                    self._send_audio(packet)
            self._ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))

    def recv(self, timeout: float | None = None):
        return self._ws.recv(timeout=timeout)

    def close(self, reason: str = "stream_close") -> None:
        """关闭流，并通过 close frame 告知 relay 关闭原因。

        The server keeps `reason` only when it matches a short tag shape
        (`^[a-z0-9][a-z0-9_-]{0,39}$`), so it can tell a deliberate stop from a
        dropped connection.
        """
        with self._lock:
            try:
                if self._encoder is not None:
                    self._encoder.close()
            finally:
                self._ws.close(1000, reason)


def connect_live(
    api_key: str,
    translation: str,
    translation_target_lang: str | None = None,
    sample_rate: int = 16000,
    run_id: str | None = None,
    *,
    hosted: bool | None = None,
    model: str | None = None,
    stream_purpose: str | None = None,
) -> GeminiLiveStream:
    """连接Gemini Live API并完成setup握手，返回可用的流包装对象。

    `run_id` 将一次识别运行中因静音休眠/流切换而重连的多个流归为同一次运行。
    """
    if not api_key:
        raise RuntimeError("Gemini API key is missing")

    # Hosted mode: connect through the subtitle-server relay. The server mints a
    # short-lived backend ticket URL and injects its own upstream key.
    import realtime_subtitle.core.config as _config
    if hosted is None:
        hosted = bool(_config.RELAY_MODE)
    relay_session_id = None
    if hosted:
        # Mirror the model the setup frame carries (models/<GEMINI_MODEL>) so the
        # relay can authorize/meter the stream before the first setup frame.
        override_model = str(model or "").strip()
        if override_model:
            relay_model = override_model if override_model.startswith("models/") else f"models/{override_model}"
        else:
            relay_model = _config.relay_model_name("gemini")
        relay_info = _config.relay_connect_info(
            "gemini",
            model=relay_model,
            run_id=run_id,
            audio_codec="opus",
            stream_purpose=stream_purpose,
        )
        relay_session_id = relay_info.get("session_id")
        url = relay_info["url"]
        connect_kwargs = {"max_size": None}
        relay_headers = relay_info.get("headers") or {}
        if relay_headers:
            connect_kwargs["additional_headers"] = relay_headers
    else:
        url = f"{GEMINI_WEBSOCKET_URL}?key={api_key}"
        connect_kwargs = {"max_size": None}

    global _working_setup_layout
    layouts = [_working_setup_layout] if _working_setup_layout else list(SETUP_LAYOUTS)

    last_error: Exception | None = None
    for layout in layouts:
        ws = sync_connect(url, **connect_kwargs)
        try:
            setup_message = get_setup_message(
                translation, translation_target_lang, layout=layout, model=model,
            )
            ws.send(json.dumps(setup_message))

            # Wait for setupComplete before streaming audio.
            message = ws.recv(timeout=SETUP_COMPLETE_TIMEOUT_SECONDS)
            try:
                res = json.loads(message)
            except Exception as error:
                raise RuntimeError(f"Invalid Gemini setup response: {error}")

            if isinstance(res, dict) and "setupComplete" in res:
                if _working_setup_layout != layout:
                    _working_setup_layout = layout
                # Old decoder releases do not advertise batch support. Keep
                # their JSON/Base64 path usable throughout a rolling upgrade.
                formats = res.get("relayAudioFormats")
                opus_batch = isinstance(formats, list) and "opus-batch-v1" in formats
                stream = GeminiLiveStream(ws, sample_rate=sample_rate, opus=hosted, opus_batch=opus_batch)
                stream.relay_session_id = relay_session_id
                return stream

            if isinstance(res, dict) and res.get("error"):
                error = res["error"]
                raise RuntimeError(
                    f"Gemini setup failed: {error.get('code')} {error.get('message', '')}"
                )

            raise RuntimeError(f"Unexpected Gemini setup response: {str(res)[:200]}")
        except Exception as error:
            try:
                ws.close()
            except Exception:
                pass
            last_error = error
            message_text = str(error)
            # Schema mismatch (server rejects a field name): try the next layout.
            if "Cannot find field" in message_text or "Unknown name" in message_text:
                print(f"⚠️  Gemini setup layout '{layout}' rejected; trying next layout...")
                continue
            raise

    raise RuntimeError(f"Gemini setup failed for all known layouts: {last_error}")


def validate_api_key(api_key: str, timeout_seconds: float = 5.0) -> tuple[bool, str | None]:
    """通过REST端点快速校验API key是否可用。"""
    try:
        response = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            params={"key": api_key, "pageSize": 1},
            timeout=timeout_seconds,
        )
    except requests.RequestException as error:
        return False, f"无法连接到 Gemini 验证服务器（请检查网络或代理）: {error}"

    if response.status_code == 200:
        return True, None

    try:
        payload = response.json()
        message = payload.get("error", {}).get("message") or response.text
    except Exception:
        message = response.text
    return False, f"HTTP {response.status_code}: {str(message)[:300]}"
