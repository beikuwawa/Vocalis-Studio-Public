# Windows PowerShell 5.1 compatible. No persistent execution-policy change.
[CmdletBinding()]
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$InstallArgs)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$OutputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$Script:AppRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))

# --- language -----------------------------------------------------------------
# English literals stay in place and are translated at output time, so a missing entry
# simply falls back to English instead of breaking a message. The prompt only appears
# when the script is started with no arguments at all (the double-click path); any
# argument means a scripted run, which must never block on input.
$Script:Lang = 'zh'
# This block runs before the argument normalisation below, so guard against $null here:
# Set-StrictMode 2.0 turns a missing .Count into a terminating error.
if ($null -eq $InstallArgs) { $InstallArgs = @() }
$FilteredArgs = New-Object System.Collections.ArrayList
$RequestedLang = ''
for ($ArgIndex = 0; $ArgIndex -lt $InstallArgs.Count; $ArgIndex++) {
    $Current = [string]$InstallArgs[$ArgIndex]
    if ($Current -eq '--lang') {
        # A trailing --lang with no value (install.bat --lang) must not silently swallow the flag:
        # that would drop $InstallArgs to zero and fall through to the interactive prompt below,
        # while install.bat sees a non-empty %~1, never pauses and never asks. Arguments mean a
        # scripted run, so fail fast with a usage error instead of blocking on input (see :16-17).
        if ($ArgIndex + 1 -ge $InstallArgs.Count) {
            throw 'install.bat: --lang requires a value. Expected --lang en|zh (or --lang=en). No prompts shown because arguments were given.'
        }
        $RequestedLang = [string]$InstallArgs[$ArgIndex + 1]; $ArgIndex++
        continue
    }
    if ($Current -like '--lang=*') { $RequestedLang = $Current.Substring(7); continue }
    # install.bat can hand us an empty element (`install.bat ""`), and argparse would choke on it.
    # Dropping it here makes that call identical to a bare run, including the language prompt below.
    if (-not $Current) { continue }
    [void]$FilteredArgs.Add($Current)
}
$InstallArgs = $FilteredArgs.ToArray()
if ($RequestedLang) {
    $Script:Lang = $(if ($RequestedLang -match '^(?i:zh|cn|c|chinese|中文)$') { 'zh' } elseif ($RequestedLang -match '^(?i:en|e|english)$') { 'en' } else { 'zh' })
} elseif ($InstallArgs.Count -eq 0) {
    Write-Host ''
    Write-Host '  Choose language / 请选择语言'
    Write-Host '    [E] English'
    Write-Host '    [C] 中文'
    Write-Host ''
    $Choice = ''
    try { $Choice = [string](Read-Host '  E/C (press Enter for 中文)') } catch { $Choice = '' }
    $Script:Lang = $(if ($Choice -match '^(?i:e|en|english)$') { 'en' } else { 'zh' })
}

