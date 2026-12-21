# Offline preparation. Run from the releases' licenses/ffmpeg-build directory.
# Place the two pinned MSYS packages in BuildTools or pass -BuildTools <path>.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Destination,
    [string]$BuildTools = (Join-Path $PSScriptRoot 'BuildTools'),
    [string]$FfmpegSource = (Join-Path $PSScriptRoot '..\FFmpeg-946fcce07b.tar.gz'),
    [string]$ZlibSource = (Join-Path $PSScriptRoot 'zlib-1.4.tar.gz')
)
$ErrorActionPreference = 'Stop'
function Get-VerifiedArchive([string]$File, [string]$Expected) {
    $full = (Resolve-Path -LiteralPath $File).Path
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $full).Hash -ne $Expected) {
        throw "Source checksum mismatch: $full"
    }
    return $full
}
function Expand-VerifiedArchive([string]$Archive, [string]$Output, [string[]]$Options) {
    & tar.exe -xf $Archive -C $Output @Options
    if ($LASTEXITCODE) { throw "Extraction failed: $Archive" }
}
if (Test-Path -LiteralPath $Destination) { throw 'Choose a new, empty build location.' }
$ff = Get-VerifiedArchive $FfmpegSource '86f82e82456005881d1b97e9ce02f8a40bf2d181c8c958f8ae736886fdba2a34'
$zl = Get-VerifiedArchive $ZlibSource '02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584'
$mk = Get-VerifiedArchive (Join-Path $BuildTools 'make-4.4.1-3-x86_64.pkg.tar.zst') 'af0bdba17f06fe037f0194069adaa31a8fe45f1a11381501896aea1fae37bd5d'
$cu = Get-VerifiedArchive (Join-Path $BuildTools 'coreutils-9.0-1-x86_64.pkg.tar.zst') '5f7a90dcd42b9c01f254c87312e731344d84c46be495ac0432d674dab3ba2442'
$root = (New-Item -Path $Destination -ItemType Directory).FullName
$src = (New-Item -Path (Join-Path $root 'src') -ItemType Directory).FullName
$zlib = (New-Item -Path (Join-Path $root 'zlib') -ItemType Directory).FullName
Expand-VerifiedArchive $ff $src @('--strip-components','1')
Expand-VerifiedArchive $zl $zlib @('--strip-components','1')
Expand-VerifiedArchive $mk $root @('usr/bin/make.exe')
Expand-VerifiedArchive $cu $root @('usr/bin/ln.exe','usr/bin/chmod.exe')
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'rebuild.cmd') -Destination $root
$patch = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'localized.sed'))
[IO.File]::WriteAllText((Join-Path $root 'localized.sed'), $patch.Replace([string][char]13,''), [Text.Encoding]::ASCII)
Write-Output "Prepared $root. Run rebuild.cmd there."
