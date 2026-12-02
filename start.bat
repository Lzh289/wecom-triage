@echo off
REM ---------------------------------------------------------------
REM  WeCom Triage - one-click launcher
REM
REM  What it does:
REM    1. Re-decrypt the local WeCom databases (so the snapshot is fresh)
REM    2. Start the flame widget (floating desktop indicator)
REM    3. Start the panel window
REM
REM  Why step 1: this app reads a *snapshot*. Without re-decrypting you
REM  would keep seeing yesterday's unread even after reading everything.
REM
REM  Where is the decryption tool?
REM    %WECOM_TOOL_DIR%  (set it once, e.g. setx WECOM_TOOL_DIR D:\wecom-decrypt-tools)
REM    otherwise <project>\tools\wecom-decrypt
REM  If neither exists we skip step 1 and use the last known snapshot.
REM
REM  ZERO third-party dependencies for the app itself: any Python 3.10+.
REM  A local .venv is used if present.
REM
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

REM ---- locate the decryption tool ----
if "%WECOM_TOOL_DIR%"=="" set "WECOM_TOOL_DIR=%~dp0tools\wecom-decrypt"
set "SNAPSHOT=%WECOM_TOOL_DIR%\wxwork_decrypted"

echo [1/3] Refreshing the data snapshot ...
if not exist "%WECOM_TOOL_DIR%\decrypt_wxwork_db.py" (
    echo      [WARN] decryption tool not found at:
    echo             %WECOM_TOOL_DIR%
    echo            Skipping refresh; the app will use the last snapshot.
    echo            Set it once with:
    echo              setx WECOM_TOOL_DIR D:\path\to\wechat-decrypt
    echo.
    goto :launch
)
REM WeCom keeps recent messages in its WAL until it exits.
REM refresh closes it gracefully, decrypts, then reopens it.
"%PY%" -m wecom_triage refresh
if errorlevel 1 (
    echo.
    echo      [WARN] snapshot refresh failed - continuing with the last one.
    echo.
)
echo.

:launch
REM Only pass --db-dir when the folder really exists, otherwise let the app
REM fall back to the directory it remembered from the last successful collect.
set "DBARG="
if exist "%SNAPSHOT%" set DBARG=--db-dir "%SNAPSHOT%"

echo [2/3] Starting the flame widget ...
REM --no-collect: the panel below does the collecting, the widget just reads.
start "" /b "%PY%" -m wecom_triage widget %DBARG% --no-collect --interval 15
echo.

echo [3/3] Starting the panel ...
echo Close the panel window to stop everything.
echo.

"%PY%" -m wecom_triage.panel %DBARG% %*
set "RC=%ERRORLEVEL%"

REM panel closed -> stop the widget started above as well
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" -ErrorAction SilentlyContinue | ForEach-Object {" ^
  "  if ($_.CommandLine -and $_.CommandLine -match 'wecom_triage widget') {" ^
  "    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } }" >nul 2>nul

if not "%RC%"=="0" (
    echo.
    echo [exit %RC%] startup failed - see the message above.
    echo.
    pause
)
exit /b %RC%
