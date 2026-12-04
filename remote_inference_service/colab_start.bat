@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
set "REPO_ROOT=%SCRIPT_DIR%.."
set "PY_BIN=%REPO_ROOT%\.venv\Scripts\python.exe"
if not exist "%PY_BIN%" set "PY_BIN=python"
"%PY_BIN%" "%SCRIPT_DIR%colab_launcher.py" start %*
endlocal
