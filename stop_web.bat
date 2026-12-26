@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

set "PORT=%~1"
if not defined PORT set "PORT=18080"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_web.ps1" -Port "%PORT%"
set "EC=%errorlevel%"
endlocal & exit /b %EC%
