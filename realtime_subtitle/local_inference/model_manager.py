from __future__ import annotations

import hashlib
import logging
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from . import LOCAL_INFERENCE_DISPLAY_NAMES, get_common_runtime_issues, get_engine_runtime_issues

logger = logging.getLogger(__name__)
PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parents[1]
VENDOR_DIR = PACKAGE_DIR / "vendor"

QWEN3_ASR_DIR_NAME = "qwen3-asr-gguf"
COHERE_TRANSCRIBE_2_DIR_NAME = "cohere-transcribe-2"
DEFAULT_ASR_MODEL = "qwen3-asr"
ASR_MODEL_ORDER = ("qwen3-asr", "cohere-transcribe-2")
# The tag is part of the folder name: the ctypes bindings in vendor llama.py and
# mtmd_audio.py follow this build's headers, so an older runtime must not be picked up.
LLAMA_CPP_TAG = "b11985"
QWEN_LLAMA_VULKAN_BIN_DIR_NAME = f"llama_vulkan_{LLAMA_CPP_TAG}"
# transcribe.cpp native runtime for Cohere Transcribe 2.0 (isolated worker process so its
# ggml shared libraries never collide with llama.cpp's ggml libraries in the main process).
# Windows (x86_64) and Linux (x86_64, aarch64) all use our fork build
# (febilly/transcribe.cpp) with Cohere v2 soft draft-bias, speculative prefill
# verification, and early repetition guard.
TRANSCRIBE_CPP_VERSION = "0.6.0"
TRANSCRIBE_CPP_RELEASE_TAG = "cohere-draftbias-v0.6.0-1"
TRANSCRIBE_CPP_FORK_VERSION = "0.6.0-1"
TRANSCRIBE_CPP_WIN_RELEASE_TAG = TRANSCRIBE_CPP_RELEASE_TAG
TRANSCRIBE_CPP_WIN_VERSION = TRANSCRIBE_CPP_FORK_VERSION
TRANSCRIBE_VULKAN_BIN_DIR_NAME = f"transcribe_vulkan_{TRANSCRIBE_CPP_RELEASE_TAG}"
TRANSCRIBE_CPP_RELEASE_URL_TEMPLATE = (
    "https://github.com/febilly/transcribe.cpp/releases/download/{tag}/{filename}"
)
TRANSCRIBE_CPP_WIN_RELEASE_URL_TEMPLATE = TRANSCRIBE_CPP_RELEASE_URL_TEMPLATE
TRANSCRIBE_CPP_WIN_ARCHIVE = (
    f"transcribe-native-{TRANSCRIBE_CPP_FORK_VERSION}-windows-x86_64-cpu-vulkan.tar.gz"
)
TRANSCRIBE_CPP_WIN_SHA256 = (
    "7252d1b3b16542a0e37b5d3f3cf35b83b08c784b5ec7bfdd9e5215916be34b6d"
)
TRANSCRIBE_CPP_LINUX_X86_64_ARCHIVE = (
    f"transcribe-native-{TRANSCRIBE_CPP_FORK_VERSION}-linux-x86_64-cpu-vulkan.tar.gz"
)
TRANSCRIBE_CPP_LINUX_X86_64_SHA256 = (
    "4c301c9d06580e1ec8c3bb90fa0e67de1dd741b4d527b44d1e11817d8d41ffa4"
)
TRANSCRIBE_CPP_LINUX_AARCH64_ARCHIVE = (
    f"transcribe-native-{TRANSCRIBE_CPP_FORK_VERSION}-linux-aarch64-cpu-vulkan.tar.gz"
)
TRANSCRIBE_CPP_LINUX_AARCH64_SHA256 = (
    "9fbd02fa5dd5c0da808e3c668aa8c78876b882f111b8957ab0ad3254032ec8f7"
)
# Mirror copies hosted in LOCAL_RUNTIME_REPO (HF + hf-mirror.com) so Windows and Linux
# users download through HF/mirrors first and fall back to GitHub Releases only if needed.
TRANSCRIBE_RUNTIME_REVISION = "ddd0de6d376c83f5e47d68171b9099962c9aab31"
# Cohere Transcribe 2.0 (2.1B) Q5_K_M GGUF from handy-computer (transcribe.cpp):
# Q5_K linear weights with SwiGLU down_proj bumped to Q6_K, attn_out Q8_0, tok_emb Q6_K,
# and F32 norms/timestamp heads (1.36% LibriSpeech WER vs 1.35% BF16, 1.66 GB vs 2.35 GB Q8_0).
COHERE_TRANSCRIBE_2_REPO_ID = "handy-computer/cohere-transcribe-2.0-gguf"
COHERE_TRANSCRIBE_2_REVISION = "c5ee570b152bafdede71a08da15a10526d889209"
COHERE_TRANSCRIBE_2_MODEL_FILE = "cohere-transcribe-2.0-Q5_K_M.gguf"
COHERE_TRANSCRIBE_2_MODEL_SHA256 = (
    "dc4636fdfaee6f073eedc9f596277571b0d8ae978d5cb350aea1b68f9b1d6c72"
)
# What versions before the llama.cpp mtmd migration downloaded; see _legacy_files().
LEGACY_QWEN3_ASR_DIR_NAME = "qwen3-asr"
LEGACY_QWEN3_ASR_FILES = (
    "qwen3_asr_encoder_frontend.int4.onnx",
    "qwen3_asr_encoder_backend.int4.onnx",
    "qwen3_asr_llm.q4_k.gguf",
)
LEGACY_RUNTIME_DIR_NAME = "qwen_llama_vulkan_bin"
LEGACY_ARCHIVE_PATTERNS = ("qwen3-asr-1.7b-gguf.zip*", "llama-cpp-vulkan-*.zip*")
FIRERED_VAD_DIR_NAME = "firered_vad"
FIRERED_VAD_MODEL_DIR_NAME = "Stream-VAD"
FIRERED_VAD_ONNX_NAME = "fireredvad_stream_vad_with_cache.onnx"
FIRERED_VAD_CMVN_NAME = "cmvn.ark"
HYMT2_DIR_NAME = "hymt2"
HYMT3_7B_DIR_NAME = "hymt3-7b"
HYMT3_1_8B_DIR_NAME = "hymt3-1.8b"
INDEX_TRANSLATE_DIR_NAME = "index-translate"
DEFAULT_TRANSLATION_MODEL = "hymt3-1.8b"
TRANSLATION_MODEL_ORDER = ("hymt3-1.8b", "hymt3-7b", "index-translate", "hymt2")
HYMT2_REPO_ID = "febilly/Hy-MT2-1.8B-StreamRevise-v4-GGUF"
# The repo also carries an .imatrix.gguf (quantization calibration data);
# inference needs only this weight file.
HYMT2_MODEL_FILE = "Hy-MT2-1.8B-StreamRevise-v4-Q4_K_M.gguf"
HYMT3_1_8B_REPO_ID = "febilly/Hy-MT3-1.8B-StreamRevise-GGUF"
HYMT3_1_8B_MODEL_FILE = "Hy-MT3-1.8B-StreamRevise-Q4_K_M.gguf"
# Built-in local translation model registry.
# To enable automatic download for a model once its Hugging Face repo is public,
# fill in hf_repo and hf_filename (and optionally hf_revision / hf_sha256) below.
TRANSLATION_MODEL_SPECS = {
    "hymt3-1.8b": {
        "dir_name": HYMT3_1_8B_DIR_NAME,
        "hf_repo": HYMT3_1_8B_REPO_ID,
        "hf_filename": HYMT3_1_8B_MODEL_FILE,
        "hf_revision": "main",
        "hf_sha256": None,
        "default": True,
        "estimated_bytes": 1_133_080_672,
        # Measured RTX 3080 Vulkan (llama.cpp b11985, n_ctx=2048, FP16 KV): 1,290 MiB peak (~1.353 GB).
        "estimated_vram_bytes": 1_353_000_000,
        "env_var": "HYMT3_1_8B_GGUF",
        "preferred": (
            lambda p: "streamrevise" in p.name.lower() and "q6_k" in p.name.lower(),
            lambda p: p.name == HYMT3_1_8B_MODEL_FILE,
            lambda p: "streamrevise" in p.name.lower(),
            lambda _p: True,
        ),
    },
    "hymt3-7b": {
        "dir_name": HYMT3_7B_DIR_NAME,
        "hf_repo": "",
        "hf_filename": "",
        "hf_revision": "main",
        "hf_sha256": None,
        "default": False,
        "estimated_bytes": 4_624_649_312,
        "estimated_vram_bytes": 4_700_000_000,
        "env_var": "HYMT3_7B_GGUF",
        "preferred": (
            lambda p: "streamrevise" in p.name.lower() and "q4_k_m" in p.name.lower(),
            lambda p: "streamrevise" in p.name.lower(),
            lambda _p: True,
        ),
    },
    "index-translate": {
        "dir_name": INDEX_TRANSLATE_DIR_NAME,
        "hf_repo": "",
        "hf_filename": "",
        "hf_revision": "main",
        "hf_sha256": None,
        "default": False,
        "estimated_bytes": 1_556_390_944,
        "estimated_vram_bytes": 1_700_000_000,
        "env_var": "INDEX_TRANSLATE_GGUF",
        "preferred": (
            lambda p: "streamrevise" in p.name.lower() and "q6_k" in p.name.lower(),
            lambda p: "streamrevise" in p.name.lower(),
            lambda _p: True,
        ),
    },
    "hymt2": {
        "dir_name": HYMT2_DIR_NAME,
        "hf_repo": HYMT2_REPO_ID,
        "hf_filename": HYMT2_MODEL_FILE,
        "hf_revision": "main",
        "hf_sha256": None,
        "default": False,
        "estimated_bytes": 1_100_000_000,
        "estimated_vram_bytes": 1_300_000_000,
        "env_var": "",
        "preferred": (
            lambda p: p.name == HYMT2_MODEL_FILE,
            lambda _p: True,
        ),
    },
}
NEMOTRON_BOUNDARY_DIR_NAME = (
    "sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-560ms-int8-2026-06-11"
)
NEMOTRON_BOUNDARY_FILES = (
    "encoder.int8.onnx",
    "decoder.int8.onnx",
    "joiner.int8.onnx",
    "tokens.txt",
)
# Decoder GGUF + mmproj audio encoder, pinned to a commit and checked by sha256 because
# the 1.7B repo is third party (ggml-org only has Q8_0 and bf16). Measured 2026-10-30
# (FLEURS + live clips, 3080): Q6_K matched Q8_0 accuracy, and a bf16 encoder was no
# better than Q8_0 and cost 270 MB VRAM.
QWEN3_ASR_VARIANTS = {
    "1.7B": {
        "repo": "mradermacher/Qwen3-ASR-1.7B-GGUF",
        "revision": "664b960e358348943aefcdc26b3cf09eff1fb0ac",
        "decoder": "Qwen3-ASR-1.7B.Q6_K.gguf",
        "mmproj": "Qwen3-ASR-1.7B.mmproj-Q8_0.gguf",
        "sha256": {
            "Qwen3-ASR-1.7B.Q6_K.gguf": "534b653ee0074264c80533df9637e9eb556c04457f30cd1ba08fe48dcb608263",
            "Qwen3-ASR-1.7B.mmproj-Q8_0.gguf": "780b5b48dfbc23c219cc9d3da9fdaccc7da567fa661b3724d19bda50fbcfc8c3",
        },
    },
    "0.6B": {
        "repo": "ggml-org/Qwen3-ASR-0.6B-GGUF",
        "revision": "928ab958557df9aa2ef1c93e0e83c7ad0933fae2",
        "decoder": "Qwen3-ASR-0.6B-Q8_0.gguf",
        "mmproj": "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf",
        "sha256": {
            "Qwen3-ASR-0.6B-Q8_0.gguf": "bca259818b50ca7c4c05e9bdb35a5dc04fa039653a6d6f3f0f331f96f6aa1971",
            "mmproj-Qwen3-ASR-0.6B-Q8_0.gguf": "41a342b5e4c514e968cb756de6cd1b7be39eff43c44c57a2ef5fc6522e36603d",
        },
    },
}
LLAMA_CPP_RELEASE_URL_TEMPLATE = (
    "https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{filename}"
)
_MODEL_SIZE_BYTES = {
    "qwen3-asr": 2_030_000_000,
    "cohere-transcribe-2": 1_660_023_168,
    "hymt2": 1_100_000_000,
}
# Rough VRAM while loaded (weights + KV cache + runtime), shown before download.
_MODEL_VRAM_BYTES = {
    "qwen3-asr": 2_100_000_000,
    "cohere-transcribe-2": 1_900_000_000,
    "hymt2": 1_300_000_000,
}

