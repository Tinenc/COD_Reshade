$ErrorActionPreference = 'Stop'
$targets = Get-Content -LiteralPath "$PSScriptRoot\targets.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$root = Split-Path -Path $targets.hq.exe
$manifest = Join-Path $root '..\..\appmanifest_1938090.acf'
$build = 'unknown'
if (Test-Path -LiteralPath $manifest) {
    $match = [regex]::Match((Get-Content -LiteralPath $manifest -Raw), '"buildid"\s+"(\d+)"')
    if ($match.Success) { $build = $match.Groups[1].Value }
}
$vs = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
$dumpbin = Get-ChildItem "$vs\VC\Tools\MSVC\*\bin\Hostx64\x64\dumpbin.exe" | Sort-Object FullName | Select-Object -Last 1
if (!$dumpbin) { throw 'MSVC dumpbin not found' }
$records = foreach ($profile in 'hq','sp26') {
    $exe = $targets.$profile.exe
    $dir = Split-Path -Path $exe
    $files = @($exe)
    $files += Get-ChildItem -LiteralPath $dir -File | Where-Object Name -Match '^(dxgi|d3d11|d3d12|ReShade.*)\.dll$|\.addon(64)?$|^ReShade\.ini$' | Select-Object -ExpandProperty FullName
    $files += Join-Path $dir 'D3D12\D3D12Core.dll'
    $items = foreach ($file in $files) {
        if (!(Test-Path -LiteralPath $file)) { continue }
        $item = Get-Item -LiteralPath $file
        [ordered]@{ name=$item.FullName; bytes=$item.Length; product=$item.VersionInfo.ProductName; version=$item.VersionInfo.FileVersion; sha256=(Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash }
    }
    $imports = & $dumpbin.FullName /nologo /dependents $exe
    if ($LASTEXITCODE -ne 0) { throw "Cannot inspect $exe" }
    $gfx = @($imports | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^(d3d\d+|dxgi|d3dcompiler_\d+|vulkan-1|opengl32)\.dll$' } | Sort-Object -Unique)
    [ordered]@{ profile=$profile; graphics_dependencies=$gfx; runtime_api='unverified'; files=@($items) }
}
$out = Join-Path $PSScriptRoot 'output\baseline'
New-Item -ItemType Directory -Force -Path $out | Out-Null
$file = Join-Path $out "steam-$build-$(Get-Date -Format yyyyMMdd-HHmmss-fff).json"
[ordered]@{ steam_build=$build; time=(Get-Date -Format o); profiles=@($records) } | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath $file -Encoding UTF8
Get-Content -LiteralPath $file -Raw
