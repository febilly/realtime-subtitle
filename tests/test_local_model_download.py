import hashlib
import io
import shutil
import threading
import zipfile
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

import realtime_subtitle.core.config as config
from realtime_subtitle.local_inference import model_manager


class FakeResponse:
    def __init__(
        self,
        data: bytes,
        *,
        status=200,
        content_type="application/octet-stream",
        chunks=None,
        content_length=None,
        content_range=None,
        error_on_eof=None,
    ):
        self._stream = io.BytesIO(data)
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        if content_length is not False:
            self.headers["Content-Length"] = str(len(data) if content_length is None else content_length)
        if content_range is not None:
            self.headers["Content-Range"] = content_range
        self._chunks = list(chunks) if chunks is not None else None
        self._error_on_eof = error_on_eof

    def read(self, size):
        if self._chunks is not None:
            if self._chunks:
                return self._chunks.pop(0)
            if self._error_on_eof is not None:
                err = self._error_on_eof
                self._error_on_eof = None
                raise err
            return b""
        chunk = self._stream.read(size)
        if not chunk and self._error_on_eof is not None:
            err = self._error_on_eof
            self._error_on_eof = None
            raise err
        return chunk

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def models_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(model_manager, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(model_manager, "_ensure_llama_runtime", lambda progress=None: None)
    monkeypatch.delenv("REALTIME_SUBTITLE_HF_ENDPOINT", raising=False)
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    monkeypatch.setattr(model_manager, "_hf_endpoint_choice", None)
    monkeypatch.setattr(model_manager, "_DOWNLOAD_RETRY_BASE_DELAY_SEC", 0.0)
    # No real network in tests: each test sets the probe outcome it needs.
    monkeypatch.setattr(model_manager, "_probe_endpoint", lambda url, timeout, **kw: url.startswith("https://huggingface.co/"))
    return tmp_path


MIRROR_HYMT2_URL = (
    "https://hf-mirror.com/febilly/Hy-MT2-1.8B-StreamRevise-v4-GGUF/resolve/main/"
    "Hy-MT2-1.8B-StreamRevise-v4-Q4_K_M.gguf"
)


def _probe_results(monkeypatch, *, official, mirror):
    calls = []

    def fake_probe(url, timeout):
        calls.append((url, timeout))
        return mirror if url.startswith("https://hf-mirror.com/") else official

    monkeypatch.setattr(model_manager, "_probe_endpoint", fake_probe)
    return calls


def test_hymt2_uses_the_mirror_when_only_it_gets_through(models_dir, monkeypatch):
    # Mainland China: huggingface.co times out, hf-mirror resolves and the HF CDN serves.
    calls = _probe_results(monkeypatch, official=False, mirror=True)
    requested = []

    def fake_urlopen(request, timeout=None):
        requested.append(request.full_url)
        return FakeResponse(b"GGUF" + b"\0" * 100)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)
    progress = []

    model_manager.download_hymt2(lambda stage, done, total: progress.append((stage, done, total)))

    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    assert dest.read_bytes().startswith(b"GGUF")
    assert requested == [MIRROR_HYMT2_URL]
    assert sorted(timeout for _, timeout in calls) == [5.0, 5.0]
    assert progress[0] == ("source-probe", 0, None)
    assert progress[-1] == ("hymt2", 104, 104)


def test_official_hf_is_used_when_the_mirror_fails_and_neither_fails_fast(models_dir, monkeypatch):
    _probe_results(monkeypatch, official=False, mirror=False)
    # Neither answered: fail at once instead of waiting out a connect timeout,
    # and remember nothing, so the next download probes again.
    with pytest.raises(model_manager.HFUnreachable):
        model_manager._ordered_hf_endpoints("a/b", "c")
    assert model_manager._hf_endpoint_choice is None

    _probe_results(monkeypatch, official=True, mirror=False)
    assert model_manager._ordered_hf_endpoints("a/b", "c") == ["https://huggingface.co", "https://hf-mirror.com"]


def test_official_hf_goes_first_when_both_get_through(models_dir, monkeypatch):
    _probe_results(monkeypatch, official=True, mirror=True)
    assert model_manager._ordered_hf_endpoints("a/b", "c") == ["https://huggingface.co", "https://hf-mirror.com"]


def test_hymt2_falls_back_to_the_other_endpoint_when_a_download_fails(models_dir, monkeypatch):
    _probe_results(monkeypatch, official=True, mirror=False)
    requested = []

    def fake_urlopen(request, timeout=None):
        requested.append(request.full_url)
        if request.full_url.startswith("https://huggingface.co/"):
            raise OSError("connection reset")
        return FakeResponse(b"GGUF" + b"\0" * 100)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)

    model_manager.download_hymt2()

    assert requested[-1] == MIRROR_HYMT2_URL
    assert model_manager.get_hymt2_model_path() is not None


def test_the_probe_runs_once_per_run(models_dir, monkeypatch):
    calls = _probe_results(monkeypatch, official=False, mirror=True)
    first = model_manager._ordered_hf_endpoints("a/b", "c")
    second = model_manager._ordered_hf_endpoints("x/y", "z", lambda *a: pytest.fail("probed again"))

    assert first == second == ["https://hf-mirror.com", "https://huggingface.co"]
    assert len(calls) == 2


