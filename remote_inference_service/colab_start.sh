#!/usr/bin/env bash
# Zero-Drive idempotent launcher for Realtime Subtitle remote inference service on Colab GPU
# (Protocol v2 / mandatory Opus, default translation model: hymt3-1.8b).
#
# Pulls official llama.cpp CUDA prebuilt binaries and public Hugging Face GGUF weights
# directly on the Colab VM into /content/rs_colab/models (no Google Drive required).
#
# Environment variables:
#   WORK_ROOT=/content/rs_colab
#   RUNTIME_ROOT=/content/rs_colab/runtime
#   MODELS_ROOT=/content/rs_colab/models
#   TRANSLATION_MODEL=hymt3-1.8b   # or hymt2 / hymt3-7b / index-translate
#   LLAMA_TAG=b11985
#   LLAMA_CUDA_VARIANT=cuda-12.8
#   WS_HOST=127.0.0.1
#   WS_PORT=18775
#   LLAMA_PORT=18776
#   DAEMON_MODE=0                  # 1 = detach llama-server & server.py and wait for health_ok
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
LLAMA_CUDA_VARIANT="${LLAMA_CUDA_VARIANT:-cuda-12.8}"
WS_HOST="${WS_HOST:-127.0.0.1}"
WS_PORT="${WS_PORT:-18775}"
LLAMA_PORT="${LLAMA_PORT:-18776}"
LLAMA_CTX="${LLAMA_CTX:-4096}"
LLAMA_PARALLEL="${LLAMA_PARALLEL:-2}"
QWEN_WORKERS="${QWEN_WORKERS:-1}"
DAEMON_MODE="${DAEMON_MODE:-0}"
WARMUP="${WARMUP:-1}"
ENABLE_CF_TUNNEL="${ENABLE_CF_TUNNEL:-1}"
REMOTE_AUTH_TOKEN="${REMOTE_AUTH_TOKEN:-}"

if [[ "${ENABLE_CF_TUNNEL}" == "1" && -z "${REMOTE_AUTH_TOKEN}" ]]; then
  REMOTE_AUTH_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
fi

LLAMA_BIN_DIR="${LLAMA_BIN_DIR:-${MODELS_ROOT}/llama_vulkan_${LLAMA_TAG}}"
mkdir -p "${MODELS_ROOT}" "${LLAMA_BIN_DIR}"

if command -v nvidia-smi >/dev/null 2>&1; then
  GPU_INFO="$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -n 1 || true)"
  echo "[colab] GPU: ${GPU_INFO:-unknown}"
else
  echo "[colab] WARNING: nvidia-smi not found; running without NVIDIA GPU?" >&2
fi

# 1. System library: libopus0 (mandatory for protocol v2 Opus)
if [[ "${SKIP_APT:-0}" != "1" ]]; then
  if ldconfig -p 2>/dev/null | grep -q "libopus\.so\.0"; then
    echo "[colab] libopus0: OK (already installed)"
  else
    echo "[colab] Installing libopus0 ..."
    apt-get update -qq && apt-get install -y -qq libopus0 >/dev/null
    ldconfig
  fi
fi

# 2. Python dependencies (idempotent import check)
if [[ "${SKIP_PIP:-0}" != "1" ]]; then
  if python3 -c "import numpy, gguf, soundfile, websockets, requests, dotenv, onnxruntime, kaldi_native_fbank" 2>/dev/null; then
    echo "[colab] Python dependencies: OK (already installed)"
  else
    echo "[colab] Installing Python dependencies ..."
    REQ_FILE="${SCRIPT_DIR}/requirements-linux.txt"
    if command -v uv >/dev/null 2>&1; then
      uv pip install --system -q -r "${REQ_FILE}"
    else
      python3 -m pip install -q -r "${REQ_FILE}"
    fi
  fi
fi

