@echo off
title Turnstile - live feed (closing this window does not stop the turnstile)
rem Starts the turnstile (the "TFC Turnstile" task, which runs as SYSTEM), then shows its live feed.
rem If the turnstile is already running, it only opens the feed.
schtasks /run /tn "TFC Turnstile" >nul 2>&1
if errorlevel 1 (
  echo Could not start the turnstile. The "TFC Turnstile" task is missing or blocked. Ask IT.
  echo.
)
set "PY="
py -3.13 --version >nul 2>nul && set "PY=py -3.13"
if not defined PY (where py >nul 2>nul && set "PY=py")
if not defined PY set "PY=python"
%PY% "%~dp0viewer.py"
pause
