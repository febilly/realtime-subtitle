#!/usr/bin/env bash
# Zero-Drive parallel idempotent launcher for Realtime Subtitle remote inference on Colab GPU
# (Protocol v2 / mandatory Opus, default translation model: hymt3-1.8b).
#
# Phase 1 (parallel): apt libopus0 + uv pip deps + llama.cpp CUDA runtime + HF GGUF models + cloudflared
# Phase 2 (parallel): llama-server + server.py (Qwen3-ASR & Hy-MT warmup) + cloudflared quick tunnel
#
# Environment variables:
#   WORK_ROOT=/content/rs_colab
#   RUNTIME_ROOT=/content/rs_colab/runtime
#   MODELS_ROOT=/content/rs_colab/models
#   TRANSLATION_MODEL=hymt3-1.8b   # or hymt2 / hymt3-7b / index-translate
#   LLAMA_TAG=b11985
#   LLAMA_RUNTIME_MODE=colab       # colab (native CUDA 13.0 sm_75/80/89/90 on HF) | official (GitHub cuda-12.8)
#   LLAMA_CUDA_VARIANT=cuda-12.8   # used when LLAMA_RUNTIME_MODE=official
#   WS_HOST=127.0.0.1
#   WS_PORT=18775
#   LLAMA_PORT=18776
#   DAEMON_MODE=0                  # 1 = detach services and wait for health_ok + tunnel URL
#   WARMUP=1                       # 1 = preload/warm up ASR & MT on startup, 0 = --no-warmup
#   ENABLE_CF_TUNNEL=1             # 1 = start Cloudflare quick tunnel with auth token
#   REMOTE_AUTH_TOKEN=             # optional bearer token (auto-generated when ENABLE_CF_TUNNEL=1)
#   HF_TOKEN=                      # optional for private HF repos
#   MT_HF_REPO=                    # optional override HF repo for custom/private MT model
#   MT_HF_FILENAME=                # optional override GGUF filename for custom/private MT model

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK_ROOT="${WORK_ROOT:-${SCRIPT_DIR}}"
if [[ -d "${WORK_ROOT}/runtime/realtime_subtitle" ]]; then
  RUNTIME_ROOT="${RUNTIME_ROOT:-${WORK_ROOT}/runtime}"
else
  RUNTIME_ROOT="${RUNTIME_ROOT:-$(cd "${SCRIPT_DIR}/.." && pwd)}"
fi
MODELS_ROOT="${MODELS_ROOT:-${WORK_ROOT}/models}"
TRANSLATION_MODEL="${TRANSLATION_MODEL:-hymt3-1.8b}"
LLAMA_TAG="${LLAMA_TAG:-b11985}"
LLAMA_RUNTIME_MODE="${LLAMA_RUNTIME_MODE:-colab}"
LLAMA_CUDA_VARIANT="${LLAMA_CUDA_VARIANT:-cuda-12.8}"
WS_HOST="${WS_HOST:-127.0.0.1}"
WS_PORT="${WS_PORT:-18775}"
LLAMA_PORT="${LLAMA_PORT:-18776}"
LLAMA_CTX="${LLAMA_CTX:-4096}"
LLAMA_PARALLEL="${LLAMA_PARALLEL:-2}"
# Batch ready ASR requests without delaying the first one.
QWEN_WORKERS="${QWEN_WORKERS:-4}"
export REMOTE_QWEN_BATCH_WAIT_MS="${REMOTE_QWEN_BATCH_WAIT_MS:-${YAKUTAN_QWEN_BATCH_WAIT_MS:-0}}"
DAEMON_MODE="${DAEMON_MODE:-0}"
WARMUP="${WARMUP:-1}"
ENABLE_CF_TUNNEL="${ENABLE_CF_TUNNEL:-1}"
REMOTE_AUTH_TOKEN="${REMOTE_AUTH_TOKEN:-}"

if [[ "${ENABLE_CF_TUNNEL}" == "1" && -z "${REMOTE_AUTH_TOKEN}" ]]; then
  REMOTE_AUTH_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi

LLAMA_BIN_DIR="${LLAMA_BIN_DIR:-${MODELS_ROOT}/llama_vulkan_${LLAMA_TAG}}"
CUDA_LIB_DIR="/usr/local/cuda/lib64"
mkdir -p "${MODELS_ROOT}" "${LLAMA_BIN_DIR}" "${WORK_ROOT}/bin"

if command -v nvidia-smi >/dev/null 2>&1; then
  GPU_INFO="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -n 1 || true)"
  echo "[colab] GPU: ${GPU_INFO:-unknown}"
