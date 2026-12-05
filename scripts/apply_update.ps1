param(
    [string]$InstalledDirectory = '',
    [string]$Destination = ''
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Assert-NoReparsePoint([string]$Path) {
    $Current = [System.IO.Path]::GetFullPath($Path)
    while ($Current) {
        if (Test-Path -LiteralPath $Current) {
            $Item = Get-Item -LiteralPath $Current -Force
            if ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw "请使用实际文件夹，更新路径不支持目录链接或符号链接：$Current"
            }
        }
        $Parent = [System.IO.Path]::GetDirectoryName($Current)
        if ($Parent -eq $Current) { break }
        $Current = $Parent
    }
}

function Assert-RelativePath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path) -or $Path -match '[\\:*?"<>|\x00-\x1f]' -or
        [System.IO.Path]::IsPathRooted($Path)) {
        throw "更新包清单包含无效的文件路径：$Path"
    }
    foreach ($Part in $Path.Split('/')) {
        if (-not $Part -or $Part -in '.', '..' -or $Part -match '[. ]$' -or
            $Part -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
            throw "更新包清单包含无效的文件路径：$Path"
        }
    }
}

function Assert-ExpectedFile([string]$Path, [long]$Size, [string]$Sha256) {
    Assert-NoReparsePoint $Path
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "更新文件缺失：$Path。请使用对应版本的完整包。"
    }
    $Item = Get-Item -LiteralPath $Path -Force
    if ($Item.PSIsContainer -or $Item.Length -ne $Size) {
        throw "更新文件大小不匹配：$Path。请使用对应版本的完整包。"
    }
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Sha256) {
        throw "更新文件校验失败：$Path。请使用对应版本的完整包。"
    }
}