def test_a_hand_set_endpoint_goes_first_without_probing(models_dir, monkeypatch):
    monkeypatch.setattr(model_manager, "_probe_endpoint", lambda *a, **k: pytest.fail("probed"))
    monkeypatch.setenv("HF_ENDPOINT", "https://my-mirror.example/")

    assert model_manager._ordered_hf_endpoints("a/b", "c") == [
        "https://my-mirror.example", "https://huggingface.co", "https://hf-mirror.com",
    ]


def test_download_rejects_a_gateway_page_and_keeps_no_model(models_dir, monkeypatch):
    monkeypatch.setattr(
        model_manager, "urlopen",
        lambda request, timeout=None: FakeResponse(b"<html>login</html>", content_type="text/html"),
    )

    with pytest.raises(RuntimeError, match="HTML page"):
        model_manager.download_hymt2()
    assert model_manager.get_hymt2_model_path() is None


def test_download_resumes_a_partial_file_with_a_range_request(models_dir, monkeypatch):
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    dest.parent.mkdir(parents=True)
    dest.with_name(dest.name + ".part").write_bytes(b"GGUF1234")
    headers_seen = []

    def fake_urlopen(request, timeout=None):
        headers_seen.append(request.headers.get("Range"))
        return FakeResponse(b"5678", status=206)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)

    model_manager._stream_download("https://example.invalid/x.gguf", dest, "hymt2")

    assert headers_seen == ["bytes=8-"]
    assert dest.read_bytes() == b"GGUF12345678"


def test_complete_partial_file_is_accepted_on_416(models_dir, monkeypatch):
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    dest.parent.mkdir(parents=True)
    dest.with_name(dest.name + ".part").write_bytes(b"GGUF5678")
    headers = Message()
    headers["Content-Range"] = "bytes */8"

    def fake_urlopen(request, timeout=None):
        raise HTTPError(request.full_url, 416, "Range Not Satisfiable", headers, None)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)

    model_manager._stream_download("https://example.invalid/x.gguf", dest, "hymt2")

    assert dest.read_bytes() == b"GGUF5678"


def test_cancel_stops_the_download_and_keeps_the_partial_for_resume(models_dir, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    class SlowResponse(FakeResponse):
        def read(self, size):
            started.set()
            release.wait(5)
            return b"GGUF"

    monkeypatch.setattr(
        model_manager, "urlopen", lambda request, timeout=None: SlowResponse(b"GGUF" * 4),
    )
    monkeypatch.setattr(model_manager, "_ordered_hf_endpoints", lambda *a: ["https://huggingface.co"])
    errors = []

    def run():
        try:
            model_manager.run_download("hymt2")
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(5)
    assert model_manager.get_download_progress()["active"] is True
    with pytest.raises(model_manager.DownloadBusy):
        model_manager.run_download("qwen3-asr")
    assert model_manager.cancel_download() is True
    release.set()
    worker.join(5)

    assert len(errors) == 1 and isinstance(errors[0], model_manager.DownloadCancelled)
    state = model_manager.get_download_progress()
    assert state["active"] is False and state["cancelled"] is True
    part = models_dir / "hymt2" / (model_manager.HYMT2_MODEL_FILE + ".part")
    assert part.read_bytes() == b"GGUF"
    assert model_manager.get_hymt2_model_path() is None
    assert model_manager.cancel_download() is False


def test_existing_hymt2_skips_the_network_and_ignores_the_imatrix_file(models_dir, monkeypatch):
    model_dir = models_dir / "hymt2"
    model_dir.mkdir()
    (model_dir / "Hy-MT2.imatrix.gguf").write_bytes(b"GGUF")
    assert model_manager.get_hymt2_model_path() is None
    (model_dir / "custom.gguf").write_bytes(b"GGUF")
    monkeypatch.setattr(model_manager, "urlopen", lambda *a, **k: pytest.fail("network used"))

    model_manager.download_hymt2()

    assert model_manager.get_hymt2_model_path() == model_dir / "custom.gguf"


def test_qwen3_asr_downloads_pinned_files_and_verifies_sha256(models_dir, monkeypatch):
    requested = []
    body = b"GGUF" + b"\0" * 8

    def fake_urlopen(request, timeout=None):
        requested.append(request.full_url)
        return FakeResponse(body)

    variant = dict(model_manager.QWEN3_ASR_VARIANTS["1.7B"])
    digest = hashlib.sha256(body).hexdigest()
    variant["sha256"] = {variant["decoder"]: digest, variant["mmproj"]: digest}
    monkeypatch.setitem(model_manager.QWEN3_ASR_VARIANTS, "1.7B", variant)
    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)
    monkeypatch.setattr(model_manager, "_ordered_hf_endpoints", lambda *a: ["https://hf-mirror.com"])
    monkeypatch.setattr(config, "LOCAL_QWEN_ASR_MODEL", "1.7B")

    model_manager.download_qwen3_asr()

    model_dir = models_dir / model_manager.QWEN3_ASR_DIR_NAME
    base = f"https://hf-mirror.com/{variant['repo']}/resolve/{variant['revision']}/"
    assert requested == [base + variant["mmproj"], base + variant["decoder"]]
    assert model_manager.get_qwen3_asr_files() == (model_dir / variant["decoder"], model_dir / variant["mmproj"])


