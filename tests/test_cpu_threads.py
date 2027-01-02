"""Unit tests for CPU physical-core detection and thread budgeting."""

from __future__ import annotations

import types
import pytest

from realtime_subtitle.local_inference import cpu_threads


class TestComputeCpuThreadBudget:
    def test_solo_uses_physical_cores_without_smt(self):
        assert cpu_threads.compute_cpu_thread_budget(14, shared_with_peer=False) == (14, 14)
        assert cpu_threads.compute_cpu_thread_budget(8, shared_with_peer=False) == (8, 8)
        assert cpu_threads.compute_cpu_thread_budget(4, shared_with_peer=False) == (4, 4)
        assert cpu_threads.compute_cpu_thread_budget(1, shared_with_peer=False) == (1, 1)

    def test_solo_caps_decode_and_batch_on_many_core_servers(self):
        assert cpu_threads.compute_cpu_thread_budget(24, shared_with_peer=False) == (16, 24)
        assert cpu_threads.compute_cpu_thread_budget(64, shared_with_peer=False) == (16, 32)

    def test_shared_with_peer_splits_physical_cores(self):
        assert cpu_threads.compute_cpu_thread_budget(14, shared_with_peer=True) == (7, 7)
        assert cpu_threads.compute_cpu_thread_budget(8, shared_with_peer=True) == (4, 4)
        assert cpu_threads.compute_cpu_thread_budget(6, shared_with_peer=True) == (3, 3)
        assert cpu_threads.compute_cpu_thread_budget(4, shared_with_peer=True) == (2, 2)
        assert cpu_threads.compute_cpu_thread_budget(2, shared_with_peer=True) == (1, 1)
        assert cpu_threads.compute_cpu_thread_budget(1, shared_with_peer=True) == (1, 1)

    def test_override_takes_precedence(self):
        assert cpu_threads.compute_cpu_thread_budget(14, shared_with_peer=True, override=6) == (6, 6)
        assert cpu_threads.compute_cpu_thread_budget(14, shared_with_peer=False, override=10) == (10, 10)


class TestDeviceRunsOnCpu:
    def test_explicit_cpu_never_needs_gpu_probe(self, monkeypatch):
        called = False

        def fail_probe():
            nonlocal called
            called = True
            raise AssertionError("probe_gpu_devices should not be called for explicit cpu")

        monkeypatch.setattr(cpu_threads, "probe_gpu_devices", fail_probe)
        assert cpu_threads.device_runs_on_cpu("cpu") is True
        assert called is False

    def test_auto_with_no_gpus_runs_on_cpu(self):
        assert cpu_threads.device_runs_on_cpu("auto", devices=[]) is True

    def test_auto_or_vulkan_with_gpu_present_is_not_cpu(self):
        gpus = [{"index": 0, "name": "Vulkan0", "description": "RTX 3080", "discrete": True}]
        assert cpu_threads.device_runs_on_cpu("auto", devices=gpus) is False
        assert cpu_threads.device_runs_on_cpu("vulkan:0", devices=gpus) is False


class TestResolveCpuThreads:
    def test_both_cpu_splits_cores(self, monkeypatch):
        monkeypatch.delenv("LOCAL_CPU_THREADS", raising=False)
        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)
        gpus = [{"index": 0, "name": "Vulkan0", "description": "RTX 3080", "discrete": True}]

        assert cpu_threads.resolve_cpu_threads(
            this_device="cpu", peer_device="cpu", devices=gpus
        ) == (7, 7)

    def test_both_auto_without_gpu_splits_cores(self, monkeypatch):
        monkeypatch.delenv("LOCAL_CPU_THREADS", raising=False)
        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)

        assert cpu_threads.resolve_cpu_threads(
            this_device="auto", peer_device="auto", devices=[]
        ) == (7, 7)

    def test_only_one_engine_on_cpu_gets_full_physical_cores(self, monkeypatch):
        monkeypatch.delenv("LOCAL_CPU_THREADS", raising=False)
        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)
        gpus = [{"index": 0, "name": "Vulkan0", "description": "RTX 3080", "discrete": True}]

        assert cpu_threads.resolve_cpu_threads(
            this_device="cpu", peer_device="vulkan:0", devices=gpus
        ) == (14, 14)
        assert cpu_threads.resolve_cpu_threads(
            this_device="cpu", peer_device="auto", devices=gpus
        ) == (14, 14)
        assert cpu_threads.resolve_cpu_threads(
            this_device="cpu", peer_device=None, devices=gpus
        ) == (14, 14)

    def test_env_override_applies(self, monkeypatch):
        monkeypatch.setenv("LOCAL_CPU_THREADS", "5")
        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)

        assert cpu_threads.resolve_cpu_threads(
            this_device="cpu", peer_device="cpu", devices=[]
        ) == (5, 5)


