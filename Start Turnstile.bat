@echo off
title Turnstile - leave this window open
cd /d "%~dp0"
set "PY="
py -3.13 --version >nul 2>nul && set "PY=py -3.13"
if not defined PY (where py >nul 2>nul && set "PY=py")
if not defined PY set "PY=python"
%PY% "program\turnstile.py"
echo.
echo The program has stopped.
pause