else
  echo "[colab] WARNING: nvidia-smi not found; running without NVIDIA GPU?" >&2
fi

stop_pid_file() {
  local pidfile="$1"
  if [[ -f "${pidfile}" ]]; then
    local old_pid
    old_pid="$(cat "${pidfile}" 2>/dev/null || true)"
    if [[ -n "${old_pid}" ]] && kill -0 "${old_pid}" 2>/dev/null; then
      kill "${old_pid}" 2>/dev/null || true
      for _ in $(seq 1 20); do
        kill -0 "${old_pid}" 2>/dev/null || break
        sleep 0.2
      done
      kill -9 "${old_pid}" 2>/dev/null || true
    fi
    rm -f "${pidfile}"
  fi
}

stop_pid_file /tmp/rs_cloudflared.pid
stop_pid_file /tmp/rs_server.pid
stop_pid_file /tmp/rs_llama.pid
rm -f /tmp/rs_cf_url.txt

# Phase 1: Run all independent preparation tasks in parallel
# (includes launching cloudflared early so tunnel registration & DNS propagation
# overlap completely with model downloads)
python3 - \
  "${RUNTIME_ROOT}" \
  "${SCRIPT_DIR}" \
  "${WORK_ROOT}" \
  "${MODELS_ROOT}" \
  "${LLAMA_BIN_DIR}" \
  "${TRANSLATION_MODEL}" \
  "${LLAMA_TAG}" \
  "${LLAMA_RUNTIME_MODE}" \
  "${LLAMA_CUDA_VARIANT}" \
  "${ENABLE_CF_TUNNEL}" \
  "${WS_PORT}" \
  "${REMOTE_AUTH_TOKEN}" <<'PY'
import concurrent.futures
import contextlib
import hashlib
import io
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

(
    runtime_root_s,
    service_dir_s,
    work_root_s,
    models_root_s,
    llama_bin_dir_s,
    mt_kind_raw,
    llama_tag,
    llama_runtime_mode,
    llama_cuda_variant,
    enable_cf_s,
    ws_port_s,
    remote_auth_token,
) = sys.argv[1:13]

runtime_root = Path(runtime_root_s)
service_dir = Path(service_dir_s)
work_root = Path(work_root_s)
models_root = Path(models_root_s)
llama_bin_dir = Path(llama_bin_dir_s)
enable_cf = enable_cf_s == "1"
ws_port = int(ws_port_s)

sys.path.insert(0, str(runtime_root))
sys.path.insert(0, str(service_dir))

with contextlib.redirect_stdout(io.StringIO()):
    from realtime_subtitle.local_inference.model_manager import (
        LOCAL_RUNTIME_REPO,
        QWEN3_ASR_DIR_NAME,
        QWEN3_ASR_VARIANTS,
        TRANSLATION_MODEL_SPECS,
    )
    from protocol import find_translation_gguf, normalize_model_kind

mt_kind = normalize_model_kind(mt_kind_raw)
hf_endpoint = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
hf_token = (os.environ.get("HF_TOKEN") or "").strip()

DEFAULT_COLAB_CUDA_ARCHIVE = "llama-b11985-bin-ubuntu-cuda-13.0-colab-x64-min.tar.gz"
DEFAULT_COLAB_CUDA_SHA256 = "d7ae7849a0eff6993559a99368077f2e970995b3f7eb7302a9cd7fcc4520b533"

COLAB_CUDA_ARCHIVE = os.environ.get(
    "COLAB_CUDA_ARCHIVE",
    f"llama-{llama_tag}-bin-ubuntu-cuda-13.0-colab-x64-min.tar.gz",
)
COLAB_CUDA_SHA256 = os.environ.get(
    "COLAB_CUDA_SHA256",
    DEFAULT_COLAB_CUDA_SHA256 if COLAB_CUDA_ARCHIVE == DEFAULT_COLAB_CUDA_ARCHIVE else "",
).strip()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def curl_download(url: str, dest: Path, *, auth_token: str = "") -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    cmd = ["curl", "-sfL", "--retry", "3", "--retry-delay", "2", "-o", str(tmp)]
    if auth_token:
        cmd.extend(["-H", f"Authorization: Bearer {auth_token}"])
    cmd.append(url)
    subprocess.run(cmd, check=True)
    tmp.replace(dest)