class TestPhysicalCpuCount:
    def test_returns_sane_physical_count(self):
        count = cpu_threads.physical_cpu_count()
        assert isinstance(count, int)
        assert count >= 1


class TestLlamaContextDefaultThreads:
    def test_llama_default_threads_never_exceeds_physical_cores(self, monkeypatch):
        from realtime_subtitle.local_inference.vendor.qwen_asr_gguf.inference import llama as llama_mod

        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)
        t, tb = llama_mod._default_cpu_threads()
        assert (t, tb) == (14, 14)


class TestCohereCpuThreadWiring:
    def test_cohere_passes_split_n_threads_on_cpu(self, monkeypatch, tmp_path):
        from realtime_subtitle.local_inference import asr_cohere
        import realtime_subtitle.core.config as config

        fake_model = tmp_path / "cohere.gguf"
        fake_model.write_bytes(b"GGUF")
        fake_rt = tmp_path / "rt"
        fake_rt.mkdir()

        monkeypatch.setattr(config, "LOCAL_INFERENCE_DEVICE", "cpu")
        monkeypatch.setattr(config, "LOCAL_TRANSLATION_DEVICE", "cpu")
        monkeypatch.setattr(config, "LOCAL_INFERENCE_BACKEND", "local")
        monkeypatch.delenv("LOCAL_CPU_THREADS", raising=False)
        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)
        monkeypatch.setattr(asr_cohere, "resolve_device", lambda setting: (0, 0, "cpu"))

        captured = {}

        def fake_spawn(self):
            self._proc = types.SimpleNamespace(poll=lambda: None)

        def fake_request(self, header, payload=b""):
            captured["init"] = dict(header)
            return {"ok": True, "device": "CPU", "backend": "cpu", "version": "test"}

        monkeypatch.setattr(asr_cohere.CohereTranscribe2ASREngine, "_spawn_worker", fake_spawn)
        monkeypatch.setattr(asr_cohere.CohereTranscribe2ASREngine, "_request", fake_request)
        monkeypatch.setattr(asr_cohere.CohereTranscribe2ASREngine, "unload", lambda self: None)

        asr_cohere.CohereTranscribe2ASREngine(model_path=fake_model, runtime_dir=fake_rt)
        assert captured["init"]["device"] == "cpu"
        assert captured["init"]["n_threads"] == 7

    def test_cohere_omits_n_threads_on_gpu(self, monkeypatch, tmp_path):
        from realtime_subtitle.local_inference import asr_cohere
        import realtime_subtitle.core.config as config

        fake_model = tmp_path / "cohere.gguf"
        fake_model.write_bytes(b"GGUF")
        fake_rt = tmp_path / "rt"
        fake_rt.mkdir()

        gpus = [{"index": 0, "name": "Vulkan0", "description": "RTX 3080", "discrete": True}]
        monkeypatch.setattr(config, "LOCAL_INFERENCE_DEVICE", "vulkan:0")
        monkeypatch.setattr(config, "LOCAL_TRANSLATION_DEVICE", "vulkan:0")
        monkeypatch.setattr(config, "LOCAL_INFERENCE_BACKEND", "local")
        monkeypatch.setattr(cpu_threads, "probe_gpu_devices", lambda: gpus)
        monkeypatch.setattr(asr_cohere, "resolve_device", lambda setting: (99, 0, "vulkan:0"))

        captured = {}

        def fake_spawn(self):
            self._proc = types.SimpleNamespace(poll=lambda: None)

        def fake_request(self, header, payload=b""):
            captured["init"] = dict(header)
            return {"ok": True, "device": "GPU 0", "backend": "vulkan", "version": "test"}

        monkeypatch.setattr(asr_cohere.CohereTranscribe2ASREngine, "_spawn_worker", fake_spawn)
        monkeypatch.setattr(asr_cohere.CohereTranscribe2ASREngine, "_request", fake_request)
        monkeypatch.setattr(asr_cohere.CohereTranscribe2ASREngine, "_warmup_vulkan_pipelines", lambda self: None)
        monkeypatch.setattr(asr_cohere.CohereTranscribe2ASREngine, "unload", lambda self: None)

        asr_cohere.CohereTranscribe2ASREngine(model_path=fake_model, runtime_dir=fake_rt)
        assert "n_threads" not in captured["init"]


