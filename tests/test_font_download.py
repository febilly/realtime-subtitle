import time
from urllib.error import URLError

from realtime_subtitle.core import font_download


class _Headers:
    def __init__(self, content_type="font/ttc", content_range=None, content_length=None):
        self._content_type = content_type
        self._content_range = content_range
        self._content_length = content_length

    def get_content_type(self):
        return self._content_type

    def get(self, name, default=None):
        if name == "Content-Range":
            return self._content_range if self._content_range is not None else default
        if name == "Content-Length":
            return str(self._content_length) if self._content_length is not None else default
        return default


class _FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self._body = body
        self.status = status
        self.headers = headers or _Headers()
        self._offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def getcode(self):
        return self.status

    def read(self, size=-1):
        if size is None or size < 0:
            chunk = self._body[self._offset:]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk


def _font_bytes():
    return font_download.FONT_MAGIC + b"\0" * (font_download.FONT_MIN_BYTES - 4)


def _reset_state():
    font_download._cancel_event.clear()
    font_download._state.update(
        active=False,
        stage="idle",
        done=0,
        total=None,
        source="",
        error=None,
        retrying=False,
    )


def test_existing_font_reports_already(tmp_path):
    _reset_state()
    target = tmp_path / "NotoSansCJK-Regular.ttc"
    target.write_bytes(b"existing")
    assert font_download.start_download(str(target)) == "already"
    progress = font_download.get_progress()
    assert progress["active"] is False
    assert progress["stage"] == "done"


def test_downloads_and_resumes_from_partial_file(tmp_path, monkeypatch):
    _reset_state()
    body = _font_bytes() + b"tail"
    part = tmp_path / "font.ttc.part"
    target = tmp_path / "font.ttc"
    part.write_bytes(body[:1000])
    requests = []

    def fake_urlopen(request, timeout=None):
        requests.append(request)
        return _FakeResponse(
            body[1000:],
            status=206,
            headers=_Headers(
                content_range=f"bytes 1000-{len(body) - 1}/{len(body)}",
                content_length=len(body) - 1000,
            ),
        )

    monkeypatch.setattr(font_download, "urlopen", fake_urlopen)
    size = font_download._download_from_source("https://mirror.example/font.ttc", str(part), str(target))

    assert size == len(body)
    assert target.read_bytes() == body
    assert not part.exists()
    assert requests[0].get_header("Range") == "bytes=1000-"


def test_falls_back_to_next_source_after_failure(tmp_path, monkeypatch):
    _reset_state()
    target = tmp_path / "font.ttc"
    font_download._state["active"] = True
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        if "bad.example" in request.full_url:
            raise URLError("blocked")
        return _FakeResponse(_font_bytes(), headers=_Headers(content_length=font_download.FONT_MIN_BYTES))

    monkeypatch.setattr(font_download, "_ordered_sources", lambda: ["https://bad.example/font.ttc", "https://good.example/font.ttc"])
    monkeypatch.setattr(font_download, "urlopen", fake_urlopen)

    font_download._run_download(str(target))

    assert target.exists()
    assert calls == ["https://bad.example/font.ttc", "https://good.example/font.ttc"]
    progress = font_download.get_progress()
    assert progress["active"] is False
    assert progress["stage"] == "done"
    assert progress["source"] == "https://good.example/font.ttc"


def test_probe_prefers_fastest_reachable_source(monkeypatch):
    def fake_probe(url, timeout=None):
        if url == "https://fast.example/font.ttc":
            return True
        time.sleep(0.2)
        return True

    monkeypatch.setattr(font_download, "FONT_SOURCES", ("https://slow.example/font.ttc", "https://fast.example/font.ttc"))
    monkeypatch.setattr(font_download, "_probe_source", fake_probe)

    ordered = font_download._ordered_sources()
    assert ordered[0] == "https://fast.example/font.ttc"
