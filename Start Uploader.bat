@echo off
cd /d "%~dp0"
set FRC_DASHBOARD_LAN=1
title DJGreen Event Uploader backend
".venv\Scripts\python.exe" -W ignore run_with_truststore.py
echo.
echo uploader stopped
pause
