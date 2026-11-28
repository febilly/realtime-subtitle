@echo off
chcp 65001 >nul
title Realtime Subtitle Hy-MT3 7B llama-server (Windows fallback backend)

setlocal enabledelayedexpansion

cd /d "%~dp0.."
set "PROJECT_ROOT=%CD%"
set "PORT=18776"

echo =======================================================
echo       Realtime Subtitle Hy-MT3 7B llama-server
echo =======================================================
echo.
echo [Info] server_windows.py loads local_models\hymt3-7b\*.gguf in-process by default.
echo        Use this script only as an external HTTP fallback on 127.0.0.1:%PORT%.
echo.

set "HYMT_MODEL="
for %%F in ("%PROJECT_ROOT%\local_models\hymt3-7b\*.gguf") do (
    echo %%~nxF | findstr /i ".imatrix." >nul
    if errorlevel 1 (
        if not defined HYMT_MODEL set "HYMT_MODEL=%%~fF"
    )
)

if not defined HYMT_MODEL (
    echo [ERROR] Hy-MT3 7B GGUF not found under:
    echo         %PROJECT_ROOT%\local_models\hymt3-7b\*.gguf
    pause
    exit /b 1
)

set "LLAMA_SERVER="
if exist "%PROJECT_ROOT%\llama-server.exe" (
    set "LLAMA_SERVER=%PROJECT_ROOT%\llama-server.exe"
) else if exist "%PROJECT_ROOT%\local_models\llama-server.exe" (
    set "LLAMA_SERVER=%PROJECT_ROOT%\local_models\llama-server.exe"
) else if exist "%PROJECT_ROOT%\local_models\llama_vulkan_b11985\llama-server.exe" (
    set "LLAMA_SERVER=%PROJECT_ROOT%\local_models\llama_vulkan_b11985\llama-server.exe"
) else (
    for %%P in (llama-server.exe) do set "LLAMA_SERVER=%%~$PATH:P"
)

if "%LLAMA_SERVER%"=="" (
    echo [ERROR] llama-server.exe not found in project root, local_models, or PATH.
    pause
    exit /b 1
)

echo llama-server: %LLAMA_SERVER%
echo Model:        %HYMT_MODEL%
echo Listen:       127.0.0.1:%PORT%
echo.

"%LLAMA_SERVER%" -m "%HYMT_MODEL%" --port %PORT% --host 127.0.0.1 -c 4096 -ngl 99 --override-kv tokenizer.ggml.eos_token_id=int:127960

if errorlevel 1 (
    echo.
    echo [llama-server exited with code %ERRORLEVEL%]
    pause
)
