@echo off
setlocal
cd /d "%~dp0"
for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
call "%VS%\Common7\Tools\VsDevCmd.bat" -arch=x64 -host_arch=x64 >nul || exit /b 1
if not exist studio mkdir studio
fxc /nologo /WX /T cs_5_0 /E main /Fo studio\studio.cso src\studio.hlsl || exit /b 1
cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /DSTUDIO /LD /Ivendor /Fobuild\studio_addon.obj src\buffer_addon.cpp /link /OUT:studio\Studio.addon64 /IMPLIB:build\StudioAddon.lib || exit /b 1
cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /DSTUDIO /Fobuild\studio_host.obj src\buffer_host.cpp user32.lib d3d12.lib dxgi.lib d3dcompiler.lib /Festudio\Studio.exe /link /IMPLIB:build\Studio.lib || exit /b 1