# A copy of the llama.cpp runtime so it downloads through HF and its mirrors
# too; the upstream GitHub URL above stays as the last resort.
LOCAL_RUNTIME_REPO = "febilly/realtime-subtitle-local-runtime"
LOCAL_RUNTIME_REVISION = "dc80402dfe3d6be8d90c93c60bd67a77a4c36115"
LLAMA_RUNTIME_ZIP = f"llama-{LLAMA_CPP_TAG}-bin-win-vulkan-x64-min.zip"
LLAMA_RUNTIME_ZIP_SHA256 = "b007fea086a8a788cc9e266b236cb27b750fa76e20fc45453f995a10d3856f25"
HF_ENDPOINT_OFFICIAL = "https://huggingface.co"
# Same resolve/ layout as HF. In mainland China huggingface.co is blocked but
# HF's file CDNs are not, and the mirror redirects there: it resolves, the CDN serves.
HF_ENDPOINT_MIRROR = "https://hf-mirror.com"
HF_PROBE_TIMEOUT_SECONDS = 5.0
MODELS_DIR_STORE_KEY = "localModelsDir"


def _default_models_dir() -> Path:
    configured = os.environ.get("REALTIME_SUBTITLE_LOCAL_MODELS_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    if os.environ.get("APPIMAGE") and not sys.platform.startswith("win32"):
        xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return Path(xdg_data) / "RealtimeSubtitle" / "local_models"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "local_models"
    return PROJECT_ROOT / "local_models"


def is_models_dir_env_override() -> bool:
    return bool(os.environ.get("REALTIME_SUBTITLE_LOCAL_MODELS_DIR", "").strip())


def _load_saved_models_dir() -> Path | None:
    try:
        import realtime_subtitle.core.local_store as local_store
        raw = str(local_store.load().get(MODELS_DIR_STORE_KEY) or "").strip()
        if raw:
            return Path(os.path.expandvars(os.path.expanduser(raw)))
    except Exception:
        logger.debug("Could not read saved local models directory", exc_info=True)
    return None


def _initial_models_dir() -> Path:
    if is_models_dir_env_override():
        return _default_models_dir()
    saved = _load_saved_models_dir()
    if saved is not None:
        return saved
    return _default_models_dir()


MODELS_DIR = _initial_models_dir()


def get_models_dir() -> Path:
    return MODELS_DIR.resolve()


def nearest_existing_models_dir() -> Path:
    """Existing directory closest to MODELS_DIR, for initializing a folder picker
    without prematurely creating MODELS_DIR on disk."""
    path = MODELS_DIR.resolve()
    while not path.is_dir() and path.parent != path:
        path = path.parent
    return path


def apply_cache_env() -> None:
    """Keep optional model caches beside the user-managed local model folder."""
    os.environ.setdefault("HF_HOME", str((MODELS_DIR / "huggingface").resolve()))


def _find_dir(name: str, ready) -> Path | None:
    candidate = MODELS_DIR.resolve() / name
    return candidate if ready(candidate) else None


def qwen3_asr_variant() -> dict:
    import realtime_subtitle.core.config as config

    size = str(getattr(config, "LOCAL_QWEN_ASR_MODEL", "1.7B") or "1.7B")
    variant = dict(QWEN3_ASR_VARIANTS.get(size) or QWEN3_ASR_VARIANTS["1.7B"])
    # Experiments: other files in the same folder, without touching the table.
    for key, name in (("decoder", "LOCAL_QWEN_ASR_DECODER_FILE"), ("mmproj", "LOCAL_QWEN_ASR_MMPROJ_FILE")):
        override = str(getattr(config, name, "") or "").strip()
        if override:
            variant[key] = override
    return variant


def _qwen_model_ready(path: Path) -> bool:
    variant = qwen3_asr_variant()
    return path.is_dir() and all((path / variant[key]).is_file() for key in ("decoder", "mmproj"))


def _runtime_names() -> tuple[str, ...]:
    if sys.platform == "win32":
        return ("llama.dll", "ggml.dll", "ggml-base.dll", "ggml-vulkan.dll", "mtmd.dll")
    return ("libllama.so", "libggml.so", "libggml-base.so", "libmtmd.so")


def _runtime_ready(path: Path) -> bool:
    return path.is_dir() and all((path / name).is_file() for name in _runtime_names())


def _transcribe_runtime_names() -> tuple[str, ...]:
    if sys.platform == "win32":
        return ("transcribe.dll", "ggml.dll", "ggml-base.dll", "ggml-vulkan.dll")
    return ("libtranscribe.so", "libggml.so", "libggml-base.so")


def _transcribe_runtime_ready(path: Path) -> bool:
    return path.is_dir() and all((path / name).is_file() for name in _transcribe_runtime_names())


def transcribe_bin_dir() -> Path:
    configured = os.environ.get("REALTIME_SUBTITLE_TRANSCRIBE_BIN_DIR", "").strip()
    if configured:
        explicit = Path(configured).expanduser()
        if _transcribe_runtime_ready(explicit):
            return explicit
    found = _find_dir(TRANSCRIBE_VULKAN_BIN_DIR_NAME, _transcribe_runtime_ready)
    if found is not None:
        return found
    return MODELS_DIR / TRANSCRIBE_VULKAN_BIN_DIR_NAME


def llama_runtime_required_paths(models_root: Path | None = None) -> list[Path]:
    root = Path(models_root).resolve() if models_root is not None else MODELS_DIR.resolve()
    rt_dir = root / QWEN_LLAMA_VULKAN_BIN_DIR_NAME
    return [rt_dir / name for name in _runtime_names()]


def qwen3_required_paths(models_root: Path | None = None) -> list[Path]:
    root = Path(models_root).resolve() if models_root is not None else MODELS_DIR.resolve()
    variant = qwen3_asr_variant()
    model_dir = root / QWEN3_ASR_DIR_NAME
    return [
        model_dir / variant["decoder"],
        model_dir / variant["mmproj"],
        *llama_runtime_required_paths(root),
    ]


def qwen_llama_bin_dir() -> Path:
    configured = os.environ.get("REALTIME_SUBTITLE_LLAMA_BIN_DIR", "").strip()
    if configured:
        explicit = Path(configured).expanduser()
        if _runtime_ready(explicit):
            return explicit
    found = _find_dir(QWEN_LLAMA_VULKAN_BIN_DIR_NAME, _runtime_ready)
    if found is not None:
        return found
    return MODELS_DIR / QWEN_LLAMA_VULKAN_BIN_DIR_NAME


def _gpu_used_mb() -> int | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return int(result.stdout.strip().splitlines()[0])
    except Exception:
        return None


@contextmanager
def warn_if_weights_not_resident(label: str, weights_path):
    try:
        size_mb = Path(weights_path).stat().st_size / (1024 * 1024)
    except OSError:
        size_mb = 0.0
    before = _gpu_used_mb()
    try:
        yield
    finally:
        after = _gpu_used_mb()
        if before is not None and after is not None and size_mb > 0:
            delta = after - before
            if delta < size_mb * 0.5:
                logger.warning(
                    "%s weights may be in shared GPU memory (expected +%.0f MiB, observed +%d MiB); "
                    "free VRAM and reload the model to avoid PCIe-bound decoding",
                    label,
                    size_mb,
                    delta,
                )
            else:
                logger.info("%s weights resident in VRAM (+%d MiB)", label, delta)


def prepare_qwen_llama_runtime_env() -> None:
    os.environ["REALTIME_SUBTITLE_LLAMA_BIN"] = str(qwen_llama_bin_dir().resolve())
    os.environ["GGML_VK_ENABLE_MEMORY_PRIORITY"] = "1"
    os.environ.pop("GGML_VK_ALLOW_SYSMEM_FALLBACK", None)
    # ggml-vulkan puts weights in host-visible VRAM (the ReBAR window) when it
    # can. With ASR and Hy-MT2 in one process the second model then lands in
    # shared GPU memory, even with VRAM free and memory priority on: measured
    # 3080, second-loaded model 107ms -> 365ms (ASR) / 46ms -> 285ms (Hy-MT2).
    # Plain device-local memory keeps both resident.
    os.environ["GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM"] = "1"


_ASR_MODEL_ALIASES = {
    "qwen3-asr": "qwen3-asr",
    "qwen3_asr": "qwen3-asr",
    "qwen3": "qwen3-asr",
    "qwen": "qwen3-asr",
    "cohere-transcribe-2": "cohere-transcribe-2",
    "cohere-transcribe-2.0": "cohere-transcribe-2",
    "cohere_transcribe_2": "cohere-transcribe-2",
    "cohere_transcribe_2_0": "cohere-transcribe-2",
    "cohere-v2": "cohere-transcribe-2",
    "cohere_v2": "cohere-transcribe-2",
    "cohere2": "cohere-transcribe-2",
    "cohere": "cohere-transcribe-2",
}


def normalize_asr_model(value: str | None) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    return _ASR_MODEL_ALIASES.get(raw)


def get_cohere_transcribe_2_model_path() -> Path | None:
    configured = os.environ.get("COHERE_TRANSCRIBE_2_GGUF", "").strip()
    if configured:
        explicit = Path(configured).expanduser()
        if explicit.is_file():
            return explicit
    model_dir = MODELS_DIR.resolve() / COHERE_TRANSCRIBE_2_DIR_NAME
    if not model_dir.is_dir():
        return None
    ggufs = sorted(
        path for path in model_dir.glob("*.gguf") if ".imatrix." not in path.name
    )
    if not ggufs:
        return None
    for predicate in (
        lambda p: p.name == COHERE_TRANSCRIBE_2_MODEL_FILE,
        lambda p: "q5_k_m" in p.name.lower(),
        lambda _p: True,
    ):
        matches = [path for path in ggufs if predicate(path)]
        if matches:
            return matches[0]
    return None


def get_local_model_path(engine: str) -> str | None:
    canonical = normalize_asr_model(engine)
    if canonical == "qwen3-asr":
        found = _find_dir(QWEN3_ASR_DIR_NAME, _qwen_model_ready)
        return str(found) if found else None
    if canonical == "cohere-transcribe-2":
        found_file = get_cohere_transcribe_2_model_path()
        return str(found_file) if found_file else None
    return None


def get_selected_asr_model() -> str:
    env_override = normalize_asr_model(os.environ.get("LOCAL_ASR_MODEL"))
    if env_override is not None:
        return env_override
    try:
        import realtime_subtitle.core.config as config
        configured = normalize_asr_model(getattr(config, "LOCAL_ASR_MODEL", ""))
        if configured is not None:
            return configured
    except Exception:
        pass
    if os.environ.get("COHERE_TRANSCRIBE_2_GGUF", "").strip():
        return "cohere-transcribe-2"
    for candidate in ASR_MODEL_ORDER:
        if get_local_model_path(candidate) is not None:
            return candidate
    return DEFAULT_ASR_MODEL


def get_qwen3_asr_files(model_dir: str | None = None) -> tuple[Path, Path] | None:
    """(decoder GGUF, mmproj GGUF) of the configured variant, or None when not downloaded."""
    base = Path(model_dir) if model_dir else None
    if base is None:
        found = get_local_model_path("qwen3-asr")
        if not found:
            return None
        base = Path(found)
    variant = qwen3_asr_variant()
    decoder, mmproj = base / variant["decoder"], base / variant["mmproj"]
    return (decoder, mmproj) if decoder.is_file() and mmproj.is_file() else None


def _nemotron_boundary_ready(path: Path) -> bool:
    return path.is_dir() and all(
        (path / filename).is_file() for filename in NEMOTRON_BOUNDARY_FILES
    )


def get_semantic_boundary_model_path(explicit: str | None = None) -> Path | None:
    """Find the optional Nemotron timestamp sidecar without downloading it."""
    candidates: list[Path] = []
    runtime_root = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else PROJECT_ROOT
    )
    raw = str(explicit or "").strip()
    if raw:
        configured = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not configured.is_absolute():
            configured = runtime_root / configured
        candidates.append(configured)
    candidates.append(runtime_root / "models" / NEMOTRON_BOUNDARY_DIR_NAME)
    candidates.append(MODELS_DIR / NEMOTRON_BOUNDARY_DIR_NAME)

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if _nemotron_boundary_ready(resolved):
            return resolved
    return None


