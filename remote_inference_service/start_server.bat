@echo off
rem Realtime Subtitle Remote Inference Server - Windows one-click entry
rem Closing this console window stops the server and its child processes.
setlocal
cd /d "%~dp0.."

set "PYTHON_EXE="
if exist "%CD%\.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%CD%\.venv\Scripts\python.exe"
) else (
    for %%P in (python.exe) do set "PYTHON_EXE=%%~$PATH:P"
)

if not defined PYTHON_EXE (
    echo [ERROR] Python not found. Please install Python 3.10+ or create .venv
    pause
    exit /b 1
)

rem 0.0.0.0 = accept LAN connections (the service has NO authentication; trusted networks only).
"%PYTHON_EXE%" "%~dp0launcher.py" --host 0.0.0.0 %*

if errorlevel 1 (
    echo.
    echo Server stopped with exit code %ERRORLEVEL%.
    pause
)
