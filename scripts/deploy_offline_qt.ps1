param(
    [Parameter(Mandatory=$true)][string]$Stage,
    [Parameter(Mandatory=$true)][string]$Frontend,
    [string]$Root = (Split-Path -Parent $PSScriptRoot),
    [switch]$PortableRoot
)
$ErrorActionPreference = 'Stop'
$appRoot = (Resolve-Path -LiteralPath $Root).Path
$stageRoot = (Resolve-Path -LiteralPath $Stage).Path
$releaseExe = (Resolve-Path -LiteralPath $Frontend).Path
if ($stageRoot -eq $appRoot) { throw 'Use a separate staging directory, never the installed application.' }
$qtRoot = Join-Path $appRoot 'tool\qt\6.7.3\msvc2019_64'
$stageBin = if ($PortableRoot) { Join-Path $stageRoot 'runtime' } else { Join-Path $stageRoot 'bin' }
$deployedExe = Join-Path $stageBin 'vocalis_frontend.exe'
New-Item -ItemType Directory -Force $stageBin | Out-Null
Copy-Item -LiteralPath $releaseExe -Destination $deployedExe -Force
$previousPath = $env:PATH
try {
    $env:PATH = "$qtRoot\bin;$env:SystemRoot\System32;$env:SystemRoot"
    $pluginOptions = if ($PortableRoot) { @('--skip-plugin-types', 'qmltooling') } else { @() }
    & "$qtRoot\bin\windeployqt.exe" --release --no-patchqt --no-compiler-runtime --no-translations @pluginOptions `
        --qmldir "$appRoot\frontend_cpp\qml" --dir $stageBin $deployedExe
    if ($LASTEXITCODE -ne 0) { throw "windeployqt failed: $LASTEXITCODE" }
} finally {
    $env:PATH = $previousPath
}
$redistRoot = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\2022\BuildTools\VC\Redist\MSVC'
$redist = Get-ChildItem -LiteralPath $redistRoot -Directory |
    Where-Object { $_.Name -match '^14\.\d+\.\d+$' } |
    Sort-Object { [version]$_.Name } | Select-Object -Last 1
Get-ChildItem -LiteralPath (Join-Path $redist.FullName 'x64\Microsoft.VC143.CRT') -Filter '*.dll' |
    Copy-Item -Destination $stageBin
New-Item -ItemType Directory -Force "$stageBin\translations" | Out-Null
Get-ChildItem -LiteralPath "$qtRoot\translations" -File |
    Where-Object { $_.Name -match '_(zh_CN|ja|en)\.qm$' } |
    Copy-Item -Destination "$stageBin\translations"
[IO.File]::WriteAllText("$stageBin\qt.conf", "[Paths]`nPrefix=.`nQmlImports=qml`n")
Get-FileHash -LiteralPath $deployedExe -Algorithm SHA256