def _firered_file_ready(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 100_000


def firered_vad_model_dir() -> Path:
    # Shipped with the app (~2.3 MB): local ASR and silence sleep both use it.
    return PACKAGE_DIR / "models" / FIRERED_VAD_DIR_NAME / FIRERED_VAD_MODEL_DIR_NAME


def firered_vad_onnx_path() -> Path:
    return firered_vad_model_dir() / FIRERED_VAD_ONNX_NAME


def firered_vad_cmvn_path() -> Path:
    return firered_vad_model_dir() / FIRERED_VAD_CMVN_NAME


def is_firered_vad_cached() -> bool:
    return (
        _firered_file_ready(firered_vad_onnx_path())
        and firered_vad_cmvn_path().is_file()
    )


def is_qwen3_asr_ready() -> bool:
    return bool(get_local_model_path("qwen3-asr")) and _runtime_ready(qwen_llama_bin_dir())


def is_cohere_transcribe_2_ready() -> bool:
    return (
        get_cohere_transcribe_2_model_path() is not None
        and _transcribe_runtime_ready(transcribe_bin_dir())
    )


def is_asr_models_ready(engine: str) -> bool:
    canonical = normalize_asr_model(engine)
    if canonical == "qwen3-asr":
        return is_qwen3_asr_ready()
    if canonical == "cohere-transcribe-2":
        return is_cohere_transcribe_2_ready()
    return False


def is_asr_cached(engine: str) -> bool:
    canonical = normalize_asr_model(engine)
    if canonical is None:
        return False
    return (
        is_firered_vad_cached()
        and is_asr_models_ready(canonical)
        and not get_engine_runtime_issues(canonical)
    )


def get_hymt2_model_path() -> Path | None:
    model_dir = MODELS_DIR.resolve() / HYMT2_DIR_NAME
    if model_dir.is_dir():
        if (model_dir / HYMT2_MODEL_FILE).is_file():
            return model_dir / HYMT2_MODEL_FILE
        files = sorted(path for path in model_dir.glob("*.gguf") if ".imatrix." not in path.name)
        if files:
            return files[0]
    return None


def is_hymt2_cached() -> bool:
    return get_hymt2_model_path() is not None and _runtime_ready(qwen_llama_bin_dir())


_TRANSLATION_MODEL_ALIASES = {
    "hymt3-7b": "hymt3-7b",
    "hy-mt3-7b": "hymt3-7b",
    "hymt3_7b": "hymt3-7b",
    "7b": "hymt3-7b",
    "hymt3-1.8b": "hymt3-1.8b",
    "hy-mt3-1.8b": "hymt3-1.8b",
    "hymt3_1.8b": "hymt3-1.8b",
    "hymt3-1_8b": "hymt3-1.8b",
    "1.8b": "hymt3-1.8b",
    "index": "index-translate",
    "index-translate": "index-translate",
    "index_translate": "index-translate",
    "streamrevise": "index-translate",
    "hymt2": "hymt2",
    "hy-mt2": "hymt2",
    "v4": "hymt2",
}


def normalize_translation_model(value: str | None) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    return _TRANSLATION_MODEL_ALIASES.get(raw)


def get_translation_model_path(model_id: str) -> Path | None:
    normalized = normalize_translation_model(model_id) or model_id
    if normalized == "hymt2":
        return get_hymt2_model_path()
    spec = TRANSLATION_MODEL_SPECS.get(normalized)
    if spec is None:
        return None
    env_var = spec.get("env_var") or ""
    if env_var:
        configured = os.environ.get(env_var, "").strip()
        if configured:
            explicit = Path(configured).expanduser()
            if explicit.is_file():
                return explicit
    model_dir = MODELS_DIR.resolve() / spec["dir_name"]
    if not model_dir.is_dir():
        return None
    ggufs = sorted(
        path for path in model_dir.glob("*.gguf") if ".imatrix." not in path.name
    )
    for predicate in spec["preferred"]:
        matches = [path for path in ggufs if predicate(path)]
        if matches:
            return matches[0]
    return None


def is_translation_model_cached(model_id: str) -> bool:
    return get_translation_model_path(model_id) is not None and _runtime_ready(qwen_llama_bin_dir())


def get_selected_translation_model() -> str:
    env_override = normalize_translation_model(os.environ.get("LOCAL_MT_MODEL"))
    if env_override is not None:
        return env_override
    try:
        import realtime_subtitle.core.config as config
        configured = normalize_translation_model(getattr(config, "LOCAL_TRANSLATION_MODEL", ""))
        if configured is not None:
            return configured
    except Exception:
        pass
    if os.environ.get("INDEX_TRANSLATE_GGUF", "").strip():
        return "index-translate"
    for candidate in ("hymt3-1.8b", "hymt3-7b", "index-translate", "hymt2"):
        path = get_translation_model_path(candidate)
        if path is not None:
            if candidate == "index-translate" and "streamrevise" not in path.name.lower():
                continue
            return candidate
    return DEFAULT_TRANSLATION_MODEL


class DownloadCancelled(RuntimeError):
    """The user cancelled a model download; partial files are kept for resume."""


class DownloadBusy(RuntimeError):
    """Another model download is already running."""


class ModelNotDownloadable(ValueError):
    """The requested built-in model has no download URL configured yet."""


_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
_DOWNLOAD_READ_CHUNK_BYTES = 64 * 1024
_PROGRESS_INTERVAL_SEC = 0.5
# Resumable retry policy for network fluctuations:
# - Consecutive failures with zero forward progress stop after _DOWNLOAD_MAX_NO_PROGRESS_RETRIES.
# - Each attempt that writes new bytes resets the consecutive counter, bounded by _DOWNLOAD_MAX_TOTAL_RETRIES.
_DOWNLOAD_MAX_NO_PROGRESS_RETRIES = 5
_DOWNLOAD_MAX_TOTAL_RETRIES = 50
_DOWNLOAD_RETRY_BASE_DELAY_SEC = 1.0
_DOWNLOAD_RETRY_MAX_DELAY_SEC = 10.0
_TRANSIENT_HTTP_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
# Check the file header after download: an error page or a truncated file must
# fail here, not later when llama.cpp tries to load it.
_FILE_MAGIC = {".gguf": b"GGUF", ".zip": b"PK", ".gz": b"\x1f\x8b"}

_download_lock = threading.Lock()
_download_cancel = threading.Event()
_download_state_lock = threading.Lock()
_download_state: dict = {
    "active": False, "component": None, "stage": None,
    "done": 0, "total": None, "error": None, "cancelled": False,
    "retrying": False, "retry_attempt": 0,
}


def get_download_progress() -> dict:
    with _download_state_lock:
        return dict(_download_state)


def _set_download_state(**values) -> None:
    with _download_state_lock:
        _download_state.update(values)


def cancel_download() -> bool:
    """Ask the running download to stop at its next chunk."""
    if not _download_lock.locked():
        return False
    _download_cancel.set()
    return True


def _report(progress_callback, stage: str, done: int, total: int | None) -> None:
    """progress_callback(stage, done_bytes, total_bytes_or_None)."""
    if progress_callback is None:
        return
    try:
        progress_callback(stage, done, total)
    except Exception:
        # Progress is display only; it must never break the download.
        logger.debug("Download progress callback failed", exc_info=True)


def _hf_override_endpoints() -> list[str]:
    """Endpoints set by hand (REALTIME_SUBTITLE_HF_ENDPOINT / HF_ENDPOINT)."""
    endpoints: list[str] = []
    for value in (os.environ.get("REALTIME_SUBTITLE_HF_ENDPOINT"), os.environ.get("HF_ENDPOINT")):
        endpoint = (value or "").strip().rstrip("/")
        if endpoint and endpoint not in endpoints:
            endpoints.append(endpoint)
    return endpoints


def _hf_file_url(endpoint: str, repo_id: str, filename: str, revision: str = "main") -> str:
    return f"{endpoint}/{repo_id}/resolve/{revision}/{filename}"


class HFUnreachable(OSError):
    """The source probe reached neither HuggingFace nor the mirror."""


def _probe_endpoint(url: str, timeout: float) -> bool:
    """Fetch one byte through every redirect: proves the whole chain, from the
    site that resolves the file to the CDN that serves it, is reachable."""
    request = Request(url, headers={"User-Agent": "RealtimeSubtitle", "Range": "bytes=0-0"})
    host = urlparse(url).netloc
    started = time.monotonic()
    try:
        response = urlopen(request, timeout=timeout)
        with response:
            response.read(1)
            final_host = urlparse(response.geturl()).netloc
        # Warning level: nothing configures logging, so INFO never reaches the console.
        logger.warning("Download source probe: %s OK in %.1fs (served by %s)",
                       host, time.monotonic() - started, final_host)
        return True
    except Exception as exc:
        logger.warning("Download source probe: %s failed after %.1fs: %s", host, time.monotonic() - started, exc)
        return False


_hf_choice_lock = threading.Lock()
# Endpoint order picked by the first probe of this run; later files reuse it.
_hf_endpoint_choice: list[str] | None = None


def _probe_hf_endpoints(repo_id: str, filename: str) -> list[str] | None:
    """Probe HF and the mirror at the same time. HF goes first when it works,
    the mirror when only it does. None when neither answered, so the next
    download probes again."""
    official_url = _hf_file_url(HF_ENDPOINT_OFFICIAL, repo_id, filename)
    mirror_url = _hf_file_url(HF_ENDPOINT_MIRROR, repo_id, filename)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="hf-probe")
    try:
        official = pool.submit(_probe_endpoint, official_url, HF_PROBE_TIMEOUT_SECONDS)
        mirror = pool.submit(_probe_endpoint, mirror_url, HF_PROBE_TIMEOUT_SECONDS)
        done, _ = wait((official, mirror), timeout=HF_PROBE_TIMEOUT_SECONDS)
    finally:
        # A probe stuck past the deadline finishes on its own socket timeout.
        pool.shutdown(wait=False)

    def ok(future) -> bool:
        return future in done and future.exception() is None and bool(future.result())

    official_ok, mirror_ok = ok(official), ok(mirror)
    logger.warning("Download source probe: huggingface.co=%s hf-mirror.com=%s", official_ok, mirror_ok)
    if official_ok:
        return [HF_ENDPOINT_OFFICIAL, HF_ENDPOINT_MIRROR]
    if mirror_ok:
        return [HF_ENDPOINT_MIRROR, HF_ENDPOINT_OFFICIAL]
    return None


