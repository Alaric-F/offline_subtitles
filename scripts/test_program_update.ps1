$ErrorActionPreference = 'Stop'
$Root = Join-Path ([IO.Path]::GetTempPath()) ('qwen-update-test-' + [guid]::NewGuid().ToString('N'))
$App = Join-Path $Root 'app'
$Update = Join-Path $Root 'update'
$Payload = Join-Path $Update 'payload'
function Put([string]$Path, [string]$Text) {
    $null = New-Item -ItemType Directory -Path (Split-Path -Parent $Path) -Force
    [IO.File]::WriteAllText($Path, $Text)
}
function Require([bool]$Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
function Digest([string]$Path) { (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function RunUpdate([switch]$Rollback, [switch]$Fail) {
    $Arguments = @('-NoProfile','-ExecutionPolicy','Bypass','-File',"$Update/apply_program_update.ps1",'-InstallDirectory',$App)
    if ($Rollback) { $Arguments += '-Rollback' }
    # Windows PowerShell turns redirected native stderr into ErrorRecords.
    # Negative tests must inspect the exit code instead of terminating early.
    try {
        $ErrorActionPreference = 'Continue'
        & powershell.exe @Arguments *> "$Root/last-run.log"
        $Code = $LASTEXITCODE
    } finally { $ErrorActionPreference = 'Stop' }
    Require (($Code -eq 0) -ne [bool]$Fail) 'Unexpected updater exit status; inspect the retained test log.'
}
$Runtime = @{schema=1; backend='cpu'; runtime_id='test-runtime'}
$null = New-Item -ItemType Directory -Path $Update -Force
Copy-Item "$PSScriptRoot/apply_program_update.ps1" $Update
try {
    Put "$App/offline-subtitles-native.exe" 'old-ui'
    Put "$App/backends/qwen3/_internal/subtitle_app/worker.py" 'same-worker'
    Put "$App/.components/qwen3-runtime.json" ($Runtime | ConvertTo-Json)
    Put "$App/models/user-model.safetensors" 'protected model'
    Put "$App/backends/qwen3/_internal/runtime.dll" 'protected runtime'
    Put "$App/logs/user.log" 'protected log'
    Put "$Payload/offline-subtitles-native.exe" 'new-ui'
    Put "$Payload/backends/qwen3/_internal/subtitle_app/worker.py" 'same-worker'
    $Files = @(foreach ($Name in @('offline-subtitles-native.exe','backends/qwen3/_internal/subtitle_app/worker.py')) {
        @{path=$Name; sha256=(Digest "$Payload/$Name"); size=(Get-Item "$Payload/$Name").Length}
    })
    $Program = @{schema=1; backend='cpu'; runtime_id='wrong-runtime'; files=$Files}
    Put "$Payload/.components/qwen3-program.json" ($Program | ConvertTo-Json -Depth 4)
    RunUpdate -Fail
    Require ((Get-Content "$App/offline-subtitles-native.exe" -Raw) -eq 'old-ui') 'Incompatible update modified the program.'
    $Program.runtime_id = 'test-runtime'
    Put "$Payload/.components/qwen3-program.json" ($Program | ConvertTo-Json -Depth 4)
    Put "$Payload/offline-subtitles-native.exe" 'corrupt payload'
    RunUpdate -Fail
    Require ((Get-Content "$App/offline-subtitles-native.exe" -Raw) -eq 'old-ui') 'Corrupt update modified the program.'
    Put "$Payload/offline-subtitles-native.exe" 'new-ui'
    $Before = (Get-Item "$App/backends/qwen3/_internal/subtitle_app/worker.py").LastWriteTimeUtc
    # Exclusive locks prove that an ordinary update never reads or copies these
    # large components, including a full integrity scan of installed weights.
    $ModelLock = [IO.File]::Open("$App/models/user-model.safetensors", 'Open', 'Read', 'None')
    $RuntimeLock = [IO.File]::Open("$App/backends/qwen3/_internal/runtime.dll", 'Open', 'Read', 'None')
    try { RunUpdate } finally { $ModelLock.Dispose(); $RuntimeLock.Dispose() }
    Require ((Get-Content "$App/offline-subtitles-native.exe" -Raw) -eq 'new-ui') 'New program was not installed.'
    Require ((Get-Item "$App/backends/qwen3/_internal/subtitle_app/worker.py").LastWriteTimeUtc -eq $Before) 'Unchanged worker was replaced.'
    Require (-not (Test-Path "$App/.updates/program-backup/old/backends")) 'Unchanged worker was backed up.'
    RunUpdate -Rollback
    Require ((Get-Content "$App/offline-subtitles-native.exe" -Raw) -eq 'old-ui') 'Rollback did not restore the program.'
    Require (-not (Test-Path "$App/.components/qwen3-program.json")) 'Rollback left a newly installed receipt.'
    Require ((Get-Content "$App/logs/user.log" -Raw) -eq 'protected log') 'Update changed user logs.'
    # Recover an interrupted transaction after its old file was moved away.
    $StatePath = "$App/.updates/program-backup/journal.json"
    $State = Get-Content $StatePath -Raw | ConvertFrom-Json
    $State.status = 'applying'
    $State | ConvertTo-Json -Depth 6 | Set-Content $StatePath
    Remove-Item "$App/offline-subtitles-native.exe"
    RunUpdate -Rollback
    Require ((Get-Content "$App/offline-subtitles-native.exe" -Raw) -eq 'old-ui') 'Interrupted update could not be recovered.'
    Remove-Item -LiteralPath $Root -Recurse -Force
    Write-Host 'Program update, compatibility rejection, integrity, unchanged files and rollback checks passed.'
} catch {
    Write-Host "Test evidence retained at $Root"
    if (Test-Path "$Root/last-run.log") { Get-Content "$Root/last-run.log" | Write-Host }
    throw
}
