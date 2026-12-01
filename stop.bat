@echo off
REM ASCII only - see the note in start.bat
chcp 65001 >nul
title Stop WeChat Unread Overview
cd /d "%~dp0"

echo Looking for leftover background processes...
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$found = 0;" ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" -ErrorAction SilentlyContinue | ForEach-Object {" ^
  "  if ($_.CommandLine -and $_.CommandLine -match 'wecom_triage') {" ^
  "    $script:found++; Write-Host ('  kill PID ' + $_.ProcessId);" ^
  "    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } };" ^
  "if (-not $script:found) { Write-Host '  none found.' }"

echo.
echo Done.
timeout /t 2 >nul
exit /b 0
