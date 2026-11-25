@echo off
title Turnstile - install (one time)
cd /d "%~dp0"
set "PY="
py -3.13 --version >nul 2>nul && set "PY=py -3.13"
if not defined PY (where py >nul 2>nul && set "PY=py")
if not defined PY set "PY=python"
echo Using: %PY%
%PY% --version
echo Installing the reader software this program needs (pyscard)...
echo.
%PY% -m pip install --upgrade pyscard
echo.
echo If you see "Successfully installed" above, you are done. You can close this window.
pause