def ensure_hf_file(
    repo: str,
    revision: str,
    filename: str,
    dest: Path,
    expected_sha256: str | None = None,
) -> str:
    t0 = time.perf_counter()
    if dest.is_file() and dest.stat().st_size > 1_000_000:
        if expected_sha256:
            if sha256_file(dest) == expected_sha256:
                return f"{dest.name}: OK (cached, sha256 verified)"
        else:
            return f"{dest.name}: OK (cached)"
    url = f"{hf_endpoint}/{repo}/resolve/{revision}/{filename}"
    tmp = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["curl", "-sfL", "--retry", "3", "--retry-delay", "2", "-o", str(tmp)]
    if hf_token:
        cmd.extend(["-H", f"Authorization: Bearer {hf_token}"])
    cmd.append(url)
    subprocess.run(cmd, check=True)
    if expected_sha256:
        actual = sha256_file(tmp)
        if actual != expected_sha256:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"SHA256 mismatch for {dest.name}: expected {expected_sha256}, got {actual}")
    tmp.replace(dest)
    mb = dest.stat().st_size / (1024 * 1024)
    dt = time.perf_counter() - t0
    return f"{dest.name}: ready ({mb:.1f} MiB in {dt:.1f}s)"


def task_libopus() -> str:
    if os.environ.get("SKIP_APT") == "1":
        return "libopus0: skipped (SKIP_APT=1)"
    t0 = time.perf_counter()
    chk = subprocess.run("ldconfig -p 2>/dev/null | grep -q 'libopus\\.so\\.0'", shell=True)
    if chk.returncode == 0:
        return "libopus0: OK (already installed)"
    subprocess.run("apt-get update -qq && apt-get install -y -qq libopus0 >/dev/null && ldconfig", shell=True, check=True)
    return f"libopus0: installed ({time.perf_counter() - t0:.1f}s)"