$Script:Zh = @{
    'Components validated by setup_install (its own hash verification).' = '组件已由 setup_install 自行核对通过（它内部会做哈希校验）。'
    'Cache entries (not components). Grouped by what deleting really costs:' = '缓存条目（不是组件）。按「删除的真实代价」分组：'
    'Only time (archives stay in verification\downloads):' = '只花时间（归档仍在 verification\downloads）：'
    'Downloads again if deleted:' = '删了要重新下载：'
    'Blocks the next install if kept; deleting costs about five minutes of unpacking, no download:' = '留着会挡死下一次安装；删掉只需重新解压约五分钟，不用重新下载：'
    'Stale receipts removed together with legacy-extracted:' = '与 legacy-extracted 一起删掉的陈旧回执：'
    'Cache kept.' = '已保留缓存。'
    'Removed ' = '已删除 '
    ' cache item(s).' = ' 项缓存。'
    'Application: ' = '应用目录：'
    'GUI CHECK OK: isolated Python 3.11 x64, PySide6 6.7.3 and QtMultimedia.' = 'GUI 检查通过：隔离的 Python 3.11 x64、PySide6 6.7.3 与 QtMultimedia。'
    'GUI CHECK FAILED: ' = 'GUI 检查失败：'
    'GUI CHECK FAILED: project .venv is missing; a system Python alone is not a complete GUI installation.' = 'GUI 检查失败：项目 .venv 不存在；只有系统 Python 不算完整的 GUI 安装。'
    'Read-only Python: ' = '只读检查用的 Python：'
    'No Python 3.11 x64 found. Installation would download the official 32.7 MB full ZIP into tool/python-gui, create .venv and install requirements.txt.' = '未找到 Python 3.11 x64。安装会下载官方 32.7 MB 完整 ZIP 到 tool/python-gui，创建 .venv 并安装 requirements.txt。'
    'Then the existing deployment modules restore the fixed legacy GSV, V5 bundle/models, optional Whisper and isolated FFmpeg. Run install.bat to proceed.' = '随后由现有部署模块恢复固定的旧 GSV、V5 源码/模型、可选 Whisper 与隔离的 FFmpeg。请运行 install.bat 继续。'
    'Component checks completed, but the GUI environment is not ready. Run install.bat to complete it.' = '组件检查已完成，但 GUI 环境尚未就绪。请运行 install.bat 完成安装。'
    'Existing PySide6 6.7.3/QtMultimedia validated; GUI dependencies unchanged.' = '已确认现有 PySide6 6.7.3/QtMultimedia；GUI 依赖未改动。'
    'Installing missing GUI requirements; existing GUI diagnostic: ' = '正在安装缺失的 GUI 依赖；现有 GUI 诊断：'
    'Bootstrap log: ' = '引导日志：'
    'Creating isolated .venv with ' = '正在创建隔离的 .venv，使用 '
    'Components validated. To start: .\.venv\Scripts\pythonw.exe main.py' = '组件已通过验证。启动方式：.\.venv\Scripts\pythonw.exe main.py'
    'Continue? [y/N]' = '继续吗？[y/N]'
    'Delete these cache files now? [y/N]' = '现在删除这些缓存文件吗？[y/N]'
    'Next the installer will ask whether to open the GUI: Open the GUI now? [y/N] (y = launch the GUI).' = '接下来安装器会询问是否打开图形界面：Open the GUI now? [y/N]（回答 y 即启动）。'
    'Cache files (not components; removing them is safe, the next install refetches):' = '缓存文件（不是组件；删除是安全的，下次安装会重新下载）：'
    'Kept: verification\downloads (archive and wheels), verification\install reports.' = '保留：verification\downloads（归档与 wheel）、verification\install 报告。'
    'This restores GUI, fixed GSV runtimes, shared models, V5 and FFmpeg under this checkout.' = '这会在当前目录下恢复 GUI、固定的 GSV 运行时、共享模型、V5 与 FFmpeg。'
    'A fresh setup downloads a verified upstream archive, then publishes only the four-model core profile. Actual installed and cache sizes are reported separately.' = '全新安装先取得固定上游归档，仅发布四款模型轻量组件；实际安装、暂存和缓存占用分别报告，不设最低空间指标。'
    'Existing deployments are checked without replacement. Unknown or mixed profiles require review; actual free space is reported.' = '已有部署仅核验、不直接替换；未知或混合组件需核查，报告实际可用空间。'
    'Existing user projects, audio and valid components are preserved. No training or GUI will start.' = '现有用户项目、音频和有效组件都会保留。不会启动训练或 GUI。'
    'A 64-bit Windows installation is required.' = '需要 64 位 Windows。'
    'Repository is incomplete: requirements.txt or voicepack_backend/setup_install.py is missing.' = '仓库不完整：缺少 requirements.txt 或 voicepack_backend/setup_install.py。'
    'Usage: install.bat [--yes] [--check | --dry-run] [--skip-whisper] [--source "extracted GSV folder"] [--lang en|zh]' = '用法：install.bat [--yes] [--check | --dry-run] [--skip-whisper] [--source "已解压的 GSV 目录"] [--lang en|zh]'
    'Without arguments: asks for language, then Continue, then cache cleanup (3 prompts); install.bat additionally asks about opening the GUI and pauses once.' = '不带参数：依次询问语言、是否继续、是否清理缓存（共 3 次）；install.bat 还会询问是否打开 GUI，并 pause 一次。'
    '--check and --dry-run do not install/download. Existing environments are not replaced.' = '--check 与 --dry-run 不安装、不下载。已有环境不会被替换。'
    'Existing .venv is not a working Python 3.11 x64. Preserve or rename it yourself; this installer will not delete, reset or replace it.' = '现有 .venv 不是可用的 Python 3.11 x64。请自行保留或改名；本安装器不会删除、重置或替换它。'
    'Existing .venv does not resolve to an isolated environment in this checkout. It will not be modified.' = '现有 .venv 不是本目录下的隔离环境。不会改动它。'
    'Existing .venv inherits global packages. Preserve it and create an isolated Python 3.11 x64 environment before retrying; this installer will not change its configuration.' = '现有 .venv 会继承全局包。请保留它并先创建隔离的 Python 3.11 x64 环境再重试；本安装器不会改它的配置。'
}

function Convert-Message([string]$Text) {
    if ($Script:Lang -ne 'zh' -or -not $Text) { return $Text }
    if ($Script:Zh.ContainsKey($Text)) { return $Script:Zh[$Text] }
    foreach ($Key in $Script:Zh.Keys) {
        if ($Key.Length -gt 3 -and $Text.StartsWith($Key)) {
            return $Script:Zh[$Key] + $Text.Substring($Key.Length)
        }
    }
    return $Text
}

function Write-Text([string]$Text) { Write-Host (Convert-Message $Text) }

$Script:LogPath = $null
$Script:ExitCode = 1
$InstallArgs = @($InstallArgs)
$ReadOnly = ($InstallArgs -contains '--check') -or ($InstallArgs -contains '--dry-run')
$DryRun = $InstallArgs -contains '--dry-run'
$Yes = $InstallArgs -contains '--yes'
$PythonZipUrl = 'https://www.python.org/ftp/python/3.11.5/python-3.11.5-amd64.zip'
$PythonMetadataUrl = 'https://www.python.org/ftp/python/3.11.5/windows-3.11.5.json'
$PythonZipSha256 = 'fd28f0f0f11bfef5fe01d9d3e688cbf4a9189e0b0cfc41490afef66e74227c2b'
$PythonZipSize = 32674596

function Write-InstallMessage([string]$Message) {
    Write-Host (Convert-Message $Message)
    if ($Script:LogPath) {
        Add-Content -LiteralPath $Script:LogPath -Value $Message -Encoding UTF8
    }
}

function Quote-NativeArgument([string]$Value) {
    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') { return $Value }
    # CommandLineToArgvW quoting: double backslashes before quotes/end quote.
    $Escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $Escaped = [regex]::Replace($Escaped, '(\\+)$', '$1$1')
    return '"' + $Escaped + '"'
}

