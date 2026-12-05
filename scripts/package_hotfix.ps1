param(
    [Parameter(Mandatory=$true)][string]$TargetDirectory,
    [Parameter(Mandatory=$true)][string[]]$BaselineDirectories,
    [Parameter(Mandatory=$true)][string]$OutputDirectory
)
$ErrorActionPreference = 'Stop'
$Names = @('OfflineSubtitles.exe', 'subtitle-worker.exe')
if (-not ('OfflineSubtitlesDelta' -as [type])) {
    Add-Type -Path (Join-Path $PSScriptRoot 'msdelta.cs')
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$TargetDirectory = (Resolve-Path -LiteralPath $TargetDirectory).Path
$OutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
$null = [System.IO.Directory]::CreateDirectory($OutputDirectory)
$Archive = Join-Path $OutputDirectory 'OfflineSubtitles-windows-x64-hotfix.zip'
$Checksum = $Archive + '.sha256'
if ((Test-Path -LiteralPath $Archive) -or (Test-Path -LiteralPath $Checksum)) {
    throw 'Hotfix output already exists.'
}
$Targets = [ordered]@{}
foreach ($Name in $Names) {
    $File = Get-Item -LiteralPath (Join-Path $TargetDirectory $Name)
    $Targets[$Name] = @{
        sha256 = (Get-FileHash -LiteralPath $File.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        size = $File.Length
    }
}
$TargetId = $Targets[$Names[0]].sha256.Substring(0,12) + '-' + $Targets[$Names[1]].sha256.Substring(0,12)
$Stage = Join-Path $OutputDirectory ('.hotfix-package-' + [guid]::NewGuid().ToString('N'))
$TemporaryArchive = Join-Path $OutputDirectory ('.hotfix-' + [guid]::NewGuid().ToString('N') + '.zip')
$TemporaryChecksum = $TemporaryArchive + '.sha256'
$Published = $false
$null = New-Item -ItemType Directory -Path $Stage
try {
    $Baselines = @()
    foreach ($Directory in $BaselineDirectories) {
        $Directory = (Resolve-Path -LiteralPath $Directory).Path
        $Files = [ordered]@{}
        foreach ($Name in $Names) {
            $File = Get-Item -LiteralPath (Join-Path $Directory $Name)
            $Files[$Name] = @{
                sha256 = (Get-FileHash -LiteralPath $File.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
                size = $File.Length
            }
        }
        $Id = $Files[$Names[0]].sha256.Substring(0,12) + '-' + $Files[$Names[1]].sha256.Substring(0,12)
        if ($Baselines | Where-Object { $_.id -eq $Id }) { continue }
        $DeltaDirectory = Join-Path $Stage ('deltas/' + $Id)
        $null = [System.IO.Directory]::CreateDirectory($DeltaDirectory)
        # Two isolated processes use separate MSDelta state and output files.
        # Each generated delta is reconstructed and checked before packaging.
        $Jobs = @()
        try {
            foreach ($Name in $Names) {
                $Delta = Join-Path $DeltaDirectory ($Name + '.delta')
                $Jobs += Start-Job -ScriptBlock {
                    param($Source, $Target, $Delta, $Helper, $Expected)
                    $ErrorActionPreference = 'Stop'
                    Add-Type -Path $Helper
                    [OfflineSubtitlesDelta]::Create($Source, $Target, $Delta)
                    $Verification = $Delta + '.verify'
                    [OfflineSubtitlesDelta]::Apply($Source, $Delta, $Verification)
                    if ((Get-FileHash -LiteralPath $Verification -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Expected) {
                        throw 'Delta reconstruction checksum mismatch'
                    }
                    Remove-Item -LiteralPath $Verification
                } -ArgumentList (Join-Path $Directory $Name), (Join-Path $TargetDirectory $Name), $Delta, (Join-Path $PSScriptRoot 'msdelta.cs'), $Targets[$Name].sha256
            }
            $Jobs | Wait-Job | Receive-Job -ErrorAction Stop
            if ($Jobs | Where-Object { $_.State -ne 'Completed' }) { throw 'Delta generation failed' }
        } finally {
            $Jobs | Stop-Job
            $Jobs | Remove-Job -Force
        }
        foreach ($Name in $Names) {
            $Relative = 'deltas/' + $Id + '/' + $Name + '.delta'
            $Delta = Join-Path $Stage $Relative
            $Files[$Name].delta = $Relative
            $Files[$Name].delta_sha256 = (Get-FileHash -LiteralPath $Delta -Algorithm SHA256).Hash.ToLowerInvariant()
            Write-Host "$Id/$Name delta $((Get-Item -LiteralPath $Delta).Length) bytes"
        }
        $Baselines += @{ id = $Id; files = $Files }
    }
    if ($Baselines.Count -eq 0) { throw 'No baseline directories supplied.' }
    $Manifest = @{ format_version = 1; target_id = $TargetId; target = $Targets; baselines = $Baselines }
    [System.IO.File]::WriteAllText((Join-Path $Stage 'hotfix-manifest.json'), ($Manifest | ConvertTo-Json -Depth 8), [System.Text.UTF8Encoding]::new($false))
    foreach ($Name in @('apply_hotfix.ps1', 'apply_hotfix.cmd', 'rollback_hotfix.cmd', 'msdelta.cs')) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $Name) -Destination (Join-Path $Stage $Name)
    }
    [System.IO.Compression.ZipFile]::CreateFromDirectory($Stage, $TemporaryArchive, [System.IO.Compression.CompressionLevel]::Optimal, $false)
    $Digest = (Get-FileHash -LiteralPath $TemporaryArchive -Algorithm SHA256).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText($TemporaryChecksum, "$Digest  $([System.IO.Path]::GetFileName($Archive))" + [Environment]::NewLine, [System.Text.Encoding]::ASCII)
    [System.IO.File]::Move($TemporaryArchive, $Archive)
    $Published = $true
    [System.IO.File]::Move($TemporaryChecksum, $Checksum)
    Write-Host "$Archive ($((Get-Item -LiteralPath $Archive).Length) bytes)"
} catch {
    if ($Published -and (Test-Path -LiteralPath $Archive)) { Remove-Item -LiteralPath $Archive }
    throw
} finally {
    foreach ($Path in @($TemporaryArchive, $TemporaryChecksum)) {
        if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path }
    }
    Remove-Item -LiteralPath $Stage -Recurse -Force
}
