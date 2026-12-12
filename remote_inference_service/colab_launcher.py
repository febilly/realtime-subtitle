#!/usr/bin/env python3
"""Zero-Drive Colab GPU launcher for Realtime Subtitle remote inference (Protocol v2 / Opus).

Workflow:
1. Reuses an existing Colab GPU session (or provisions a new one via ``colab new --gpu``).
2. Builds a minimal ~3 MB runtime bundle (service scripts + minimal realtime_subtitle +
   2.3 MB FireRed VAD) with deterministic SHA-256 and uploads it only when changed.
3. Runs ``colab_start.sh`` on the Colab VM to pull official prebuilt ``llama.cpp b11985``
   CUDA binaries + public Hugging Face GGUF weights (Qwen3-ASR 1.7B + Hy-MT3 1.8B by
   default) idempotently and launch ``llama-server`` + ``server.py``.
4. Opens local SSH port forwarding (``127.0.0.1:18775 -> remote 127.0.0.1:18775``) via
   ``colab ssh --proxy-mode``. On Ctrl+C / exit, stops the Colab VM unless ``--keep-vm``.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Sequence

SUPPORTED_GPUS = ("T4", "L4", "G4", "A100", "H100")
SUPPORTED_TUNNELS = ("cloudflared", "ssh")
DEFAULT_SESSION = "realtime-subtitle"
DEFAULT_GPU = "T4"
DEFAULT_TUNNEL = "cloudflared"
DEFAULT_TRANSLATION_MODEL = "hymt3-1.8b"
REMOTE_WORK_ROOT = "/content/rs_colab"

BUNDLE_SERVICE_FILES: tuple[str, ...] = (
    "server.py",
    "stream_session.py",
    "protocol.py",
    "requirements-linux.txt",
    "benchmark_concurrent.py",
    "colab_start.sh",
)

BUNDLE_RUNTIME_FILES: tuple[str, ...] = (
    "realtime_subtitle/__init__.py",
    "realtime_subtitle/paths.py",
    "realtime_subtitle/audio/__init__.py",
    "realtime_subtitle/audio/opus_native.py",
    "realtime_subtitle/audio/opus_audio.py",
    "realtime_subtitle/core/__init__.py",
    "realtime_subtitle/core/config.py",
    "realtime_subtitle/core/local_store.py",
    "realtime_subtitle/shared/__init__.py",
    "realtime_subtitle/shared/hymt_languages.py",
    "realtime_subtitle/shared/vrchat_bridge.py",
    "realtime_subtitle/text/__init__.py",
    "realtime_subtitle/text/sentence_segmentation.py",
    "realtime_subtitle/streaming_translation/__init__.py",
    "realtime_subtitle/streaming_translation/api/__init__.py",
    "realtime_subtitle/streaming_translation/api/base.py",
    "realtime_subtitle/streaming_translation/api/hymt2.py",
    "realtime_subtitle/local_inference/__init__.py",
    "realtime_subtitle/local_inference/asr_qwen3.py",
    "realtime_subtitle/local_inference/boundary_scout.py",
    "realtime_subtitle/local_inference/gpu_devices.py",
    "realtime_subtitle/local_inference/model_manager.py",
    "realtime_subtitle/local_inference/mtmd_audio.py",
    "realtime_subtitle/local_inference/qwen3_asr_mtmd.py",
    "realtime_subtitle/local_inference/qwen_microbatch.py",
    "realtime_subtitle/local_inference/recognizer.py",
    "realtime_subtitle/local_inference/remote_client.py",
    "realtime_subtitle/local_inference/repetition_guard.py",
    "realtime_subtitle/local_inference/semantic_boundary.py",
    "realtime_subtitle/local_inference/spec_decode.py",
    "realtime_subtitle/local_inference/subtitle_pipeline.py",
    "realtime_subtitle/local_inference/subtitle_segments.py",
    "realtime_subtitle/local_inference/vad_processor.py",
    "realtime_subtitle/local_inference/models/firered_vad/Stream-VAD/cmvn.ark",
    "realtime_subtitle/local_inference/models/firered_vad/Stream-VAD/fireredvad_stream_vad_with_cache.onnx",
    "realtime_subtitle/local_inference/vendor/qwen_asr_gguf/__init__.py",
    "realtime_subtitle/local_inference/vendor/qwen_asr_gguf/inference/__init__.py",
    "realtime_subtitle/local_inference/vendor/qwen_asr_gguf/inference/llama.py",
)


def _add_deterministic_bytes(tar: tarfile.TarFile, arcname: str, data: bytes, *, executable: bool = False) -> None:
    info = tarfile.TarInfo(name=arcname)
    info.size = len(data)
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mode = 0o755 if executable else 0o644
    tar.addfile(info, io.BytesIO(data))


def build_runtime_bundle(repo_root: Path, output_tar: Path) -> str:
    """Create a deterministic minimal .tar.gz bundle and return its SHA-256 hex digest."""
    repo_root = Path(repo_root).resolve()
    service_dir = repo_root / "remote_inference_service"
    entries: list[tuple[str, Path, bool]] = []
    for filename in BUNDLE_SERVICE_FILES:
        src = service_dir / filename
        if not src.is_file():
            raise FileNotFoundError(f"Missing service file: {src}")
        entries.append((filename, src, filename.endswith(".sh") or filename == "server.py"))
    for rel in BUNDLE_RUNTIME_FILES:
        src = repo_root / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing runtime file: {src}")
        entries.append((f"runtime/{rel}", src, False))

    entries.sort(key=lambda item: item[0])
    raw_tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=raw_tar_buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for arcname, src, executable in entries:
            data = src.read_bytes()
            if arcname.endswith(".sh"):
                data = data.replace(b"\r\n", b"\n")
            _add_deterministic_bytes(tar, arcname, data, executable=executable)

    import gzip

    output_tar.parent.mkdir(parents=True, exist_ok=True)
    gz_bytes = gzip.compress(raw_tar_buffer.getvalue(), compresslevel=6, mtime=0)
    output_tar.write_bytes(gz_bytes)
    return hashlib.sha256(gz_bytes).hexdigest()


def normalize_gpu(value: str) -> str:
    gpu = str(value or DEFAULT_GPU).strip().upper()
    if gpu not in SUPPORTED_GPUS:
        raise ValueError(f"Unsupported Colab GPU {value!r}; choose from {', '.join(SUPPORTED_GPUS)}")
    return gpu


def _find_ssh_identity(explicit: str | None = None) -> tuple[str | None, str | None]:
    """Return (private_key_path, public_key_path) if present."""
    if explicit:
        path = Path(explicit).expanduser()
        if path.suffix == ".pub":
            priv = path.with_suffix("")
            return (str(priv) if priv.is_file() else None), (str(path) if path.is_file() else None)
        pub = Path(str(path) + ".pub")
        return (str(path) if path.is_file() else None), (str(pub) if pub.is_file() else None)
    ssh_dir = Path.home() / ".ssh"
    for name in ("id_ed25519", "id_ecdsa", "id_rsa"):
        priv = ssh_dir / name
        pub = ssh_dir / f"{name}.pub"
        if priv.is_file() and pub.is_file():
            return str(priv), str(pub)
    return None, None


def build_ssh_forward_command(
    *,
    ssh_bin: str,
    colab_bin: str,
    session: str,
    local_port: int,
    remote_port: int,
    identity_priv: str | None = None,
    identity_pub: str | None = None,
    is_windows: bool | None = None,
) -> list[str]:
    win = (sys.platform == "win32") if is_windows is None else bool(is_windows)
    colab_cmd = colab_bin.replace("\\", "/") if win else colab_bin
    proxy_parts = [f'"{colab_cmd}"' if " " in colab_cmd else colab_cmd, "ssh", "--proxy-mode", "-s", session]
    if identity_pub:
        pub = identity_pub.replace("\\", "/") if win else identity_pub
        proxy_parts.extend(["-i", f'"{pub}"' if " " in pub else pub])
    proxy_cmd = " ".join(proxy_parts)

    cmd = [
        ssh_bin,
        "-N",
        "-T",
        "-o", "StrictHostKeyChecking=no",
        "-o", f"UserKnownHostsFile={'NUL' if win else '/dev/null'}",
        "-o", "ServerAliveInterval=20",
        "-o", "ServerAliveCountMax=3",
        "-o", "ExitOnForwardFailure=yes",
        "-o", f"ProxyCommand={proxy_cmd}",
    ]
    if identity_priv:
        cmd.extend(["-i", identity_priv])
    cmd.extend(["-L", f"127.0.0.1:{int(local_port)}:127.0.0.1:{int(remote_port)}", "root@colab"])
    return cmd


def _run_checked(cmd: Sequence[str], *, input_text: str | None = None, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd),
        input=input_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture,
        check=True,
    )


def _create_session(
    colab_bin: str,
    session: str,
    gpu: str,
    *,
    timeout_seconds: float = 45.0,
    max_attempts: int = 2,
) -> None:
    """Provision a new Colab GPU session with a timeout & retry for stalled handshakes."""
    for attempt in range(1, max_attempts + 1):
        try:
            subprocess.run(
                [colab_bin, "new", "-s", session, "--gpu", gpu],
                text=True,
                encoding="utf-8",
                errors="replace",
                check=True,
                timeout=timeout_seconds,
            )
            return
        except subprocess.TimeoutExpired:
            if _session_exists(colab_bin, session):
                print(
                    f"[colab-launcher] Session '{session}' is active after timeout; continuing.",
                    flush=True,
                )
                return
            if attempt >= max_attempts:
                raise RuntimeError(
                    f"Timed out waiting for Colab to provision session '{session}' (--gpu {gpu})"
                ) from None
            print(
                f"[colab-launcher] 'colab new' stalled after {int(timeout_seconds)}s; retrying ({attempt + 1}/{max_attempts}) ...",
                flush=True,
            )


def _session_exists(colab_bin: str, session: str) -> bool:
    result = subprocess.run(
        [colab_bin, "status", "-s", session],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    if result.returncode != 0:
        return False
    combined = f"{result.stdout}\n{result.stderr}".lower()
    if "not found" in combined or "no active session" in combined:
        return False
    return bool(combined.strip())


def _remote_bundle_sha256(colab_bin: str, session: str) -> str:
    code = (
        "from pathlib import Path\n"
        f"p = Path({REMOTE_WORK_ROOT!r}) / 'runtime.sha256'\n"
        "print(p.read_text(encoding='utf-8').strip() if p.is_file() else '')\n"
    )
    for attempt in range(3):
        result = subprocess.run(
            [colab_bin, "exec", "-s", session],
            input=code,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )
        if result.returncode == 0:
            for line in reversed(result.stdout.splitlines()):
                cleaned = line.strip()
                if len(cleaned) == 64 and all(ch in "0123456789abcdef" for ch in cleaned.lower()):
                    return cleaned.lower()
            return ""
        if attempt < 2:
            time.sleep(2.0)
    return ""


def _sync_runtime_bundle(colab_bin: str, session: str, repo_root: Path) -> str:
    with tempfile.TemporaryDirectory(prefix="rs-colab-bundle-") as tmpdir:
        tar_path = Path(tmpdir) / "rs_colab_bundle.tar.gz"
        local_sha = build_runtime_bundle(repo_root, tar_path)
        remote_sha = _remote_bundle_sha256(colab_bin, session)
        if remote_sha == local_sha:
            print(f"[colab-launcher] Runtime bundle unchanged ({local_sha[:12]}), skipping upload.", flush=True)
            return local_sha

        size_mb = tar_path.stat().st_size / (1024 * 1024)
        print(f"[colab-launcher] Uploading runtime bundle ({size_mb:.2f} MiB, sha256={local_sha[:12]}) ...", flush=True)
        remote_tar = "/content/rs_colab_bundle.tar.gz"
        _run_checked([colab_bin, "upload", "-s", session, str(tar_path), remote_tar])
        unpack_code = (
            "import os, tarfile\n"
            "from pathlib import Path\n"
            f"root = Path({REMOTE_WORK_ROOT!r})\n"
            "root.mkdir(parents=True, exist_ok=True)\n"
            f"tar_path = Path({remote_tar!r})\n"
            "with tarfile.open(tar_path, 'r:gz') as tf:\n"
            "    tf.extractall(root)\n"
            "tar_path.unlink(missing_ok=True)\n"
            "for name in ('colab_start.sh', 'server.py'):\n"
            "    p = root / name\n"
            "    if p.is_file():\n"
            "        os.chmod(p, 0o755)\n"
            f"(root / 'runtime.sha256').write_text({local_sha!r} + '\\n', encoding='utf-8')\n"
            "print('[colab] Runtime bundle unpacked.')\n"
        )
        _run_checked([colab_bin, "exec", "-s", session], input_text=unpack_code)
        return local_sha


def _start_remote_services(
    colab_bin: str,
    session: str,
    args: argparse.Namespace,
    *,
    auth_token: str = "",
) -> str:
    env_vars = {
        "WORK_ROOT": REMOTE_WORK_ROOT,
        "TRANSLATION_MODEL": args.translation_model,
        "WS_PORT": str(args.remote_port),
        "LLAMA_PORT": str(args.llama_port),
        "DAEMON_MODE": "1",
        "WARMUP": "1" if args.warmup else "0",
        "ENABLE_CF_TUNNEL": "1" if args.tunnel == "cloudflared" else "0",
    }
    if auth_token:
        env_vars["REMOTE_AUTH_TOKEN"] = auth_token
    for passthrough in (
        "HF_TOKEN", "HF_ENDPOINT", "MT_HF_REPO", "MT_HF_FILENAME", "MT_HF_REVISION", "LLAMA_CUDA_VARIANT",
        "QWEN_WORKERS", "REMOTE_QWEN_BATCH_WAIT_MS", "LOCAL_INCREMENTAL_TRIGGER_SILENCE_MS",
    ):
        val = os.environ.get(passthrough, "").strip()
        if val:
            env_vars[passthrough] = val

    run_code = (
        "import os, subprocess, sys\n"
        f"env = dict(os.environ, **{env_vars!r})\n"
        f"proc = subprocess.Popen(['bash', {REMOTE_WORK_ROOT + '/colab_start.sh'!r}], "
        "env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)\n"
        "for line in proc.stdout:\n"
        "    print(line, end='', flush=True)\n"
        "rc = proc.wait()\n"
        "print(f'__RS_COLAB_EXIT__={rc}', flush=True)\n"
    )
    print(
        f"[colab-launcher] Preparing & starting remote server on Colab "
        f"({args.gpu}, MT={args.translation_model}, warmup={args.warmup}, tunnel={args.tunnel}) ...",
        flush=True,
    )
    proc = subprocess.Popen(
        [colab_bin, "exec", "-s", session, "--timeout", "0"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(run_code)
    proc.stdin.close()
    remote_rc: int | None = None
    public_url = ""
    for line in proc.stdout:
        stripped = line.strip()
        if stripped.startswith("__RS_COLAB_EXIT__="):
            try:
                remote_rc = int(stripped.split("=", 1)[1])
            except ValueError:
                remote_rc = 1
            continue
        if stripped.startswith("__RS_PUBLIC_URL__="):
            public_url = stripped.split("=", 1)[1].strip()
            continue
        print(line, end="", flush=True)
    cli_rc = proc.wait()
    if cli_rc != 0:
        raise RuntimeError(f"colab exec failed with exit code {cli_rc}")
    if remote_rc != 0:
        raise RuntimeError(f"Remote colab_start.sh failed (exit code: {remote_rc})")
    return public_url


def _wait_public_probe(public_url: str, *, timeout_seconds: float = 25.0) -> dict:
    repo_root = Path(__file__).resolve().parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from realtime_subtitle.local_inference.remote_client import probe_remote_server

    deadline = time.monotonic() + timeout_seconds
    last: dict = {"ready": False, "error": "timeout"}
    while time.monotonic() < deadline:
        last = probe_remote_server(public_url, timeout=5.0)
        if last.get("ready"):
            return last
        time.sleep(1.0)
    return last


def _build_keepalive_script(*, check_cloudflared: bool, tick_seconds: float, ticks_per_cycle: int) -> str:
    """Return remote Python script that keeps the Colab kernel active and monitors daemons."""
    checks = [
        ("llama-server", "/tmp/rs_llama.pid", "/tmp/rs_llama_server.log"),
        ("server.py", "/tmp/rs_server.pid", "/tmp/rs_server.log"),
    ]
    if check_cloudflared:
        checks.append(("cloudflared", "/tmp/rs_cloudflared.pid", "/tmp/rs_cloudflared.log"))
    return (
        "import os, time\n"
        f"checks = {checks!r}\n"
        f"for _ in range({int(ticks_per_cycle)}):\n"
        "    for name, pid_path, log_path in checks:\n"
        "        alive = False\n"
        "        try:\n"
        "            pid = int(open(pid_path, encoding='utf-8').read().strip())\n"
        "            os.kill(pid, 0)\n"
        "            alive = True\n"
        "        except Exception:\n"
        "            alive = False\n"
        "        if not alive:\n"
        "            print(f'__RS_DEAD__={name}', flush=True)\n"
        "            try:\n"
        "                tail = ''.join(open(log_path, encoding='utf-8', errors='replace').readlines()[-15:])\n"
        "                if tail:\n"
        "                    print(tail, flush=True)\n"
        "            except Exception:\n"
        "                pass\n"
        "            raise SystemExit(2)\n"
        "    print('__RS_KEEPALIVE__=ok', flush=True)\n"
        f"    time.sleep({float(tick_seconds)!r})\n"
        "print('__RS_CYCLE_OK__=1', flush=True)\n"
    )


def _run_keepalive_loop(
    colab_bin: str,
    session: str,
    *,
    check_cloudflared: bool = True,
    tick_seconds: float = 30.0,
    ticks_per_cycle: int = 20,
) -> None:
    """Keep the Colab Jupyter kernel actively executing so Google does not reclaim it as idle.

    Runs 10-minute cycles (20 x 30s) so each new `colab exec` also lets colab-cli refresh
    the runtime proxy token well before expiry, while watching remote daemon PIDs.
    """
    script = _build_keepalive_script(
        check_cloudflared=check_cloudflared,
        tick_seconds=tick_seconds,
        ticks_per_cycle=ticks_per_cycle,
    )
    exec_timeout = str(int(max(90, tick_seconds * 3)))
    consecutive_failures = 0

    while True:
        proc = subprocess.Popen(
            [colab_bin, "exec", "-s", session, "--timeout", exec_timeout],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            proc.stdin.write(script)
            proc.stdin.close()
            cycle_ok = False
            dead_service = ""
            extra_logs: list[str] = []
            for line in proc.stdout:
                stripped = line.strip()
                if stripped == "__RS_KEEPALIVE__=ok":
                    consecutive_failures = 0
                elif stripped == "__RS_CYCLE_OK__=1":
                    cycle_ok = True
                elif stripped.startswith("__RS_DEAD__="):
                    dead_service = stripped.split("=", 1)[1].strip()
                elif dead_service:
                    extra_logs.append(line)
            proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            return

        if dead_service:
            detail = "".join(extra_logs).strip()
            msg = f"Remote process '{dead_service}' exited unexpectedly on Colab."
            if detail:
                msg += f"\n{detail}"
            raise RuntimeError(msg)

        if cycle_ok:
            consecutive_failures = 0
            continue

        # Connection dropped mid-cycle: distinguish transient hiccup vs reclaimed VM.
        if not _session_exists(colab_bin, session):
            raise RuntimeError(
                f"Colab session '{session}' was terminated by Google Colab. "
                "Restart colab_start.bat to provision a new GPU instance."
            )
        consecutive_failures += 1
        backoff = min(30.0, 3.0 * consecutive_failures)
        print(
            f"[colab-launcher] Keepalive connection interrupted; reconnecting in {int(backoff)}s ...",
            flush=True,
        )
        try:
            time.sleep(backoff)
        except KeyboardInterrupt:
            return


def stop_session(colab_bin: str, session: str) -> None:
    print(f"[colab-launcher] Stopping Colab session '{session}' ...", flush=True)
    for attempt in range(3):
        result = subprocess.run([colab_bin, "stop", "-s", session], check=False)
        if result.returncode == 0:
            return
        if attempt < 2:
            time.sleep(2.0)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    start_p = sub.add_parser("start", help="Start/reuse Colab GPU session, sync runtime, launch server & tunnel")
    start_p.add_argument("--session", "-s", default=DEFAULT_SESSION)
    start_p.add_argument("--gpu", default=DEFAULT_GPU, help=f"Colab GPU ({', '.join(SUPPORTED_GPUS)}; default: {DEFAULT_GPU})")
    start_p.add_argument("--translation-model", default=DEFAULT_TRANSLATION_MODEL)
    start_p.add_argument(
        "--tunnel",
        choices=SUPPORTED_TUNNELS,
        default=DEFAULT_TUNNEL,
        help=f"Connectivity mode ({', '.join(SUPPORTED_TUNNELS)}; default: {DEFAULT_TUNNEL})",
    )
    start_p.add_argument(
        "--warmup",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="preload and warm up ASR/MT models on startup (disable with --no-warmup)",
    )
    start_p.add_argument("--local-port", type=int, default=18775)
    start_p.add_argument("--remote-port", type=int, default=18775)
    start_p.add_argument("--llama-port", type=int, default=18776)
    start_p.add_argument("--identity", "-i", default="", help="Optional SSH key path (--tunnel ssh only)")
    start_p.add_argument("--keep-vm", action="store_true", help="Do not stop the Colab VM when launcher exits")

    stop_p = sub.add_parser("stop", help="Stop the Colab GPU session")
    stop_p.add_argument("--session", "-s", default=DEFAULT_SESSION)

    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    colab_bin = shutil.which("colab")
    if not colab_bin:
        print("[colab-launcher] ERROR: 'colab' CLI not found on PATH. Install google-colab-cli first.", file=sys.stderr)
        return 1

    if args.command == "stop":
        stop_session(colab_bin, args.session)
        return 0

    try:
        args.gpu = normalize_gpu(args.gpu)
    except ValueError as exc:
        print(f"[colab-launcher] ERROR: {exc}", file=sys.stderr)
        return 2

    ssh_bin: str | None = None
    identity_priv: str | None = None
    identity_pub: str | None = None
    if args.tunnel == "ssh":
        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            print("[colab-launcher] ERROR: 'ssh' client not found on PATH (needed for --tunnel ssh).", file=sys.stderr)
            return 1
        identity_priv, identity_pub = _find_ssh_identity(args.identity or None)
        if not identity_pub:
            print(
                "[colab-launcher] ERROR: No SSH key found (~/.ssh/id_ed25519.pub or id_ecdsa.pub). "
                "Run: ssh-keygen -t ed25519",
                file=sys.stderr,
            )
            return 1

    repo_root = Path(__file__).resolve().parent.parent
    if _session_exists(colab_bin, args.session):
        print(f"[colab-launcher] Reusing active Colab session '{args.session}'.", flush=True)
    else:
        print(f"[colab-launcher] Creating Colab GPU session '{args.session}' (--gpu {args.gpu}) ...", flush=True)
        _create_session(colab_bin, args.session, args.gpu)

    try:
        _sync_runtime_bundle(colab_bin, args.session, repo_root)
        auth_token = (
            os.environ.get("REMOTE_AUTH_TOKEN", "").strip() or secrets.token_urlsafe(24)
            if args.tunnel == "cloudflared"
            else ""
        )
        public_url = _start_remote_services(colab_bin, args.session, args, auth_token=auth_token)

        if args.tunnel == "cloudflared":
            if not public_url:
                raise RuntimeError("Cloudflare tunnel did not report a public URL")
            print("[colab-launcher] Verifying Cloudflare tunnel from local machine ...", flush=True)
            probe = _wait_public_probe(public_url, timeout_seconds=25.0)
            if not probe.get("ready"):
                print(
                    f"[colab-launcher] WARNING: Local probe did not confirm ready yet ({probe.get('error')}); "
                    "DNS propagation may take a few more seconds.",
                    flush=True,
                )
            print("\n======================================================================", flush=True)
            print(f"  Colab 远程推理服务已就绪 (Protocol v2 / Opus, GPU: {args.gpu}, MT: {args.translation_model})", flush=True)
            print(f"  客户端 WebSocket 地址 (含一次性鉴权令牌):", flush=True)
            print(f"    {public_url}", flush=True)
            if args.keep_vm:
                print("  按 Ctrl+C 退出（--keep-vm 已启用，Colab GPU 实例将保持运行）", flush=True)
            else:
                print("  按 Ctrl+C 停止并自动释放 Colab GPU 实例", flush=True)
            print("======================================================================\n", flush=True)
            _run_keepalive_loop(colab_bin, args.session, check_cloudflared=True)
        else:
            assert ssh_bin is not None
            ssh_cmd = build_ssh_forward_command(
                ssh_bin=ssh_bin,
                colab_bin=colab_bin,
                session=args.session,
                local_port=args.local_port,
                remote_port=args.remote_port,
                identity_priv=identity_priv,
                identity_pub=identity_pub,
            )
            print("\n======================================================================", flush=True)
            print(f"  Colab 远程推理服务已就绪 (Protocol v2 / Opus, GPU: {args.gpu}, MT: {args.translation_model})", flush=True)
            print(f"  客户端 WebSocket 地址: ws://127.0.0.1:{args.local_port}", flush=True)
            if args.keep_vm:
                print("  按 Ctrl+C 断开端口转发（--keep-vm 已启用，Colab GPU 实例将保持运行）", flush=True)
            else:
                print("  按 Ctrl+C 停止转发并自动释放 Colab GPU 实例", flush=True)
            print("======================================================================\n", flush=True)

            proc = subprocess.Popen(ssh_cmd)
            try:
                proc.wait()
            except KeyboardInterrupt:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
    except Exception as exc:
        print(f"[colab-launcher] ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if not args.keep_vm:
            stop_session(colab_bin, args.session)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
