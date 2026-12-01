@echo off
rem One-time setup for the DJGreen Event Uploader on a PC. Run from this folder.
cd /d "%~dp0"
echo === DJGreen Event Uploader setup ===

rem Python 3.12 is what this was tested with; fall back to whatever "python" is.
set "PY=py -3.12"
%PY% --version >nul 2>nul || set "PY=python"
%PY% --version >nul 2>nul || (echo Python 3.12 is required: https://www.python.org/downloads/ & pause & exit /b 1)

if not exist .venv\Scripts\python.exe (
  echo Creating .venv ...
  %PY% -m venv .venv || (pause & exit /b 1)
)

echo Installing packages ...
.venv\Scripts\python.exe -m pip install -r requirements.txt && goto pkgsok
echo Normal install failed (SSL-inspecting network?). Retrying with the Windows certificate store ...
.venv\Scripts\python.exe make_ca_bundle.py "%TEMP%\windows-ca.pem" || goto pkgfail
.venv\Scripts\python.exe -m pip install --cert "%TEMP%\windows-ca.pem" -r requirements.txt && goto pkgsok
:pkgfail
echo.
echo Package install failed. Try a different network (e.g. a phone hotspot).
pause & exit /b 1
:pkgsok

rem The uploader looks for its Google client file in %USERPROFILE%\.ytuploader (it also finds the one in this folder)
if not exist "%USERPROFILE%\.ytuploader" mkdir "%USERPROFILE%\.ytuploader"
if exist client_secrets.json (
  copy /y client_secrets.json "%USERPROFILE%\.ytuploader\client_secrets.json" >nul
) else (
  echo WARNING: client_secrets.json is missing from this folder; copy it here and run this again.
)

echo.
echo Setup done. Next:
echo   1. Run:  .venv\Scripts\python.exe sign_in.py      (sign in to Google once; skip if you were already signed in to the FRC uploader)
echo   2. Then double-click "Start Uploader.bat"
pause
