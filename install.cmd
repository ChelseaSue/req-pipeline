@echo off
rem One-click install of req-pipeline. Arguments are passed on, e.g.: install.cmd -IndexUrl https://mirror/simple
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set CODE=%ERRORLEVEL%
if "%~1"=="" pause
exit /b %CODE%