def task_python_deps() -> str:
    if os.environ.get("SKIP_PIP") == "1":
        return "python deps: skipped (SKIP_PIP=1)"
    t0 = time.perf_counter()
    chk = subprocess.run(
        [sys.executable, "-c", "import numpy, gguf, soundfile, websockets, requests, dotenv, onnxruntime, kaldi_native_fbank"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if chk.returncode == 0:
        return "python deps: OK (already installed)"
    req_file = str(service_dir / "requirements-linux.txt")
    if shutil.which("uv"):
        subprocess.run(["uv", "pip", "install", "--system", "-q", "-r", req_file], check=True)
        tool = "uv"
    else:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", req_file], check=True)
        tool = "pip"
    return f"python deps ({tool}): installed ({time.perf_counter() - t0:.1f}s)"


def _stop_cf_pid() -> None:
    pid_path = Path("/tmp/rs_cloudflared.pid")
    if not pid_path.is_file():
        return
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
        os.kill(pid, signal.SIGTERM)
        for _ in range(15):
            time.sleep(0.1)
            try:
                os.kill(pid, 0)
            except OSError:
                break
        else:
            os.kill(pid, signal.SIGKILL)
    except Exception:
        pass
    pid_path.unlink(missing_ok=True)


def task_cloudflared() -> str:
    if not enable_cf:
        return "cloudflared: disabled"
    t0 = time.perf_counter()
    cf_bin = work_root / "bin" / "cloudflared"
    if not (cf_bin.is_file() and os.access(cf_bin, os.X_OK)):
        curl_download(
            "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
            cf_bin,
        )
        os.chmod(cf_bin, 0o755)

    pattern = re.compile(r"https://([a-z0-9-]+\.trycloudflare\.com)")
    log_path = Path("/tmp/rs_cloudflared.log")
    pid_path = Path("/tmp/rs_cloudflared.pid")
    url_path = Path("/tmp/rs_cf_url.txt")

    for attempt in range(1, 4):
        _stop_cf_pid()
        log_path.unlink(missing_ok=True)
        with open(os.devnull, "rb") as devnull, log_path.open("wb") as log_fh:
            proc = subprocess.Popen(
                [str(cf_bin), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{ws_port}"],
                stdin=devnull,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        pid_path.write_text(f"{proc.pid}\n", encoding="utf-8")

        deadline = time.monotonic() + 45.0
        host = ""
        registered_at: float | None = None
        dns_ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if not host:
                m = pattern.search(text)
                if m:
                    host = m.group(1)
            if host and "Registered tunnel connection" in text:
                if registered_at is None:
                    registered_at = time.monotonic()
                elif time.monotonic() - registered_at >= 2.0:
                    try:
                        socket.getaddrinfo(host, 443)
                        dns_ready = True
                    except OSError:
                        pass
                    break
            time.sleep(0.5)

        if host and registered_at is not None and proc.poll() is None:
            url_path.write_text(f"wss://{host}/s/{remote_auth_token}\n", encoding="utf-8")
            note = "registered + DNS" if dns_ready else "registered (DNS pending; edge fallback ready)"
            return f"cloudflared tunnel: {note} ({time.perf_counter() - t0:.1f}s)"
        time.sleep(attempt * 4)

    _stop_cf_pid()
    tail = ""
    try:
        tail = "".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines(True)[-15:])
    except Exception:
        pass
    raise RuntimeError(f"cloudflared failed after 3 attempts: {tail.strip()}")


def _extract_flat(archive: Path, dest_dir: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="rs-extract-") as tmp:
        subprocess.run(["tar", "-xzf", str(archive), "-C", tmp], check=True)
        subprocess.run(
            f"find '{tmp}' \\( -type f -o -type l \\) -exec cp -a {{}} '{dest_dir}/' \\;",
            shell=True,
            check=True,
        )


def task_llama_runtime() -> str:
    t0 = time.perf_counter()
    mode = (llama_runtime_mode or "colab").strip().lower()
    expected_used = "colab-cuda-13.0" if (mode == "colab" and Path("/usr/local/cuda/lib64").is_dir()) else f"official-{llama_cuda_variant}"
    marker = llama_bin_dir / f".ready_{llama_tag}_{expected_used}"
    if (
        marker.is_file()
        and (llama_bin_dir / "llama-server").is_file()
        and any(llama_bin_dir.glob("libllama.so*"))
    ):
        return f"llama.cpp {llama_tag} ({expected_used}): OK (cached)"

    with tempfile.TemporaryDirectory(prefix="rs-llama-dl-") as tmp_s:
        tmp = Path(tmp_s)
        used = ""
        if mode == "colab" and Path("/usr/local/cuda/lib64").is_dir():
            url = (
                os.environ.get("COLAB_CUDA_URL")
                or f"{hf_endpoint}/{LOCAL_RUNTIME_REPO}/resolve/main/{COLAB_CUDA_ARCHIVE}"
            ).strip()
            tgz = tmp / COLAB_CUDA_ARCHIVE
            try:
                curl_download(url, tgz, auth_token=hf_token)
                if COLAB_CUDA_SHA256:
                    actual = sha256_file(tgz)
                    if actual != COLAB_CUDA_SHA256:
                        raise RuntimeError(f"SHA256 mismatch for {COLAB_CUDA_ARCHIVE}: {actual}")
                _extract_flat(tgz, llama_bin_dir)
                used = "colab-cuda-13.0"
            except Exception as exc:
                print(
                    f"[colab] Native Colab CUDA runtime unavailable ({exc}); falling back to official {llama_cuda_variant} ...",
                    flush=True,
                )

        if used != "colab-cuda-13.0":
            base_url = f"https://github.com/ggml-org/llama.cpp/releases/download/{llama_tag}"
            llama_tgz = tmp / f"llama-{llama_tag}-bin-ubuntu-{llama_cuda_variant}-x64.tar.gz"
            cudart_tgz = tmp / f"cudart-llama-{llama_tag}-bin-ubuntu-{llama_cuda_variant}-x64.tar.gz"
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as sub_ex:
                f1 = sub_ex.submit(curl_download, f"{base_url}/{llama_tgz.name}", llama_tgz)
                f2 = sub_ex.submit(curl_download, f"{base_url}/{cudart_tgz.name}", cudart_tgz)
                f1.result()
                f2.result()
            _extract_flat(llama_tgz, llama_bin_dir)
            _extract_flat(cudart_tgz, llama_bin_dir)
            used = f"official-{llama_cuda_variant}"

    srv = llama_bin_dir / "llama-server"
    if srv.is_file():
        os.chmod(srv, 0o755)
    (llama_bin_dir / f".ready_{llama_tag}_{used}").write_text(used + "\n", encoding="utf-8")
    return f"llama.cpp {llama_tag} ({used}): ready ({time.perf_counter() - t0:.1f}s)"


def task_mt_model() -> str:
    existing = find_translation_gguf(models_root, mt_kind)
    if existing is not None:
        return f"{mt_kind} ({existing.name}): OK (cached)"
    spec = TRANSLATION_MODEL_SPECS.get(mt_kind)
    if spec is None:
        raise RuntimeError(f"Unsupported translation model: {mt_kind}")
    repo = (os.environ.get("MT_HF_REPO") or spec.get("hf_repo") or "").strip()
    filename = (os.environ.get("MT_HF_FILENAME") or spec.get("hf_filename") or "").strip()
    revision = (os.environ.get("MT_HF_REVISION") or spec.get("hf_revision") or "main").strip()
    if not repo or not filename:
        raise RuntimeError(
            f"Translation model '{mt_kind}' has no public HF repository configured. "
            f"Use --translation-model hymt3-1.8b (default), or set MT_HF_REPO and MT_HF_FILENAME."
        )
    return ensure_hf_file(
        repo,
        revision,
        filename,
        models_root / spec["dir_name"] / filename,
        expected_sha256=spec.get("hf_sha256"),
    )


qwen = QWEN3_ASR_VARIANTS["1.7B"]
qwen_dir = models_root / QWEN3_ASR_DIR_NAME

tasks = [
    ("libopus0", task_libopus),
    ("python_deps", task_python_deps),
    ("cloudflared", task_cloudflared),
    ("llama_runtime", task_llama_runtime),
    ("qwen_decoder", lambda: ensure_hf_file(
        qwen["repo"], qwen["revision"], qwen["decoder"],
        qwen_dir / qwen["decoder"], expected_sha256=(qwen.get("sha256") or {}).get(qwen["decoder"]),
    )),
    ("qwen_mmproj", lambda: ensure_hf_file(
        qwen["repo"], qwen["revision"], qwen["mmproj"],
        qwen_dir / qwen["mmproj"], expected_sha256=(qwen.get("sha256") or {}).get(qwen["mmproj"]),
    )),
    ("mt_model", task_mt_model),
]

t_phase1 = time.perf_counter()
print("[colab] Phase 1: preparing dependencies, runtime, and models in parallel ...", flush=True)
with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks)) as executor:
    fut_map = {executor.submit(fn): name for name, fn in tasks}
    errors: list[str] = []
    for fut in concurrent.futures.as_completed(fut_map):
        name = fut_map[fut]
        try:
            print(f"[colab]   ✓ {fut.result()}", flush=True)
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            print(f"[colab]   ✗ {name} failed: {exc}", file=sys.stderr, flush=True)
    if errors:
        _stop_cf_pid()
        raise SystemExit("Preparation failed: " + "; ".join(errors))
print(f"[colab] Phase 1 complete in {time.perf_counter() - t_phase1:.1f}s", flush=True)
PY

# Locate translation GGUF
MT_GGUF="$(python3 - "${RUNTIME_ROOT}" "${SCRIPT_DIR}" "${MODELS_ROOT}" "${TRANSLATION_MODEL}" <<'PY'
import contextlib
import io
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[2])
with contextlib.redirect_stdout(io.StringIO()):
    from protocol import find_translation_gguf
    found = find_translation_gguf(Path(sys.argv[3]), sys.argv[4])