def _ordered_hf_endpoints(repo_id: str, filename: str, progress_callback=None) -> list[str]:
    """Endpoints in try order: hand-set ones first (no probe), otherwise the
    order chosen by the first probe of this run. Every endpoint stays in the
    list so a failed download still falls through to the other one."""
    global _hf_endpoint_choice
    override = _hf_override_endpoints()
    defaults = [HF_ENDPOINT_OFFICIAL, HF_ENDPOINT_MIRROR]
    if override:
        chosen = defaults
    else:
        with _hf_choice_lock:
            if _hf_endpoint_choice is None:
                _report(progress_callback, "source-probe", 0, None)
                _hf_endpoint_choice = _probe_hf_endpoints(repo_id, filename)
            if _hf_endpoint_choice is None:
                # Neither answered in time: fail now rather than sit through
                # the OS connect timeout (~21 s on Windows) per endpoint.
                raise HFUnreachable("huggingface.co and hf-mirror.com are both unreachable")
            chosen = _hf_endpoint_choice
    endpoints: list[str] = []
    for endpoint in (*override, *chosen):
        if endpoint not in endpoints:
            endpoints.append(endpoint)
    return endpoints


def _parse_content_range(headers) -> tuple[int | None, int | None, int | None]:
    """Parse Content-Range ("bytes 0-3/1069", "bytes */1069", "bytes 0-3/*") -> (start, end, total)."""
    value = headers.get("Content-Range") if headers else None
    if not value:
        return (None, None, None)
    text = value.strip()
    if text.lower().startswith("bytes "):
        text = text[6:].strip()
    if "/" not in text:
        return (None, None, None)
    range_part, total_part = text.rsplit("/", 1)
    range_part = range_part.strip()
    total_part = total_part.strip()
    total = int(total_part) if total_part.isdigit() else None
    if range_part == "*":
        return (None, None, total)
    if "-" in range_part:
        start_s, end_s = range_part.split("-", 1)
        start_s, end_s = start_s.strip(), end_s.strip()
        if start_s.isdigit() and end_s.isdigit():
            return (int(start_s), int(end_s), total)
    return (None, None, total)


def _parse_content_range_total(headers) -> int | None:
    """Total length from Content-Range ("bytes 0-3/1069288640" / "bytes */1069288640")."""
    return _parse_content_range(headers)[2]


def _parse_retry_after(headers) -> float | None:
    value = headers.get("Retry-After") if headers else None
    if not value:
        return None
    try:
        delay = float(value.strip())
    except ValueError:
        return None
    return max(0.0, delay)


def _part_has_valid_magic(part: Path, magic: bytes | None) -> bool:
    if not magic:
        return True
    try:
        if part.stat().st_size < len(magic):
            return False
        with open(part, "rb") as handle:
            return handle.read(len(magic)) == magic
    except OSError:
        return False


def _probe_remote_size(url: str, timeout: float) -> int | None:
    """Ask for byte 0-0 to learn remote file size when an HTTP 416 omits Content-Range."""
    try:
        response = urlopen(
            Request(url, headers={"User-Agent": "RealtimeSubtitle", "Range": "bytes=0-0"}),
            timeout=timeout,
        )
    except Exception:
        return None
    with response:
        if (response.headers.get_content_type() or "") == "text/html":
            return None
        _, _, cr_total = _parse_content_range(response.headers)
        if cr_total is not None:
            return cr_total
        status = getattr(response, "status", None) or response.getcode()
        if status == 200:
            length = response.headers.get("Content-Length")
            if length and length.isdigit():
                return int(length)
    return None


def _retry_delay(no_progress_failures: int, made_progress: bool, retry_after: float | None = None) -> float:
    base = float(_DOWNLOAD_RETRY_BASE_DELAY_SEC)
    if base <= 0:
        return 0.0
    max_delay = max(base, float(_DOWNLOAD_RETRY_MAX_DELAY_SEC))
    if retry_after is not None:
        return min(retry_after, max(max_delay, 15.0))
    if made_progress or no_progress_failures <= 1:
        return min(base, max_delay)
    return min(base * (2 ** (no_progress_failures - 1)), max_delay)


def _wait_retry_backoff(delay: float, stage: str) -> None:
    if _download_cancel.is_set():
        raise DownloadCancelled(stage)
    if delay <= 0:
        return
    if _download_cancel.wait(delay):
        raise DownloadCancelled(stage)


def _verify_download(path: Path, expected_bytes: int | None, magic: bytes | None) -> None:
    actual = path.stat().st_size
    if expected_bytes is not None and actual != expected_bytes:
        raise OSError(f"size mismatch: expected {expected_bytes} bytes, got {actual}")
    if magic:
        with open(path, "rb") as handle:
            if handle.read(len(magic)) != magic:
                raise OSError("unexpected file header (error page or blocked by a gateway?)")


