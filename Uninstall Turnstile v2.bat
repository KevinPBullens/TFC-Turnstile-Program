@echo off
title Uninstall TFC Turnstile v2
net session >nul 2>&1
if %errorlevel%==0 goto admin
echo Asking for administrator permission...
powershell -NoProfile -Command "Start-Process -FilePath \"%~f0\" -Verb RunAs"
exit /b
:admin
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\uninstall.ps1"
echo.
pause
