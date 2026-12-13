"""Own the microphone's remote stream across VRChat mute and reconnects."""
from __future__ import annotations

import threading


class RemoteMicClient:
    def __init__(self, url, *, init_config, timeout, on_open, on_frame, on_final, on_error):
        self._url = url
        self._config = init_config
        self._timeout = timeout
        self._on_open = on_open
        self._on_frame = on_frame
        self._on_final = on_final
        self._on_error = on_error
        self._stream = None
        self._paused = False
        self._stop = threading.Event()
        self._changed = threading.Event()
        self._disconnected = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="RemoteMic")

    def _open(self):
        from realtime_subtitle.local_inference.remote_client import RemoteSubtitleStreamClient

        # stop() flushes old rows. Never forward those into a subsequent turn.
        def active():
            return (self._stream is stream and not self._paused
                    and not self._stop.is_set() and not self._changed.is_set())

        def disconnected(_error):
            self._disconnected.set()
            self._changed.set()

        stream = RemoteSubtitleStreamClient(
            self._url, init_config=dict(self._config), timeout=self._timeout,
            on_frame=lambda frame: active() and self._on_frame(frame),
            on_final=lambda row: active() and self._on_final(row),
            on_error=lambda error: active() and self._on_error(error),
            on_disconnect=disconnected,
        )
        stream.start()
        self._stream = stream
        self._on_open()

    def start(self, *, paused=False):
        self._paused = paused
        if not paused:
            self._open()
        self._thread.start()

    def send(self, data):
        stream = self._stream
        if stream and not self._paused and not self._changed.is_set():
            stream.send(data)

    def set_corpus_text(self, text):
        self._config["corpus_text"] = text or ""
        stream = self._stream
        if stream:
            stream.set_corpus_text(text)

    def pause(self):
        self._paused = True
        self._changed.set()

    def resume(self):
        if self._paused:
            self._paused = False
            self._changed.set()

    def stop(self):
        self._stop.set()
        self._changed.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3)

    def _run(self):
        while True:
            self._changed.wait()
            self._changed.clear()
            stream, self._stream = self._stream, None
            if stream:
                stream.stop()
            if self._stop.is_set():
                return
            if self._disconnected.is_set():
                self._disconnected.clear()
                self._changed.wait(2)
            if not self._paused and not self._changed.is_set():
                try:
                    self._open()
                except Exception as exc:
                    self._on_error(exc)
                    self._changed.wait(2)
                    self._changed.set()
