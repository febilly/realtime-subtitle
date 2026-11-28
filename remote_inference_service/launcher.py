#!/usr/bin/env python3
"""Unified launcher and health diagnosis for Realtime Subtitle Remote Inference Server on Windows.

默认加载 Qwen3-ASR 1.7B + Hy-MT3 7B StreamRevise (进程内直接加载 local_models/hymt3-7b/*.gguf)。
外部 llama-server 仅作内置引擎不可用时的回退 (见 run_hymt3_llama_server.bat)。
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SERVICE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SERVICE_DIR.parent
for _p in (str(PROJECT_ROOT), str(SERVICE_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from protocol import DEFAULT_TRANSLATION_MODEL, find_translation_gguf, normalize_model_kind  # noqa: E402
from winutils import REQUIRED_MODULES, check_dependencies, check_port_in_use, get_local_ips  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

os.system("")  # Enable ANSI escape sequences on Windows
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
CYAN = "\033[96m"
BOLD = "\033[1m"
RESET = "\033[0m"

MODELS_ROOT = PROJECT_ROOT / "local_models"
SERVER_PY = SERVICE_DIR / "server_windows.py"


def check_models(models_dir: Path, *, translation_model: str = DEFAULT_TRANSLATION_MODEL) -> dict[str, dict[str, Any]]:
    from realtime_subtitle.local_inference.model_manager import (
        TRANSLATION_MODEL_SPECS,
        llama_runtime_required_paths,
        qwen3_required_paths,
    )

    kind = normalize_model_kind(translation_model)
    qwen_missing = [p.name for p in qwen3_required_paths(models_dir) if not p.is_file()]

    mt_gguf = find_translation_gguf(models_dir, kind)
    spec = TRANSLATION_MODEL_SPECS.get(kind, {})
    dir_name = spec.get("dir_name", kind)
    if mt_gguf is None:
        mt_missing = [f"{dir_name}/*.gguf"]
    else:
        mt_missing = [p.name for p in llama_runtime_required_paths(models_dir) if not p.is_file()]

    return {
        "Qwen3-ASR (语音识别)": {
            "ready": len(qwen_missing) == 0,
            "missing": qwen_missing,
        },
        f"{kind} (实时流式翻译)": {
            "ready": len(mt_missing) == 0,
            "missing": mt_missing,
        },
    }


def print_banner(translation_model: str) -> None:
    print(f"""
{CYAN}================================================================{RESET}
{BOLD}     Realtime Subtitle 远程推理服务端 一键启动器 (Windows)      {RESET}
{CYAN}================================================================{RESET}
项目路径: {PROJECT_ROOT}
模型目录: {MODELS_ROOT}
翻译模型: {translation_model}
Python:   {sys.executable} (v{sys.version.split()[0]})
""")


def _port_conflict_hosts(host: str) -> tuple[str, ...]:
    hosts = ["127.0.0.1"]
    if host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::", ""):
        hosts.append(host)
    else:
        for ip in get_local_ips():
            if ip != "127.0.0.1":
                hosts.append(ip)
                break
    return tuple(dict.fromkeys(hosts))


def run() -> None:
    parser = argparse.ArgumentParser(description="Realtime Subtitle 远程推理服务一键启动")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址 (默认 0.0.0.0；仅本机请传 127.0.0.1)")
    parser.add_argument("--port", type=int, default=18775, help="WebSocket 端口 (默认 18775)")
    parser.add_argument(
        "--translation-model",
        default=os.getenv("REMOTE_TRANSLATION_MODEL") or DEFAULT_TRANSLATION_MODEL,
        help="翻译模型类型 (默认 hymt3-7b)",
    )
    parser.add_argument("--models-root", default=str(MODELS_ROOT))
    parser.add_argument("--check-only", action="store_true", help="仅执行环境诊断并退出")
    args = parser.parse_args()

    models_root = Path(args.models_root).expanduser().resolve()
    model_kind = normalize_model_kind(args.translation_model)
    print_banner(model_kind)

    if check_port_in_use(args.port, _port_conflict_hosts(args.host)):
        print(f"{RED}[错误] 端口 {args.port} 已被占用！{RESET}")
        sys.exit(1)

    print(f"{BOLD}[1/4] 检查运行依赖...{RESET}")
    installed, missing = check_dependencies()
    if missing:
        print(f"{YELLOW}[提示] 检测到缺少以下依赖库:{RESET}")
        for dep in missing:
            print(f"  - {RED}[MISSING]{RESET} {dep}")
        print(f"请先执行: pip install -r requirements.txt")
    else:
        print(f"  {GREEN}[OK]{RESET} 所有核心依赖库均已就绪 ({len(installed)}/{len(REQUIRED_MODULES)})")

    print(f"\n{BOLD}[2/4] 检查模型资产 ({models_root})...{RESET}")
    model_statuses = check_models(models_root, translation_model=model_kind)
    for model_name, info in model_statuses.items():
        if info["ready"]:
            print(f"  - {GREEN}✓ 就绪{RESET}: {model_name}")
        else:
            print(f"  - {RED}✕ 缺失{RESET}: {model_name} (缺少: {', '.join(info['missing'])})")

    if args.check_only:
        print(f"\n{GREEN}诊断完成。{RESET}")
        return

    print(f"\n{BOLD}[3/4] 网络地址配置{RESET}")
    print(f"服务端监听地址: {args.host}:{args.port}")
    print(f"{CYAN}供客户端填写的远程连接地址:{RESET}")
    for ip in get_local_ips():
        print(f"   ► {BOLD}{GREEN}ws://{ip}:{args.port}{RESET}")
    print(f"{YELLOW}[防火墙提醒] 若局域网无法连入，请运行「允许局域网访问(防火墙放行).bat」放行 TCP {args.port}。{RESET}")
    print(f"{YELLOW}[安全提醒] 本服务无鉴权，请仅在可信局域网内开放。{RESET}")

    subprocesses: list[subprocess.Popen] = []

    def _terminate_subprocesses() -> None:
        for proc in subprocesses:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass
        time.sleep(0.5)
        for proc in subprocesses:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass

    def cleanup_processes(*_) -> None:
        print(f"\n{YELLOW}正在安全停止服务端与子进程...{RESET}")
        _terminate_subprocesses()
        print(f"{GREEN}所有服务已停止。{RESET}")
        sys.exit(0)

    signal.signal(signal.SIGINT, cleanup_processes)
    signal.signal(signal.SIGTERM, cleanup_processes)

    print(f"\n{BOLD}[4/4] 启动 WebSocket 主推理服务...{RESET}")
    server_cmd = [
        sys.executable,
        str(SERVER_PY),
        "--host", args.host,
        "--port", str(args.port),
        "--runtime-root", str(PROJECT_ROOT),
        "--models-root", str(models_root),
        "--translation-model", model_kind,
    ]

    main_proc = subprocess.Popen(server_cmd)
    subprocesses.append(main_proc)

    exit_code = 0
    try:
        while True:
            polled = main_proc.poll()
            if polled is not None:
                exit_code = polled
                break
            time.sleep(0.5)
    except SystemExit:
        raise
    except BaseException:
        pass
    finally:
        _terminate_subprocesses()

    if exit_code == 0:
        print(f"{GREEN}服务端已退出。{RESET}")
    else:
        print(f"{RED}[错误] 服务端异常退出 (exit code {exit_code})，请查看上方日志。{RESET}")
    sys.exit(exit_code or 0)


if __name__ == "__main__":
    run()
