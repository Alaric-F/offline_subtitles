param(
    [string]$InstalledDirectory = '',
    [switch]$Revert
)
$ErrorActionPreference = 'Stop'
$Names = @('OfflineSubtitles.exe', 'subtitle-worker.exe')
if (-not ('OfflineSubtitlesDelta' -as [type])) { Add-Type -Path (Join-Path $PSScriptRoot 'msdelta.cs') }

function Get-Sha([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $Item = Get-Item -LiteralPath $Path -Force
    if ($Item.PSIsContainer -or ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
        throw "请使用普通程序文件：$Path"
    }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Assert-Closed {
    foreach ($Process in Get-Process -Name OfflineSubtitles,subtitle-worker -ErrorAction SilentlyContinue) {
        $Path = $null
        try { $Path = $Process.Path } catch {}
        if ($Path -and $Names -contains [System.IO.Path]::GetFileName($Path) -and
            [System.IO.Path]::GetDirectoryName($Path) -eq $InstalledDirectory) {
            throw '请先关闭离线字幕工坊和正在运行的字幕任务，再运行修复工具。'
        }
    }
}

function Save-Journal {
    $Temporary = $JournalPath + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [System.IO.File]::WriteAllText($Temporary, ($script:Journal | ConvertTo-Json -Depth 8), [System.Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $JournalPath) {
            [OfflineSubtitlesDelta]::ReplaceFile($Temporary, $JournalPath)
        } else {
            [System.IO.File]::Move($Temporary, $JournalPath)
        }
    } finally {
        if (Test-Path -LiteralPath $Temporary) { Remove-Item -LiteralPath $Temporary }
    }
}

function Restore-Originals {
    Assert-Closed
    foreach ($Name in $Names) {
        $Current = Get-Sha (Join-Path $InstalledDirectory $Name)
        $Original = $script:Journal.baseline.$Name.sha256
        if ($Current -eq $Original) { continue }
        if ($Current -and $Current -cne $script:Journal.target.$Name.sha256) {
            throw "程序文件已被其他方式修改，请保留现场后人工处理：$Name"
        }
        if ((Get-Sha (Join-Path $StateDirectory ($Name + '.original'))) -cne $Original) {
            throw "回退备份缺失或校验失败：$Name"
        }
    }
    $script:Journal.phase = 'restoring'
    Save-Journal
    foreach ($Name in $Names) {
        $CurrentPath = Join-Path $InstalledDirectory $Name
        $Original = $script:Journal.baseline.$Name.sha256
        if ((Get-Sha $CurrentPath) -eq $Original) { continue }
        $Temporary = Join-Path $InstalledDirectory ('.hotfix-' + [guid]::NewGuid().ToString('N') + '.exe')
        try {
            [System.IO.File]::Copy((Join-Path $StateDirectory ($Name + '.original')), $Temporary, $false)
            if ((Get-Sha $Temporary) -cne $Original) { throw "回退文件校验失败：$Name" }
            if (Test-Path -LiteralPath $CurrentPath) {
                [OfflineSubtitlesDelta]::ReplaceFile($Temporary, $CurrentPath)
            } else {
                [System.IO.File]::Move($Temporary, $CurrentPath)
            }
        } finally {
            if (Test-Path -LiteralPath $Temporary) { Remove-Item -LiteralPath $Temporary }
        }
    }
    $script:Journal.phase = 'reverted'
    Save-Journal
}

if ([string]::IsNullOrWhiteSpace($InstalledDirectory)) {
    $InstalledDirectory = Read-Host '请拖入含 OfflineSubtitles.exe 的旧程序文件夹，然后按回车'
}
$InstalledDirectory = [System.IO.Path]::GetFullPath($InstalledDirectory.Trim().Trim('"')).TrimEnd('\', '/')
if (-not (Test-Path -LiteralPath $InstalledDirectory -PathType Container)) {
    throw '请选择已解压的完整程序文件夹。'
}
$Manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'hotfix-manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($Manifest.format_version -ne 1 -or $Manifest.target_id -cnotmatch '^[a-f0-9]{12}-[a-f0-9]{12}$') {
    throw '修复包清单无效，请重新下载。'
}
foreach ($Name in $Names) {
    if ($Manifest.target.$Name.sha256 -cnotmatch '^[a-f0-9]{64}$') { throw '目标程序校验信息无效。' }
}
$StateDirectory = Join-Path $InstalledDirectory ('.offline-subtitles-hotfix-' + $Manifest.target_id)
$JournalPath = Join-Path $StateDirectory 'transaction.json'
foreach ($Path in @($StateDirectory, $JournalPath)) {
    if ((Test-Path -LiteralPath $Path) -and ((Get-Item -LiteralPath $Path -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
        throw "修复记录路径不能是链接：$Path"
    }
}
Assert-Closed
$LockPath = Join-Path $InstalledDirectory '.offline-subtitles-hotfix.lock'
if ((Test-Path -LiteralPath $LockPath) -and ((Get-Item -LiteralPath $LockPath -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    throw '修复锁文件不能是链接。'
}
$Lock = $null
$TemporaryTargets = @{}
$script:Journal = $null
try {
    try {
        $Lock = [System.IO.File]::Open($LockPath, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
    } catch {
        throw '无法锁定程序目录。请关闭其他修复工具，并确认此目录可写。'
    }
    if (Test-Path -LiteralPath $JournalPath) {
        $script:Journal = Get-Content -LiteralPath $JournalPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($script:Journal.format_version -ne 1 -or $script:Journal.target_id -cne $Manifest.target_id) {
            throw '已有修复记录无效，请保留原目录后人工处理。'
        }
        foreach ($Name in $Names) {
            if ($script:Journal.baseline.$Name.sha256 -cnotmatch '^[a-f0-9]{64}$' -or
                $script:Journal.target.$Name.sha256 -cne $Manifest.target.$Name.sha256) {
                throw '已有回退记录与本修复包不匹配。'
            }
        }
        $KnownBaseline = $false
        foreach ($Candidate in $Manifest.baselines) {
            $Matches = $true
            foreach ($Name in $Names) {
                if ($Candidate.files.$Name.sha256 -cne $script:Journal.baseline.$Name.sha256) { $Matches = $false }
            }
            if ($Matches) { $KnownBaseline = $true; break }
        }
        if (-not $KnownBaseline) { throw '已有回退记录的旧版本校验信息无效。' }
    }
    if ($Revert) {
        if (-not $script:Journal) { throw '此目录没有本修复包的回退记录。' }
        Restore-Originals
        Write-Host '已恢复修复前的两个程序文件。'
        return
    }
    $AlreadyApplied = $true
    foreach ($Name in $Names) {
        if ((Get-Sha (Join-Path $InstalledDirectory $Name)) -cne $Manifest.target.$Name.sha256) { $AlreadyApplied = $false }
    }
    if ($AlreadyApplied) {
        if ($script:Journal -and $script:Journal.phase -ne 'applied') {
            $script:Journal.phase = 'applied'
            Save-Journal
        }
        Write-Host '当前程序已是本修复版本。'
        return
    }
    if ($script:Journal) { Restore-Originals }
    $CurrentHashes = @{}
    foreach ($Name in $Names) { $CurrentHashes[$Name] = Get-Sha (Join-Path $InstalledDirectory $Name) }
    $Baseline = $null
    foreach ($Candidate in $Manifest.baselines) {
        $Matches = $true
        foreach ($Name in $Names) {
            if ($Candidate.files.$Name.sha256 -cne $CurrentHashes[$Name]) { $Matches = $false }
        }
        if ($Matches) { $Baseline = $Candidate; break }
    }
    if (-not $Baseline) { throw '两个程序文件与受支持的旧版本不匹配。请选择原始 v0.1.0 或诊断更新版本目录。' }
    if ($Baseline.id -cnotmatch '^[a-f0-9]{12}-[a-f0-9]{12}$') { throw '旧版本标识无效。' }
    Write-Host '正在生成并校验两个修复后的程序文件，请稍候……'
    foreach ($Name in $Names) {
        $Relative = 'deltas/' + $Baseline.id + '/' + $Name + '.delta'
        if ($Baseline.files.$Name.delta -cne $Relative) { throw '差分文件路径无效。' }
        $Delta = Join-Path $PSScriptRoot $Relative
        if ((Get-Sha $Delta) -cne $Baseline.files.$Name.delta_sha256) { throw "差分文件校验失败：$Name" }
        $Temporary = Join-Path $InstalledDirectory ('.hotfix-' + [guid]::NewGuid().ToString('N') + '.exe')
        $TemporaryTargets[$Name] = $Temporary
        [OfflineSubtitlesDelta]::Apply((Join-Path $InstalledDirectory $Name), $Delta, $Temporary)
        if ((Get-Sha $Temporary) -cne $Manifest.target.$Name.sha256 -or
            (Get-Item -LiteralPath $Temporary).Length -ne $Manifest.target.$Name.size) {
            throw "修复结果校验失败：$Name"
        }
    }
    Assert-Closed
    if (-not $script:Journal) {
        $null = [System.IO.Directory]::CreateDirectory($StateDirectory)
        $script:Journal = [pscustomobject]@{
            format_version = 1; target_id = $Manifest.target_id; phase = 'preparing'
            baseline = $Baseline.files; target = $Manifest.target
        }
        Save-Journal
    }
    foreach ($Name in $Names) {
        $Original = Join-Path $InstalledDirectory $Name
        $Backup = Join-Path $StateDirectory ($Name + '.original')
        if ((Get-Sha $Original) -cne $script:Journal.baseline.$Name.sha256) { throw "旧程序发生变化：$Name" }
        if ((Get-Sha $Backup) -cne $script:Journal.baseline.$Name.sha256) {
            if (Test-Path -LiteralPath $Backup) { Remove-Item -LiteralPath $Backup }
            [System.IO.File]::Copy($Original, $Backup, $false)
        }
        if ((Get-Sha $Backup) -cne $script:Journal.baseline.$Name.sha256) { throw "备份校验失败：$Name" }
    }
    $script:Journal.phase = 'applying'
    Save-Journal
    foreach ($Name in $Names) {
        [OfflineSubtitlesDelta]::ReplaceFile($TemporaryTargets[$Name], (Join-Path $InstalledDirectory $Name))
    }
    foreach ($Name in $Names) {
        if ((Get-Sha (Join-Path $InstalledDirectory $Name)) -cne $Manifest.target.$Name.sha256) { throw "安装校验失败：$Name" }
    }
    $script:Journal.phase = 'applied'
    Save-Journal
    Write-Host '修复完成。现在可以运行 OfflineSubtitles.exe。'
    Write-Host '需要回退时，请运行同一修复包中的 rollback_hotfix.cmd，并选择此程序目录。'
} catch {
    $Failure = $_
    if ($script:Journal -and $script:Journal.phase -in 'preparing', 'applying', 'restoring') {
        try { Restore-Originals } catch { Write-Warning "自动回退尚未完成。关闭程序后重新运行回退工具。$($_.Exception.Message)" }
    }
    throw $Failure
} finally {
    foreach ($Path in $TemporaryTargets.Values) {
        if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path }
    }
    if ($Lock) { $Lock.Dispose() }
}
