import asyncio
import threading

import pytest


@pytest.mark.asyncio
async def test_update_ipc_message_queues_finals_and_pushes_immediately():
    from realtime_subtitle.sessions.realtime_session_base import RealtimeSessionBase

    frames = []

    class DummySession(RealtimeSessionBase):
        def __init__(self):
            self._ipc_lock = threading.Lock()
            self._ipc_ongoing_text = ""
            self._ipc_pending_finals = []
            self._has_active_listen_non_final = False
            self.loop = None
            self.broadcast_callback = self._record

        async def _record(self, payload):
            frames.append(payload)

        def _minify_token(self, token, is_final=False):
            return dict(token, is_final=is_final)

    session = DummySession()

    # Without a live loop, multiple finals queue without overwriting.
    session.update_ipc_message("first", ongoing=False)
    session.update_ipc_message("second", ongoing=False)
    finals, non_finals = session._take_ipc_tokens()
    assert [t["text"] for t in finals] == ["first", "second"]
    assert non_finals == []

    # With a live loop and no active Listen non-final, ongoing and final push immediately.
    session.loop = asyncio.get_running_loop()
    session.update_ipc_message("draft", ongoing=True)
    await asyncio.sleep(0)
    assert frames[-1] == {
        "type": "update",
        "non_final_tokens": [{
            "text": "draft",
            "speaker": "0",
            "translation_status": "original",
            "is_final": False,
        }],
    }

    session.update_ipc_message("done", ongoing=False)
    await asyncio.sleep(0)
    assert frames[-1]["final_tokens"][0]["text"] == "done"
    assert frames[-1]["non_final_tokens"] == []

    # When Listen has active non-final tokens, IPC ongoing is deferred and final omits non_final_tokens.
    before = len(frames)
    session._has_active_listen_non_final = True
    session.update_ipc_message("listen-protected-draft", ongoing=True)
    await asyncio.sleep(0)
    assert len(frames) == before

    session.update_ipc_message("listen-protected-final", ongoing=False)
    await asyncio.sleep(0)
    assert len(frames) == before + 1
    assert frames[-1]["final_tokens"][0]["text"] == "listen-protected-final"
    assert "non_final_tokens" not in frames[-1]


@pytest.mark.asyncio
async def test_local_publish_frame_extends_existing_tokens():
    from realtime_subtitle.sessions.local_session import LocalInferenceSession

    frames = []

    class DummyLocal(LocalInferenceSession):
        def __init__(self):
            self._ipc_lock = threading.Lock()
            self._ipc_ongoing_text = "ipc-draft"
            self._ipc_pending_finals = ["ipc-final"]
            self._local_live_rows = {}
            self.loop = asyncio.get_running_loop()
            self.broadcast_callback = self._record

        async def _record(self, payload):
            frames.append(payload)

        def get_osc_translation_enabled(self):
            return False

        def _minify_token(self, token, is_final=False):
            return dict(token, is_final=is_final)

    session = DummyLocal()
    await asyncio.to_thread(session._publish_local_frame, {
        "type": "update",
        "final_tokens": [{"text": "local-final", "is_final": True}],
        "non_final_tokens": [{"text": "local-draft", "is_final": False}],
        "local_segments": [],
    })
    await asyncio.sleep(0.05)

    assert [t["text"] for t in frames[-1]["final_tokens"]] == ["local-final", "ipc-final"]
    assert [t["text"] for t in frames[-1]["non_final_tokens"]] == ["local-draft", "ipc-draft"]
