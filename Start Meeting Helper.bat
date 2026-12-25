@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_EXE=python.exe"
set "PYTHONW_EXE=pythonw.exe"
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"
if exist ".venv\Scripts\pythonw.exe" set "PYTHONW_EXE=.venv\Scripts\pythonw.exe"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p=Get-CimInstance Win32_Process | Where-Object { ($_.Name -like 'python*') -and $_.CommandLine -match 'meeting_helper_(modern|web)_gui\.py' }; if ($p) { exit 2 }"
if errorlevel 2 (
  echo PySufler already running.
  powershell -NoProfile -Command "Start-Sleep -Seconds 3"
  exit /b 0
)

set "GUI_ENTRY=meeting_helper_web_gui.py"
if not exist "frontend\dist\index.html" set "GUI_ENTRY=meeting_helper_modern_gui.py"
"%PYTHON_EXE%" -m py_compile "%GUI_ENTRY%"
if errorlevel 1 (
  echo.
  echo Failed to validate PySufler GUI: %GUI_ENTRY%
  pause
  exit /b 1
)

start "PySufler" "%PYTHONW_EXE%" "%GUI_ENTRY%" %*
exit /b 0
