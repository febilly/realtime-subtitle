from types import SimpleNamespace
import time

import numpy as np
import pytest

import realtime_subtitle.audio.audio_capture as audio_capture
import realtime_subtitle.audio.pyaudio_capture as pyaudio_capture


class _FakeStream:
    def __init__(self, *, callback, channels, rate, fmt, device_index, active=True):
        self.callback = callback
        self.channels = channels
        self.rate = rate
        self.fmt = fmt
        self.device_index = device_index
        self._active = active
        self.started = False
        self.stopped = False
        self.closed = False

    def start_stream(self):
        self.started = True

    def stop_stream(self):
        self.stopped = True
        self._active = False

    def close(self):
        self.closed = True

    def is_active(self):
        return self._active

    def push_audio(self, raw: bytes, frames: int = 0):
        return self.callback(raw, frames, None, 0)


class _FakePyAudioModule:
    paWASAPI = 13
    paDirectSound = 1
    paMME = 2
    paFloat32 = 1
    paInt16 = 8
    paContinue = 0
    paComplete = 1

    def __init__(self, host_apis: dict[int, dict], devices: list[dict], *, open_handler=None):
        self.host_apis = host_apis
        self.devices = {int(d["index"]): dict(d) for d in devices}
        self.open_handler = open_handler
        self.instances = []
        self.open_calls = []

    def PyAudio(self):
        inst = _FakePyAudioInstance(self)
        self.instances.append(inst)
        return inst


class _FakePyAudioInstance:
    def __init__(self, mod: _FakePyAudioModule):
        self._mod = mod
        self.terminated = False
        self.streams = []

    def get_host_api_info_by_type(self, host_api_type):
        if host_api_type not in self._mod.host_apis:
            raise OSError(f"Host API {host_api_type} unavailable")
        return dict(self._mod.host_apis[host_api_type])

    def get_device_info_by_index(self, index):
        return dict(self._mod.devices[int(index)])

    def get_device_info_generator_by_host_api(self, *, host_api_index=None, host_api_type=None):
        if host_api_type is not None:
            host_api_index = self._mod.host_apis[host_api_type]["index"]
        for d in self._mod.devices.values():
            if int(d["hostApi"]) == int(host_api_index):
                yield dict(d)

    def open(self, **kwargs):
        self._mod.open_calls.append(dict(kwargs))
        if self._mod.open_handler is not None:
            res = self._mod.open_handler(kwargs)
            if isinstance(res, Exception):
                raise res
            if res is not None:
                self.streams.append(res)
                return res
        stream = _FakeStream(
            callback=kwargs["stream_callback"],
            channels=kwargs["channels"],
            rate=kwargs["rate"],
            fmt=kwargs["format"],
            device_index=kwargs["input_device_index"],
        )
        self.streams.append(stream)
        return stream

    def terminate(self):
        self.terminated = True


def _sample_wasapi_fixture(*, open_handler=None) -> _FakePyAudioModule:
    host_apis = {
        _FakePyAudioModule.paWASAPI: {
            "index": 2,
            "type": _FakePyAudioModule.paWASAPI,
            "name": "Windows WASAPI",
            "defaultInputDevice": 10,
            "defaultOutputDevice": 2,
        },
        _FakePyAudioModule.paDirectSound: {
            "index": 1,
            "type": _FakePyAudioModule.paDirectSound,
            "name": "Windows DirectSound",
            "defaultInputDevice": 20,
            "defaultOutputDevice": -1,
        },
        _FakePyAudioModule.paMME: {
            "index": 0,
            "type": _FakePyAudioModule.paMME,
            "name": "MME",
            "defaultInputDevice": 30,
            "defaultOutputDevice": -1,
        },
    }
    devices = [
        {
            "index": 1,
            "name": "头戴式耳机 (2- HECATE G2 Pro)",
            "hostApi": 2,
            "maxInputChannels": 0,
            "maxOutputChannels": 2,
            "defaultSampleRate": 48000.0,
            "isLoopbackDevice": False,
        },
        {
            "index": 2,
            "name": "耳机 (2- HECATE G2 Pro)",
            "hostApi": 2,
            "maxInputChannels": 0,
            "maxOutputChannels": 6,
            "defaultSampleRate": 48000.0,
            "isLoopbackDevice": False,
        },
        {
            "index": 3,
            "name": "头戴式耳机 (2- HECATE G2 Pro) [Loopback]",
            "hostApi": 2,
            "maxInputChannels": 2,
            "maxOutputChannels": 0,
            "defaultSampleRate": 48000.0,
            "isLoopbackDevice": True,
        },
        {
            "index": 4,
            "name": "耳机 (2- HECATE G2 Pro) [Loopback]",
            "hostApi": 2,
            "maxInputChannels": 6,
            "maxOutputChannels": 0,
            "defaultSampleRate": 48000.0,
            "isLoopbackDevice": True,
        },
        {
            "index": 10,
            "name": "Bluetooth Hands-Free AG Audio Mic Very Long Device Name",
            "hostApi": 2,
            "maxInputChannels": 1,
            "maxOutputChannels": 0,
            "defaultSampleRate": 16000.0,
            "isLoopbackDevice": False,
        },
        {
            "index": 20,
            "name": "Other DirectSound Mic",
            "hostApi": 1,
            "maxInputChannels": 1,
            "maxOutputChannels": 0,
            "defaultSampleRate": 44100.0,
            "isLoopbackDevice": False,
        },
        {
            "index": 30,
            "name": "Bluetooth Hands-Free AG Audio M",  # 31-char MME truncation
            "hostApi": 0,
            "maxInputChannels": 1,
            "maxOutputChannels": 0,
            "defaultSampleRate": 16000.0,
            "isLoopbackDevice": False,
        },
    ]
    return _FakePyAudioModule(host_apis, devices, open_handler=open_handler)