function Invoke-Probe([string]$Executable, [string[]]$Arguments, [int]$TimeoutSeconds = 15) {
    $Start = New-Object Diagnostics.ProcessStartInfo
    $Start.FileName = $Executable
    $Start.Arguments = (($Arguments | ForEach-Object { Quote-NativeArgument $_ }) -join ' ')
    $Start.WorkingDirectory = $Script:AppRoot
    $Start.UseShellExecute = $false
    $Start.CreateNoWindow = $true
    $Start.RedirectStandardOutput = $true
    $Start.RedirectStandardError = $true
    $Start.EnvironmentVariables['PYTHONUTF8'] = '1'
    $Start.EnvironmentVariables['PYTHONDONTWRITEBYTECODE'] = '1'
    $Process = New-Object Diagnostics.Process
    $Process.StartInfo = $Start
    try {
        [void]$Process.Start()
        $Stdout = $Process.StandardOutput.ReadToEndAsync()
        $Stderr = $Process.StandardError.ReadToEndAsync()
        if (-not $Process.WaitForExit($TimeoutSeconds * 1000)) {
            $Process.Kill()
            [void]$Process.WaitForExit(5000)
            throw ('Python probe timed out after ' + $TimeoutSeconds + ' seconds.')
        }
        $Text = $Stdout.GetAwaiter().GetResult()
        $ErrorText = $Stderr.GetAwaiter().GetResult()
        if ($Process.ExitCode -ne 0) { throw ('Python probe failed: ' + $ErrorText.Trim()) }
        return $Text.Trim()
    } finally { $Process.Dispose() }
}

function Get-PythonInfo([string]$Executable, [string[]]$Prefix = @()) {
    $Code = 'import json,struct,sys; print(json.dumps({''executable'':sys.executable,''version'':list(sys.version_info[:3]),''bits'':struct.calcsize(''P'')*8,''prefix'':sys.prefix,''base_prefix'':sys.base_prefix}))'
    try {
        return ((Invoke-Probe $Executable (@($Prefix) + @('-I', '-B', '-c', $Code))) | ConvertFrom-Json)
    } catch { return $null }
}

function Test-CompatiblePython($Info) {
    return $null -ne $Info -and $Info.bits -eq 64 -and $Info.version[0] -eq 3 -and $Info.version[1] -eq 11
}

function Get-GuiState([string]$Executable) {
    $Code = @'
import json
state = {'version': None, 'usable': False, 'error': None}
try:
    import PySide6
    state['version'] = PySide6.__version__
    from PySide6 import QtWidgets, QtMultimedia
    import shiboken6
    state['usable'] = True
except Exception as exc:
    state['error'] = str(exc)
print(json.dumps(state))
'@
    # A probe failure must stay decidable here instead of escaping as a throw: the second call site
    # runs right after pip installed PySide6, and that first import is the one step a slow machine
    # can survive and still be reported as a failed install. Measured on the dev machine the full
    # probe takes ~1.0 s warm (Get-PythonInfo's probe: ~0.38 s), but it first opens 462.3 MiB of
    # PySide6/shiboken6 DLLs across 2621 files - exactly where a cold disk plus antivirus first
    # access inflates past the 15 s default. 60 s keeps 60x headroom over the warm measurement and
    # stays under setup_install's 90 s runtime-probe timeout; the default 15 s is untouched for the
    # other call sites. The catch returns the same shape the probe prints rather than $null, because
    # StrictMode 2.0 turns every $Gui.version below into a terminating error on $null.
    try {
        return ((Invoke-Probe $Executable @('-I', '-B', '-c', $Code) -TimeoutSeconds 60) | ConvertFrom-Json)
    } catch {
        return [pscustomobject]@{ version = $null; usable = $false; error = $_.Exception.Message }
    }
}

function Get-PipTransport([string]$Executable) {
    # Speed-based transport choice for pip over three candidate sets: the official PyPI
    # wheel host measured over the direct and the proxy channel, plus trusted domestic
    # mirrors (Tsinghua TUNA / Aliyun, HTTPS only) measured over direct only. The fastest
    # candidate wins. Returns the parsed decision object: decision = direct | proxy |
    # mirror, with no_proxy_hosts (direct) or index_url (mirror).
    # SUPPLY-CHAIN NOTE, deliberately explicit: requirements.txt carries no --require-hashes,
    # so a mirror serves whatever bytes it returns. That is why only well-known
    # institution-run HTTPS mirrors are candidates, why the chosen mirror is always logged
    # ("using mirror <url>"), and why VOICEWT_NO_PYPI_MIRROR=1 skips mirrors entirely.
    # -i is a command-line argument and survives --isolated (verified live). The probe's
    # own budget is <= 30 s; -TimeoutSeconds 45 only absorbs a cold interpreter start.
    # A probe crash or a broken interpreter returns the proxy decision = keep today's
    # behavior, the install is never blocked. Comments stay ASCII so tests can extract
    # this block verbatim (see test_installer_pip_channel).
    try {
        $DecisionLine = (Invoke-Probe $Executable @('-m', 'voicepack_backend.pip_transport') -TimeoutSeconds 45 -split '\r?\n' | Where-Object { $_ } | Select-Object -Last 1)
        if (-not $DecisionLine) { throw 'pip transport probe printed nothing.' }
        $Decision = $DecisionLine | ConvertFrom-Json
        if ($Decision.decision -eq 'mirror') {
            Write-InstallMessage ('pip transport: using mirror ' + $Decision.index_url + ' (' + $Decision.reason + ')')
            return $Decision
        }
        if ($Decision.decision -eq 'direct') {
            Write-InstallMessage ('pip transport: direct wins, NO_PROXY=' + $Decision.no_proxy_hosts + ' (' + $Decision.reason + ')')
            return $Decision
        }
        Write-InstallMessage ('pip transport: keeping the default proxy route (' + $Decision.reason + ')')
        return $Decision
    } catch {
        Write-InstallMessage ('pip transport: probe unavailable, keeping the default proxy route (' + $_.Exception.Message + ')')
        return [pscustomobject]@{ decision = 'proxy'; no_proxy_hosts = ''; index_url = ''; reason = $_.Exception.Message }
    }
}