# 3. Prebuilt llama.cpp CUDA runtime (idempotent)
LLAMA_MARKER="${LLAMA_BIN_DIR}/.ready_${LLAMA_TAG}_${LLAMA_CUDA_VARIANT}"
if [[ -f "${LLAMA_MARKER}" && -x "${LLAMA_BIN_DIR}/llama-server" ]] && ls "${LLAMA_BIN_DIR}"/libllama.so* >/dev/null 2>&1; then
  echo "[colab] llama.cpp ${LLAMA_TAG} (${LLAMA_CUDA_VARIANT}): OK (cached)"
else
  echo "[colab] Downloading prebuilt llama.cpp ${LLAMA_TAG} (${LLAMA_CUDA_VARIANT}) ..."
  TMP_LLAMA="$(mktemp -d)"
  trap 'rm -rf "${TMP_LLAMA}"' EXIT
  BASE_URL="https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_TAG}"
  LLAMA_TGZ="llama-${LLAMA_TAG}-bin-ubuntu-${LLAMA_CUDA_VARIANT}-x64.tar.gz"
  CUDART_TGZ="cudart-llama-${LLAMA_TAG}-bin-ubuntu-${LLAMA_CUDA_VARIANT}-x64.tar.gz"
  curl -fL --retry 3 --retry-delay 2 "${BASE_URL}/${LLAMA_TGZ}" -o "${TMP_LLAMA}/${LLAMA_TGZ}"
  curl -fL --retry 3 --retry-delay 2 "${BASE_URL}/${CUDART_TGZ}" -o "${TMP_LLAMA}/${CUDART_TGZ}"
  mkdir -p "${TMP_LLAMA}/extract"
  tar -xzf "${TMP_LLAMA}/${LLAMA_TGZ}" -C "${TMP_LLAMA}/extract"
  tar -xzf "${TMP_LLAMA}/${CUDART_TGZ}" -C "${TMP_LLAMA}/extract"
  find "${TMP_LLAMA}/extract" \( -type f -o -type l \) -exec cp -a {} "${LLAMA_BIN_DIR}/" \;
  chmod +x "${LLAMA_BIN_DIR}/llama-server" 2>/dev/null || true
  rm -rf "${TMP_LLAMA}"
  trap - EXIT
  touch "${LLAMA_MARKER}"
  echo "[colab] llama.cpp ${LLAMA_TAG} (${LLAMA_CUDA_VARIANT}): ready"
fi

# 4. Download public Hugging Face GGUF weights (idempotent + sha256 verification)
python3 - "${RUNTIME_ROOT}" "${SCRIPT_DIR}" "${MODELS_ROOT}" "${TRANSLATION_MODEL}" <<'PY'
import hashlib
import os
import subprocess
import sys
from pathlib import Path

runtime_root = Path(sys.argv[1])
service_dir = Path(sys.argv[2])
models_root = Path(sys.argv[3])
mt_kind = sys.argv[4]

sys.path.insert(0, str(runtime_root))
sys.path.insert(0, str(service_dir))

from realtime_subtitle.local_inference.model_manager import (
    QWEN3_ASR_DIR_NAME,
    QWEN3_ASR_VARIANTS,
    TRANSLATION_MODEL_SPECS,
)
from protocol import find_translation_gguf, normalize_model_kind

mt_kind = normalize_model_kind(mt_kind)
hf_endpoint = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
hf_token = (os.environ.get("HF_TOKEN") or "").strip()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_hf_file(repo: str, revision: str, filename: str, dest: Path, expected_sha256: str | None = None) -> None:
    if dest.is_file() and dest.stat().st_size > 1_000_000:
        if expected_sha256:
            if sha256_file(dest) == expected_sha256:
                print(f"[colab] {dest.name}: OK (cached, sha256 verified)", flush=True)
                return
            print(f"[colab] {dest.name}: sha256 mismatch, re-downloading ...", flush=True)
        else:
            print(f"[colab] {dest.name}: OK (cached)", flush=True)
            return

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    url = f"{hf_endpoint}/{repo}/resolve/{revision}/{filename}"
    print(f"[colab] Downloading {dest.name} from {repo} ...", flush=True)
    cmd = ["curl", "-fL", "--retry", "3", "--retry-delay", "2", "-o", str(tmp)]
    if hf_token:
        cmd.extend(["-H", f"Authorization: Bearer {hf_token}"])
    cmd.append(url)
    subprocess.run(cmd, check=True)
    if expected_sha256:
        actual = sha256_file(tmp)
        if actual != expected_sha256:
            tmp.unlink(missing_ok=True)
            raise SystemExit(f"SHA256 mismatch for {dest.name}: expected {expected_sha256}, got {actual}")
    tmp.replace(dest)
    print(f"[colab] {dest.name}: ready ({dest.stat().st_size / (1024 * 1024):.1f} MiB)", flush=True)


