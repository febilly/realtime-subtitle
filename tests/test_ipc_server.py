import asyncio
import json
import os
import sys
import tempfile
from unittest.mock import MagicMock

import pytest

from module_stubs import monkeypatch_module, pop_module, set_module

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Mock config module before importing ipc_server
mock_config = type(sys)("realtime_subtitle.core.config")
mock_config.IPC_HOST = "127.0.0.1"
mock_config.IPC_DISCOVERY_FILE = os.path.join(tempfile.gettempdir(), "test_rt_discovery.json")
mock_config.IPC_PORT_RANGE = range(24000, 24010)
mock_config.OSC_COMPAT_MODE = False
mock_config.OSC_TEXT_MAX_LENGTH = 144
mock_config.OSC_SEND_TARGET_PORT = 9000
mock_config.OSC_CLIENT_IP = "127.0.0.1"
mock_config.OSC_SERVER_IP = "127.0.0.1"
mock_config.OSC_COMPAT_LISTEN_PORT = 9001
mock_config.LOCAL_SETTINGS_FILE = os.environ.get(
    "LOCAL_SETTINGS_FILE",
    os.path.join(os.path.dirname(__file__), "..", "build", "test-local-settings.json"),
)
_previous_config = sys.modules.get("realtime_subtitle.core.config")
set_module("realtime_subtitle.core.config", mock_config)

# Mock vrchat_oscquery before importing osc_manager
mock_vrchat_common = type(sys)("vrchat_oscquery.common")
mock_vrchat_common.dict_to_dispatcher = lambda d: d
mock_vrchat_common.vrc_client = MagicMock(return_value=MagicMock())
mock_vrchat_common.APP_HOST = "127.0.0.1"
sys.modules["vrchat_oscquery.common"] = mock_vrchat_common

mock_vrchat_threaded = type(sys)("vrchat_oscquery.threaded")
mock_vrchat_threaded.vrc_osc = MagicMock()
sys.modules["vrchat_oscquery.threaded"] = mock_vrchat_threaded
sys.modules["vrchat_oscquery"] = type(sys)("vrchat_oscquery")

from realtime_subtitle.web.ipc_server import IPCServer
from realtime_subtitle.outputs.osc_manager import osc_manager as rt_osc
from realtime_subtitle.shared.vrchat_bridge import (
    serialize_message,
    deserialize_message,
    YakutanMessage,
    ForeignSpeech,
    OscState,
)

# Imports above bound the stub; put the real config back so later test
# modules (e.g. llm_refine users) do not inherit it.
if _previous_config is None:
    pop_module("realtime_subtitle.core.config")
else:
    set_module("realtime_subtitle.core.config", _previous_config)


@pytest.fixture(autouse=True)
def _stub_config(monkeypatch, unused_tcp_port):
    # Windows may reserve the entire fixed 24000-24009 range.
    monkeypatch.setattr(mock_config, "IPC_PORT_RANGE", range(unused_tcp_port, unused_tcp_port + 1))
    monkeypatch_module(monkeypatch, "realtime_subtitle.core.config", mock_config)


@pytest.fixture(autouse=True)
def cleanup_discovery_file():
    yield
    path = mock_config.IPC_DISCOVERY_FILE
    if os.path.exists(path):
        os.remove(path)


class TestIPCServerStartup:
    @pytest.mark.asyncio
    async def test_server_starts_and_writes_discovery_file(self):
        server = IPCServer()
        try:
            await server.start()
            assert server._running is True
            assert server._port is not None
            assert server._port in mock_config.IPC_PORT_RANGE
            assert os.path.exists(mock_config.IPC_DISCOVERY_FILE)
            with open(mock_config.IPC_DISCOVERY_FILE, "r") as f:
                data = json.load(f)
            assert data["host"] == mock_config.IPC_HOST
            assert data["port"] == server._port
            assert "pid" in data
            assert "timestamp" in data
        finally:
            await server.stop()

    @pytest.mark.asyncio
    async def test_server_idempotent_start(self):
        server = IPCServer()
        try:
            await server.start()
            first_port = server._port
            await server.start()
            assert server._port == first_port
        finally:
            await server.stop()


class TestIPCServerDispatch:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mixed", [False, True])
    async def test_yakutan_message_dispatch(self, mixed):
        received = []
        original_add = rt_osc.add_speak_lines_and_send
        rt_osc.add_speak_lines_and_send = lambda lines, **kw: received.append((lines, kw))

        server = IPCServer()
        server.is_others_sending_osc = lambda: mixed
        try:
            await server.start()
            host = mock_config.IPC_HOST
            port = server._port
            reader, writer = await asyncio.open_connection(host, port)
            msg = YakutanMessage(text="hello\n你好", ongoing=False)
            writer.write(serialize_message(msg).encode("utf-8"))
            await writer.drain()
            await asyncio.sleep(0.1)
            writer.close()
            await writer.wait_closed()

            assert len(received) == 1
            assert received[0] == (["hello", "你好"], {"ongoing": False, "combined_with_others": mixed, "record_history": True})
        finally:
            rt_osc.add_speak_lines_and_send = original_add
            await server.stop()

    @pytest.mark.asyncio
    async def test_heartbeat_echo(self):
        server = IPCServer()
        try:
            await server.start()
            host = mock_config.IPC_HOST
            port = server._port
            reader, writer = await asyncio.open_connection(host, port)
            msg = {"type": "HEARTBEAT"}
            writer.write((json.dumps(msg) + "\n").encode("utf-8"))
            await writer.drain()
            response = await asyncio.wait_for(reader.readline(), timeout=1.0)
            data = deserialize_message(response.decode("utf-8"))
            assert data is not None
            assert data["type"] == "HEARTBEAT"
            writer.close()
            await writer.wait_closed()
        finally:
            await server.stop()


