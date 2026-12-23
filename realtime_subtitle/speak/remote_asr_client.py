"""Own the microphone's remote stream across VRChat mute and clean stop on disconnect."""
from __future__ import annotations

import threading


class RemoteMicClient:
    def __init__(self, url, *, init_config, timeout, on_open, on_frame, on_final, on_error,
                 on_disconnect=None, on_drain_done=None):
        self._url = url
        self._config = dict(init_config)
        self._timeout = timeout
        self._on_open = on_open
        self._on_frame = on_frame
        self._on_final = on_final
        self._on_error = on_error
        self._on_disconnect = on_disconnect
        self._on_drain_done = on_drain_done
        self._stream = None
        self._draining_stream = None
        self._drain_requested = False
        self._paused = False
        self._stop = threading.Event()
        self._changed = threading.Event()
        self._disconnected = threading.Event()
        self._disconnect_error = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="RemoteMic")

    def _open(self):
        from realtime_subtitle.local_inference.remote_client import RemoteSubtitleStreamClient

        # stop() flushes old rows. Forward them only while draining for VRChat mute.
        def active():
            return (self._stream is stream and not self._paused
                    and not self._stop.is_set() and not self._changed.is_set())

        def allow_final():
            return active() or (self._draining_stream is stream and not self._stop.is_set())

        def disconnected(error):
            # RemoteSubtitleStreamClient already reported the error via on_error;
            # align with Listen (local_session.py) by stopping cleanly instead of
            # looping every 2s and repeating error toasts.
            self._disconnect_error = error
            self._disconnected.set()
            self._stop.set()
            self._changed.set()

        stream = RemoteSubtitleStreamClient(
            self._url, init_config=dict(self._config), timeout=self._timeout,
            on_frame=lambda frame: active() and self._on_frame(frame),
            on_final=lambda row: allow_final() and self._on_final(row),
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

    def update_config(self, updates):
        if not isinstance(updates, dict) or not updates:
            return
        self._config.update(updates)
        stream = self._stream
        if stream is not None:
            stream.update_config(dict(updates))

    def set_corpus_text(self, text):
        self.update_config({"corpus_text": text or ""})

    def pause(self, *, finalize: bool = False):
        self._paused = True
        self._drain_requested = bool(finalize)
        self._changed.set()

    def resume(self):
        if self._paused:
            self._paused = False
            self._drain_requested = False
            self._changed.set()

    def stop(self):
        self._stop.set()
        self._drain_requested = False
        self._changed.set()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)

    def _run(self):
        while True:
            self._changed.wait()
            self._changed.clear()
            stream, self._stream = self._stream, None
            should_drain = bool(stream and self._paused and self._drain_requested and not self._stop.is_set())
            self._drain_requested = False
            if stream:
                if should_drain:
                    self._draining_stream = stream
                try:
                    stream.stop()
                finally:
                    if self._draining_stream is stream:
                        self._draining_stream = None
                if should_drain and callable(self._on_drain_done):
                    try:
                        self._on_drain_done()
                    except Exception:
                        pass
            if self._disconnected.is_set():
                err = self._disconnect_error
                self._disconnected.clear()
                if callable(self._on_disconnect):
                    self._on_disconnect(err)
                return
            if self._stop.is_set():
                return
            if not self._paused and not self._changed.is_set():
                try:
                    self._open()
                except Exception as exc:
                    # Match Listen: report once and stop instead of retrying forever.
                    self._on_error(exc)
                    if callable(self._on_disconnect):
                        self._on_disconnect(exc)
                    return
