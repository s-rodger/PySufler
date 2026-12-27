@echo off
setlocal
if not defined LOCALAPPDATA exit /b 1
if not exist "%~dp0PySufler.exe" exit /b 2
if exist "%~dp0.env" (
  echo Use a clean portable directory without an .env file.
  pause
  exit /b 3
)
set "APPDATA=%LOCALAPPDATA%\PySufler-Preview-2.1-P31"
start "" /D "%~dp0" "%~dp0PySufler.exe"
