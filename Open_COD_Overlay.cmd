@echo off
cd /d "%~dp0"
python cod_overlay.py --host
if errorlevel 1 pause
