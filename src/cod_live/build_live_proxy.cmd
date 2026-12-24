@echo off
setlocal
if exist "C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvars64.bat" (
  call "C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvars64.bat" >nul
) else (
  call "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul
)
cd /d "%~dp0"
if not exist "..\..\build\cod_live" mkdir "..\..\build\cod_live"
cl.exe /nologo /O2 /MD /W3 /LD /D "WIN32" /D "NDEBUG" /D "_WINDOWS" /D "_USRDLL" dxgi_proxy.cpp /Fe"..\..\build\cod_live\dxgi.dll" /Fo"..\..\build\cod_live\dxgi_proxy.obj" /link /DEF:dxgi.def /DLL /MACHINE:X64 user32.lib shell32.lib ole32.lib /SUBSYSTEM:WINDOWS
if errorlevel 1 exit /b 1
echo BUILD_OK
endlocal
