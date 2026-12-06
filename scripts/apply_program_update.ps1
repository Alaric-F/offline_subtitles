param(
    [string]$InstallDirectory = '',
    [switch]$Rollback
)
# Only program files are replaced. Runtime, models, logs and settings are never
# traversed or copied. Run from the unpacked update, with the application closed.
$ErrorActionPreference = 'Stop'
if (-not $InstallDirectory) {
    Add-Type -AssemblyName System.Windows.Forms
    $Dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $Dialog.Description = 'Select the existing Offline Subtitles program directory'
    if ($Dialog.ShowDialog() -ne 'OK') { return }
    $InstallDirectory = $Dialog.SelectedPath
}
$Root = [IO.Path]::GetFullPath($InstallDirectory).TrimEnd('\', '/')
if (-not (Test-Path -LiteralPath $Root -PathType Container)) { throw 'Program directory does not exist.' }

function SafePath([string]$Base, [string]$Relative) {
    if ($Relative -notmatch '^(offline-subtitles-native\.exe|LICENSE|NATIVE_DEVELOP\.md|licenses/[A-Za-z0-9_.-]+|backends/qwen3/_internal/subtitle_app/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py|\.components/qwen3-program\.json)$') {
        throw 'The update contains an unsupported program path.'
    }
    return Join-Path $Base $Relative
}
function NoLinks([string]$Path) {
    $Item = [IO.Path]::GetFullPath($Path)
    while ($Item) {
        if (Test-Path -LiteralPath $Item) {
            if ((Get-Item -LiteralPath $Item -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Updates cannot use linked directories or files.'
            }
        }
        $Parent = Split-Path -Parent $Item
        if ($Parent -eq $Item) { break }
        $Item = $Parent
    }
}
function Hash([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function SaveState($State) {
    $State | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath "$Backup/journal.tmp" -Encoding UTF8
    Move-Item -LiteralPath "$Backup/journal.tmp" -Destination "$Backup/journal.json" -Force
}
function Restore($State) {
    foreach ($Entry in $State.files) {
        $Target = SafePath $Root $Entry.path
        $Old = SafePath "$Backup/old" $Entry.path
        NoLinks $Target
        NoLinks $Old
        if (Test-Path -LiteralPath $Old) {
            if ((Hash $Old) -ne $Entry.old_sha256) { throw 'Rollback backup checksum mismatch.' }
            # Keep the verified backup until the entire restoration succeeds.
            Copy-Item -LiteralPath $Old -Destination $Target -Force
        } elseif (-not $Entry.existed -and (Test-Path -LiteralPath $Target)) {
            if ((Hash $Target) -ne $Entry.sha256) { throw 'A new program file changed after the update; preserved it.' }
            Remove-Item -LiteralPath $Target
        }
    }
    $State.status = 'rolled_back'
    SaveState $State
}
NoLinks $Root
$Updates = Join-Path $Root '.updates'
NoLinks $Updates
$null = New-Item -ItemType Directory -Path $Updates -Force
# A process-scoped file lock prevents simultaneous update/rollback operations.
$Lock = [IO.File]::Open("$Updates/update.lock", 'OpenOrCreate', 'ReadWrite', 'None')
try {
    $Backup = Join-Path $Updates 'program-backup'
    NoLinks $Backup
    $Executables = @((Join-Path $Root 'offline-subtitles-native.exe'), (Join-Path $Root 'backends/qwen3/subtitle-worker.exe'))
    foreach ($Process in @(Get-Process -Name offline-subtitles-native,subtitle-worker -ErrorAction SilentlyContinue)) {
        if ($Process.Path -and $Executables -contains $Process.Path) { throw 'Close the program and its running tasks before updating or rolling back.' }
    }
    if ($Rollback) {
        $State = Get-Content -LiteralPath "$Backup/journal.json" -Raw | ConvertFrom-Json
        Restore $State
        Write-Host 'Previous program restored. Models and runtime were not copied.'
        return
    }
    $Payload = Join-Path $PSScriptRoot 'payload'
    $Receipt = SafePath $Payload '.components/qwen3-program.json'
    NoLinks $Receipt
    $Program = Get-Content -LiteralPath $Receipt -Raw | ConvertFrom-Json
    $RuntimePath = Join-Path $Root '.components/qwen3-runtime.json'
    NoLinks $RuntimePath
    $Runtime = Get-Content -LiteralPath $RuntimePath -Raw | ConvertFrom-Json
    if ($Program.schema -ne 1 -or $Runtime.schema -ne 1 -or
        -not $Program.runtime_id -or $Program.runtime_id -ne $Runtime.runtime_id -or $Program.backend -ne $Runtime.backend) {
        throw 'This program update requires a different runtime. Install the matching runtime and program together.'
    }
    $Files = @($Program.files) + @([pscustomobject]@{
        path='.components/qwen3-program.json'; sha256=(Hash $Receipt); size=(Get-Item -LiteralPath $Receipt).Length
    })
    $Seen = @{}
    $Changes = @()
    foreach ($Entry in $Files) {
        $Source = SafePath $Payload $Entry.path
        $Target = SafePath $Root $Entry.path
        NoLinks $Source
        NoLinks $Target
        if ($Seen.ContainsKey($Entry.path)) { throw 'Duplicate update path.' }
        $Seen[$Entry.path] = $true
        if ((Get-Item -LiteralPath $Source).Length -ne $Entry.size -or (Hash $Source) -ne $Entry.sha256) {
            throw 'Program update checksum mismatch.'
        }
        $Existed = Test-Path -LiteralPath $Target -PathType Leaf
        $OldHash = if ($Existed) { Hash $Target } else { '' }
        if ($OldHash -eq $Entry.sha256) { continue }
        if ($Existed) {
            # A running EXE fails here, before any installed file is moved.
            $Probe = [IO.File]::Open($Target, 'Open', 'ReadWrite', 'None')
            $Probe.Dispose()
        }
        $Changes += [pscustomobject]@{path=$Entry.path; sha256=$Entry.sha256; existed=$Existed; old_sha256=$OldHash}
    }
    if (-not $Changes.Count) { Write-Host 'Program is already up to date.'; return }
    if (Test-Path -LiteralPath "$Backup/journal.json") {
        $Previous = Get-Content -LiteralPath "$Backup/journal.json" -Raw | ConvertFrom-Json
        if ($Previous.status -eq 'applying') { throw 'An interrupted update exists. Run this script with -Rollback first.' }
        # Keep the earlier recovery point until this transaction has succeeded.
        Move-Item -LiteralPath $Backup -Destination "$Updates/program-backup-$([guid]::NewGuid().ToString('N'))"
    } elseif (Test-Path -LiteralPath $Backup) {
        throw 'Unrecognized backup directory; no files were replaced.'
    }
    $null = New-Item -ItemType Directory -Path $Backup
    $State = [pscustomobject]@{schema=1; status='applying'; files=$Changes}
    SaveState $State
    try {
        foreach ($Entry in $Changes) {
            $Target = SafePath $Root $Entry.path
            $Old = SafePath "$Backup/old" $Entry.path
            $Staged = SafePath "$Backup/new" $Entry.path
            $null = New-Item -ItemType Directory -Path (Split-Path -Parent $Target),(Split-Path -Parent $Staged) -Force
            Copy-Item -LiteralPath (SafePath $Payload $Entry.path) -Destination $Staged
            if ((Hash $Staged) -ne $Entry.sha256) { throw 'Staged update checksum mismatch.' }
            if ($Entry.existed) {
                $null = New-Item -ItemType Directory -Path (Split-Path -Parent $Old) -Force
                Move-Item -LiteralPath $Target -Destination $Old
            }
            Move-Item -LiteralPath $Staged -Destination $Target
        }
        $State.status = 'complete'
        SaveState $State
    } catch {
        $Failure = $_
        Restore $State
        throw $Failure
    }
    Write-Host "Updated $($Changes.Count) program files. Models and runtime were not copied or rechecked."
    Write-Host 'To restore the previous program, run this update again with -Rollback.'
} finally {
    $Lock.Dispose()
}