class TestIPCServerOscState:
    @pytest.mark.asyncio
    async def test_osc_state_sent_on_connect(self):
        server = IPCServer()
        mock_session = MagicMock()
        mock_session.get_osc_translation_enabled.return_value = True
        server.set_session(mock_session)
        try:
            await server.start()
            host = mock_config.IPC_HOST
            port = server._port
            reader, writer = await asyncio.open_connection(host, port)
            await asyncio.sleep(0.1)
            response = await asyncio.wait_for(reader.readline(), timeout=1.0)
            data = deserialize_message(response.decode("utf-8"))
            assert data is not None
            assert data["type"] == "OSC_STATE"
            assert data["enabled"] is True
            writer.close()
            await writer.wait_closed()
        finally:
            await server.stop()

    @pytest.mark.asyncio
    async def test_osc_state_broadcasted_on_change(self):
        server = IPCServer()
        mock_session = MagicMock()
        mock_session.get_osc_translation_enabled.return_value = True
        server.set_session(mock_session)
        try:
            await server.start()
            host = mock_config.IPC_HOST
            port = server._port
            r1, w1 = await asyncio.open_connection(host, port)
            r2, w2 = await asyncio.open_connection(host, port)
            await asyncio.sleep(0.1)
            await r1.readline()
            await r2.readline()

            await server.broadcast_osc_state(False)
            await asyncio.sleep(0.1)

            data1 = deserialize_message((await asyncio.wait_for(r1.readline(), timeout=1.0)).decode("utf-8"))
            data2 = deserialize_message((await asyncio.wait_for(r2.readline(), timeout=1.0)).decode("utf-8"))

            assert data1["type"] == "OSC_STATE"
            assert data1["enabled"] is False
            assert data2["type"] == "OSC_STATE"
            assert data2["enabled"] is False

            w1.close(); await w1.wait_closed()
            w2.close(); await w2.wait_closed()
        finally:
            await server.stop()


class TestIPCServerBroadcast:
    @pytest.mark.asyncio
    async def test_broadcast_foreign_speech(self):
        server = IPCServer()
        try:
            await server.start()
            host = mock_config.IPC_HOST
            port = server._port

            # Connect two clients
            r1, w1 = await asyncio.open_connection(host, port)
            r2, w2 = await asyncio.open_connection(host, port)

            await asyncio.sleep(0.1)
            while r1._buffer: await r1.readline()
            while r2._buffer: await r2.readline()

            await server.broadcast_foreign_speech("bonjour", "fr")
            await asyncio.sleep(0.1)

            async def read_msg(reader):
                line = await asyncio.wait_for(reader.readline(), timeout=1.0)
                return deserialize_message(line.decode("utf-8"))

            data1 = await read_msg(r1)
            data2 = await read_msg(r2)

            assert data1["type"] == "FOREIGN_SPEECH"
            assert data1["source_text"] == "bonjour"
            assert data1["detected_language"] == "fr"
            assert data2["type"] == "FOREIGN_SPEECH"
            assert data2["source_text"] == "bonjour"

            w1.close()
            await w1.wait_closed()
            w2.close()
            await w2.wait_closed()
        finally:
            await server.stop()

    @pytest.mark.asyncio
    async def test_broadcast_with_no_clients(self):
        server = IPCServer()
        try:
            await server.start()
            await server.broadcast_foreign_speech("hello")
        finally:
            await server.stop()


class TestIPCServerStop:
    @pytest.mark.asyncio
    async def test_stop_removes_discovery_file(self):
        server = IPCServer()
        await server.start()
        assert os.path.exists(mock_config.IPC_DISCOVERY_FILE)
        await server.stop()
        assert not os.path.exists(mock_config.IPC_DISCOVERY_FILE)
        assert server._running is False

    @pytest.mark.asyncio
    async def test_stop_closes_client_connections(self):
        server = IPCServer()
        await server.start()
        host = mock_config.IPC_HOST
        port = server._port
        reader, writer = await asyncio.open_connection(host, port)
        await server.stop()
        await asyncio.sleep(0.1)
        assert server._running is False
        writer.close()
        await writer.wait_closed()


class TestIPCServerFixes:
    @pytest.mark.asyncio
    async def test_atexit_registered_once_per_discovery_file(self, monkeypatch):
        from realtime_subtitle.web import ipc_server as ipc_mod

        registered = []
        monkeypatch.setattr(ipc_mod.atexit, "register", lambda fn, *args: registered.append((fn, args)))
        monkeypatch.setattr(ipc_mod, "_REGISTERED_DISCOVERY_CLEANUPS", set())

        server = IPCServer()
        await server.start()
        await server.stop()
        await server.start()
        await server.stop()

        assert len(registered) == 1

    @pytest.mark.asyncio
    async def test_osc_state_uses_is_others_sending_osc(self):
        server = IPCServer()
        session = MagicMock()
        session.get_osc_translation_enabled.return_value = True
        server.set_session(session)
        effective = {"active": False}
        server.is_others_sending_osc = lambda: effective["active"]

        try:
            await server.start()
            reader, writer = await asyncio.open_connection(mock_config.IPC_HOST, server._port)

            initial = deserialize_message((await asyncio.wait_for(reader.readline(), timeout=1.0)).decode("utf-8"))
            assert initial == {"type": "OSC_STATE", "enabled": False}

            effective["active"] = True
            await server.broadcast_osc_state()
            updated = deserialize_message((await asyncio.wait_for(reader.readline(), timeout=1.0)).decode("utf-8"))
            assert updated == {"type": "OSC_STATE", "enabled": True}

            writer.close()
            await writer.wait_closed()
        finally:
            await server.stop()
