@echo off
cd /d "%~dp0.."
where py >nul 2>&1 && py -3 -m gm tui && exit /b %ERRORLEVEL%
python -m gm tui
if errorlevel 1 pause
