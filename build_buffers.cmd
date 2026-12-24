@echo off
setlocal
cd /d "%~dp0"
for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
call "%VS%\Common7\Tools\VsDevCmd.bat" -arch=x64 -host_arch=x64 >nul || exit /b 1
if not exist bufferlab mkdir bufferlab
cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /LD /Ivendor /Fobuild\buffer_addon.obj src\buffer_addon.cpp /link /OUT:bufferlab\LocalBuffer.addon64 /IMPLIB:build\LocalBuffer.lib || exit /b 1
cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /Fobuild\buffer_host.obj src\buffer_host.cpp user32.lib d3d12.lib dxgi.lib /Febufferlab\BufferLab.exe /link /IMPLIB:build\BufferLab.lib || exit /b 1