def _verify_or_discard(part: Path, expected_bytes: int | None, magic: bytes | None) -> None:
    try:
        _verify_download(part, expected_bytes, magic)
    except OSError:
        # Corrupt content cannot be resumed; delete so the next try starts over.
        part.unlink(missing_ok=True)
        raise


def _stream_download(url: str, dest: Path, stage: str, progress_callback=None,
                     timeout: float = 30.0, *, sha256: str | None = None) -> None:
    """Download to dest.part (resumable), verify, then rename to dest.

    Transient network drops, timeouts, and premature EOFs automatically retry
    in place using HTTP Range requests without discarding dest.part. A cancelled
    or exhausted download also leaves dest.part behind so the next attempt (or
    fallback mirror) resumes from the saved offset. Only corrupt content
    (wrong file header, oversized partial, or sha256 mismatch) deletes it.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    magic = _FILE_MAGIC.get(dest.suffix.lower())
    had_initial_part = part.is_file() and part.stat().st_size > 0
    restarted_stale_part = False
    expected_total: int | None = None
    no_progress_failures = 0
    total_retries = 0

    def _schedule_retry(error: Exception, before_done: int, current_done: int,
                        retry_after: float | None = None) -> None:
        nonlocal no_progress_failures, total_retries
        if _download_cancel.is_set():
            raise DownloadCancelled(stage)
        made_progress = current_done > before_done
        if made_progress:
            no_progress_failures = 0
        else:
            no_progress_failures += 1
        total_retries += 1
        if (
            no_progress_failures > _DOWNLOAD_MAX_NO_PROGRESS_RETRIES
            or total_retries > _DOWNLOAD_MAX_TOTAL_RETRIES
        ):
            raise error
        delay = _retry_delay(no_progress_failures, made_progress, retry_after)
        attempt_label = total_retries if made_progress else no_progress_failures
        attempt_cap = _DOWNLOAD_MAX_TOTAL_RETRIES if made_progress else _DOWNLOAD_MAX_NO_PROGRESS_RETRIES
        logger.warning(
            "%s: network interruption at %.1f MB (%s); resuming in %.1fs (retry %d/%d)",
            stage,
            current_done / (1024 * 1024),
            error,
            delay,
            attempt_label,
            attempt_cap,
        )
        _set_download_state(retrying=True, retry_attempt=no_progress_failures or 1)
        _wait_retry_backoff(delay, stage)

    try:
        while True:
            if _download_cancel.is_set():
                raise DownloadCancelled(stage)

            done = part.stat().st_size if part.is_file() else 0
            if done > 0 and magic and not _part_has_valid_magic(part, magic):
                logger.warning("%s: existing partial file has invalid header, restarting from 0", stage)
                part.unlink(missing_ok=True)
                done = 0
                had_initial_part = False

            before_done = done
            headers = {"User-Agent": "RealtimeSubtitle"}
            if done:
                headers["Range"] = f"bytes={done}-"
                logger.info("Resuming %s at %.1f MB", stage, done / (1024 * 1024))

            try:
                response = urlopen(Request(url, headers=headers), timeout=timeout)
            except HTTPError as exc:
                try:
                    if exc.code == 416 and done:
                        # Range past the end: .part is either complete or longer than the
                        # remote (stale/corrupt). Content-Range "bytes */<total>" tells which.
                        remote_total = _parse_content_range_total(exc.headers)
                        if remote_total is None:
                            remote_total = _probe_remote_size(url, timeout)
                        if remote_total is not None and done == remote_total:
                            _verify_or_discard(part, remote_total, magic)
                            if sha256 and _sha256_file(part) != sha256:
                                part.unlink(missing_ok=True)
                                if had_initial_part and not restarted_stale_part:
                                    logger.warning("%s: completed partial file failed sha256, restarting from 0", stage)
                                    restarted_stale_part = True
                                    had_initial_part = False
                                    expected_total = None
                                    no_progress_failures = 0
                                    continue
                                raise OSError("sha256 mismatch")
                            os.replace(part, dest)
                            _report(progress_callback, stage, done, done)
                            return
                        # Stale, oversized, or unverifiable partial on 416: discard and restart once.
                        part.unlink(missing_ok=True)
                        if not restarted_stale_part:
                            logger.warning(
                                "%s: discarding stale partial file after HTTP 416 and restarting from 0", stage
                            )
                            restarted_stale_part = True
                            had_initial_part = False
                            expected_total = None
                            no_progress_failures = 0
                            continue
                        raise
                    if exc.code in _TRANSIENT_HTTP_STATUS_CODES:
                        retry_after = _parse_retry_after(exc.headers)
                        _schedule_retry(exc, before_done, done, retry_after=retry_after)
                        continue
                    raise
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            except (URLError, HTTPException, TimeoutError, OSError) as exc:
                _schedule_retry(exc, before_done, done)
                continue

            read_error: Exception | None = None
            total: int | None = expected_total
            with response:
                status = getattr(response, "status", None) or response.getcode()
                if (response.headers.get_content_type() or "") == "text/html":
                    # Binary weights are never served as HTML: this is a portal/gateway page.
                    raise OSError(f"{stage}: got an HTML page (blocked by a network gateway?)")

                cr_start, _cr_end, cr_total = _parse_content_range(response.headers)
                length = response.headers.get("Content-Length")
                content_length = int(length) if length and length.isdigit() else None

                restart_from_zero = False
                if done:
                    if status == 206:
                        if cr_start is not None and cr_start != done:
                            if cr_start == 0:
                                logger.info("%s: server started range at byte 0, restarting", stage)
                                restart_from_zero = True
                            else:
                                read_error = OSError(
                                    f"{stage}: unexpected Content-Range start {cr_start} (expected {done})"
                                )
                        if read_error is None:
                            if cr_total is not None:
                                total = cr_total
                            elif content_length is not None:
                                total = (0 if restart_from_zero else done) + content_length
                            else:
                                total = expected_total
                    else:
                        logger.info("%s: server ignored the range request, restarting", stage)
                        restart_from_zero = True
                        total = content_length
                else:
                    total = cr_total if (status == 206 and cr_total is not None) else content_length

                if read_error is None and expected_total is not None and total is not None and total != expected_total:
                    if not restart_from_zero and not restarted_stale_part:
                        logger.warning(
                            "%s: remote size changed (%d -> %d bytes), restarting from 0",
                            stage, expected_total, total,
                        )
                        part.unlink(missing_ok=True)
                        restarted_stale_part = True
                        had_initial_part = False
                        expected_total = total
                        no_progress_failures = 0
                        continue
                    raise OSError(f"{stage}: remote size mismatch ({expected_total} != {total})")
                if read_error is None and total is not None:
                    expected_total = total

                if read_error is None:
                    first_chunk = b""
                    if restart_from_zero:
                        # Peek the first chunk before truncating an existing .part file so a
                        # disguised non-HTML error body or dropped stream cannot wipe progress.
                        try:
                            first_chunk = response.read(_DOWNLOAD_READ_CHUNK_BYTES)
                        except (URLError, HTTPException, TimeoutError, OSError) as exc:
                            read_error = exc
                        else:
                            if not first_chunk:
                                read_error = OSError(f"{stage}: empty response when restarting download")
                            elif magic and len(first_chunk) >= len(magic) and not first_chunk.startswith(magic):
                                raise OSError("unexpected file header (error page or blocked by a gateway?)")

                if read_error is None:
                    mode = "wb" if (restart_from_zero or done == 0) else "ab"
                    if restart_from_zero:
                        done = 0
                    _set_download_state(retrying=False, retry_attempt=0)
                    _report(progress_callback, stage, done, total)
                    last_report = time.monotonic()
                    with open(part, mode) as handle:
                        if first_chunk:
                            handle.write(first_chunk)
                            done += len(first_chunk)
                            now = time.monotonic()
                            if now - last_report >= _PROGRESS_INTERVAL_SEC:
                                last_report = now
                                _report(progress_callback, stage, done, total)
                        while True:
                            if _download_cancel.is_set():
                                raise DownloadCancelled(stage)
                            try:
                                chunk = response.read(_DOWNLOAD_READ_CHUNK_BYTES)
                            except (URLError, HTTPException, TimeoutError, OSError) as exc:
                                read_error = exc
                                break
                            if not chunk:
                                break
                            if done == 0 and magic and len(chunk) >= len(magic) and not chunk.startswith(magic):
                                handle.close()
                                part.unlink(missing_ok=True)
                                raise OSError("unexpected file header (error page or blocked by a gateway?)")
                            handle.write(chunk)
                            done += len(chunk)
                            now = time.monotonic()
                            if now - last_report >= _PROGRESS_INTERVAL_SEC:
                                last_report = now
                                _report(progress_callback, stage, done, total)
                        handle.flush()

            actual = part.stat().st_size if part.is_file() else 0
            done = actual
            _report(progress_callback, stage, done, total)

            if read_error is not None:
                _schedule_retry(read_error, before_done, done)
                continue

            if total is not None and actual < total:
                # Premature EOF (TCP/TLS closed before Content-Length): keep .part and resume.
                _schedule_retry(
                    OSError(f"incomplete download: got {actual} of {total} bytes"),
                    before_done,
                    done,
                )
                continue

            _verify_or_discard(part, total, magic)
            if sha256 and _sha256_file(part) != sha256:
                part.unlink(missing_ok=True)
                if had_initial_part and not restarted_stale_part:
                    logger.warning("%s: resumed partial file failed sha256, restarting from 0", stage)
                    restarted_stale_part = True
                    had_initial_part = False
                    expected_total = None
                    no_progress_failures = 0
                    continue
                raise OSError("sha256 mismatch")
            os.replace(part, dest)
            return
    finally:
        _set_download_state(retrying=False, retry_attempt=0)


def _download_file(url: str, dest: Path, stage: str, progress_callback=None) -> None:
    logger.info("Downloading %s", stage)
    _stream_download(url, dest, stage, progress_callback)


def _linux_llama_archive_name(tag: str) -> str:
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return f"llama-{tag}-bin-ubuntu-vulkan-x64.tar.gz"
    if machine in ("aarch64", "arm64"):
        return f"llama-{tag}-bin-ubuntu-vulkan-arm64.tar.gz"
    raise RuntimeError(f"Unsupported Linux architecture for automatic llama.cpp download: {machine}")


def _download_linux_llama_runtime(destination: Path, progress_callback=None) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    archive_name = _linux_llama_archive_name(LLAMA_CPP_TAG)
    archive_path = MODELS_DIR / archive_name
    _download_file(
        LLAMA_CPP_RELEASE_URL_TEMPLATE.format(tag=LLAMA_CPP_TAG, filename=archive_name),
        archive_path,
        "llama-runtime",
        progress_callback,
    )
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                name = os.path.basename(member.name)
                if not name or ".so" not in name:
                    continue
                target = destination / name
                if member.issym():
                    link_target = os.path.basename(member.linkname)
                    if not link_target or "/" in link_target or "\\" in link_target:
                        continue
                    target.unlink(missing_ok=True)
                    os.symlink(link_target, target)
                elif member.isreg():
                    source = archive.extractfile(member)
                    if source is None:
                        continue
                    with source, open(target, "wb") as out_handle:
                        shutil.copyfileobj(source, out_handle)
    finally:
        archive_path.unlink(missing_ok=True)


def _download_llama_runtime(destination: Path, progress_callback=None) -> None:
    if _runtime_ready(destination):
        return
    if sys.platform.startswith("linux"):
        _download_linux_llama_runtime(destination, progress_callback)
        return
    if sys.platform != "win32":
        raise RuntimeError("Automatic llama.cpp runtime download is only supported on Windows and Linux")
    destination.mkdir(parents=True, exist_ok=True)
    tag = LLAMA_CPP_TAG
    archive_path = MODELS_DIR / LLAMA_RUNTIME_ZIP
    try:
        _download_hf_file(
            LOCAL_RUNTIME_REPO, LLAMA_RUNTIME_ZIP, archive_path, "llama-runtime", progress_callback,
            revision=LOCAL_RUNTIME_REVISION, sha256=LLAMA_RUNTIME_ZIP_SHA256,
        )
    except DownloadCancelled:
        raise
    except Exception as exc:
        logger.warning("llama.cpp runtime download from HF failed, trying GitHub: %s", exc)
        archive_path = MODELS_DIR / f"llama-cpp-vulkan-{tag}.zip"
        _download_file(
            LLAMA_CPP_RELEASE_URL_TEMPLATE.format(tag=tag, filename=f"llama-{tag}-bin-win-vulkan-x64.zip"),
            archive_path, "llama-runtime", progress_callback,
        )
    with zipfile.ZipFile(archive_path, "r") as archive:
        for member in archive.namelist():
            name = os.path.basename(member)
            if not name:
                continue
            if name in _runtime_names() or (
                name.endswith(".dll") and name.startswith(("ggml-", "libomp"))
            ):
                with archive.open(member) as source, open(destination / name, "wb") as target:
                    shutil.copyfileobj(source, target)
    archive_path.unlink(missing_ok=True)
    (MODELS_DIR / (LLAMA_RUNTIME_ZIP + ".part")).unlink(missing_ok=True)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_DOWNLOAD_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_hf_file(repo_id: str, filename: str, dest: Path, stage: str, progress_callback=None,
                      *, revision: str = "main", sha256: str | None = None) -> None:
    failures: list[str] = []
    for endpoint in _ordered_hf_endpoints(repo_id, filename, progress_callback):
        host = urlparse(endpoint).netloc or endpoint
        try:
            logger.info("Downloading %s from %s", filename, host)
            _stream_download(
                _hf_file_url(endpoint, repo_id, filename, revision),
                dest,
                stage,
                progress_callback,
                sha256=sha256,
            )
            return
        except DownloadCancelled:
            raise
        except Exception as exc:
            logger.warning("%s download from %s failed: %s", filename, host, exc)
            failures.append(f"{host}: {exc}")
    raise RuntimeError(f"{filename} download failed (" + "; ".join(failures) + ")")


def download_qwen3_asr(progress_callback=None) -> None:
    variant = qwen3_asr_variant()
    model_dir = MODELS_DIR / QWEN3_ASR_DIR_NAME
    model_dir.mkdir(parents=True, exist_ok=True)
    _ensure_llama_runtime(progress_callback)
    for key, stage in (("mmproj", "qwen3-asr-encoder"), ("decoder", "qwen3-asr")):
        filename = variant[key]
        dest = model_dir / filename
        if not dest.is_file():
            _download_hf_file(
                variant["repo"], filename, dest, stage, progress_callback,
                revision=variant["revision"], sha256=variant["sha256"].get(filename),
            )


def _ensure_llama_runtime(progress_callback=None) -> None:
    # Qwen3-ASR and Hy-MT2 share one llama.cpp runtime; whichever is
    # downloaded first brings it along.
    if not _runtime_ready(qwen_llama_bin_dir()):
        _download_llama_runtime(MODELS_DIR / QWEN_LLAMA_VULKAN_BIN_DIR_NAME, progress_callback)


def _transcribe_archive_spec() -> tuple[str, str]:
    if sys.platform == "win32":
        return TRANSCRIBE_CPP_WIN_ARCHIVE, TRANSCRIBE_CPP_WIN_SHA256
    if sys.platform.startswith("linux"):
        machine = platform.machine().lower()
        if machine in ("x86_64", "amd64"):
            return TRANSCRIBE_CPP_LINUX_X86_64_ARCHIVE, TRANSCRIBE_CPP_LINUX_X86_64_SHA256
        if machine in ("aarch64", "arm64"):
            return TRANSCRIBE_CPP_LINUX_AARCH64_ARCHIVE, TRANSCRIBE_CPP_LINUX_AARCH64_SHA256
        raise RuntimeError(
            f"Unsupported Linux architecture for automatic transcribe.cpp download: {machine}"
        )
    raise RuntimeError(
        "Automatic transcribe.cpp runtime download is only supported on Windows and Linux"
    )


def _extract_transcribe_archive(archive_path: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive.getmembers():
            name = os.path.basename(member.name)
            if not name or "/" in name or "\\" in name:
                continue
            if sys.platform == "win32":
                wanted = name.lower().endswith(".dll") or name == "contract.json"
            else:
                wanted = ".so" in name or name == "contract.json"
            if not wanted:
                continue
            target = destination / name
            if member.issym():
                link_target = os.path.basename(member.linkname)
                if not link_target or "/" in link_target or "\\" in link_target:
                    continue
                target.unlink(missing_ok=True)
                os.symlink(link_target, target)
            elif member.isreg():
                source = archive.extractfile(member)
                if source is None:
                    continue
                if target.is_symlink():
                    target.unlink(missing_ok=True)
                with source, open(target, "wb") as out_handle:
                    shutil.copyfileobj(source, out_handle)
                if sys.platform != "win32" and ".so" in name:
                    try:
                        os.chmod(target, 0o755)
                    except OSError:
                        pass


def _download_transcribe_runtime(destination: Path, progress_callback=None) -> None:
    if _transcribe_runtime_ready(destination):
        return
    archive_name, expected_sha256 = _transcribe_archive_spec()
    archive_path = MODELS_DIR / archive_name
    downloaded = False
    try:
        _download_hf_file(
            LOCAL_RUNTIME_REPO,
            archive_name,
            archive_path,
            "transcribe-runtime",
            progress_callback,
            revision=TRANSCRIBE_RUNTIME_REVISION,
            sha256=expected_sha256,
        )
        downloaded = True
    except DownloadCancelled:
        raise
    except Exception as exc:
        logger.warning(
            "transcribe.cpp runtime download from HF failed, trying GitHub: %s", exc
        )
        archive_path.unlink(missing_ok=True)
        (MODELS_DIR / (archive_name + ".part")).unlink(missing_ok=True)
    if not downloaded:
        url = TRANSCRIBE_CPP_RELEASE_URL_TEMPLATE.format(
            tag=TRANSCRIBE_CPP_RELEASE_TAG,
            filename=archive_name,
        )
        _stream_download(
            url,
            archive_path,
            "transcribe-runtime",
            progress_callback,
            sha256=expected_sha256,
        )
    try:
        _extract_transcribe_archive(archive_path, destination)
    finally:
        archive_path.unlink(missing_ok=True)
        (MODELS_DIR / (archive_name + ".part")).unlink(missing_ok=True)


def _ensure_transcribe_runtime(progress_callback=None) -> None:
    if not _transcribe_runtime_ready(transcribe_bin_dir()):
        _download_transcribe_runtime(
            MODELS_DIR / TRANSCRIBE_VULKAN_BIN_DIR_NAME, progress_callback
        )


def download_cohere_transcribe_2(progress_callback=None) -> None:
    model_dir = MODELS_DIR / COHERE_TRANSCRIBE_2_DIR_NAME
    model_dir.mkdir(parents=True, exist_ok=True)
    _ensure_transcribe_runtime(progress_callback)
    if get_cohere_transcribe_2_model_path() is None:
        dest = model_dir / COHERE_TRANSCRIBE_2_MODEL_FILE
        _download_hf_file(
            COHERE_TRANSCRIBE_2_REPO_ID,
            COHERE_TRANSCRIBE_2_MODEL_FILE,
            dest,
            "cohere-transcribe-2",
            progress_callback,
            revision=COHERE_TRANSCRIBE_2_REVISION,
            sha256=COHERE_TRANSCRIBE_2_MODEL_SHA256,
        )


def prepare_engine(engine: str, progress_callback=None) -> None:
    canonical = normalize_asr_model(engine)
    if canonical == "qwen3-asr":
        if not is_qwen3_asr_ready():
            download_qwen3_asr(progress_callback)
        return
    if canonical == "cohere-transcribe-2":
        if not is_cohere_transcribe_2_ready():
            download_cohere_transcribe_2(progress_callback)
        return
    raise ValueError(f"Unknown local ASR engine: {engine}")


def is_translation_model_downloadable(model_id: str) -> bool:
    normalized = normalize_translation_model(model_id) or model_id
    spec = TRANSLATION_MODEL_SPECS.get(normalized)
    if spec is None:
        return False
    return bool(str(spec.get("hf_repo") or "").strip() and str(spec.get("hf_filename") or "").strip())


def download_translation_model(model_id: str, progress_callback=None) -> None:
    """Common downloader for any built-in local translation model."""
    normalized = normalize_translation_model(model_id) or model_id
    spec = TRANSLATION_MODEL_SPECS.get(normalized)
    if spec is None:
        raise ValueError(f"Unknown local translation model: {model_id}")
    if get_translation_model_path(normalized) is None:
        hf_repo = str(spec.get("hf_repo") or "").strip()
        hf_filename = str(spec.get("hf_filename") or "").strip()
        if not hf_repo or not hf_filename:
            display_name = LOCAL_INFERENCE_DISPLAY_NAMES.get(normalized, normalized)
            raise ModelNotDownloadable(f"{display_name} download is not available yet")
        dest = MODELS_DIR / spec["dir_name"] / hf_filename
        _download_hf_file(
            hf_repo,
            hf_filename,
            dest,
            normalized,
            progress_callback,
            revision=str(spec.get("hf_revision") or "main"),
            sha256=spec.get("hf_sha256"),
        )
    _ensure_llama_runtime(progress_callback)


def download_hymt2(progress_callback=None) -> None:
    """Download the Hy-MT2 GGUF from the endpoint the source probe picked."""
    download_translation_model("hymt2", progress_callback)


def _resolve_component(component: str) -> tuple[str, str]:
    raw = str(component or "").strip().lower()
    asr_model = normalize_asr_model(raw)
    if asr_model is not None:
        return ("asr", asr_model)
    normalized = normalize_translation_model(raw)
    if normalized and normalized in TRANSLATION_MODEL_SPECS:
        return ("translation", normalized)
    raise ValueError(f"Unknown local model component: {component}")


def run_download(component: str) -> None:
    """Run one component download, publishing progress for the UI.

    Only one download runs at a time; raises DownloadBusy otherwise.
    """
    kind, canonical = _resolve_component(component)
    if kind == "translation" and get_translation_model_path(canonical) is None:
        if not is_translation_model_downloadable(canonical):
            display_name = LOCAL_INFERENCE_DISPLAY_NAMES.get(canonical, canonical)
            raise ModelNotDownloadable(f"{display_name} download is not available yet")
    if not _download_lock.acquire(blocking=False):
        raise DownloadBusy(get_download_progress().get("component") or "")
    try:
        _download_cancel.clear()
        _set_download_state(
            active=True, component=canonical, stage=None, done=0, total=None,
            error=None, cancelled=False, retrying=False, retry_attempt=0,
        )

        def progress(stage, done, total):
            _set_download_state(stage=stage, done=int(done), total=total)

        try:
            if kind == "asr":
                prepare_engine(canonical, progress)
            else:
                download_translation_model(canonical, progress)
        except DownloadCancelled:
            _set_download_state(cancelled=True)
            raise
        except Exception as exc:
            _set_download_state(error=str(exc))
            raise
    finally:
        _set_download_state(active=False, retrying=False, retry_attempt=0)
        _download_cancel.clear()
        _download_lock.release()


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for root_dir, _dirs, files in os.walk(path):
        for name in files:
            file_path = Path(root_dir) / name
            try:
                if not file_path.is_symlink():
                    total += file_path.stat().st_size
            except OSError:
                continue
    return total


def _managed_dir_names() -> tuple[str, ...]:
    names = [
        QWEN3_ASR_DIR_NAME,
        COHERE_TRANSCRIBE_2_DIR_NAME,
        QWEN_LLAMA_VULKAN_BIN_DIR_NAME,
        TRANSCRIBE_VULKAN_BIN_DIR_NAME,
        f"transcribe_vulkan_v{TRANSCRIBE_CPP_VERSION}",
        LEGACY_QWEN3_ASR_DIR_NAME,
        LEGACY_RUNTIME_DIR_NAME,
        NEMOTRON_BOUNDARY_DIR_NAME,
        "huggingface",
    ]
    for spec in TRANSLATION_MODEL_SPECS.values():
        dir_name = spec["dir_name"]
        if dir_name not in names:
            names.append(dir_name)
    return tuple(names)


def _managed_top_level_files(base_dir: Path) -> list[Path]:
    if not base_dir.is_dir():
        return []
    found: list[Path] = []
    seen: set[Path] = set()
    patterns = (
        *LEGACY_ARCHIVE_PATTERNS,
        f"{LLAMA_RUNTIME_ZIP}*",
        f"transcribe-native-{TRANSCRIBE_CPP_VERSION}-*",
        f"transcribe-native-{TRANSCRIBE_CPP_WIN_VERSION}-*",
    )
    for pattern in patterns:
        for path in base_dir.glob(pattern):
            if path.is_file() and not path.is_symlink() and path not in seen:
                seen.add(path)
                found.append(path)
    return found


def _managed_entries(base_dir: Path) -> list[Path]:
    entries: list[Path] = []
    for name in _managed_dir_names():
        candidate = base_dir / name
        if candidate.is_dir():
            entries.append(candidate)
    entries.extend(_managed_top_level_files(base_dir))
    return entries


def _managed_bytes(base_dir: Path | None = None) -> int:
    root = (base_dir or MODELS_DIR).resolve()
    return sum(_dir_size_bytes(entry) for entry in _managed_entries(root))


def _persist_models_dir(target: Path) -> None:
    import realtime_subtitle.core.local_store as local_store

    default_dir = _default_models_dir().resolve()
    if target.resolve() == default_dir:
        local_store.merge(removals=[MODELS_DIR_STORE_KEY])
    else:
        local_store.merge(updates={MODELS_DIR_STORE_KEY: str(target.resolve())})


def _validate_target_models_dir(new_dir: str | Path) -> Path:
    raw = str(new_dir or "").strip()
    if not raw:
        raise ValueError("Model directory path cannot be empty")
    target = Path(os.path.expandvars(os.path.expanduser(raw))).resolve()
    if target.exists() and not target.is_dir():
        raise ValueError(f"Path is not a directory: {target}")
    return target


def set_models_dir(new_dir: str | Path, *, persist: bool = True) -> dict:
    """Switch MODELS_DIR without moving existing files."""
    global MODELS_DIR
    if _download_lock.locked():
        raise DownloadBusy("Cannot change model directory while a download is running")
    if is_models_dir_env_override():
        raise RuntimeError("Model directory is locked by REALTIME_SUBTITLE_LOCAL_MODELS_DIR")
    target = _validate_target_models_dir(new_dir)
    target.mkdir(parents=True, exist_ok=True)
    previous = MODELS_DIR.resolve()
    MODELS_DIR = target
    old_hf = str((previous / "huggingface").resolve())
    if not os.environ.get("HF_HOME") or os.environ.get("HF_HOME") == old_hf:
        os.environ["HF_HOME"] = str((target / "huggingface").resolve())
    if persist:
        _persist_models_dir(target)
    return {"models_dir": str(target)}


def _move_file_preserving(src_file: Path, dst_file: Path) -> tuple[int, str | None]:
    """Move one file across same or different drives.

    If copying succeeds but unlinking the source fails (e.g. a loaded DLL on
    Windows), keeps the copy at dst_file and reports the source filename.
    """
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    size = src_file.stat().st_size
    try:
        os.replace(src_file, dst_file)
        return size, None
    except OSError:
        # Cross-device link or locked source file: copy to temp then replace.
        tmp_dst = dst_file.with_name(dst_file.name + ".moving")
        try:
            shutil.copy2(src_file, tmp_dst)
            os.replace(tmp_dst, dst_file)
        finally:
            if tmp_dst.exists():
                tmp_dst.unlink(missing_ok=True)
        try:
            src_file.unlink()
            return size, None
        except OSError as exc:
            logger.warning("Copied %s to %s but could not remove original: %s", src_file, dst_file, exc)
            return size, src_file.name


def move_models_dir(new_dir: str | Path, *, persist: bool = True) -> dict:
    """Move all managed local model/runtime files from MODELS_DIR to new_dir and switch to it."""
    global MODELS_DIR
    if _download_lock.locked():
        raise DownloadBusy("Cannot move model directory while a download is running")
    if is_models_dir_env_override():
        raise RuntimeError("Model directory is locked by REALTIME_SUBTITLE_LOCAL_MODELS_DIR")
    src = MODELS_DIR.resolve()
    dst = _validate_target_models_dir(new_dir)
    if src == dst:
        return {"models_dir": str(dst), "moved_bytes": 0, "moved_items": [], "failed": []}
    if dst.is_relative_to(src):
        raise ValueError("Target directory cannot be inside the current model directory")

    entries = _managed_entries(src)
    needed_bytes = sum(_dir_size_bytes(entry) for entry in entries)
    dst_probe = dst
    while not dst_probe.exists() and dst_probe.parent != dst_probe:
        dst_probe = dst_probe.parent
    same_device = False
    try:
        same_device = src.exists() and os.stat(src).st_dev == os.stat(dst_probe).st_dev
    except OSError:
        same_device = False
    if not same_device and needed_bytes > 0:
        try:
            free = int(shutil.disk_usage(dst_probe).free)
            if free < needed_bytes:
                raise OSError(
                    f"Not enough free disk space at destination (need {needed_bytes} bytes, free {free} bytes)"
                )
        except OSError:
            raise

    dst.mkdir(parents=True, exist_ok=True)
    moved_bytes = 0
    moved_items: list[str] = []
    failed: list[str] = []

    for entry in entries:
        if entry.is_file():
            try:
                size, leftover = _move_file_preserving(entry, dst / entry.name)
                moved_bytes += size
                moved_items.append(entry.name)
                if leftover:
                    failed.append(leftover)
            except OSError as exc:
                logger.warning("Failed to move %s: %s", entry, exc)
                failed.append(entry.name)
            continue

        item_moved = False
        for root_dir, _dirs, files in os.walk(entry):
            rel_dir = Path(root_dir).relative_to(src)
            for name in files:
                src_file = Path(root_dir) / name
                if src_file.is_symlink():
                    continue
                dst_file = dst / rel_dir / name
                try:
                    size, leftover = _move_file_preserving(src_file, dst_file)
                    moved_bytes += size
                    item_moved = True
                    if leftover:
                        failed.append(leftover)
                except OSError as exc:
                    logger.warning("Failed to move %s: %s", src_file, exc)
                    failed.append(src_file.name)
        if item_moved:
            moved_items.append(entry.name)
        # Clean up emptied subdirectories inside the moved managed folder.
        for root_dir, _dirs, _files in os.walk(entry, topdown=False):
            try:
                Path(root_dir).rmdir()
            except OSError:
                pass

    MODELS_DIR = dst
    old_hf = str((src / "huggingface").resolve())
    if not os.environ.get("HF_HOME") or os.environ.get("HF_HOME") == old_hf:
        os.environ["HF_HOME"] = str((dst / "huggingface").resolve())
    if persist:
        _persist_models_dir(dst)
    return {
        "models_dir": str(dst),
        "moved_bytes": moved_bytes,
        "moved_items": moved_items,
        "failed": failed,
    }


def delete_local_model(component: str) -> dict:
    """Delete downloaded weights for one local model (or legacy files)."""
    if _download_lock.locked():
        raise DownloadBusy("Cannot delete models while a download is running")
    raw = str(component or "").strip().lower()
    if raw == "legacy":
        result = remove_legacy_files()
        return {"component": "legacy", **result}

    kind, canonical = _resolve_component(raw)
    if kind == "asr":
        asr_dir = QWEN3_ASR_DIR_NAME if canonical == "qwen3-asr" else COHERE_TRANSCRIBE_2_DIR_NAME
        target_dir = MODELS_DIR.resolve() / asr_dir
    else:
        target_dir = MODELS_DIR.resolve() / TRANSLATION_MODEL_SPECS[canonical]["dir_name"]

    removed_bytes = 0
    failed: list[str] = []
    if target_dir.is_dir():
        for path in sorted(target_dir.iterdir()):
            if not path.is_file() or path.is_symlink():
                continue
            name_lower = path.name.lower()
            if not (name_lower.endswith(".gguf") or name_lower.endswith(".part") or name_lower.endswith(".onnx")):
                continue
            try:
                size = path.stat().st_size
                path.unlink()
                removed_bytes += size
            except OSError as exc:
                logger.warning("Could not delete %s: %s", path, exc)
                failed.append(path.name)
        try:
            target_dir.rmdir()
        except OSError:
            pass
    return {"component": canonical, "removed_bytes": removed_bytes, "failed": failed}


def get_engine_status(engine: str) -> dict:
    canonical = normalize_asr_model(engine)
    if canonical is None:
        raise ValueError(f"Unknown local ASR engine: {engine}")
    model_path = get_local_model_path(canonical)
    if canonical == "qwen3-asr":
        runtime_path = qwen_llama_bin_dir()
        runtime_ready = _runtime_ready(runtime_path)
        install_dir = (MODELS_DIR / QWEN3_ASR_DIR_NAME).resolve()
    else:
        runtime_path = transcribe_bin_dir()
        runtime_ready = _transcribe_runtime_ready(runtime_path)
        install_dir = (MODELS_DIR / COHERE_TRANSCRIBE_2_DIR_NAME).resolve()
    disk_bytes = _dir_size_bytes(install_dir)
    if disk_bytes == 0 and model_path:
        p = Path(model_path)
        if p.is_file():
            try:
                disk_bytes = p.stat().st_size
            except OSError:
                disk_bytes = 0
    return {
        "engine": canonical,
        "display_name": LOCAL_INFERENCE_DISPLAY_NAMES[canonical],
        "ready": is_asr_cached(canonical),
        "model_ready": bool(model_path),
        "model_path": model_path,
        "install_dir": str(install_dir),
        "disk_bytes": disk_bytes,
        "downloadable": True,
        "default": canonical == DEFAULT_ASR_MODEL,
        "runtime_ready": runtime_ready,
        "runtime_path": str(runtime_path),
        "vad_ready": is_firered_vad_cached(),
        "vad_path": str(firered_vad_onnx_path()),
        "runtime_issues": get_engine_runtime_issues(canonical),
        "estimated_bytes": _MODEL_SIZE_BYTES[canonical],
        "estimated_vram_bytes": _MODEL_VRAM_BYTES[canonical],
    }


def get_selected_asr_status(model_id: str | None = None) -> dict:
    selected = normalize_asr_model(model_id) if model_id else None
    return get_engine_status(selected or get_selected_asr_model())


def get_translation_model_status(model_id: str) -> dict:
    normalized = normalize_translation_model(model_id) or model_id
    spec = TRANSLATION_MODEL_SPECS.get(normalized)
    if spec is None:
        raise ValueError(f"Unknown local translation model: {model_id}")
    path = get_translation_model_path(normalized)
    runtime_path = qwen_llama_bin_dir()
    install_dir = (MODELS_DIR / spec["dir_name"]).resolve()
    disk_bytes = _dir_size_bytes(install_dir)
    if disk_bytes == 0 and path is not None and path.is_file():
        try:
            disk_bytes = path.stat().st_size
        except OSError:
            disk_bytes = 0
    return {
        "engine": normalized,
        "display_name": LOCAL_INFERENCE_DISPLAY_NAMES[normalized],
        "ready": path is not None and _runtime_ready(runtime_path),
        "model_ready": path is not None,
        "model_path": str(path) if path else None,
        "runtime_ready": _runtime_ready(runtime_path),
        "runtime_path": str(runtime_path),
        "runtime_issues": get_common_runtime_issues(),
        "install_dir": str(install_dir),
        "disk_bytes": disk_bytes,
        "downloadable": is_translation_model_downloadable(normalized),
        "default": bool(spec.get("default", False)),
        "estimated_bytes": spec["estimated_bytes"],
        "estimated_vram_bytes": spec["estimated_vram_bytes"],
    }


def get_hymt2_status() -> dict:
    return get_translation_model_status("hymt2")


def get_selected_translation_status(model_id: str | None = None) -> dict:
    selected = normalize_translation_model(model_id) if model_id else None
    return get_translation_model_status(selected or get_selected_translation_model())


def _legacy_files() -> list[Path]:
    """Files left in MODELS_DIR by versions before the llama.cpp mtmd migration.

    Matched by name, so anything else in the folders stays.
    """
    found: list[Path] = []
    model_dir = MODELS_DIR / LEGACY_QWEN3_ASR_DIR_NAME
    found.extend(model_dir / name for name in LEGACY_QWEN3_ASR_FILES)
    runtime_dir = MODELS_DIR / LEGACY_RUNTIME_DIR_NAME
    if runtime_dir.is_dir():
        found.extend(
            path for path in runtime_dir.iterdir()
            if path.suffix.lower() in (".dll", ".so")
            and path.name.startswith(("ggml", "llama", "libggml", "libllama", "libomp"))
        )
    if MODELS_DIR.is_dir():
        found.extend(
            path for pattern in LEGACY_ARCHIVE_PATTERNS for path in MODELS_DIR.glob(pattern)
            if LLAMA_CPP_TAG not in path.name
        )
    return [path for path in found if path.is_file() and not path.is_symlink()]


def get_legacy_files_status() -> dict:
    files = _legacy_files()
    return {
        "bytes": sum(path.stat().st_size for path in files),
        "count": len(files),
        "models_dir": str(MODELS_DIR.resolve()),
    }


def remove_legacy_files() -> dict:
    """Delete the old model and runtime; a file still in use (old version running) stays."""
    removed_bytes = 0
    failed: list[str] = []
    for path in _legacy_files():
        try:
            size = path.stat().st_size
            path.unlink()
            removed_bytes += size
        except OSError as exc:
            logger.warning("Could not delete %s: %s", path, exc)
            failed.append(path.name)
    for name in (LEGACY_QWEN3_ASR_DIR_NAME, LEGACY_RUNTIME_DIR_NAME):
        try:
            (MODELS_DIR / name).rmdir()
        except OSError:
            pass  # missing, or holds files that are not ours
    return {"removed_bytes": removed_bytes, "failed": failed}


def models_dir_free_bytes() -> int | None:
    """Free space on the drive downloads land on; MODELS_DIR may not exist yet."""
    path = MODELS_DIR.resolve()
    while not path.exists() and path.parent != path:
        path = path.parent
    try:
        return int(shutil.disk_usage(path).free)
    except OSError:
        return None


def get_all_local_models_status() -> dict:
    asr = {engine_id: get_engine_status(engine_id) for engine_id in ASR_MODEL_ORDER}
    selected_asr_id = get_selected_asr_model()
    translation = {
        model_id: get_translation_model_status(model_id)
        for model_id in TRANSLATION_MODEL_ORDER
    }
    selected_id = get_selected_translation_model()
    legacy = get_legacy_files_status()
    managed = _managed_bytes()
    has_any_models = bool(
        any(entry.get("model_ready") for entry in asr.values())
        or any(entry.get("model_ready") for entry in translation.values())
        or legacy.get("count", 0) > 0
    )
    return {
        "models_dir": str(MODELS_DIR.resolve()),
        "default_models_dir": str(_default_models_dir().resolve()),
        "models_dir_env_override": is_models_dir_env_override(),
        "has_any_models": has_any_models,
        "has_movable_files": managed > 0,
        "managed_bytes": managed,
        "disk_free_bytes": models_dir_free_bytes(),
        "default_asr_model": DEFAULT_ASR_MODEL,
        "asr_order": list(ASR_MODEL_ORDER),
        "asr": asr,
        "asr_selected": asr[selected_asr_id],
        "default_translation_model": DEFAULT_TRANSLATION_MODEL,
        "translation_order": list(TRANSLATION_MODEL_ORDER),
        "translation": translation,
        "translation_selected": translation[selected_id],
        "legacy": legacy,
    }
