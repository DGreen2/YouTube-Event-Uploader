@echo off
rem Puts a "DJGreen Event Uploader" shortcut (with the program's icon) on your Desktop.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\DJGreen Event Uploader.lnk');" ^
  "$s.TargetPath='%~dp0Start Uploader.bat';$s.WorkingDirectory='%~dp0';$s.IconLocation='%~dp0assets\icon.ico';$s.WindowStyle=7;$s.Save()"
echo Shortcut created on your Desktop.
pause
