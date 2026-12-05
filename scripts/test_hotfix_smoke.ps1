$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Run the hotfix smoke test on Windows.' }
if ($PSVersionTable.PSVersion.Major -ne 5) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $PSCommandPath
    if ($LASTEXITCODE -ne 0) { throw 'Windows PowerShell hotfix smoke test failed.' }
    return
}

$Names = @('OfflineSubtitles.exe', 'subtitle-worker.exe')
$Temporary = Join-Path ([System.IO.Path]::GetTempPath()) ('offline-subtitles-hotfix-smoke-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $Temporary

function Write-Pair([string]$Directory, [int]$Seed) {
    $null = New-Item -ItemType Directory -Path $Directory
    for ($Index = 0; $Index -lt $Names.Count; $Index++) {
        $Bytes = New-Object byte[] 2048
        for ($Position = 0; $Position -lt $Bytes.Length; $Position++) {
            $Bytes[$Position] = [byte](($Position * 17 + $Seed + $Index * 37) % 251)
        }
        [System.IO.File]::WriteAllBytes((Join-Path $Directory $Names[$Index]), $Bytes)
    }
}

function Assert-Pair([string]$Actual, [string]$Expected, [string]$Stage) {
    foreach ($Name in $Names) {
        $ActualHash = (Get-FileHash -LiteralPath (Join-Path $Actual $Name) -Algorithm SHA256).Hash
        $ExpectedHash = (Get-FileHash -LiteralPath (Join-Path $Expected $Name) -Algorithm SHA256).Hash
        if ($ActualHash -ne $ExpectedHash) { throw "Hotfix smoke mismatch at $Stage for $Name" }
    }
}

function Invoke-Installer([switch]$Revert) {
    $Arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $Apply, '-InstalledDirectory', $Installed)
    if ($Revert) { $Arguments += '-Revert' }
    & powershell.exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw 'Hotfix installer smoke command failed.' }
}

try {
    $Original = Join-Path $Temporary 'original'
    $Diagnostic = Join-Path $Temporary 'diagnostic'
    $Target = Join-Path $Temporary 'target'
    Write-Pair $Original 11
    Write-Pair $Diagnostic 53
    Write-Pair $Target 97
    $Output = Join-Path $Temporary 'package'
    & (Join-Path $PSScriptRoot 'package_hotfix.ps1') -TargetDirectory $Target -BaselineDirectories @($Original, $Diagnostic) -OutputDirectory $Output
    $Package = Join-Path $Temporary 'unpacked'
    Expand-Archive -LiteralPath (Join-Path $Output 'OfflineSubtitles-windows-x64-hotfix.zip') -DestinationPath $Package
    $Apply = Join-Path $Package 'apply_hotfix.ps1'
    $Manifest = Get-Content -LiteralPath (Join-Path $Package 'hotfix-manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json

    foreach ($Baseline in @($Original, $Diagnostic)) {
        $Label = [System.IO.Path]::GetFileName($Baseline)
        $Installed = Join-Path $Temporary ('installed-' + $Label)
        $null = New-Item -ItemType Directory -Path $Installed
        foreach ($Name in $Names) { Copy-Item -LiteralPath (Join-Path $Baseline $Name) -Destination (Join-Path $Installed $Name) }
        Invoke-Installer
        Assert-Pair $Installed $Target 'apply'
        Invoke-Installer
        Assert-Pair $Installed $Target 'idempotent apply'
        Invoke-Installer -Revert
        Assert-Pair $Installed $Baseline 'revert'
        Invoke-Installer
        Assert-Pair $Installed $Target 'reapply'

        # Reproduce an interrupted replacement while retaining the real journal.
        Copy-Item -LiteralPath (Join-Path $Baseline 'subtitle-worker.exe') -Destination (Join-Path $Installed 'subtitle-worker.exe') -Force
        Invoke-Installer
        Assert-Pair $Installed $Target 'mixed-state recovery'
        Invoke-Installer -Revert
        Assert-Pair $Installed $Baseline 'revert after recovery'

        $Worker = Join-Path $Installed 'subtitle-worker.exe'
        (Get-Item -LiteralPath $Worker).IsReadOnly = $true
        $FaultExit = 0
        try {
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Apply -InstalledDirectory $Installed *> (Join-Path $Temporary ('fault-' + $Label + '.log'))
            $FaultExit = $LASTEXITCODE
        } catch {
            $FaultExit = $LASTEXITCODE
        } finally {
            (Get-Item -LiteralPath $Worker).IsReadOnly = $false
        }
        if ($FaultExit -eq 0) { throw 'Read-only replacement fault unexpectedly succeeded.' }
        Assert-Pair $Installed $Baseline 'automatic failure rollback'

        $State = Join-Path $Installed ('.offline-subtitles-hotfix-' + $Manifest.target_id)
        Get-ChildItem -LiteralPath $State -Recurse -File -Force | ForEach-Object { $_.IsReadOnly = $false }
        Remove-Item -LiteralPath $State -Recurse -Force
        Invoke-Installer
        Assert-Pair $Installed $Target 'apply after fault cleanup'
        Invoke-Installer -Revert
        Assert-Pair $Installed $Baseline 'final revert'
        Write-Host "Hotfix smoke passed for $Label under Windows PowerShell 5.1."
    }
} finally {
    Get-ChildItem -LiteralPath $Temporary -Recurse -File -Force | ForEach-Object { $_.IsReadOnly = $false }
    Remove-Item -LiteralPath $Temporary -Recurse -Force
}