function Invoke-PipFallback([string]$Executable, [string]$Requirement, [string]$Certificate, [string]$CacheDir, [string]$IndexUrl) {
    # Called only after all three pip retries failed; the retry loop itself stays untouched so
    # transient faults keep their 5/10 s backoff. voicepack_backend.pip_fallback runs pip once
    # more with captured output to classify the error shape: only "[Errno 13] / Permission
    # denied / WinError 5/32 landing on a .dll/.pyd/.exe path" (antivirus blocking fresh
    # VC-runtime DLLs inside site-packages) switches to manual wheel extraction - skipping only
    # DLLs that are BOTH VC-runtime-named AND really present in System32/SysWOW64, then
    # verifying `import shiboken6`/`import PySide6`. Network or resolver errors come back as
    # decision not_applicable and must keep failing like before. Exit codes: 0 installed,
    # 4 not applicable, 3 manual extraction failed; Invoke-Probe throws on any non-zero exit,
    # so every failure escapes with the module's own explicit stderr message (whitelist
    # advice) instead of a silent continue. -TimeoutSeconds 1800 only bounds a cold-cache
    # wheel download; the module itself is fast once the pip cache is warm. $IndexUrl
    # threads the mirror decision through: the confirming pip run and the wheel fetch
    # must use the same index or a slow day turns them into a half-hour detour.
    $PipFallbackArgs = @('-m', 'voicepack_backend.pip_fallback', '--requirement', $Requirement, '--cert', $Certificate, '--cache-dir', $CacheDir)
    if ($IndexUrl) { $PipFallbackArgs += @('-i', $IndexUrl) }
    $FallbackLine = (Invoke-Probe $Executable $PipFallbackArgs -TimeoutSeconds 1800 -split '\r?\n' | Where-Object { $_ } | Select-Object -Last 1)
    Write-InstallMessage ('pip fallback: ' + $FallbackLine)
    $Fallback = $FallbackLine | ConvertFrom-Json
    if ($Fallback.decision -ne 'installed') { throw ('pip fallback reported: ' + $Fallback.decision + ' - ' + $Fallback.reason) }
}

function Invoke-InstallProcess([string]$Executable, [string[]]$Arguments) {
    Write-InstallMessage ('> ' + $Executable + ' ' + (($Arguments | ForEach-Object { Quote-NativeArgument $_ }) -join ' '))
    $SavedPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Executable @Arguments 2>&1 | ForEach-Object { Write-InstallMessage ([string]$_) }
        $Result = $LASTEXITCODE
    } finally { $ErrorActionPreference = $SavedPreference }
    if ($Result -ne 0) {
        $Script:ExitCode = $Result
        throw ('Command exited with code ' + $Result + '. Re-run after correcting the reported cause; download state is retained.')
    }
}