def test_qwen3_asr_rejects_a_file_with_the_wrong_sha256(models_dir, monkeypatch):
    monkeypatch.setattr(model_manager, "urlopen", lambda request, timeout=None: FakeResponse(b"GGUF tampered"))
    monkeypatch.setattr(model_manager, "_ordered_hf_endpoints", lambda *a: ["https://huggingface.co"])
    monkeypatch.setattr(config, "LOCAL_QWEN_ASR_MODEL", "1.7B")

    with pytest.raises(RuntimeError, match="sha256 mismatch"):
        model_manager.download_qwen3_asr()
    assert not list((models_dir / model_manager.QWEN3_ASR_DIR_NAME).glob("*.gguf"))


def test_runtime_comes_from_the_pinned_hf_repo(models_dir, monkeypatch):
    requested = []
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in ("llama.dll", "mtmd.dll", "libomp.dll", "llama-server.exe"):
            bundle.writestr(name, b"x")

    def fake_urlopen(request, timeout=None):
        requested.append(request.full_url)
        return FakeResponse(archive.getvalue())

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)
    monkeypatch.setattr(model_manager, "_ordered_hf_endpoints", lambda *a: ["https://hf-mirror.com"])
    monkeypatch.setattr(model_manager, "LLAMA_RUNTIME_ZIP_SHA256", hashlib.sha256(archive.getvalue()).hexdigest())
    monkeypatch.setattr(model_manager.sys, "platform", "win32")

    model_manager._download_llama_runtime(models_dir / "runtime")

    base = f"https://hf-mirror.com/{model_manager.LOCAL_RUNTIME_REPO}/resolve/{model_manager.LOCAL_RUNTIME_REVISION}/"
    assert requested == [base + model_manager.LLAMA_RUNTIME_ZIP]
    assert sorted(path.name for path in (models_dir / "runtime").iterdir()) == ["libomp.dll", "llama.dll", "mtmd.dll"]
    assert not (models_dir / model_manager.LLAMA_RUNTIME_ZIP).exists()


def test_firered_vad_ships_with_the_app():
    model_path = model_manager.firered_vad_onnx_path()
    cmvn_path = model_manager.firered_vad_cmvn_path()
    assert model_path.is_file() and cmvn_path.is_file()
    assert model_manager.is_firered_vad_cached()
    assert hashlib.sha256(model_path.read_bytes()).hexdigest() == (
        "b3c97836130dc34fc32d56fab551e88cf9454511de2b3c250a5e6578dee74b93"
    )
    assert hashlib.sha256(cmvn_path.read_bytes()).hexdigest() == (
        "c87f6f13edf0f0ec7535ddfc9cc3387d9268cb234b70182d566c5e2edf3ca473"
    )


def test_runtime_falls_back_to_github_when_hf_fails(models_dir, monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("llama.dll", b"x")
    requested = []

    def fake_urlopen(request, timeout=None):
        requested.append(request.full_url)
        if "github.com" not in request.full_url:
            raise OSError("blocked")
        return FakeResponse(archive.getvalue())

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)
    monkeypatch.setattr(model_manager, "_ordered_hf_endpoints", lambda *a: ["https://hf-mirror.com"])
    monkeypatch.setattr(model_manager.sys, "platform", "win32")

    model_manager._download_llama_runtime(models_dir / "runtime")

    assert "github.com/ggml-org/llama.cpp" in requested[-1]
    assert (models_dir / "runtime" / "llama.dll").is_file()


def _make_legacy_files(root):
    model_dir = root / "qwen3-asr"
    runtime_dir = root / "qwen_llama_vulkan_bin"
    model_dir.mkdir(parents=True)
    runtime_dir.mkdir()
    for name in model_manager.LEGACY_QWEN3_ASR_FILES:
        (model_dir / name).write_bytes(b"x" * 10)
    (runtime_dir / "llama.dll").write_bytes(b"x" * 5)
    (runtime_dir / "ggml-vulkan.dll").write_bytes(b"x" * 5)


def test_legacy_cleanup_removes_old_files_and_keeps_everything_else(models_dir):
    _make_legacy_files(models_dir)
    (models_dir / "llama-cpp-vulkan-b8391.zip").write_bytes(b"x" * 3)
    kept = [
        models_dir / "qwen3-asr" / "notes.txt",
        models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE,
        models_dir / model_manager.QWEN3_ASR_DIR_NAME / "Qwen3-ASR-1.7B.Q6_K.gguf",
        models_dir / model_manager.QWEN_LLAMA_VULKAN_BIN_DIR_NAME / "llama.dll",
        models_dir / f"llama-cpp-vulkan-{model_manager.LLAMA_CPP_TAG}.zip.part",
    ]
    for path in kept:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    status = model_manager.get_all_local_models_status()["legacy"]
    assert status["count"] == 6 and status["bytes"] == 43

    assert model_manager.remove_legacy_files() == {"removed_bytes": 43, "failed": []}

    assert all(path.is_file() for path in kept)
    assert not (models_dir / "qwen_llama_vulkan_bin").exists()
    assert (models_dir / "qwen3-asr").is_dir()  # still holds notes.txt
    assert model_manager.get_legacy_files_status()["count"] == 0


