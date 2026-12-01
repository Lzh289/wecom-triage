@echo off
REM ---------------------------------------------------------------
REM  WeCom Triage - one-click launcher
REM  This project has ZERO third-party dependencies, so no venv is
REM  required: any Python 3.10+ works. A local .venv is used if present.
REM  NOTE: keep this file ASCII-only - cmd.exe parses .bat with the OEM
REM  codepage, so UTF-8 Chinese here would break parsing.
REM ---------------------------------------------------------------
chcp 65001 >nul
title WeCom Triage
cd /d "%~dp0"

echo ============================================
echo   WeCom Triage - Launcher
echo ============================================
echo.

REM 1) prefer a local venv if the user made one
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY if exist ".venv\bin\python.exe" set "PY=%~dp0.venv\bin\python.exe"

REM 2) otherwise the py launcher
if not defined PY (
    where py >nul 2>nul
    if not errorlevel 1 for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
)

REM 3) otherwise plain python on PATH
if not defined PY set "PY=python"

"%PY%" -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.10+ not found.
    echo.
    echo   Install it from https://www.python.org/downloads/
    echo   ^(tick "Add python.exe to PATH" during setup^)
    echo.
    pause
    exit /b 1
)

echo Starting... a panel window will open shortly.
echo Close that window to stop everything.
echo.

"%PY%" -m wecom_triage.panel %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo [exit %RC%] startup failed - see the message above.
    echo.
    pause
)
exit /b %RC%
