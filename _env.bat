@echo off
setlocal EnableExtensions
REM Shared: resolve Python 3.10+ and clear broken pip proxy
set "PY="
if exist "%~dp0.python-path" set /p PY=<"%~dp0.python-path"
if not defined PY if exist "D:\python\python310\python.exe" set "PY=D:\python\python310\python.exe"
if not defined PY for /f "delims=" %%P in ('py -3.10 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%P"
if not defined PY for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%P"
if not defined PY (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        "%%P" -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
        if not errorlevel 1 set "PY=%%P" & goto :py_found
    )
)
:py_found
if not defined PY (
    echo [ERROR] Python 3.10+ not found.
    echo   Install Python 3.10+ or create .python-path with full path to python.exe
    exit /b 1
)
"%PY%" -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Need Python 3.10+, got: %PY%
    exit /b 1
)
set "PIP_NO_PROXY=*"
set "HTTP_PROXY="
set "HTTPS_PROXY="
set "ALL_PROXY="
set "http_proxy="
set "https_proxy="
set "all_proxy="
endlocal & set "PY=%PY%"