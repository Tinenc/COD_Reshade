@echo off
setlocal
cd /d "%~dp0"
for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
call "%VS%\Common7\Tools\VsDevCmd.bat" -arch=x64 -host_arch=x64 >nul || exit /b 1
if not exist build\df_reshade mkdir build\df_reshade
cl /nologo /EHsc /std:c++17 /utf-8 /O2 /MT /LD /Fobuild\df_reshade\df_bootstrap_hook.obj src\df_bootstrap_hook.cpp /link /OUT:build\df_reshade\DfBootstrapHook64.dll || exit /b 1
del /q build\df_reshade\df_bootstrap_hook.obj build\df_reshade\DfBootstrapHook64.lib build\df_reshade\DfBootstrapHook64.exp 2>nul
echo BUILD_OK
