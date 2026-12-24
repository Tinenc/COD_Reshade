@echo off
setlocal
cd /d "%~dp0"
for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
call "%VS%\Common7\Tools\VsDevCmd.bat" -arch=x64 -host_arch=x64 >nul || exit /b 1
if not exist build mkdir build
cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /Fobuild\replay.obj src\replay.cpp /Febuild\ReplayLocal.exe || exit /b 1
cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /LD /Ivendor /Fobuild\mesh.obj src\mesh.cpp d3dcompiler.lib /link /OUT:lab\Mesh.addon64 /IMPLIB:build\Mesh.lib || exit /b 1
if exist src\host.cpp cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /Fobuild\host.obj src\host.cpp user32.lib d3d12.lib dxgi.lib d3dcompiler.lib /Felab\MeshLabLocal.exe /link /IMPLIB:build\Host.lib || exit /b 1