class TestQwenAndHyMTThreadWiring:
    def test_qwen_asr_passes_split_threads_when_both_on_cpu(self, monkeypatch, tmp_path):
        from realtime_subtitle.local_inference import asr_qwen3, qwen3_asr_mtmd
        import realtime_subtitle.core.config as config

        dec = tmp_path / "dec.gguf"
        mm = tmp_path / "mm.gguf"
        dec.write_bytes(b"GGUF")
        mm.write_bytes(b"GGUF")

        monkeypatch.setattr(config, "LOCAL_INFERENCE_DEVICE", "cpu")
        monkeypatch.setattr(config, "LOCAL_TRANSLATION_DEVICE", "cpu")
        monkeypatch.setattr(config, "LOCAL_QWEN_ENCODER_DEVICE", "auto")
        monkeypatch.setattr(config, "LOCAL_INFERENCE_BACKEND", "local")
        monkeypatch.delenv("LOCAL_CPU_THREADS", raising=False)
        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)
        monkeypatch.setattr(asr_qwen3, "prepare_qwen_llama_runtime_env", lambda: None)
        monkeypatch.setattr(asr_qwen3, "get_qwen3_asr_files", lambda _d: (dec, mm))
        monkeypatch.setattr(asr_qwen3, "resolve_device", lambda _s: (0, 0, "cpu"))
        monkeypatch.setattr(asr_qwen3, "describe_device", lambda _s: "CPU")

        captured = {}

        class FakeMtmdQwenASR:
            def __init__(self, *args, **kwargs):
                captured.update(kwargs)
                self.encoder = types.SimpleNamespace(active_gpu=False)

        monkeypatch.setattr(qwen3_asr_mtmd, "MtmdQwenASR", FakeMtmdQwenASR)
        asr_qwen3.Qwen3ASREngine()
        assert captured["n_threads"] == 7
        assert captured["n_threads_batch"] == 7
        assert captured["encoder_n_threads"] == 7

    def test_hymt_engine_passes_solo_and_split_threads(self, monkeypatch, tmp_path):
        from realtime_subtitle.streaming_translation.api import hymt2
        from realtime_subtitle.local_inference import gpu_devices, model_manager, spec_decode
        from realtime_subtitle.local_inference.vendor.qwen_asr_gguf.inference import llama as llama_mod
        import realtime_subtitle.core.config as config

        fake_gguf = tmp_path / "Hy-MT3-1.8B-StreamRevise-Q4_K_M.gguf"
        fake_gguf.write_bytes(b"GGUF")

        gpus = [{"index": 0, "name": "Vulkan0", "description": "RTX 3080", "discrete": True}]
        monkeypatch.setattr(config, "LOCAL_INFERENCE_BACKEND", "local")
        monkeypatch.delenv("LOCAL_CPU_THREADS", raising=False)
        monkeypatch.setattr(cpu_threads, "physical_cpu_count", lambda: 14)
        monkeypatch.setattr(cpu_threads, "probe_gpu_devices", lambda: gpus)
        monkeypatch.setattr(gpu_devices, "resolve_device", lambda _s: (0, 0, "cpu"))
        monkeypatch.setattr(gpu_devices, "describe_device", lambda _s: "CPU")
        monkeypatch.setattr(model_manager, "prepare_qwen_llama_runtime_env", lambda: None)
        monkeypatch.setattr(hymt2, "_resolve_local_model_path", lambda _p, model_id=None: (fake_gguf, "hymt3-1.8b"))

        captured = {}

        class FakeModel:
            n_vocab = 100

            def __init__(self, *args, **kwargs):
                pass

            def token_eos(self):
                return 1

            def token_to_piece(self, _tid):
                return "<|eos|>"

            def tokenize(self, _text, **_kwargs):
                return [1, 2]

        class FakeContext:
            def __init__(self, *args, **kwargs):
                captured.clear()
                captured.update(kwargs)

        monkeypatch.setattr(llama_mod, "LlamaModel", FakeModel)
        monkeypatch.setattr(llama_mod, "LlamaContext", FakeContext)
        monkeypatch.setattr(spec_decode, "SpeculativeDecoder", lambda *a, **kw: object())

        # Case 1: ASR on GPU, MT on CPU -> full physical cores (14, 14)
        monkeypatch.setattr(config, "LOCAL_INFERENCE_DEVICE", "vulkan:0")
        hymt2.HyMT2LocalEngine(device="cpu", model_id="hymt3-1.8b")
        assert captured["n_threads"] == 14
        assert captured["n_threads_batch"] == 14

        # Case 2: Both ASR and MT on CPU -> split physical cores (7, 7)
        monkeypatch.setattr(config, "LOCAL_INFERENCE_DEVICE", "cpu")
        hymt2.HyMT2LocalEngine(device="cpu", model_id="hymt3-1.8b")
        assert captured["n_threads"] == 7
        assert captured["n_threads_batch"] == 7

