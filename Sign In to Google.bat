@echo off
cd /d "%~dp0"
title DJGreen Event Uploader - Google sign-in
if not exist ".venv\Scripts\python.exe" (
    echo The .venv folder was not found. Run setup_uploader.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -W ignore sign_in.py
echo.
pause
