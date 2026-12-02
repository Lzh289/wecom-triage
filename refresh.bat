@echo off
REM ---------------------------------------------------------------
REM  WeCom Triage - refresh decrypted data, then launch the panel
REM  WeCom databases are encrypted AND we read a snapshot, so new
REM  messages only show up after re-running the decryption tool.
REM  This script does: decrypt -> start panel.
REM  ASCII only (see start.bat).
REM ---------------------------------------------------------------
chcp 65001 >nul
title WeCom Triage - Refresh
cd /d "%~dp0"

echo ============================================
echo   WeCom Triage - Refresh and Launch
echo ============================================
echo.

REM ---- find python (same rules as start.bat) ----
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY if exist ".venv\bin\python.exe" set "PY=%~dp0.venv\bin\python.exe"
if not defined PY (
    where py >nul 2>nul
    if not errorlevel 1 for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
)
if not defined PY set "PY=python"
"%PY%" -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.10+ not found. Install from python.org
    pause
    exit /b 1
)

REM ---- where the decryption tool lives ----
if "%WECOM_TOOL_DIR%"=="" set "WECOM_TOOL_DIR=%~dp0tools\wecom-decrypt"

if not exist "%WECOM_TOOL_DIR%\decrypt_wxwork_db.py" (
    echo [WARN] decryption tool not found at:
    echo        %WECOM_TOOL_DIR%
    echo.
    echo   Set it explicitly, e.g.:
    echo     set WECOM_TOOL_DIR=%~dp0tools\wecom-decrypt
    echo.
    echo   See README "How to use with WeCom" for how to get the tool.
    echo   Launching the panel with whatever data we already have...
    echo.
    goto :launch
)

echo [1/2] Re-decrypting WeCom databases...
pushd "%WECOM_TOOL_DIR%"
"%PY%" decrypt_wxwork_db.py
if errorlevel 1 (
    echo.
    echo [WARN] decryption failed - launching with existing data.
    echo        Is WeCom running and logged in? Keys are cached after the first run.
    echo.
)
popd
echo.

:launch
echo [2/2] Starting panel...
"%PY%" -m wecom_triage.panel --db-dir "%WECOM_TOOL_DIR%\wxwork_decrypted" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo [exit %RC%] startup failed - see the message above.
    pause
)
exit /b %RC%
