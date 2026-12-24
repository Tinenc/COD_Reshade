$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$fxc = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\fxc.exe" | Sort-Object FullName | Select-Object -Last 1
$hostCode = Get-Content -LiteralPath src\host.cpp -Raw
$addon = Get-Content -LiteralPath src\mesh.cpp -Raw
$shaders = [ordered]@{
  vs = [regex]::Match($hostCode,'auto vs=shader\("([^"]+)"').Groups[1].Value
  ps = [regex]::Match($hostCode,'auto ps=shader\("([^"]+)"').Groups[1].Value
  variant = [regex]::Match($addon,'(?s)sprintf_s\(text, R"\((.+?)\)", color\)').Groups[1].Value.Replace('%u','813')
}
foreach ($key in $shaders.Keys) {
    $profile = if ($key -eq 'vs') {'vs_5_0'} else {'ps_5_0'}
    $shaders[$key] | Set-Content "build\$key.hlsl" -Encoding ascii
    & $fxc.FullName /nologo /T $profile /E main /Fo "build\$key.cso" /Fc "build\$key.asm" "build\$key.hlsl"
    if ($LASTEXITCODE -ne 0) { throw "compile failure $key" }
    $asm = Get-Content "build\$key.asm" -Raw
    $signature = if ($key -eq 'vs') { ($asm -split 'Output signature:')[1] } else { ($asm -split 'Output signature:')[0] }
    if ($signature -notmatch 'COLOR\s+0\s+xyzw\s+1\s+NONE' -or $signature -notmatch 'SV_Position\s+0\s+xyzw\s+0\s+POS') { throw "signature mismatch $key" }
}
Write-Output 'Linked semantic registers match across all 3 shaders.'
