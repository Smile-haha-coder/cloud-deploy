@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

call "%~dp0_env.bat"
if errorlevel 1 (
  set "EC=!errorlevel!"
  if not defined CDP_NO_PAUSE pause
  endlocal & exit /b !EC!
)

set "TEST_ARGS=--tests"
if /i "%CDP_SKIP_TESTS%"=="1" set "TEST_ARGS="

echo.
echo Packing Docker Web deploy tar.gz (without version) ...
"%PY%" -u pack_web.py %TEST_ARGS% %*
set "EC=!errorlevel!"
if not "!EC!"=="0" echo [ERROR] Web package failed with code !EC!
if not defined CDP_NO_PAUSE pause
endlocal & exit /b %EC%