# 4a. Qwen3-ASR 1.7B
qwen = QWEN3_ASR_VARIANTS["1.7B"]
qwen_dir = models_root / QWEN3_ASR_DIR_NAME
for key in ("decoder", "mmproj"):
    fname = qwen[key]
    ensure_hf_file(
        qwen["repo"],
        qwen["revision"],
        fname,
        qwen_dir / fname,
        expected_sha256=(qwen.get("sha256") or {}).get(fname),
    )

# 4b. Translation model
existing_mt = find_translation_gguf(models_root, mt_kind)
if existing_mt is not None:
    print(f"[colab] {mt_kind} ({existing_mt.name}): OK (cached)", flush=True)
else:
    spec = TRANSLATION_MODEL_SPECS.get(mt_kind)
    if spec is None:
        raise SystemExit(f"Unsupported translation model: {mt_kind}")
    repo = (os.environ.get("MT_HF_REPO") or spec.get("hf_repo") or "").strip()
    filename = (os.environ.get("MT_HF_FILENAME") or spec.get("hf_filename") or "").strip()
    revision = (os.environ.get("MT_HF_REVISION") or spec.get("hf_revision") or "main").strip()
    if not repo or not filename:
        raise SystemExit(
            f"Translation model '{mt_kind}' has no public HF repository configured. "
            f"Use --translation-model hymt3-1.8b (default), or set MT_HF_REPO and MT_HF_FILENAME."
        )
    ensure_hf_file(
        repo,
        revision,
        filename,
        models_root / spec["dir_name"] / filename,
        expected_sha256=spec.get("hf_sha256"),
    )
PY

# 5. Locate translation GGUF & stop any previous daemon instances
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

# 6. Start llama-server
LLAMA_SERVER_BIN="${LLAMA_BIN_DIR}/llama-server"
echo "[colab] Starting llama-server (${TRANSLATION_MODEL}: $(basename "${MT_GGUF}")) ..."
LD_LIBRARY_PATH="${LLAMA_BIN_DIR}:${LD_LIBRARY_PATH:-}" \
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

for _ in $(seq 1 180); do
  if ! kill -0 "${LLAMA_PID}" 2>/dev/null; then
    echo "[colab] ERROR: llama-server exited unexpectedly. Tail of /tmp/rs_llama_server.log:" >&2
    tail -n 40 /tmp/rs_llama_server.log >&2 || true
    exit 1
  fi
  if python3 -c "import socket; s=socket.create_connection(('127.0.0.1', ${LLAMA_PORT}), 0.5); s.close()" 2>/dev/null; then
    echo "[colab] llama-server is listening on 127.0.0.1:${LLAMA_PORT}"
    break
  fi
  sleep 0.5
done

# 7. Start server.py (Protocol v2 / Opus)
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

