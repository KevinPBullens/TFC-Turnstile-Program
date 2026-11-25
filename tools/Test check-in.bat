@echo off
title Test check-in
cd /d "%~dp0.."
set "PY="
py -3.13 --version >nul 2>nul && set "PY=py -3.13"
if not defined PY (where py >nul 2>nul && set "PY=py")
if not defined PY set "PY=python"
%PY% "program\checkin_test.py"
echo.
echo Results saved to tools\checkin_test_results.txt
pause