def test_legacy_cleanup_reports_a_file_that_is_in_use(models_dir, monkeypatch):
    _make_legacy_files(models_dir)
    original = Path.unlink

    def fake_unlink(path, *args, **kwargs):
        if path.name == "llama.dll":
            raise PermissionError("in use")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fake_unlink)

    result = model_manager.remove_legacy_files()

    assert result["failed"] == ["llama.dll"] and result["removed_bytes"] == 35
    assert (models_dir / "qwen_llama_vulkan_bin" / "llama.dll").is_file()


def test_status_reports_download_and_vram_estimates(models_dir):
    status = model_manager.get_all_local_models_status()
    assert status["translation"]["hymt2"]["estimated_bytes"] == 1_100_000_000
    assert status["translation"]["hymt2"]["estimated_vram_bytes"] == 1_300_000_000
    assert status["asr"]["qwen3-asr"]["estimated_vram_bytes"] == 2_100_000_000


def test_status_reports_free_space_on_the_download_drive(models_dir, monkeypatch):
    # MODELS_DIR does not exist before the first download: measure its drive.
    monkeypatch.setattr(model_manager, "MODELS_DIR", models_dir / "not" / "yet")
    seen = []

    def fake_usage(path):
        seen.append(Path(path))
        return shutil._ntuple_diskusage(100, 40, 60)

    monkeypatch.setattr(model_manager.shutil, "disk_usage", fake_usage)
    assert model_manager.get_all_local_models_status()["disk_free_bytes"] == 60
    assert seen == [models_dir.resolve()]


def test_linux_runtime_downloads_official_tarball(models_dir, monkeypatch):
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        for name in ("libllama.so", "libggml.so.0", "libggml-base.so", "libmtmd.so", "libggml-vulkan.so"):
            info = tarfile.TarInfo(name=f"llama-b11985/{name}")
            payload = b"\x7fELF"
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        sym = tarfile.TarInfo(name="llama-b11985/libggml.so")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "libggml.so.0"
        archive.addfile(sym)

    requested = []
    monkeypatch.setattr(model_manager, "urlopen", lambda req, timeout=None: (requested.append(req.full_url), FakeResponse(buf.getvalue()))[1])
    monkeypatch.setattr(model_manager.sys, "platform", "linux")
    monkeypatch.setattr(model_manager.platform, "machine", lambda: "x86_64")

    runtime_dir = models_dir / "runtime_linux"
    model_manager._download_llama_runtime(runtime_dir)

    tag = model_manager.LLAMA_CPP_TAG
    assert requested == [
        f"https://github.com/ggml-org/llama.cpp/releases/download/{tag}/llama-{tag}-bin-ubuntu-vulkan-x64.tar.gz"
    ]
    assert model_manager._runtime_ready(runtime_dir) is True
    assert (runtime_dir / "libggml.so").is_symlink()
    assert (runtime_dir / "libggml-vulkan.so").is_file()


def test_default_translation_model_is_hymt3_1_8b(models_dir, monkeypatch):
    monkeypatch.delenv("LOCAL_MT_MODEL", raising=False)
    monkeypatch.delenv("INDEX_TRANSLATE_GGUF", raising=False)
    monkeypatch.setattr(config, "LOCAL_TRANSLATION_MODEL", "")
    assert model_manager.DEFAULT_TRANSLATION_MODEL == "hymt3-1.8b"
    assert model_manager.get_selected_translation_model() == "hymt3-1.8b"
    status = model_manager.get_all_local_models_status()
    assert status["default_translation_model"] == "hymt3-1.8b"
    assert status["translation_selected"]["engine"] == "hymt3-1.8b"
    assert status["has_any_models"] is False
    assert status["has_movable_files"] is False


def test_common_translation_downloader_handles_configured_and_unconfigured_models(models_dir, monkeypatch):
    # Unconfigured built-in model raises ModelNotDownloadable cleanly.
    with pytest.raises(model_manager.ModelNotDownloadable):
        model_manager.run_download("hymt3-7b")

    # Hy-MT3 1.8B uses the common downloader with its built-in Hugging Face repo.
    body = b"GGUF" + b"\0" * 64
    requested = []
    monkeypatch.setattr(
        model_manager,
        "urlopen",
        lambda req, timeout=None: (requested.append(req.full_url), FakeResponse(body))[1],
    )
    monkeypatch.setattr(model_manager, "_ordered_hf_endpoints", lambda *a: ["https://huggingface.co"])

    assert model_manager.is_translation_model_downloadable("hymt3-1.8b") is True
    model_manager.run_download("hymt3-1.8b")

    expected = models_dir / "hymt3-1.8b" / model_manager.HYMT3_1_8B_MODEL_FILE
    assert expected.is_file()
    assert requested == [
        f"https://huggingface.co/{model_manager.HYMT3_1_8B_REPO_ID}/resolve/main/{model_manager.HYMT3_1_8B_MODEL_FILE}"
    ]
    assert model_manager.get_translation_model_path("hymt3-1.8b") == expected


