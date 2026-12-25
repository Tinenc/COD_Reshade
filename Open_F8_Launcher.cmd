@echo off
setlocal
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0f8_launcher_gui.py" %*
) else (
    start "" pyw -3 "%~dp0f8_launcher_gui.py" %*
)
