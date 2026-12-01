@echo off
REM ---------------------------------------------------------------
REM  WeChat Unread Overview - one-click launcher
REM  NOTE: keep this file ASCII-only. cmd.exe parses .bat using the
REM  OEM codepage (936 on zh-CN), so UTF-8 Chinese here breaks parsing.
REM  Chinese messages come from the Python program, which sets UTF-8.
REM ---------------------------------------------------------------
chcp 65001 >nul
title WeChat Unread Overview
cd /d "%~dp0"

echo ============================================
echo   WeChat Unread Overview - Launcher
echo ============================================
echo.

set "VPY=.venv\Scripts\python.exe"
if not exist "%VPY%" set "VPY=.venv\bin\python.exe"
if not exist "%VPY%" (
    echo [ERROR] virtual environment .venv not found.
    echo.
    echo   python -m venv .venv
    echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

"%VPY%" -c "import wechatauto" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] missing dependency: wechatauto-replica
    echo.
    echo   "%VPY%" -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

echo Starting... a panel window will open shortly.
echo Close that window to stop everything.
echo.

"%VPY%" -m wecom_triage.panel %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo [exit %RC%] startup failed - see the message above.
    echo.
    pause
)
exit /b %RC%
