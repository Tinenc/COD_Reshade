@echo off
cd /d "G:\COD_Reshade"
python test_buffers.py view
if errorlevel 1 pause