def test_set_and_move_models_dir_and_delete_models(models_dir, tmp_path, monkeypatch):
    src_dir = tmp_path / "src_models"
    src_dir.mkdir()
    monkeypatch.setattr(model_manager, "MODELS_DIR", src_dir)
    monkeypatch.delenv("REALTIME_SUBTITLE_LOCAL_MODELS_DIR", raising=False)
    monkeypatch.setattr(config, "LOCAL_SETTINGS_FILE", str(tmp_path / "settings.json"))

    # Seed managed models + unrelated user file in the source directory.
    asr_dir = src_dir / model_manager.QWEN3_ASR_DIR_NAME
    asr_dir.mkdir(parents=True)
    variant = model_manager.qwen3_asr_variant()
    (asr_dir / variant["decoder"]).write_bytes(b"GGUF" + b"a" * 20)
    (asr_dir / variant["mmproj"]).write_bytes(b"GGUF" + b"b" * 10)
    mt_dir = src_dir / model_manager.HYMT3_1_8B_DIR_NAME
    mt_dir.mkdir(parents=True)
    (mt_dir / "Hy-MT3-1.8B-StreamRevise.Q6_K.gguf").write_bytes(b"GGUF" + b"c" * 30)
    unrelated = src_dir / "keep_me.txt"
    unrelated.write_text("user note", encoding="utf-8")

    # Reject moving into a subdirectory of itself.
    with pytest.raises(ValueError, match="inside the current model directory"):
        model_manager.move_models_dir(src_dir / "nested")

    # Move managed models to a new directory; unrelated files stay behind.
    dest_dir = tmp_path / "moved_models"
    move_res = model_manager.move_models_dir(dest_dir)
    assert Path(move_res["models_dir"]) == dest_dir.resolve()
    assert move_res["failed"] == []
    assert move_res["moved_bytes"] == 24 + 14 + 34
    assert model_manager.MODELS_DIR == dest_dir.resolve()
    assert unrelated.is_file()
    assert not (dest_dir / "keep_me.txt").exists()
    assert (dest_dir / model_manager.HYMT3_1_8B_DIR_NAME / "Hy-MT3-1.8B-StreamRevise.Q6_K.gguf").is_file()

    # Delete one translation model and ASR model.
    del_mt = model_manager.delete_local_model("hymt3-1.8b")
    assert del_mt == {"component": "hymt3-1.8b", "removed_bytes": 34, "failed": []}
    assert model_manager.get_translation_model_path("hymt3-1.8b") is None

    del_asr = model_manager.delete_local_model("qwen3-asr")
    assert del_asr == {"component": "qwen3-asr", "removed_bytes": 38, "failed": []}
    assert model_manager.get_local_model_path("qwen3-asr") is None
    assert model_manager.get_all_local_models_status()["has_any_models"] is False

    # Switch directory without moving files.
    other_dir = tmp_path / "other_models"
    set_res = model_manager.set_models_dir(other_dir)
    assert Path(set_res["models_dir"]) == other_dir.resolve()
    assert model_manager.MODELS_DIR == other_dir.resolve()