print(found or "")
PY
)"
if [[ -z "${MT_GGUF}" ]]; then
  echo "[colab] ERROR: translation GGUF for ${TRANSLATION_MODEL} not found in ${MODELS_ROOT}" >&2
  exit 1
fi

RUNTIME_LD_PATH="${LLAMA_BIN_DIR}:${CUDA_LIB_DIR}:${LD_LIBRARY_PATH:-}"

# Phase 2: Start llama-server and server.py (with concurrent ASR+MT warmup) in parallel
LLAMA_SERVER_BIN="${LLAMA_BIN_DIR}/llama-server"
echo "[colab] Phase 2: starting llama-server (${TRANSLATION_MODEL}) + server.py (warmup=${WARMUP}) in parallel ..."
LD_LIBRARY_PATH="${RUNTIME_LD_PATH}" \
  nohup "${LLAMA_SERVER_BIN}" \
  -m "${MT_GGUF}" \
  --host 127.0.0.1 \
  --port "${LLAMA_PORT}" \
  -ngl 99 \
  -c "${LLAMA_CTX}" \
  -np "${LLAMA_PARALLEL}" \
  --no-webui \
  </dev/null >/tmp/rs_llama_server.log 2>&1 &
LLAMA_PID=$!
echo "${LLAMA_PID}" > /tmp/rs_llama.pid

