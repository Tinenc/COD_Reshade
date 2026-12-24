@echo off
cd /d "%~dp0"
python studio_tool.py
if errorlevel 1 pause