def test_web_server_local_model_management_endpoints(models_dir, tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from module_stubs import patch_modules, pop_module

    src_dir = tmp_path / "src_models"
    src_dir.mkdir()
    monkeypatch.setattr(model_manager, "MODELS_DIR", src_dir)
    monkeypatch.delenv("REALTIME_SUBTITLE_LOCAL_MODELS_DIR", raising=False)
    monkeypatch.delenv("LOCAL_MT_MODEL", raising=False)
    monkeypatch.setattr(config, "LOCAL_SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(config, "LOCAL_TRANSLATION_MODEL", "")
    monkeypatch.setattr(config, "TRANSLATION_PROVIDER", "local")

    mt_dir = src_dir / model_manager.HYMT2_DIR_NAME
    mt_dir.mkdir(parents=True)
    (mt_dir / model_manager.HYMT2_MODEL_FILE).write_bytes(b"GGUF" + b"0" * 16)

    with patch_modules({"realtime_subtitle.core.config": config}):
        pop_module("realtime_subtitle.web.web_server")
        import realtime_subtitle.web.web_server as web_server

        monkeypatch.setattr(web_server, "LOCK_MANUAL_CONTROLS", False)
        monkeypatch.setattr(
            web_server, "web", SimpleNamespace(json_response=lambda data, status=200: (data, status))
        )

        srv = web_server.WebServer.__new__(web_server.WebServer)
        srv.session = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: False), is_paused=True)
        srv._is_loopback_request = lambda req: True
        srv.transcript_folder_dialog_callback = lambda default_dir: str(tmp_path / "picked")

        async def make_req(payload=None):
            return SimpleNamespace(json=lambda: asyncio.sleep(0, result=payload))

        # Pick directory
        pick_data, pick_code = asyncio.run(srv.local_inference_pick_models_dir_handler(SimpleNamespace()))
        assert pick_code == 200 and pick_data["directory"] == str(tmp_path / "picked")

        # Select model
        req = SimpleNamespace(json=lambda: asyncio.sleep(0, result={"translation_model": "hymt2"}))
        sel_data, sel_code = asyncio.run(srv.local_inference_select_model_handler(req))
        assert sel_code == 200 and sel_data["config"]["translation_model"] == "hymt2"

        # Running session blocks moving directory and deleting active model
        srv.session = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), is_paused=False)
        req_move = SimpleNamespace(json=lambda: asyncio.sleep(0, result={"directory": str(tmp_path / "moved")}))
        busy_data, busy_code = asyncio.run(srv.local_inference_move_models_dir_handler(req_move))
        assert busy_code == 409 and busy_data["code"] == "session_running"

        req_del = SimpleNamespace(json=lambda: asyncio.sleep(0, result={"component": "hymt2"}))
        del_busy_data, del_busy_code = asyncio.run(srv.local_inference_delete_model_handler(req_del))
        assert del_busy_code == 409 and del_busy_data["code"] == "model_in_use"

        # Once paused, move and delete succeed
        srv.session = SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True), is_paused=True)
        move_data, move_code = asyncio.run(srv.local_inference_move_models_dir_handler(req_move))
        assert move_code == 200 and Path(move_data["models_dir"]) == (tmp_path / "moved").resolve()

        del_data, del_code = asyncio.run(srv.local_inference_delete_model_handler(req_del))
        assert del_code == 200 and del_data["removed_bytes"] == 20
        assert del_data["config"]["translation_model"] == "hymt3-1.8b"


def test_premature_eof_keeps_partial_and_auto_resumes_to_completion(models_dir, monkeypatch):
    # Reproduces TCP FIN / TLS close_notify where HTTPResponse.read(amt) returns b""
    # before Content-Length is reached: must NOT delete .part and must resume via Range.
    full = b"GGUF" + b"0123456789abcdef" * 4  # 68 bytes
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    ranges_seen = []
    calls = 0

    def fake_urlopen(request, timeout=None):
        nonlocal calls
        calls += 1
        range_hdr = request.headers.get("Range")
        ranges_seen.append(range_hdr)
        if calls == 1:
            # Announces full 68 bytes, drops cleanly after 20 bytes (no exception, just EOF).
            return FakeResponse(full[:20], status=200, content_length=len(full))
        assert range_hdr == "bytes=20-"
        return FakeResponse(
            full[20:],
            status=206,
            content_length=len(full) - 20,
            content_range=f"bytes 20-{len(full) - 1}/{len(full)}",
        )

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)

    model_manager._stream_download("https://example.invalid/model.gguf", dest, "hymt2")

    assert ranges_seen == [None, "bytes=20-"]
    assert dest.read_bytes() == full
    assert not dest.with_name(dest.name + ".part").exists()


def test_midstream_network_errors_auto_resume_across_many_fluctuations(models_dir, monkeypatch):
    # Flaky connection drops > _DOWNLOAD_MAX_NO_PROGRESS_RETRIES times, making progress each time,
    # plus transient connect blips in between (ConnectionResetError, TimeoutError, IncompleteRead, 503).
    full = b"GGUF" + bytes(range(64)) * 2  # 132 bytes
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    digest = hashlib.sha256(full).hexdigest()
    ranges_seen = []
    step = 0
    errors = [
        ConnectionResetError("reset"),
        TimeoutError("read timed out"),
        IncompleteRead(b""),
        URLError("temporary DNS failure"),
        ConnectionResetError("reset 2"),
        TimeoutError("read timed out 2"),
        ConnectionResetError("reset 3"),
    ]

    def fake_urlopen(request, timeout=None):
        nonlocal step
        range_hdr = request.headers.get("Range")
        ranges_seen.append(range_hdr)
        start = 0 if not range_hdr else int(range_hdr.split("=", 1)[1].rstrip("-"))
        step += 1
        # Inject transient 503 and connect URLError with zero progress in between
        if step == 3:
            hdrs = Message()
            hdrs["Retry-After"] = "0"
            raise HTTPError(request.full_url, 503, "Service Unavailable", hdrs, None)
        if step == 4:
            raise URLError("temporary offline")
        if errors and start < len(full) - 16:
            chunk = full[start:start + 16]
            err = errors.pop(0)
            return FakeResponse(
                chunk,
                status=206 if start else 200,
                content_length=len(full) - start,
                content_range=f"bytes {start}-{len(full) - 1}/{len(full)}" if start else None,
                error_on_eof=err,
            )
        return FakeResponse(
            full[start:],
            status=206 if start else 200,
            content_length=len(full) - start,
            content_range=f"bytes {start}-{len(full) - 1}/{len(full)}" if start else None,
        )

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)

    model_manager._stream_download(
        "https://example.invalid/model.gguf", dest, "hymt2", sha256=digest
    )

    assert dest.read_bytes() == full
    # Confirmed it resumed from saved offsets rather than restarting from 0
    assert ranges_seen[0] is None
    assert "bytes=16-" in ranges_seen
    assert "bytes=32-" in ranges_seen
    assert "bytes=112-" in ranges_seen