start_cf_tunnel() {
  local cf_bin="${WORK_ROOT}/bin/cloudflared"
  mkdir -p "${WORK_ROOT}/bin"
  if [[ ! -x "${cf_bin}" ]]; then
    echo "[colab] Downloading cloudflared ..."
    curl -fL --retry 3 --retry-delay 2 \
      "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64" \
      -o "${cf_bin}.part"
    chmod +x "${cf_bin}.part"
    mv "${cf_bin}.part" "${cf_bin}"
  fi
  local public_host=""
  for attempt in 1 2 3; do
    stop_pid_file /tmp/rs_cloudflared.pid
    rm -f /tmp/rs_cloudflared.log
    echo "[colab] Starting Cloudflare quick tunnel -> http://127.0.0.1:${WS_PORT} (attempt ${attempt}/3) ..."
    nohup "${cf_bin}" tunnel --no-autoupdate --url "http://127.0.0.1:${WS_PORT}" \
      </dev/null >/tmp/rs_cloudflared.log 2>&1 &
    local cf_pid=$!
    echo "${cf_pid}" > /tmp/rs_cloudflared.pid

    if public_host="$(python3 - "${cf_pid}" <<'PY'
import os, re, socket, sys, time
pid = int(sys.argv[1])
pattern = re.compile(r"https://([a-z0-9-]+\.trycloudflare\.com)")
deadline = time.monotonic() + 45.0
host = ""
while time.monotonic() < deadline:
    try:
        os.kill(pid, 0)
    except OSError:
        sys.exit(1)
    try:
        text = open("/tmp/rs_cloudflared.log", "r", encoding="utf-8", errors="replace").read()
    except OSError:
        text = ""
    if not host:
        match = pattern.search(text)
        if match:
            host = match.group(1)
    if host and "Registered tunnel connection" in text:
        try:
            socket.getaddrinfo(host, 443)
            print(host, flush=True)
            sys.exit(0)
        except OSError:
            pass
    time.sleep(0.5)
if host:
    print(host, flush=True)
    sys.exit(0)
sys.exit(1)
PY
)"; then
      break
    fi
    echo "[colab] cloudflared attempt ${attempt} failed; retrying in $((attempt * 4))s ..." >&2
    tail -n 5 /tmp/rs_cloudflared.log >&2 || true
    sleep $((attempt * 4))
  done
  if [[ -z "${public_host}" ]]; then
    echo "[colab] ERROR: cloudflared failed to obtain a trycloudflare.com URL. Tail of /tmp/rs_cloudflared.log:" >&2
    tail -n 30 /tmp/rs_cloudflared.log >&2 || true
    exit 1
  fi
  echo "__RS_PUBLIC_URL__=wss://${public_host}/s/${REMOTE_AUTH_TOKEN}"
}

if [[ "${DAEMON_MODE}" == "1" ]]; then
  echo "[colab] Starting Realtime Subtitle server (Protocol v2 / Opus, warmup=${WARMUP}) on ws://${WS_HOST}:${WS_PORT} ..."
  rm -f /tmp/rs_server.log
  LD_LIBRARY_PATH="${LLAMA_BIN_DIR}:${LD_LIBRARY_PATH:-}" \
    nohup "${SERVER_CMD[@]}" </dev/null >/tmp/rs_server.log 2>&1 &
  SERVER_PID=$!
  echo "${SERVER_PID}" > /tmp/rs_server.pid

  python3 - "${WS_PORT}" "${SERVER_PID}" "${REMOTE_AUTH_TOKEN}" <<'PY'
import json
import os
import sys
import time
from websockets.sync.client import connect

port = int(sys.argv[1])
pid = int(sys.argv[2])
token = sys.argv[3].strip()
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
    try:
        os.kill(pid, 0)
    except OSError:
        print("[colab] ERROR: server.py exited unexpectedly. Tail of /tmp/rs_server.log:", file=sys.stderr)
        try:
            with open("/tmp/rs_server.log", "r", encoding="utf-8", errors="replace") as fh:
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
    start_cf_tunnel
  fi
else
  cleanup_fg() {
    stop_pid_file /tmp/rs_cloudflared.pid
    stop_pid_file /tmp/rs_llama.pid
  }
  trap cleanup_fg EXIT INT TERM
  if [[ "${ENABLE_CF_TUNNEL}" == "1" ]]; then
    start_cf_tunnel
  fi
  echo "[colab] Starting Realtime Subtitle server (Protocol v2 / Opus, warmup=${WARMUP}) on ws://${WS_HOST}:${WS_PORT} ..."
  LD_LIBRARY_PATH="${LLAMA_BIN_DIR}:${LD_LIBRARY_PATH:-}" exec "${SERVER_CMD[@]}"
fi
