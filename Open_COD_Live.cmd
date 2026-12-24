@echo off
cd /d "%~dp0"
python cod_tool.py
if errorlevel 1 pause