# ------------------------------------------------------- StreamingResampler --


def test_resampler_passthrough_same_rate():
    r = pyaudio_capture.StreamingResampler(16000, 16000)
    data = np.linspace(-0.5, 0.5, 320, dtype=np.float32)
    out = r.process(data)
    np.testing.assert_allclose(out, data)


def test_resampler_48k_to_16k_streaming_preserves_sine_and_length():
    r = pyaudio_capture.StreamingResampler(48000, 16000)
    t = np.arange(48000, dtype=np.float64) / 48000.0
    sig = np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)

    chunks = []
    pos = 0
    for step in (1, 7, 13, 320, 960, 1024, 513):
        while pos < sig.size:
            end = min(sig.size, pos + step)
            chunks.append(r.process(sig[pos:end]))
            pos = end
            break
    while pos < sig.size:
        end = min(sig.size, pos + 479)
        chunks.append(r.process(sig[pos:end]))
        pos = end

    out = np.concatenate(chunks)
    assert abs(out.size - 16000) <= 1

    # Measure dominant frequency in steady-state middle via FFT
    mid = out[4000:12000]
    freqs = np.fft.rfftfreq(mid.size, d=1.0 / 16000.0)
    peak_freq = freqs[int(np.argmax(np.abs(np.fft.rfft(mid))))]
    assert abs(peak_freq - 440.0) <= 4.0


def test_resampler_44100_to_16000_exact_rate_and_no_drift():
    r = pyaudio_capture.StreamingResampler(44100, 16000)
    t = np.arange(44100, dtype=np.float64) / 44100.0
    sig = np.sin(2.0 * np.pi * 1000.0 * t).astype(np.float32)

    parts = [r.process(sig[i : i + 441]) for i in range(0, sig.size, 441)]
    out = np.concatenate(parts)
    assert out.size == 16000

    mid = out[4000:12000]
    freqs = np.fft.rfftfreq(mid.size, d=1.0 / 16000.0)
    peak_freq = freqs[int(np.argmax(np.abs(np.fft.rfft(mid))))]
    assert abs(peak_freq - 1000.0) <= 4.0


def test_resampler_attenuates_above_nyquist_aliasing():
    r = pyaudio_capture.StreamingResampler(48000, 16000)
    t = np.arange(24000, dtype=np.float64) / 48000.0
    # 12 kHz tone is above the 8 kHz Nyquist limit of 16 kHz output
    high_tone = np.sin(2.0 * np.pi * 12000.0 * t).astype(np.float32)
    out = r.process(high_tone)
    rms = float(np.sqrt(np.mean(out[200:] ** 2)))
    assert rms < 0.02  # >34 dB attenuation


def test_resampler_upsamples_8k_to_16k():
    r = pyaudio_capture.StreamingResampler(8000, 16000)
    t = np.arange(8000, dtype=np.float64) / 8000.0
    sig = np.sin(2.0 * np.pi * 500.0 * t).astype(np.float32)
    parts = [r.process(sig[i : i + 160]) for i in range(0, sig.size, 160)]
    out = np.concatenate(parts)
    assert abs(out.size - 16000) <= 2

    mid = out[2000:10000]
    freqs = np.fft.rfftfreq(mid.size, d=1.0 / 16000.0)
    peak_freq = freqs[int(np.argmax(np.abs(np.fft.rfft(mid))))]
    assert abs(peak_freq - 500.0) <= 4.0


