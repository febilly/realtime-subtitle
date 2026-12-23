"""Unit tests for the zero-Drive Colab GPU launcher (Protocol v2 / Opus)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
RS_DIR = ROOT / "remote_inference_service"


def _load_colab_launcher():
    spec = importlib.util.spec_from_file_location("remote_inference_service_colab_launcher", RS_DIR / "colab_launcher.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["remote_inference_service_colab_launcher"] = mod
    spec.loader.exec_module(mod)
    return mod


colab_launcher = _load_colab_launcher()


def test_build_runtime_bundle_is_deterministic_and_contains_required_v2_files(tmp_path):
    tar1 = tmp_path / "bundle1.tar.gz"
    tar2 = tmp_path / "bundle2.tar.gz"
    sha1 = colab_launcher.build_runtime_bundle(ROOT, tar1)
    sha2 = colab_launcher.build_runtime_bundle(ROOT, tar2)
    assert sha1 == sha2
    assert len(sha1) == 64
    # Bundle should stay lightweight (~2-4 MiB, mostly FireRed VAD ONNX).
    assert tar1.stat().st_size < 10 * 1024 * 1024

    with tarfile.open(tar1, "r:gz") as tf:
        names = set(tf.getnames())
        assert "server.py" in names
        assert "stream_session.py" in names
        assert "colab_start.sh" in names
        assert "runtime/realtime_subtitle/audio/opus_native.py" in names
        assert "runtime/realtime_subtitle/local_inference/models/firered_vad/Stream-VAD/fireredvad_stream_vad_with_cache.onnx" in names
        sh_data = tf.extractfile("colab_start.sh").read()
        assert b"\r\n" not in sh_data
        assert b'QWEN_WORKERS="${QWEN_WORKERS:-4}"' in sh_data
        assert b'--qwen-workers "${QWEN_WORKERS}"' in sh_data
        assert b'export REMOTE_QWEN_BATCH_WAIT_MS="${REMOTE_QWEN_BATCH_WAIT_MS:-${YAKUTAN_QWEN_BATCH_WAIT_MS:-0}}"' in sh_data
        assert b"LOCAL_INCREMENTAL_TRIGGER_SILENCE_MS" not in sh_data
        assert b"LOCAL_VAD_SILENCE_DURATION" not in sh_data


def test_runtime_bundle_imports_server_and_stream_modules_in_isolation(tmp_path):
    tar_path = tmp_path / "bundle.tar.gz"
    colab_launcher.build_runtime_bundle(ROOT, tar_path)
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    with tarfile.open(tar_path, "r:gz") as tf:
        if hasattr(tarfile, "data_filter"):
            tf.extractall(unpacked, filter="data")
        else:
            tf.extractall(unpacked)

    check = (
        "import os, sys\n"
        f"repo = os.path.normcase(os.path.abspath({str(ROOT)!r}))\n"
        f"rs_dir = os.path.normcase(os.path.abspath({str(RS_DIR)!r}))\n"
        f"os.chdir({str(unpacked)!r})\n"
        f"sys.path = [{str(unpacked / 'runtime')!r}, {str(unpacked)!r}] + [\n"
        "    p for p in sys.path\n"
        "    if p and os.path.normcase(os.path.abspath(p)) not in (repo, rs_dir)\n"
        "]\n"
        "from realtime_subtitle.local_inference.model_manager import (\n"
        "    LOCAL_RUNTIME_REPO, QWEN3_ASR_DIR_NAME, QWEN3_ASR_VARIANTS, TRANSLATION_MODEL_SPECS,\n"
        ")\n"
        "import protocol, stream_session, server\n"
        "from realtime_subtitle.audio.opus_audio import RawOpusDecoder\n"
        "from realtime_subtitle.local_inference.recognizer import LocalQwenRecognizer\n"
        "from realtime_subtitle.local_inference.subtitle_pipeline import LocalSubtitlePipeline\n"
        "from realtime_subtitle.shared.hymt_languages import normalize_hymt_language\n"
    )
    result = subprocess.run([sys.executable, "-c", check], capture_output=True, text=True)
    assert result.returncode == 0, f"Isolated bundle import failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def test_colab_forwards_asr_overrides(monkeypatch):
    overrides = {
        "QWEN_WORKERS": "2",
        "REMOTE_QWEN_BATCH_WAIT_MS": "25",
        "LOCAL_INCREMENTAL_TRIGGER_SILENCE_MS": "10",
    }
    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    with patch.object(subprocess, "Popen") as popen:
        proc = popen.return_value
        proc.stdout = ["__RS_COLAB_EXIT__=0\n"]
        proc.wait.return_value = 0
        colab_launcher._start_remote_services("colab", "test", colab_launcher.parse_args(["start"]))
        code = proc.stdin.write.call_args.args[0]
    for key, value in overrides.items():
        assert f"{key!r}: {value!r}" in code


def test_normalize_gpu_rejects_unknown_values():
    assert colab_launcher.normalize_gpu("t4") == "T4"
    assert colab_launcher.normalize_gpu("L4") == "L4"
    with pytest.raises(ValueError):
        colab_launcher.normalize_gpu("RTX4090")


def test_default_translation_model_is_hymt3_1_8b():
    args = colab_launcher.parse_args(["start"])
    assert args.gpu == "T4"
    assert args.translation_model == "hymt3-1.8b"
    assert args.tunnel == "cloudflared"
    assert args.warmup is True
    assert args.local_port == 18775
    assert args.remote_port == 18775
    assert args.keep_vm is False

    args_disabled = colab_launcher.parse_args(["start", "--no-warmup", "--tunnel", "ssh"])
    assert args_disabled.warmup is False
    assert args_disabled.tunnel == "ssh"


def test_build_ssh_forward_command_formats_proxy_command_and_ports():
    cmd = colab_launcher.build_ssh_forward_command(
        ssh_bin="ssh",
        colab_bin=r"C:\Users\me\.local\bin\colab.EXE",
        session="realtime-subtitle",
        local_port=18775,
        remote_port=18775,
        identity_priv=r"C:\Users\me\.ssh\id_ed25519",
        identity_pub=r"C:\Users\me\.ssh\id_ed25519.pub",
        is_windows=True,
    )
    assert "UserKnownHostsFile=NUL" in cmd
    assert "-L" in cmd and "127.0.0.1:18775:127.0.0.1:18775" in cmd
    assert "root@colab" == cmd[-1]
    proxy_arg = next(item for item in cmd if item.startswith("ProxyCommand="))
    assert "colab.EXE ssh --proxy-mode -s realtime-subtitle" in proxy_arg
    assert "-i C:/Users/me/.ssh/id_ed25519.pub" in proxy_arg


def test_session_exists_checks_not_found_even_when_exit_code_is_zero():
    with patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(["colab", "status"], 0, stdout="[colab] Session 'x' not found.\n", stderr=""),
    ):
        assert colab_launcher._session_exists("colab", "x") is False

    with patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(["colab", "status"], 0, stdout="[x] gpu-t4 | Status: IDLE\n", stderr=""),
    ):
        assert colab_launcher._session_exists("colab", "x") is True


def test_sync_runtime_bundle_skips_upload_when_remote_sha_matches(tmp_path):
    expected_sha = colab_launcher.build_runtime_bundle(ROOT, tmp_path / "ref.tar.gz")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), kwargs.get("input")))
        return subprocess.CompletedProcess(cmd, 0, stdout=expected_sha + "\n", stderr="")

    with patch.object(subprocess, "run", side_effect=fake_run):
        actual = colab_launcher._sync_runtime_bundle("colab", "sess", ROOT)

    assert actual == expected_sha
    # Only the remote sha check ran; no upload or unpack exec call.
    assert len(calls) == 1
    assert calls[0][0][:3] == ["colab", "exec", "-s"]


def test_sync_runtime_bundle_uploads_and_unpacks_when_remote_missing():
    calls = []

    def fake_subproc(cmd, **kwargs):
        calls.append((list(cmd), kwargs.get("input")))
        return subprocess.CompletedProcess(cmd, 0, stdout="\n", stderr="")

    def fake_checked(cmd, *, input_text=None, capture=False):
        calls.append((list(cmd), input_text))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch.object(subprocess, "run", side_effect=fake_subproc), patch.object(
        colab_launcher, "_run_checked", side_effect=fake_checked
    ):
        sha = colab_launcher._sync_runtime_bundle("colab", "sess", ROOT)

    assert len(sha) == 64
    assert [c[0][1] for c in calls] == ["exec", "upload", "exec"]
    assert "/content/rs_colab_bundle.tar.gz" in calls[1][0]
    assert sha in (calls[2][1] or "")


def test_create_session_retries_after_timeout():
    attempts = []

    def fake_run(cmd, **kwargs):
        attempts.append(list(cmd))
        if len(attempts) == 1:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 45.0))
        return subprocess.CompletedProcess(cmd, 0)

    with patch.object(subprocess, "run", side_effect=fake_run), patch.object(
        colab_launcher, "_session_exists", return_value=False
    ):
        colab_launcher._create_session("colab", "rs-test", "T4", timeout_seconds=5.0, max_attempts=2)

    assert len(attempts) == 2
    assert attempts[0] == ["colab", "new", "-s", "rs-test", "--gpu", "T4"]


class _FakeKeepaliveProc:
    def __init__(self, lines, *, raise_on_iter=None):
        import io
        self.stdin = io.StringIO()
        self._lines = list(lines)
        self._raise_on_iter = raise_on_iter
        self.terminated = False

    @property
    def stdout(self):
        for line in self._lines:
            yield line
        if self._raise_on_iter is not None:
            raise self._raise_on_iter

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.terminated = True


def test_keepalive_loop_renews_cycles_and_raises_when_remote_daemon_exits():
    procs = [
        _FakeKeepaliveProc(["__RS_KEEPALIVE__=ok\n", "__RS_CYCLE_OK__=1\n"]),
        _FakeKeepaliveProc(["__RS_KEEPALIVE__=ok\n", "__RS_DEAD__=cloudflared\n", "tunnel closed\n"]),
    ]
    with patch.object(subprocess, "Popen", side_effect=procs) as popen_mock:
        with pytest.raises(RuntimeError, match="cloudflared"):
            colab_launcher._run_keepalive_loop("colab", "rs-test", tick_seconds=1.0, ticks_per_cycle=2)
    assert popen_mock.call_count == 2


def test_keepalive_loop_raises_when_colab_session_reclaimed():
    proc = _FakeKeepaliveProc(["__RS_KEEPALIVE__=ok\n"])
    with patch.object(subprocess, "Popen", return_value=proc), patch.object(
        colab_launcher, "_session_exists", return_value=False
    ):
        with pytest.raises(RuntimeError, match="terminated by Google Colab"):
            colab_launcher._run_keepalive_loop("colab", "rs-test", tick_seconds=1.0, ticks_per_cycle=2)


def test_keepalive_loop_stops_cleanly_on_keyboard_interrupt():
    proc = _FakeKeepaliveProc(["__RS_KEEPALIVE__=ok\n"], raise_on_iter=KeyboardInterrupt())
    with patch.object(subprocess, "Popen", return_value=proc):
        colab_launcher._run_keepalive_loop("colab", "rs-test", tick_seconds=1.0, ticks_per_cycle=2)
    assert proc.terminated is True
