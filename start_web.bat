@echo off
REM CloudDeploy Pro Web 模式启动（本机 Session 鉴权）
REM 用法:
REM   start_web.bat
REM   start_web.bat --port 18080
REM   start_web.bat --no-browser
call "%~dp0run_web.bat" %*
exit /b %errorlevel%