function Remove-StagingEntry([string]$Path) {
    $Item = Get-Item -LiteralPath $Path -Force
    if ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        if ($Item.PSIsContainer) {
            [System.IO.Directory]::Delete($Path)
        } else {
            [System.IO.File]::Delete($Path)
        }
    } elseif ($Item.PSIsContainer) {
        foreach ($Child in Get-ChildItem -LiteralPath $Path -Force) {
            Remove-StagingEntry $Child.FullName
        }
        [System.IO.Directory]::Delete($Path)
    } else {
        [System.IO.File]::Delete($Path)
    }
}

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw '请在 Windows 上运行此更新工具。'
}
if ([string]::IsNullOrWhiteSpace($InstalledDirectory)) {
    $InstalledDirectory = Read-Host '请拖入旧程序文件夹或输入路径，然后按回车（文件夹内应有 OfflineSubtitles.exe）'
}
$InstalledDirectory = $InstalledDirectory.Trim().Trim('"')
if ([string]::IsNullOrWhiteSpace($InstalledDirectory)) {
    throw '请输入旧程序文件夹的路径，文件夹内应有 OfflineSubtitles.exe。'
}
$Installed = [System.IO.Path]::GetFullPath($InstalledDirectory)
if (-not (Test-Path -LiteralPath $Installed -PathType Container) -or
    -not (Test-Path -LiteralPath (Join-Path $Installed 'OfflineSubtitles.exe') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $Installed 'subtitle-worker.exe') -PathType Leaf)) {
    throw '请选择旧程序文件夹，文件夹内应同时有 OfflineSubtitles.exe 和 subtitle-worker.exe。'
}
if ([string]::IsNullOrWhiteSpace($Destination)) {
    $InstalledName = [System.IO.Path]::GetFileName($Installed.TrimEnd('\', '/'))
    $InstalledParent = [System.IO.Path]::GetDirectoryName($Installed.TrimEnd('\', '/'))
    $Destination = Join-Path $InstalledParent ($InstalledName + '-updated')
}
$Target = [System.IO.Path]::GetFullPath($Destination.Trim().Trim('"'))
$TargetParent = [System.IO.Path]::GetDirectoryName($Target)
$InstalledPrefix = $Installed.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
if ($Target -eq $Installed -or $Target.StartsWith($InstalledPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw '请在旧程序文件夹外选择一个新的更新目录。'
}
if (-not $TargetParent -or -not (Test-Path -LiteralPath $TargetParent -PathType Container)) {
    throw '新程序目录的上级文件夹必须已经存在。'
}
if (Test-Path -LiteralPath $Target) {
    throw "目标文件夹已存在：$Target。请为更新目录选择一个新名称。"
}
Assert-NoReparsePoint $Installed
Assert-NoReparsePoint $TargetParent
Assert-NoReparsePoint $PSScriptRoot

$ManifestPath = Join-Path $PSScriptRoot 'update-manifest.json'
Assert-NoReparsePoint $ManifestPath
$Manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($Manifest.format_version -ne 1 -or $Manifest.bundle_name -cne 'OfflineSubtitles' -or
    $Manifest.files -isnot [System.Management.Automation.PSCustomObject]) {
    throw '更新包清单格式无效，请重新下载更新包。'
}
$PayloadRoot = Join-Path $PSScriptRoot 'payload/OfflineSubtitles'
$Seen = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
$Files = [System.Collections.Generic.List[object]]::new()
foreach ($Property in $Manifest.files.PSObject.Properties) {
    $Relative = $Property.Name
    $Entry = $Property.Value
    Assert-RelativePath $Relative
    if (-not $Seen.Add($Relative)) {
        throw "更新包清单包含重复的文件路径：$Relative"
    }
    $Size = 0L
    if (-not [long]::TryParse([string]$Entry.size, [ref]$Size) -or $Size -lt 0 -or
        $Entry.sha256 -cnotmatch '^[0-9a-f]{64}$' -or $Entry.source -cnotin 'payload', 'installed') {
        throw "更新包清单中的文件信息无效：$Relative"
    }
    if ($Entry.source -ceq 'installed') {
        if ($Relative -cnotmatch '^(?:_internal|assets)/' -or $Size -lt 8MB) {
            throw "更新包清单中的复用文件不符合要求：$Relative"
        }
        $Source = Join-Path $Installed $Relative
        Assert-NoReparsePoint $Source
        if (-not (Test-Path -LiteralPath $Source -PathType Leaf) -or
            (Get-Item -LiteralPath $Source -Force).Length -ne $Size) {
            throw "旧程序中的文件缺失或大小不匹配：$Source。请使用对应版本的完整包。"
        }
    } else {
        $Source = Join-Path $PayloadRoot $Relative
        Assert-NoReparsePoint $Source
        if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
            throw "更新包文件缺失：$Relative。请重新解压完整的更新包。"
        }
    }
    $Files.Add([pscustomobject]@{
        Relative = $Relative
        Source = $Source
        Reuse = $Entry.source -ceq 'installed'
        Size = $Size
        Sha256 = $Entry.sha256
    })
}
if ($Files.Count -eq 0 -or -not $Seen.Contains('OfflineSubtitles.exe') -or -not $Seen.Contains('subtitle-worker.exe')) {
    throw '更新包清单缺少程序文件，请重新下载更新包。'
}

$Stage = Join-Path $TargetParent ('.update-' + [guid]::NewGuid().ToString('N'))
$OwnStage = $false
try {
    $null = New-Item -ItemType Directory -Path $Stage
    $OwnStage = $true
    Write-Host '正在复用已有组件并创建新程序目录，请稍候……'
    foreach ($File in $Files) {
        $Output = Join-Path $Stage $File.Relative
        $OutputParent = [System.IO.Path]::GetDirectoryName($Output)
        Assert-NoReparsePoint $OutputParent
        $null = [System.IO.Directory]::CreateDirectory($OutputParent)
        Assert-NoReparsePoint $File.Source
        if ($File.Reuse) {
            try {
                $null = New-Item -ItemType HardLink -Path $Output -Value $File.Source
            } catch {
                if (Test-Path -LiteralPath $Output) { throw }
                [System.IO.File]::Copy($File.Source, $Output, $false)
            }
        } else {
            [System.IO.File]::Copy($File.Source, $Output, $false)
        }
    }
    Write-Host '正在校验更新文件和运行库，请稍候……'
    foreach ($File in $Files) {
        Assert-ExpectedFile (Join-Path $Stage $File.Relative) $File.Size $File.Sha256
    }
    Assert-NoReparsePoint $TargetParent
    [System.IO.Directory]::Move($Stage, $Target)
    $OwnStage = $false
} catch {
    $UpdateError = $_
    if ($OwnStage -and (Test-Path -LiteralPath $Stage)) {
        try {
            Assert-NoReparsePoint $TargetParent
            Remove-StagingEntry $Stage
        } catch {
            Write-Warning "临时更新目录清理失败，可在关闭程序后删除此目录：$Stage"
        }
    }
    throw $UpdateError
}

Write-Host "更新完成。请运行：$(Join-Path $Target 'OfflineSubtitles.exe')"
Write-Host '旧程序目录已保留，可继续使用。请保留新程序文件夹中的全部组件。'