def test_exhausted_primary_endpoint_preserves_partial_for_fallback_mirror_resume(models_dir, monkeypatch):
    # Primary endpoint delivers 30 bytes then goes completely dark.
    # After retries exhaust on primary, fallback endpoint resumes from byte 30!
    full = b"GGUF" + b"x" * 96  # 100 bytes
    _probe_results(monkeypatch, official=True, mirror=True)
    calls = []

    def fake_urlopen(request, timeout=None):
        range_hdr = request.headers.get("Range")
        calls.append((request.full_url, range_hdr))
        if request.full_url.startswith("https://huggingface.co/"):
            if range_hdr is None:
                return FakeResponse(
                    full[:30],
                    status=200,
                    content_length=len(full),
                    error_on_eof=ConnectionResetError("dropped at 30"),
                )
            raise OSError("still down")
        # Mirror resumes from byte 30 instead of restarting from 0
        assert range_hdr == "bytes=30-"
        return FakeResponse(
            full[30:],
            status=206,
            content_length=len(full) - 30,
            content_range=f"bytes 30-{len(full) - 1}/{len(full)}",
        )

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)

    model_manager.download_hymt2()

    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    assert dest.read_bytes() == full
    assert calls[-1] == (MIRROR_HYMT2_URL, "bytes=30-")


def test_exhausted_download_keeps_partial_so_subsequent_retry_resumes(models_dir, monkeypatch):
    full = b"GGUF" + b"y" * 56  # 60 bytes
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    part = dest.with_name(dest.name + ".part")

    # First attempt: delivers 24 bytes then drops permanently (premature EOF + offline)
    attempt_calls = 0

    def offline_after_24(request, timeout=None):
        nonlocal attempt_calls
        attempt_calls += 1
        if attempt_calls == 1:
            return FakeResponse(full[:24], status=200, content_length=len(full))
        raise OSError("network offline")

    monkeypatch.setattr(model_manager, "urlopen", offline_after_24)
    with pytest.raises(OSError):
        model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2")

    # .part MUST still be intact at 24 bytes!
    assert part.is_file() and part.read_bytes() == full[:24]

    # Later, network returns and user retries: resumes from byte 24!
    ranges_seen = []

    def online_again(request, timeout=None):
        ranges_seen.append(request.headers.get("Range"))
        return FakeResponse(
            full[24:],
            status=206,
            content_length=len(full) - 24,
            content_range=f"bytes 24-{len(full) - 1}/{len(full)}",
        )

    monkeypatch.setattr(model_manager, "urlopen", online_again)
    model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2")

    assert ranges_seen == ["bytes=24-"]
    assert dest.read_bytes() == full


def test_permanent_http_404_fails_immediately_without_retrying(models_dir, monkeypatch):
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    calls = 0

    def fake_urlopen(request, timeout=None):
        nonlocal calls
        calls += 1
        raise HTTPError(request.full_url, 404, "Not Found", Message(), None)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)
    with pytest.raises(HTTPError):
        model_manager._stream_download("https://example.invalid/missing.gguf", dest, "hymt2")
    assert calls == 1


def test_cancel_during_retry_backoff_exits_promptly_and_keeps_partial(models_dir, monkeypatch):
    full = b"GGUF" + b"z" * 40
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    part = dest.with_name(dest.name + ".part")
    in_backoff = threading.Event()
    calls = 0

    monkeypatch.setattr(model_manager, "_DOWNLOAD_RETRY_BASE_DELAY_SEC", 5.0)
    monkeypatch.setattr(model_manager, "_ordered_hf_endpoints", lambda *a: ["https://huggingface.co"])

    orig_wait = model_manager._wait_retry_backoff

    def spy_wait(delay, stage):
        in_backoff.set()
        return orig_wait(delay, stage)

    monkeypatch.setattr(model_manager, "_wait_retry_backoff", spy_wait)

    def fake_urlopen(request, timeout=None):
        nonlocal calls
        calls += 1
        return FakeResponse(
            full[:12],
            status=200,
            content_length=len(full),
            error_on_eof=ConnectionResetError("dropped"),
        )

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen)
    errors = []

    worker = threading.Thread(target=lambda: _run_catching(errors))
    worker.start()
    assert in_backoff.wait(2)
    assert model_manager.get_download_progress()["retrying"] is True
    assert model_manager.cancel_download() is True
    worker.join(2)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], model_manager.DownloadCancelled)
    assert part.read_bytes() == full[:12]
    assert model_manager.get_download_progress()["retrying"] is False


