param([Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference = 'Stop'
$destination = [IO.Path]::GetFullPath($Output)
$outputDir = Split-Path -Parent $destination
$source = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../packaging/windows_entry.cpp')).Path
$scratch = Join-Path (Split-Path -Parent $outputDir) 'tmp/windows_entry'
$null = New-Item -ItemType Directory -Force -Path $outputDir,$scratch

$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw 'Windows x64 C++ build tools are required to build the native entry.' }
Import-Module (Join-Path $vs 'Common7/Tools/Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64' | Out-Null
Push-Location -LiteralPath $scratch
try {
    & cl.exe /nologo /std:c++17 /utf-8 /O1 /MT /EHsc /DUNICODE /D_UNICODE /DNOMINMAX /DWIN32_LEAN_AND_MEAN $source "/Fe:$destination" /link /SUBSYSTEM:WINDOWS /MACHINE:X64 /INCREMENTAL:NO user32.lib
    if ($LASTEXITCODE -ne 0) { throw "Native entry build failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
}
