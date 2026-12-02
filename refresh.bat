@echo off
REM ---------------------------------------------------------------
REM  Kept for muscle memory: refresh.bat is now the same thing as
REM  start.bat (decrypt snapshot -> flame widget -> panel).
REM  ASCII only - see the note in start.bat.
REM ---------------------------------------------------------------
call "%~dp0start.bat" %*
exit /b %ERRORLEVEL%