# -------------------------------------------- PyAudioRecorder & matching --


def test_loopback_matches_exact_name_not_overlapping_substring(monkeypatch):
    fake_pa = _sample_wasapi_fixture()
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")

    recorder = pyaudio_capture.PyAudioRecorder(
        is_loopback=True,
        target_name="耳机 (2- HECATE G2 Pro)",
        is_default=False,
        sample_rate=16000,
    )
    with recorder:
        assert fake_pa.open_calls[0]["input_device_index"] == 4
        assert fake_pa.open_calls[0]["channels"] == 6
        assert fake_pa.open_calls[0]["rate"] == 48000
        assert fake_pa.open_calls[0]["format"] == fake_pa.paFloat32
    assert fake_pa.instances[0].terminated


def test_recorder_falls_back_to_int16_when_float32_rejected(monkeypatch):
    def handler(kwargs):
        if kwargs["format"] == _FakePyAudioModule.paFloat32:
            raise OSError("Float32 unsupported on Bluetooth HFP")
        return None

    fake_pa = _sample_wasapi_fixture(open_handler=handler)
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")

    recorder = pyaudio_capture.PyAudioRecorder(
        is_loopback=False,
        target_name="Bluetooth Hands-Free AG Audio Mic Very Long Device Name",
        is_default=True,
        sample_rate=16000,
    )
    with recorder:
        assert fake_pa.open_calls[0]["format"] == fake_pa.paFloat32
        assert fake_pa.open_calls[1]["format"] == fake_pa.paInt16
        assert fake_pa.open_calls[1]["input_device_index"] == 10
        assert fake_pa.open_calls[1]["rate"] == 16000

        stream = fake_pa.instances[0].streams[0]
        raw_int16 = np.full(320, 16384, dtype=np.int16).tobytes()
        stream.push_audio(raw_int16, 320)
        out = recorder.record(320)
        assert out.shape == (320,)
        np.testing.assert_allclose(out, 0.5, atol=1e-4)


def test_recorder_downmixes_multichannel_and_resamples(monkeypatch):
    fake_pa = _sample_wasapi_fixture()
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")

    recorder = pyaudio_capture.PyAudioRecorder(
        is_loopback=True,
        target_name="耳机 (2- HECATE G2 Pro)",
        is_default=True,
        sample_rate=16000,
    )
    with recorder:
        stream = fake_pa.instances[0].streams[0]
        # 6 channels @ 48 kHz -> 960 native frames = 320 frames @ 16 kHz.
        # Put 0.6 on channel 1 only (average across 6 channels = 0.1).
        buf = np.zeros((960, 6), dtype=np.float32)
        buf[:, 1] = 0.6
        stream.push_audio(buf.tobytes(), 960)
        out = recorder.record(320)
        assert out.shape == (320,)
        # Steady-state samples after filter warm-up settle at 0.1
        np.testing.assert_allclose(out[40:], 0.1, atol=1e-3)


def test_microphone_falls_back_to_mme_when_wasapi_fails(monkeypatch):
    def handler(kwargs):
        if kwargs["input_device_index"] == 10:
            raise OSError("Broken WASAPI driver")
        return None

    fake_pa = _sample_wasapi_fixture(open_handler=handler)
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")

    recorder = pyaudio_capture.PyAudioRecorder(
        is_loopback=False,
        target_name="Bluetooth Hands-Free AG Audio Mic Very Long Device Name",
        is_default=False,
        sample_rate=16000,
    )
    with recorder:
        # Should fall back to index 30 (MME 31-char truncated match), not index 20
        assert fake_pa.instances[0].streams[0].device_index == 30


def test_silent_loopback_returns_paced_silence_and_honors_stop(monkeypatch):
    fake_pa = _sample_wasapi_fixture()
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")

    stop_flag = False
    recorder = pyaudio_capture.PyAudioRecorder(
        is_loopback=True,
        target_name="耳机 (2- HECATE G2 Pro)",
        sample_rate=16000,
        stop=lambda: stop_flag,
    )
    with recorder:
        t0 = time.monotonic()
        out = recorder.record(320)  # 20ms of silence
        elapsed = time.monotonic() - t0
        assert out.shape == (320,)
        assert np.all(out == 0.0)
        assert elapsed >= 0.015

        # Setting stop makes record return immediately
        stop_flag = True
        t1 = time.monotonic()
        out2 = recorder.record(3200)
        assert time.monotonic() - t1 < 0.05
        assert out2.shape == (3200,)