function Assert-ApplicationStopped {
    try {
        # Read only PID and executable path; never collect command lines/tokens.
        $Processes = @(Get-CimInstance -ClassName Win32_Process -Filter "Name LIKE 'python%.exe'" -Property ProcessId, ExecutablePath -ErrorAction Stop)
    } catch {
        throw 'Cannot verify running Python processes through Windows CIM. Close Vocalis Studio/GSV and retry in a normal Windows PowerShell session, or use --check; no components were modified.'
    }
    $VenvPrefix = (Join-Path $Script:AppRoot '.venv') + [IO.Path]::DirectorySeparatorChar
    $ToolPrefix = (Join-Path $Script:AppRoot 'tool') + [IO.Path]::DirectorySeparatorChar
    $Active = @()
    foreach ($Entry in $Processes) {
        if ($Entry.ProcessId -eq $PID) { continue }
        if (-not $Entry.ExecutablePath) {
            throw ('Cannot determine the executable for Python PID ' + $Entry.ProcessId + '. Close this process through its normal application before installing, or use --check. Nothing will be terminated automatically.')
        }
        $Path = [IO.Path]::GetFullPath($Entry.ExecutablePath)
        if ($Path.StartsWith($VenvPrefix, [StringComparison]::OrdinalIgnoreCase) -or $Path.StartsWith($ToolPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            $Active += ('PID ' + $Entry.ProcessId + ': ' + $Path)
        }
    }
    if ($Active.Count -gt 0) {
        throw ('Close Vocalis Studio/GSV tasks before installing; active project interpreters: ' + ($Active -join '; ') + '. No process was terminated.')
    }
}

function Get-LocalPython {
    $Target = Join-Path $Script:AppRoot 'tool\python-gui'
    $Executable = Join-Path $Target 'python.exe'
    if (Test-Path -LiteralPath $Executable) {
        $Existing = Get-PythonInfo $Executable
        if (-not (Test-CompatiblePython $Existing)) {
            throw 'tool/python-gui exists but is not a working Python 3.11 x64. It will not be replaced automatically.'
        }
        return $Existing.executable
    }
    if (Test-Path -LiteralPath $Target) {
        throw 'tool/python-gui already contains an incomplete or unknown deployment. It will not be overwritten.'
    }
    $DownloadDirectory = Join-Path $Script:AppRoot 'verification\install\downloads'
    [void](New-Item -ItemType Directory -Path $DownloadDirectory -Force)
    $Archive = Join-Path $DownloadDirectory 'python-3.11.5-amd64.zip'
    $Partial = $Archive + '.part'
    if (-not (Test-Path -LiteralPath $Archive)) {
        $Curl = Get-Command curl.exe -ErrorAction SilentlyContinue
        if ($null -eq $Curl) { throw 'curl.exe is required for resumable downloads. Use Windows 10/11 or install Python 3.11 x64 through python.org, then retry.' }
        $CompletePartial = (Test-Path -LiteralPath $Partial) -and (Get-Item -LiteralPath $Partial).Length -eq $PythonZipSize
        if (-not $CompletePartial) {
            Invoke-InstallProcess $Curl.Source @('-L', '--fail', '--retry', '3', '--continue-at', '-', '--output', $Partial, $PythonZipUrl)
        }
        if ((Get-Item -LiteralPath $Partial).Length -ne $PythonZipSize -or (Get-FileHash -LiteralPath $Partial -Algorithm SHA256).Hash.ToLowerInvariant() -ne $PythonZipSha256) {
            $Quarantine = $Partial + '.invalid-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
            Move-Item -LiteralPath $Partial -Destination $Quarantine
            throw ('Downloaded Python archive failed its official SHA-256/size check. Retained for diagnosis: ' + $Quarantine)
        }
        Move-Item -LiteralPath $Partial -Destination $Archive
    }
    if ((Get-Item -LiteralPath $Archive).Length -ne $PythonZipSize -or (Get-FileHash -LiteralPath $Archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $PythonZipSha256) {
        throw 'Cached Python archive failed its official SHA-256/size check. It will not be executed or extracted.'
    }

    $ToolDirectory = Join-Path $Script:AppRoot 'tool'
    [void](New-Item -ItemType Directory -Path $ToolDirectory -Force)
    $Stage = Join-Path $ToolDirectory ('.python-gui-stage-' + [Guid]::NewGuid().ToString('N'))
    [void](New-Item -ItemType Directory -Path $Stage)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $Zip = [IO.Compression.ZipFile]::OpenRead($Archive)
    try {
        foreach ($Entry in $Zip.Entries) {
            $Full = [IO.Path]::GetFullPath((Join-Path $Stage $Entry.FullName))
            if (-not $Full.StartsWith($Stage + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
                throw ('Unsafe Python archive member: ' + $Entry.FullName)
            }
        }
    } finally { $Zip.Dispose() }
    Expand-Archive -LiteralPath $Archive -DestinationPath $Stage
    $StageExecutable = Join-Path $Stage 'python.exe'
    if (-not (Test-Path -LiteralPath $StageExecutable) -or -not (Test-Path -LiteralPath (Join-Path $Stage 'Lib\venv\__init__.py')) -or -not (Test-Path -LiteralPath (Join-Path $Stage 'Lib\ensurepip\__init__.py'))) {
        throw 'Official full Python ZIP lacks python.exe/venv/ensurepip. Staged files are retained; nothing was published.'
    }
    $StageInfo = Get-PythonInfo $StageExecutable
    if (-not (Test-CompatiblePython $StageInfo) -or $StageInfo.version[2] -ne 5) { throw 'Staged Python did not report Python 3.11.5 x64.' }
    Invoke-Probe $StageExecutable @('-I', '-B', '-c', 'import ensurepip,venv; print(''venv and ensurepip available'')') | Out-Null
    $Manifest = [ordered]@{schema_version=1; component='gui-python'; version='3.11.5'; architecture='amd64'; source=$PythonZipUrl; checksum_source=$PythonMetadataUrl; size=$PythonZipSize; sha256=$PythonZipSha256; installed_at=(Get-Date).ToUniversalTime().ToString('o')}
    [IO.File]::WriteAllText((Join-Path $Stage 'voicewt_component_manifest.json'), ($Manifest | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
    if (Test-Path -LiteralPath $Target) { throw 'Another installation created tool/python-gui; this staged copy will not overwrite it.' }
    $ResolvedStage = [IO.Path]::GetFullPath($Stage)
    $ResolvedTarget = [IO.Path]::GetFullPath($Target)
    $ExpectedToolPrefix = [IO.Path]::GetFullPath($ToolDirectory).TrimEnd('\') + [IO.Path]::DirectorySeparatorChar
    if (-not $ResolvedStage.StartsWith($ExpectedToolPrefix, [StringComparison]::OrdinalIgnoreCase) -or -not $ResolvedTarget.StartsWith($ExpectedToolPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Python publication paths are outside this application tool directory; publication was refused.'
    }
    Move-Item -LiteralPath $ResolvedStage -Destination $ResolvedTarget
    return $Executable
}

function Remove-InstallerCache {
    # Caches only: components, the staged archive and the reports are never touched here.
    # Grouped by what deleting really costs. The earlier flat list called everything "safe",
    # but two of these carry already-downloaded bytes, and one blocks the next install outright.
    $TimeOnly = @(
        'verification\v5_upgrade_cache',
        'verification\install\pip',
        'tool\.ffmpeg-staging',
        'tool\.v5-staging',
        'verification\baseline_probe',
        'verification\install\extractor',
        'verification\install\v5-source-app',
        'verification\install\legacy-extracted',
        'verification\install\verify-normalized',
        'tool\.python-gui-stage-*'
    )
    $Refetch = @(
        'verification\install\shared_assets',
        'tool\.faster-whisper-large-v3-staging'
    )
    $Blocking = @(
        'tool\.gsv-staging'
    )
    # legacy-extracted has two receipts beside it. Deleting the folder alone leaves receipts
    # pointing at a directory that no longer exists -- that already happened once here.
    $Companions = @(
        'verification\install\legacy-extracted.json',
        'verification\install\legacy-extracted.owner.json'
    )
    Write-Text 'Cache entries (not components). Grouped by what deleting really costs:'
    Write-Text 'Only time (archives stay in verification\downloads):'
    foreach ($Relative in $TimeOnly) { Write-Host ('  ' + $Relative) }
    Write-Text 'Downloads again if deleted:'
    foreach ($Relative in $Refetch) { Write-Host ('  ' + $Relative) }
    Write-Text 'Blocks the next install if kept; deleting costs about five minutes of unpacking, no download:'
    foreach ($Relative in $Blocking) { Write-Host ('  ' + $Relative) }
    Write-Text 'Stale receipts removed together with legacy-extracted:'
    foreach ($Relative in $Companions) { Write-Host ('  ' + $Relative) }
    Write-Text 'Kept: verification\downloads (archive and wheels), verification\install reports.'
    $Answer = Read-Host (Convert-Message 'Delete these cache files now? [y/N]')
    if ($Answer -notmatch '^(?i:y|yes)$') {
        Write-InstallMessage 'Cache kept.'
        return
    }
    $Removed = 0
    $Items = @()
    foreach ($Relative in (@($TimeOnly) + @($Refetch) + @($Blocking) + @($Companions))) {
        $Target = Join-Path $Script:AppRoot $Relative
        if ($Relative -match '\*') {
            $Items += @(Get-ChildItem -Path $Target -Force -ErrorAction SilentlyContinue)
        } elseif (Test-Path -LiteralPath $Target) {
            $Items += @(Get-Item -LiteralPath $Target -Force -ErrorAction SilentlyContinue)
        }
    }
    foreach ($Item in $Items) {
        Remove-Item -LiteralPath $Item.FullName -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $Item.FullName)) { $Removed += 1 }
    }
    $Journal = Join-Path $Script:AppRoot 'tool\.gsv-copy-journal.jsonl'
    if (Test-Path -LiteralPath $Journal) { Remove-Item -LiteralPath $Journal -Force -ErrorAction SilentlyContinue }
    Write-InstallMessage ('Removed ' + $Removed + ' cache item(s).')
}

if (($InstallArgs -contains '--help') -or ($InstallArgs -contains '-h')) {
    Write-Text 'Usage: install.bat [--yes] [--check | --dry-run] [--skip-whisper] [--source "extracted GSV folder"] [--lang en|zh]'
    Write-Text 'Without arguments: asks for language, then Continue, then cache cleanup (3 prompts); install.bat additionally asks about opening the GUI and pauses once.'
    Write-Text '--check and --dry-run do not install/download. Existing environments are not replaced.'
    exit 0
}

$SavedDataEnvironment = @{}
Push-Location -LiteralPath $Script:AppRoot
try {
    # Only this installer process and its children; never user/machine env.
    $DataRoot = Join-Path $Script:AppRoot 'user_data'
    $PrivateTemp = Join-Path $DataRoot 'temp'
    $PrivateCache = Join-Path $DataRoot 'cache'
    New-Item -ItemType Directory -Path $PrivateTemp, $PrivateCache -Force -ErrorAction Stop | Out-Null
    $WriteProbe = Join-Path $PrivateTemp ('.write-check-' + [Guid]::NewGuid().ToString('N'))
    [IO.File]::WriteAllText($WriteProbe, '')
    Remove-Item -LiteralPath $WriteProbe -ErrorAction Stop
    foreach ($Key in @('TEMP', 'TMP', 'TMPDIR', 'PIP_CACHE_DIR', 'XDG_CACHE_HOME')) {
        $SavedDataEnvironment[$Key] = [Environment]::GetEnvironmentVariable($Key, 'Process')
        $Value = if ($Key -eq 'PIP_CACHE_DIR') { Join-Path $PrivateCache 'pip' } elseif ($Key -eq 'XDG_CACHE_HOME') { $PrivateCache } else { $PrivateTemp }
        [Environment]::SetEnvironmentVariable($Key, $Value, 'Process')
    }
    if (-not [Environment]::Is64BitOperatingSystem) { throw 'A 64-bit Windows installation is required.' }
    if (-not (Test-Path -LiteralPath (Join-Path $Script:AppRoot 'requirements.txt')) -or -not (Test-Path -LiteralPath (Join-Path $Script:AppRoot 'voicepack_backend\setup_install.py'))) {
        throw 'Repository is incomplete: requirements.txt or voicepack_backend/setup_install.py is missing.'
    }
    $VenvDirectory = Join-Path $Script:AppRoot '.venv'
    $VenvExecutable = Join-Path $VenvDirectory 'Scripts\python.exe'
    $VenvInfo = $null
    if (Test-Path -LiteralPath $VenvDirectory) {
        $VenvInfo = Get-PythonInfo $VenvExecutable
        if (-not (Test-CompatiblePython $VenvInfo)) {
            throw 'Existing .venv is not a working Python 3.11 x64. Preserve or rename it yourself; this installer will not delete, reset or replace it.'
        }
        $VenvConfiguration = Join-Path $VenvDirectory 'pyvenv.cfg'
        if (-not (Test-Path -LiteralPath $VenvConfiguration) -or $VenvInfo.prefix -eq $VenvInfo.base_prefix -or ([IO.Path]::GetFullPath($VenvInfo.prefix)).TrimEnd('\') -ne $VenvDirectory.TrimEnd('\')) {
            throw 'Existing .venv does not resolve to an isolated environment in this checkout. It will not be modified.'
        }
        if ((Get-Content -LiteralPath $VenvConfiguration) -match '^\s*include-system-site-packages\s*=\s*true\s*$') {
            throw 'Existing .venv inherits global packages. Preserve it and create an isolated Python 3.11 x64 environment before retrying; this installer will not change its configuration.'
        }
    }

    $BaseExecutable = $null
    if ($VenvInfo) { $BaseExecutable = $VenvInfo.executable }
    if (-not $BaseExecutable) {
        $LocalExecutable = Join-Path $Script:AppRoot 'tool\python-gui\python.exe'
        $LocalInfo = Get-PythonInfo $LocalExecutable
        if (Test-CompatiblePython $LocalInfo) { $BaseExecutable = $LocalInfo.executable }
    }
    if (-not $BaseExecutable) {
        $Launcher = Get-Command py.exe -ErrorAction SilentlyContinue
        if ($Launcher) {
            $Info = Get-PythonInfo $Launcher.Source @('-3.11')
            if (Test-CompatiblePython $Info) { $BaseExecutable = $Info.executable }
        }
    }
    if (-not $BaseExecutable) {
        $PythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
        if ($PythonCommand) {
            $Info = Get-PythonInfo $PythonCommand.Source
            if (Test-CompatiblePython $Info) { $BaseExecutable = $Info.executable }
        }
    }

    Write-InstallMessage ('Application: ' + $Script:AppRoot)
    if ($ReadOnly) {
        $GuiCheckFailed = $false
        if ($InstallArgs -contains '--check') {
            if (-not $VenvInfo) {
                Write-InstallMessage 'GUI CHECK FAILED: project .venv is missing; a system Python alone is not a complete GUI installation.'
                $GuiCheckFailed = $true
            } else {
                try {
                    $GuiCheck = Get-GuiState $VenvExecutable
                    if ($GuiCheck.usable -and $GuiCheck.version -eq '6.7.3') {
                        Write-InstallMessage 'GUI CHECK OK: isolated Python 3.11 x64, PySide6 6.7.3 and QtMultimedia.'
                    } else {
                        Write-InstallMessage ('GUI CHECK FAILED: expected PySide6 6.7.3/QtMultimedia; version=' + $GuiCheck.version + '; ' + $GuiCheck.error)
                        $GuiCheckFailed = $true
                    }
                } catch {
                    Write-InstallMessage ('GUI CHECK FAILED: ' + $_.Exception.Message)
                    $GuiCheckFailed = $true
                }
            }
        }
        if ($BaseExecutable) {
            Write-InstallMessage ('Read-only Python: ' + $BaseExecutable)
            & $BaseExecutable '-B' '-m' 'voicepack_backend.setup_install' '--app-root' $Script:AppRoot @InstallArgs
            $Script:ExitCode = $LASTEXITCODE
        } else {
            Write-InstallMessage 'No Python 3.11 x64 found. Installation would download the official 32.7 MB full ZIP into tool/python-gui, create .venv and install requirements.txt.'
            Write-InstallMessage 'Then the existing deployment modules restore the fixed legacy GSV, V5 bundle/models, optional Whisper and isolated FFmpeg. Run install.bat to proceed.'
            if ($DryRun) { $Script:ExitCode = 0 } else { $Script:ExitCode = 1 }
        }
        if ($GuiCheckFailed -and $Script:ExitCode -eq 0) {
            Write-InstallMessage 'Component checks completed, but the GUI environment is not ready. Run install.bat to complete it.'
            $Script:ExitCode = 1
        }
    } else {
        if (-not $Yes) {
            Write-Text 'This restores GUI, fixed GSV runtimes, shared models, V5 and FFmpeg under this checkout.'
            Write-Text 'A fresh setup downloads a verified upstream archive, then publishes only the four-model core profile. Actual installed and cache sizes are reported separately.'
            Write-Text 'Existing deployments are checked without replacement. Unknown or mixed profiles require review; actual free space is reported.'
            Write-Text 'Existing user projects, audio and valid components are preserved. No training or GUI will start.'
            $Answer = Read-Host (Convert-Message 'Continue? [y/N]')
            if ($Answer -notmatch '^(?i:y|yes)$') { $Script:ExitCode = 0; return }
        }
        $LogDirectory = Join-Path $Script:AppRoot 'verification\install'
        [void](New-Item -ItemType Directory -Path $LogDirectory -Force)
        $Script:LogPath = Join-Path $LogDirectory ('bootstrap-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.log')
        Write-InstallMessage ('Bootstrap log: ' + $Script:LogPath)
        Assert-ApplicationStopped
        if (-not $BaseExecutable) { $BaseExecutable = Get-LocalPython }
        if (-not $VenvInfo) {
            Write-InstallMessage ('Creating isolated .venv with ' + $BaseExecutable)
            Invoke-InstallProcess $BaseExecutable @('-m', 'venv', $VenvDirectory)
            $VenvInfo = Get-PythonInfo $VenvExecutable
            if (-not (Test-CompatiblePython $VenvInfo)) { throw 'New .venv did not validate as Python 3.11 x64.' }
        }
        $Gui = Get-GuiState $VenvExecutable
        if ($Gui.version -and $Gui.version -ne '6.7.3') {
            throw ('Existing PySide6 version is ' + $Gui.version + ', expected 6.7.3. It will not be upgraded or downgraded automatically.')
        }
        if (-not $Gui.usable) {
            Write-InstallMessage ('Installing missing GUI requirements; existing GUI diagnostic: ' + $Gui.error)
            # pip 带 certifi 自带的 CA 列表，不认本机代理（Watt Toolkit / Steam++ 之类）的根证书，
            # HTTPS 校验失败、PySide6 装不上 —— 全新安装实测就死在这一步；curl 与 PowerShell 走
            # Windows 证书库所以一直正常。这里把 Windows「受信任的根证书」导出成 PEM 交给 pip：
            # 代理照走、不改任何环境变量、也不做「禁用代理」那种动作（那正是安全软件最敏感的特征）。
            # The export itself lives in voicepack_backend.windows_certificates (one implementation for the
            # GUI too: deduplicated by fingerprint, refreshed when the root set changes, written atomically).
            # Invoke-Probe is used because it runs with WorkingDirectory = AppRoot (the -m import needs it) and
            # throws on any non-zero exit; the module exits 3 when it finds zero roots, so an unusable store
            # fails loudly here instead of silently dropping back to certifi.
            $PipCertificate = (Invoke-Probe $VenvExecutable @('-m', 'voicepack_backend.windows_certificates', '--app-root', $Script:AppRoot) -split '\r?\n' | Where-Object { $_ } | Select-Object -Last 1)
            if (-not $PipCertificate) { throw 'windows_certificates exported no root certificates; pip would fall back to certifi and fail behind a proxy root.' }
            # 传输通道测速选路：官方源（直连/代理两通道）+ 国内镜像（只走直连）四方测速，
            # 谁快用谁——真实装机里同一 wheel 直连 95 kB/s、TUNA 16 MB/s，候选里没有快
            # 的那条再聪明的选路也白搭。mirror 决策给 pip 传 -i（命令行参数，--isolated
            # 管不到）且不设 NO_PROXY；direct 决策只在下面 pip 的三次重试窗口内设 NO_PROXY。
            # 供应链权衡：requirements.txt 没有 --require-hashes，镜像返回什么就装什么，
            # 所以候选只收知名机构的 HTTPS 镜像、选中者必须进日志、VOICEWT_NO_PYPI_MIRROR=1
            # 可整体跳过镜像。决策每次安装拿一次（不随重试放大）。
            $PipTransport = Get-PipTransport $VenvExecutable
            $PipNoProxy = ''
            $PipIndexArgs = @()
            if ($PipTransport.decision -eq 'direct') { $PipNoProxy = [string]$PipTransport.no_proxy_hosts }
            if ($PipTransport.decision -eq 'mirror') { $PipIndexArgs = @('-i', [string]$PipTransport.index_url) }
            # Both real installs stopped on this network step, so the whole pip call is retried three times
            # with 5/10 s backoff. --timeout and --isolated interact: PIP_* environment is ignored, so the
            # 60 s socket timeout has to sit on the command line. Invoke-InstallProcess both sets
            # $Script:ExitCode and throws, hence try/catch and the explicit reset before the next attempt;
            # without the reset a later step could exit carrying this stale code even after a successful retry.
            # The retry is unconditional (any non-zero exit, not only network): pip does not distinguish the
            # failure cause in its exit code, so classifying it here would only add output capture and break
            # the bootstrap log's live streaming. Re-running is idempotent, so a plain retry is the safe bet.
            # NO_PROXY 与既有值合并而不是覆盖（用户自己旁路的主机不能被顺手丢掉），无论 pip
            # 成败都在 finally 里恢复；赋 $null 即移除，与「之前没设过」的恢复语义一致。
            $SavedNoProxy = $env:NO_PROXY
            try {
                if ($PipNoProxy) { $env:NO_PROXY = (@($SavedNoProxy, $PipNoProxy) | Where-Object { $_ }) -join ',' }
                for ($Attempt = 1; ; $Attempt++) {
                    try {
                        Invoke-InstallProcess $VenvExecutable (@('-m', 'pip', '--isolated', 'install', '--disable-pip-version-check', '--timeout', '60', '--cert', $PipCertificate, '--cache-dir', (Join-Path $Script:AppRoot 'verification\install\pip')) + $PipIndexArgs + @('--requirement', (Join-Path $Script:AppRoot 'requirements.txt')))
                        break
                    } catch {
                        if ($Attempt -ge 3) {
                            # 三次重试都失败：交给 pip_fallback 判定错误形态（杀软拦 DLL 才
                            # 转手动解压）。成功则继续安装流程；失败则带着模块的显式消息
                            # （含白名单建议）向外抛，绝不静默。
                            Invoke-PipFallback $VenvExecutable (Join-Path $Script:AppRoot 'requirements.txt') $PipCertificate (Join-Path $Script:AppRoot 'verification\install\pip') $PipTransport.index_url
                            break
                        }
                        $Script:ExitCode = 0
                        Write-InstallMessage ('Retrying the GUI requirement install (attempt ' + ($Attempt + 1) + '/3).')
                        Start-Sleep -Seconds (5 * $Attempt)
                    }
                }
            } finally {
                $env:NO_PROXY = $SavedNoProxy
            }
            $Gui = Get-GuiState $VenvExecutable
            if (-not $Gui.usable -or $Gui.version -ne '6.7.3') { throw ('GUI requirements are still unavailable: ' + $Gui.error) }
        } else { Write-InstallMessage 'Existing PySide6 6.7.3/QtMultimedia validated; GUI dependencies unchanged.' }
        $BackendArguments = @('-m', 'voicepack_backend.setup_install', '--app-root', $Script:AppRoot, '--yes') + @($InstallArgs | Where-Object { $_ -ne '--yes' })
        Invoke-InstallProcess $VenvExecutable $BackendArguments
        # No extra whole-tree hash pass here. setup_install verifies every deployed file inside
        # this run: run() ends with check() -> _legacy(quick=False) -> deployment._verify_files.
        # (_ensure_legacy's leading _legacy() early-returns while tool/gsv is absent, and its
        # post-install call uses quick=True.) Re-verifying here only doubled that cost.
        Write-InstallMessage 'Components validated by setup_install (its own hash verification).'
        if (-not $Yes) {
            Remove-InstallerCache
        }
        Write-InstallMessage 'Components validated. To start: .\.venv\Scripts\pythonw.exe main.py'
        $Script:ExitCode = 0
        if (-not $Yes -and $Script:ExitCode -eq 0) {
            # install.bat 里的 GUI 询问保持英文原句（批处理按约定纯 ASCII，见编码守卫）；
            # 这里按当前语言预告同一句，中文用户看到这行就知道下面那句英文怎么答。
            Write-Text 'Next the installer will ask whether to open the GUI: Open the GUI now? [y/N] (y = launch the GUI).'
        }
    }
} catch {
    Write-InstallMessage ('ERROR: ' + $_.Exception.Message)
    if ($Script:LogPath) { Write-Host ('Bootstrap log: ' + $Script:LogPath) }
} finally {
    foreach ($Key in $SavedDataEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($Key, $SavedDataEnvironment[$Key], 'Process')
    }
    Pop-Location
}
exit $Script:ExitCode