SERVER_CMD=(
  python3 "${SCRIPT_DIR}/server.py"
  --host "${WS_HOST}"
  --port "${WS_PORT}"
  --runtime-root "${RUNTIME_ROOT}"
  --models-root "${MODELS_ROOT}"
  --translation-model "${TRANSLATION_MODEL}"
  --llama-url "http://127.0.0.1:${LLAMA_PORT}/completion"
  --qwen-workers "${QWEN_WORKERS}"
)
if [[ "${WARMUP}" == "0" ]]; then
  SERVER_CMD+=(--no-warmup)
else
  SERVER_CMD+=(--warmup)
fi
if [[ -n "${REMOTE_AUTH_TOKEN}" ]]; then
  SERVER_CMD+=(--auth-token "${REMOTE_AUTH_TOKEN}")
fi

if [[ "${DAEMON_MODE}" == "1" ]]; then
  rm -f /tmp/rs_server.log
  LD_LIBRARY_PATH="${RUNTIME_LD_PATH}" \
    nohup "${SERVER_CMD[@]}" </dev/null >/tmp/rs_server.log 2>&1 &
  SERVER_PID=$!
  echo "${SERVER_PID}" > /tmp/rs_server.pid

  python3 - "${WS_PORT}" "${SERVER_PID}" "${LLAMA_PID}" "${REMOTE_AUTH_TOKEN}" <<'PY'
import json
import os
import sys
import time
from websockets.sync.client import connect

port = int(sys.argv[1])
server_pid = int(sys.argv[2])
llama_pid = int(sys.argv[3])
token = sys.argv[4].strip()
ws_url = f"ws://127.0.0.1:{port}/s/{token}" if token else f"ws://127.0.0.1:{port}"
deadline = time.monotonic() + 240.0
log_offset = 0
last_err = None

def flush_server_log():
    global log_offset
    try:
        with open("/tmp/rs_server.log", "r", encoding="utf-8", errors="replace") as fh:
            fh.seek(log_offset)
            chunk = fh.read()
            if chunk:
                log_offset = fh.tell()
                for line in chunk.splitlines():
                    if line.startswith("[server]"):
                        print(line, flush=True)
    except OSError:
        pass

while time.monotonic() < deadline:
    flush_server_log()
    for label, pid, log_path in (
        ("llama-server", llama_pid, "/tmp/rs_llama_server.log"),
        ("server.py", server_pid, "/tmp/rs_server.log"),
    ):
        try:
            os.kill(pid, 0)
        except OSError:
            print(f"[colab] ERROR: {label} exited unexpectedly. Tail of {log_path}:", file=sys.stderr)
            try:
                with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                    print("".join(fh.readlines()[-40:]), file=sys.stderr)
            except Exception:
                pass
            sys.exit(1)
    try:
        with connect(ws_url, open_timeout=2, close_timeout=1) as ws:
            ws.send(json.dumps({"type": "health", "protocol_version": 2}))
            reply = json.loads(ws.recv(timeout=2))
            if reply.get("type") == "health_ok" and reply.get("protocol_version") == 2 and reply.get("ready"):
                flush_server_log()
                print(f"[colab] READY: {json.dumps(reply, ensure_ascii=False)}", flush=True)
                sys.exit(0)
            last_err = f"not ready: {reply}"
    except Exception as exc:
        last_err = str(exc)
    time.sleep(0.5)

print(f"[colab] ERROR: server.py health check timed out: {last_err}", file=sys.stderr)
sys.exit(1)
PY

  if [[ "${ENABLE_CF_TUNNEL}" == "1" ]]; then
    if [[ ! -s /tmp/rs_cf_url.txt ]] || ! kill -0 "$(cat /tmp/rs_cloudflared.pid 2>/dev/null || echo 0)" 2>/dev/null; then
      echo "[colab] ERROR: cloudflared tunnel is not running. Tail of /tmp/rs_cloudflared.log:" >&2
      tail -n 30 /tmp/rs_cloudflared.log >&2 || true
      exit 1
    fi
    PUBLIC_URL="$(cat /tmp/rs_cf_url.txt)"
    echo "__RS_PUBLIC_URL__=${PUBLIC_URL}"
  fi
else
  cleanup_fg() {
    stop_pid_file /tmp/rs_cloudflared.pid
    stop_pid_file /tmp/rs_llama.pid
  }
  trap cleanup_fg EXIT INT TERM
  if [[ "${ENABLE_CF_TUNNEL}" == "1" && -s /tmp/rs_cf_url.txt ]]; then
    echo "__RS_PUBLIC_URL__=$(cat /tmp/rs_cf_url.txt)"
  fi
  LD_LIBRARY_PATH="${RUNTIME_LD_PATH}" exec "${SERVER_CMD[@]}"
fi