def test_inactive_stream_raises_oserror_for_recovery(monkeypatch):
    fake_pa = _sample_wasapi_fixture()
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")

    recorder = pyaudio_capture.PyAudioRecorder(
        is_loopback=False,
        target_name="Bluetooth Hands-Free AG Audio Mic Very Long Device Name",
        sample_rate=16000,
    )
    with recorder:
        stream = fake_pa.instances[0].streams[0]
        stream._active = False
        with pytest.raises(OSError, match="no longer active"):
            recorder.record(320)


def test_failed_open_always_terminates_pyaudio(monkeypatch):
    fake_pa = _sample_wasapi_fixture(open_handler=lambda kwargs: OSError("boom"))
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")

    recorder = pyaudio_capture.PyAudioRecorder(
        is_loopback=True,
        target_name="耳机 (2- HECATE G2 Pro)",
        sample_rate=16000,
    )
    with pytest.raises(OSError, match="Failed to open"):
        with recorder:
            pass
    assert len(fake_pa.instances) == 1
    assert fake_pa.instances[0].terminated


# ----------------------------------------- AudioStreamer integration tests --


def test_audio_streamer_uses_pyaudio_on_windows_with_soundcard_enumeration(monkeypatch):
    fake_pa = _sample_wasapi_fixture()
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")
    monkeypatch.setattr(audio_capture.sys, "platform", "win32")

    fake_sc = SimpleNamespace(
        default_speaker=lambda: SimpleNamespace(id="guid-2", name="耳机 (2- HECATE G2 Pro)"),
        default_microphone=lambda: SimpleNamespace(
            id="guid-10", name="Bluetooth Hands-Free AG Audio Mic Very Long Device Name"
        ),
        all_speakers=lambda: [
            SimpleNamespace(id="guid-1", name="头戴式耳机 (2- HECATE G2 Pro)"),
            SimpleNamespace(id="guid-2", name="耳机 (2- HECATE G2 Pro)"),
        ],
        all_microphones=lambda include_loopback=False: [
            SimpleNamespace(id="guid-10", name="Bluetooth Hands-Free AG Audio Mic Very Long Device Name")
        ],
        get_speaker=lambda id: None,
        get_microphone=lambda id, include_loopback=False: None,
    )
    monkeypatch.setattr(audio_capture, "sc", fake_sc)

    streamer = audio_capture.AudioStreamer(SimpleNamespace(send=lambda _: None))
    sys_rec = streamer._create_recorder("system")
    mic_rec = streamer._create_recorder("microphone")

    assert isinstance(sys_rec, pyaudio_capture.PyAudioRecorder)
    assert sys_rec.is_loopback is True
    assert sys_rec.target_name == "耳机 (2- HECATE G2 Pro)"

    assert isinstance(mic_rec, pyaudio_capture.PyAudioRecorder)
    assert mic_rec.is_loopback is False
    assert mic_rec.target_name == "Bluetooth Hands-Free AG Audio Mic Very Long Device Name"


def test_windows_pure_pyaudio_fallback_when_soundcard_missing(monkeypatch):
    fake_pa = _sample_wasapi_fixture()
    monkeypatch.setattr(pyaudio_capture, "pyaudio", fake_pa)
    monkeypatch.setattr(pyaudio_capture.sys, "platform", "win32")
    monkeypatch.setattr(audio_capture.sys, "platform", "win32")
    monkeypatch.setattr(audio_capture, "sc", None)

    mics = audio_capture.list_microphone_devices()
    outputs = audio_capture.list_output_devices()

    assert mics["available"] is True
    assert mics["default"]["name"] == "Bluetooth Hands-Free AG Audio Mic Very Long Device Name"
    assert len(mics["devices"]) == 1

    assert outputs["available"] is True
    assert outputs["default"]["name"] == "耳机 (2- HECATE G2 Pro)"
    assert {d["name"] for d in outputs["devices"]} == {
        "头戴式耳机 (2- HECATE G2 Pro)",
        "耳机 (2- HECATE G2 Pro)",
    }

    streamer = audio_capture.AudioStreamer(
        SimpleNamespace(send=lambda _: None),
        output_device_id="wasapi:out:missing-device",
    )
    rec = streamer._create_recorder("system")
    assert isinstance(rec, pyaudio_capture.PyAudioRecorder)
    assert rec.target_name == "耳机 (2- HECATE G2 Pro)"
    assert streamer.get_output_device_id() == ""
