@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "WEB_PORT=18080"
call :detect_port %*
if exist "bin\web-!WEB_PORT!.stop-requested" del /f /q "bin\web-!WEB_PORT!.stop-requested" >nul 2>&1

call "%~dp0_env.bat"
if errorlevel 1 (
    set "EC=!errorlevel!"
    if not defined CDP_NO_PAUSE pause
    endlocal & exit /b !EC!
)

for %%F in (web_server.py main.py frontend\index.html requirements-web.txt) do if not exist "%%F" (
    echo [ERROR] Missing runtime file: %%F
    echo Please unpack or build the latest Web package again.
    if not defined CDP_NO_PAUSE pause
    endlocal & exit /b 2
)

if not exist "bin\conf\keys" mkdir "bin\conf\keys" >nul 2>&1
if not exist "bin\cache" mkdir "bin\cache" >nul 2>&1
if not exist "bin\log" mkdir "bin\log" >nul 2>&1

echo.
echo Starting CloudDeploy Pro (Web mode)...
echo URL:         http://127.0.0.1:!WEB_PORT!/
echo Change port: run_web.bat --port 18081
echo Stop:        stop_web.bat !WEB_PORT!
echo.

"%PY%" -u web_server.py --pid-file "bin\web-{port}.pid" %*
set "EC=!errorlevel!"
if exist "bin\web-!WEB_PORT!.stop-requested" (
    del /f /q "bin\web-!WEB_PORT!.stop-requested" >nul 2>&1
    set "EC=0"
    echo [web] Service stopped by stop_web.bat
)
if not "!EC!"=="0" (
    echo.
    echo [ERROR] Web service exited with code !EC!
    if "!EC!"=="2" echo Port is in use or the command arguments are invalid.
    if not defined CDP_NO_PAUSE pause
)
endlocal & exit /b %EC%

:detect_port
if "%~1"=="" exit /b 0
if /i "%~1"=="--port" (
    if not "%~2"=="" set "WEB_PORT=%~2"
    exit /b 0
)
shift
goto detect_port
