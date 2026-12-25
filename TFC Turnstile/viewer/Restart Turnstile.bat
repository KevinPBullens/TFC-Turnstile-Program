@echo off
title Restart the turnstile
rem Stops the turnstile, waits a moment, and starts it again. Use this if the turnstile acts up,
rem or after IT changes settings.ini.
echo Stopping the turnstile...
schtasks /end /tn "TFC Turnstile" >nul 2>&1
timeout /t 3 /nobreak >nul
echo Starting the turnstile...
schtasks /run /tn "TFC Turnstile" >nul 2>&1
if errorlevel 1 (
  echo Could not start the turnstile. The "TFC Turnstile" task is missing or blocked. Ask IT.
  pause
  exit /b 1
)
set "PY="
py -3.13 --version >nul 2>nul && set "PY=py -3.13"
if not defined PY (where py >nul 2>nul && set "PY=py")
if not defined PY set "PY=python"
title Turnstile - live feed (closing this window does not stop the turnstile)
%PY% "%~dp0viewer.py"
pause
