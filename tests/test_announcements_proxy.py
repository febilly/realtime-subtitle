import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from aiohttp import web


# Execute just the handler source with a narrow fake server; importing the whole
# application would initialize optional audio/device dependencies unrelated to REST.
source = Path('realtime_subtitle/web/web_server.py').read_text(encoding='utf-8')
start = source.index('    async def account_announcements_handler(')
end = source.index('    async def account_registration_info_handler(', start)
scope = {'web': web}
exec('class Handler:\n' + source[start:end], scope)


def test_announcements_proxy_public_route_and_preserves_error_status():
    server = scope['Handler']()
    server._is_loopback_request = lambda request: True
    server._server_request = AsyncMock(return_value=(200, {'announcements': []}))
    response = asyncio.run(server.account_announcements_handler(SimpleNamespace(remote='127.0.0.1')))
    assert response.status == 200
    assert json.loads(response.text) == {'announcements': []}
    assert response.headers['Cache-Control'] == 'no-store'
    server._server_request.assert_awaited_once_with('GET', '/public/announcements?format=2')
    server._server_request = AsyncMock(return_value=(503, {'detail': 'unavailable'}))
    response = asyncio.run(server.account_announcements_handler(SimpleNamespace(remote='127.0.0.1')))
    assert response.status == 503


def test_announcements_proxy_rejects_non_loopback_before_network_access():
    server = scope['Handler']()
    server._is_loopback_request = lambda request: False
    server._server_request = AsyncMock()
    response = asyncio.run(server.account_announcements_handler(SimpleNamespace(remote='198.51.100.1')))
    assert response.status == 403
    server._server_request.assert_not_awaited()


def test_local_store_post_broadcasts_changed_announcement_reads_only():
    ls_start = source.index('    async def local_store_post_handler(')
    ls_end = source.index('    def _supports_segment_mode(', ls_start)
    store_data = {}

    class FakeLocalStore:
        @staticmethod
        def load():
            return dict(store_data)

        @staticmethod
        def clear():
            store_data.clear()
            return {}

        @staticmethod
        def merge(updates=None, removals=None):
            if updates:
                for k, v in updates.items():
                    store_data[str(k)] = "" if v is None else str(v)
            for k in (removals or []):
                store_data.pop(str(k), None)
            return dict(store_data)

    class FakeRequest:
        def __init__(self, body):
            self._body = body

        async def json(self):
            return self._body

    ls_scope = {'web': web, 'local_store': FakeLocalStore, 'logger': SimpleNamespace(warning=lambda *a, **k: None)}
    exec('class LSHandler:\n' + source[ls_start:ls_end], ls_scope)
    server = ls_scope['LSHandler']()
    server._is_loopback_request = lambda _req: True
    server.broadcast_to_clients = AsyncMock()

    key = 'announcementReads:v1:https://example.com'
    asyncio.run(server.local_store_post_handler(FakeRequest({'set': {key: '{"a":1}', 'theme': 'dark'}})))
    server.broadcast_to_clients.assert_awaited_once_with({
        'type': 'announcement_reads_updated',
        'key': key,
        'value': '{"a":1}',
    })

    server.broadcast_to_clients.reset_mock()
    asyncio.run(server.local_store_post_handler(FakeRequest({'set': {key: '{"a":1}'}})))
    server.broadcast_to_clients.assert_not_awaited()

    asyncio.run(server.local_store_post_handler(FakeRequest({'set': {key: '{"a":2}'}})))
    server.broadcast_to_clients.assert_awaited_once_with({
        'type': 'announcement_reads_updated',
        'key': key,
        'value': '{"a":2}',
    })
