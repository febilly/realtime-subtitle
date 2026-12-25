import sys
from types import SimpleNamespace

import pytest

import realtime_subtitle.audio.audio_preferences as prefs
from realtime_subtitle.audio import window_audio


@pytest.fixture(autouse=True)
def reset_window_audio_support_cache():
    window_audio._reset_support_cache()
    yield
    window_audio._reset_support_cache()


def _mock_windows_build(monkeypatch, build: int):
    monkeypatch.setattr(window_audio.sys, "platform", "win32")
    monkeypatch.setattr(
        window_audio.sys,
        "getwindowsversion",
        lambda: SimpleNamespace(build=build),
        raising=False,
    )


def test_windows_builds_before_19041_are_rejected_without_probing(monkeypatch):
    _mock_windows_build(monkeypatch, 18363)
    called = []
    monkeypatch.setattr(
        window_audio,
        "_probe_windows_process_loopback",
        lambda: called.append(True) or (True, True),
    )

    assert window_audio.supported() is False
    assert called == []


@pytest.mark.parametrize("build", [19041, 19045, 22621])
def test_windows_10_2004_plus_and_win11_succeed_when_probe_passes_and_caches(monkeypatch, build):
    _mock_windows_build(monkeypatch, build)
    calls = []
    monkeypatch.setattr(
        window_audio,
        "_probe_windows_process_loopback",
        lambda: calls.append(build) or (True, True),
    )

    assert window_audio.supported() is True
    assert window_audio.supported() is True
    assert calls == [build]


def test_unpatched_windows_10_caches_unsupported_when_probe_fails(monkeypatch):
    _mock_windows_build(monkeypatch, 19041)
    calls = []
    monkeypatch.setattr(
        window_audio,
        "_probe_windows_process_loopback",
        lambda: calls.append(True) or (False, True),
    )

    assert window_audio.supported() is False
    assert window_audio.supported() is False
    assert len(calls) == 1


def test_transient_audio_service_error_is_not_cached(monkeypatch):
    _mock_windows_build(monkeypatch, 19045)
    results = iter([(False, False), (True, True)])
    calls = []

    def fake_probe():
        calls.append(True)
        return next(results)

    monkeypatch.setattr(window_audio, "_probe_windows_process_loopback", fake_probe)

    assert window_audio.supported() is False
    assert window_audio.supported() is True
    assert window_audio.supported() is True
    assert len(calls) == 2


def test_probe_marks_service_not_running_as_non_cacheable(monkeypatch):
    def fake_open(*args, **kwargs):
        window_audio._check(-2004287459)  # 0x8889001D AUDCLNT_E_SERVICE_NOT_RUNNING

    monkeypatch.setattr(window_audio, "_open_windows_loopback", fake_open)
    if sys.platform != "win32":
        fake_ole = SimpleNamespace(
            CoInitializeEx=SimpleNamespace(argtypes=None, __call__=lambda *a: 0),
            CoUninitialize=lambda: None,
        )
        monkeypatch.setattr(window_audio.C, "WinDLL", lambda *a, **k: fake_ole, raising=False)

    assert window_audio._probe_windows_process_loopback() == (False, False)


def test_audio_preferences_reports_updated_windows_10_requirement(monkeypatch):
    monkeypatch.setattr(window_audio, "supported", lambda: False)
    with pytest.raises(ValueError, match="Windows 10 2004.*19041"):
        prefs.normalize(prefs.defaults() | {"desktop_mode": "window", "window": {"pid": 42}})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows WASAPI live probe")
def test_windows_live_probe_executes_cleanly_without_leaking_activations():
    before = len(window_audio._activations)
    ok, cacheable = window_audio._probe_windows_process_loopback()
    assert isinstance(ok, bool)
    assert isinstance(cacheable, bool)
    if sys.getwindowsversion().build >= 20348 and ok:
        assert cacheable is True
    assert len(window_audio._activations) == before
