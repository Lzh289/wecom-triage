@echo off
REM ---------------------------------------------------------------
REM  WeCom Triage - refresh decrypted data, then launch the panel
REM  ASCII only: cmd.exe parses .bat with the OEM codepage.
REM ---------------------------------------------------------------
chcp 65001 >nul
title WeCom Triage
cd /d "%~dp0"

set "VPY=.venv\Scripts\python.exe"
if not exist "%VPY%" (
    echo [ERROR] .venv not found. Run:
    echo    python -m venv .venv
    echo    .venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)

REM Where the decryption tool lives. Override with WECOM_TOOL_DIR.
if "%WECOM_TOOL_DIR%"=="" set "WECOM_TOOL_DIR=tools\wecom-decrypt"
if not exist "%WECOM_TOOL_DIR%\decrypt_wxwork_db.py" goto :norefresh

echo Refreshing decrypted databases...
pushd "%WECOM_TOOL_DIR%"
"%VPY%" decrypt_wxwork_db.py
popd
echo.

:norefresh
echo Starting panel...
"%VPY%" -m wecom_triage.panel --db-dir "%WECOM_TOOL_DIR%\wxwork_decrypted" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo [exit %RC%] startup failed - see the message above.
    pause
)
exit /b %RC%