def _run_catching(errors: list) -> None:
    try:
        model_manager.run_download("hymt2")
    except Exception as exc:
        errors.append(exc)


def test_resume_protects_existing_partial_and_recovers_from_corrupt_or_stale_partial(models_dir, monkeypatch):
    # 1. Existing .part with invalid magic is discarded immediately before sending Range.
    dest = models_dir / "hymt2" / model_manager.HYMT2_MODEL_FILE
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    part.write_bytes(b"HTML_BAD_HEADER")
    ranges_seen = []

    def fake_urlopen_fresh(request, timeout=None):
        ranges_seen.append(request.headers.get("Range"))
        return FakeResponse(b"GGUF_CLEAN")

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_fresh)
    model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2")
    assert ranges_seen == [None]
    assert dest.read_bytes() == b"GGUF_CLEAN"

    # 2. Oversized .part on HTTP 416 is discarded and automatically restarted from 0.
    dest.unlink()
    part.write_bytes(b"GGUF" + b"old" * 20)
    calls = 0

    def fake_urlopen_416_oversized(request, timeout=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            hdrs = Message()
            hdrs["Content-Range"] = "bytes */10"
            raise HTTPError(request.full_url, 416, "Range Not Satisfiable", hdrs, None)
        assert request.headers.get("Range") is None
        return FakeResponse(b"GGUF123456")

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_416_oversized)
    model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2")
    assert dest.read_bytes() == b"GGUF123456"

    # 3. HTTP 416 without Content-Range probes bytes=0-0 and accepts matching complete .part.
    dest.unlink()
    part.write_bytes(b"GGUF5678")

    def fake_urlopen_416_no_range(request, timeout=None):
        if request.headers.get("Range") == "bytes=8-":
            raise HTTPError(request.full_url, 416, "Range Not Satisfiable", Message(), None)
        assert request.headers.get("Range") == "bytes=0-0"
        return FakeResponse(b"G", status=206, content_length=1, content_range="bytes 0-0/8")

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_416_no_range)
    model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2")
    assert dest.read_bytes() == b"GGUF5678"

    # 4. Disguised non-HTML error body on 200 OK during resume must NOT wipe existing .part.
    dest.unlink()
    part.write_bytes(b"GGUF_GOOD_PART")
    monkeypatch.setattr(
        model_manager,
        "urlopen",
        lambda req, timeout=None: FakeResponse(b'{"error":"gateway"}', status=200, content_type="application/json"),
    )
    with pytest.raises(OSError, match="unexpected file header"):
        model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2")
    assert part.read_bytes() == b"GGUF_GOOD_PART"

    # 5. Stale pre-existing .part that fails sha256 after resume automatically restarts cleanly once.
    good = b"GGUF_NEW_VERSION"
    good_sha = hashlib.sha256(good).hexdigest()
    part.write_bytes(b"GGUF_OLD")
    seen_ranges = []

    def fake_urlopen_stale_sha(request, timeout=None):
        r = request.headers.get("Range")
        seen_ranges.append(r)
        if r == "bytes=8-":
            return FakeResponse(good[8:], status=206, content_range=f"bytes 8-{len(good) - 1}/{len(good)}")
        return FakeResponse(good, status=200)

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_stale_sha)
    model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2", sha256=good_sha)
    assert seen_ranges == ["bytes=8-", None]
    assert dest.read_bytes() == good

    # 6. Wrong Content-Range start offset on 206 does NOT corrupt .part and retries cleanly.
    dest.unlink()
    part.write_bytes(b"GGUF1234")
    bad_range_calls = 0

    def fake_urlopen_bad_range(request, timeout=None):
        nonlocal bad_range_calls
        bad_range_calls += 1
        if bad_range_calls == 1:
            return FakeResponse(b"XXXX", status=206, content_range="bytes 100-103/12")
        return FakeResponse(b"5678", status=206, content_range="bytes 8-11/12")

    monkeypatch.setattr(model_manager, "urlopen", fake_urlopen_bad_range)
    model_manager._stream_download("https://example.invalid/m.gguf", dest, "hymt2")
    assert dest.read_bytes() == b"GGUF12345678"


def test_retry_delay_exponential_backoff_and_retry_after(monkeypatch):
    monkeypatch.setattr(model_manager, "_DOWNLOAD_RETRY_BASE_DELAY_SEC", 1.0)
    monkeypatch.setattr(model_manager, "_DOWNLOAD_RETRY_MAX_DELAY_SEC", 10.0)
    assert model_manager._retry_delay(0, made_progress=True) == 1.0
    assert model_manager._retry_delay(1, made_progress=False) == 1.0
    assert model_manager._retry_delay(2, made_progress=False) == 2.0
    assert model_manager._retry_delay(3, made_progress=False) == 4.0
    assert model_manager._retry_delay(4, made_progress=False) == 8.0
    assert model_manager._retry_delay(5, made_progress=False) == 10.0
    assert model_manager._retry_delay(1, made_progress=False, retry_after=3.5) == 3.5
    assert model_manager._retry_delay(1, made_progress=False, retry_after=99.0) == 15.0


