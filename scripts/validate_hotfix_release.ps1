param(
    [string]$PrivateSampleReleaseTag = '',
    [ValidateSet('en', 'zh')][string]$PrivateSampleLanguage = 'en'
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Validation command failed: $Program" }
}
function Assert-Checksum([string]$Path, [string]$ChecksumPath) {
    $Expected = ((Get-Content -LiteralPath $ChecksumPath -Raw).Trim() -split '\s+')[0]
    if ($Expected -notmatch '^[0-9a-f]{64}$' -or (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $Expected) {
        throw "SHA-256 mismatch: $Path"
    }
}

$ExeNames = @('OfflineSubtitles.exe', 'subtitle-worker.exe')
$SevenZip = (Get-Command 7z -ErrorAction Stop).Source
$Download = 'artifacts/hotfix-baseline-download'
$Baselines = @{
    original = 'artifacts/hotfix-baselines/original'
    diagnostic = 'artifacts/hotfix-baselines/diagnostic'
}
New-Item -ItemType Directory -Path public-evidence, $Baselines.original, $Baselines.diagnostic -Force | Out-Null
Copy-Item -LiteralPath dist/OfflineSubtitles/verification -Destination public-evidence/build -Recurse
Copy-Item -LiteralPath dist/OfflineSubtitles/build-environment.txt -Destination public-evidence/build-environment.txt
$TargetHashes = @{}
foreach ($Exe in $ExeNames) { $TargetHashes[$Exe] = (Get-FileHash "dist/OfflineSubtitles/$Exe" -Algorithm SHA256).Hash }
$TargetHashes | ConvertTo-Json | Set-Content public-evidence/target-exe-sha256.json -Encoding UTF8
Remove-Item -LiteralPath .venv-win -Recurse -Force
Invoke-Checked 'python' @('-m', 'pip', 'cache', 'purge')

Invoke-Checked 'gh' @('release', 'download', 'v0.1.0', '--repo', $env:GITHUB_REPOSITORY,
    '--pattern', 'OfflineSubtitles-windows-x64.7z.*', '--pattern', 'SHA256SUMS',
    '--pattern', 'OfflineSubtitles-windows-x64-update.zip', '--pattern', 'OfflineSubtitles-windows-x64-update.zip.sha256', '--dir', $Download)
$Parts = @(Get-ChildItem -LiteralPath $Download -Filter 'OfflineSubtitles-windows-x64.7z.???' -File)
$ExpectedHashes = @{}
foreach ($Line in Get-Content -LiteralPath "$Download/SHA256SUMS") {
    $Hash, $Name = $Line -split '  ', 2
    $ExpectedHashes[$Name] = $Hash
}
if ($Parts.Count -ne $ExpectedHashes.Count) { throw 'Baseline volume and checksum counts differ' }
foreach ($Part in $Parts) {
    if ((Get-FileHash -LiteralPath $Part.FullName -Algorithm SHA256).Hash -ne $ExpectedHashes[$Part.Name]) {
        throw "Baseline volume SHA-256 mismatch: $($Part.Name)"
    }
}
$OriginalArchive = "$Download/OfflineSubtitles-windows-x64.7z.001"
$DiagnosticArchive = "$Download/OfflineSubtitles-windows-x64-update.zip"
Assert-Checksum $DiagnosticArchive "$DiagnosticArchive.sha256"
Invoke-Checked $SevenZip @('e', $OriginalArchive, "-o$($Baselines.original)", '-y',
    'OfflineSubtitles/OfflineSubtitles.exe', 'OfflineSubtitles/subtitle-worker.exe')
Invoke-Checked $SevenZip @('e', $DiagnosticArchive, "-o$($Baselines.diagnostic)", '-y',
    'payload/OfflineSubtitles/OfflineSubtitles.exe', 'payload/OfflineSubtitles/subtitle-worker.exe')
& "$PSScriptRoot/package_hotfix.ps1" -TargetDirectory dist/OfflineSubtitles -BaselineDirectories @($Baselines.original, $Baselines.diagnostic) -OutputDirectory dist/hotfix
if ($LASTEXITCODE -ne 0) { throw 'Hotfix packaging failed' }
$Hotfix = 'dist/hotfix/OfflineSubtitles-windows-x64-hotfix.zip'
Assert-Checksum $Hotfix "$Hotfix.sha256"
Invoke-Checked $SevenZip @('t', $Hotfix)
# Keep the generated candidate in an unpublished draft even if later acceptance
# fails, so installer-only corrections do not require rebuilding the application.
$CandidateDraft = & gh release view v0.1.1 --repo $env:GITHUB_REPOSITORY --json isDraft --jq .isDraft
if ($LASTEXITCODE -ne 0 -or $CandidateDraft -ne 'true') { throw 'Candidate storage must remain an unpublished draft' }
Invoke-Checked 'gh' @('release', 'upload', 'v0.1.1', $Hotfix, "$Hotfix.sha256", '--repo', $env:GITHUB_REPOSITORY, '--clobber')
Expand-Archive -LiteralPath $Hotfix -DestinationPath artifacts/hotfix-package
Remove-Item -LiteralPath dist/OfflineSubtitles -Recurse -Force
Remove-Item -LiteralPath $DiagnosticArchive -Force
Invoke-Checked $SevenZip @('x', $OriginalArchive, '-oartifacts/hotfix-runtime', '-y')
$Parts | Remove-Item -Force
$Installed = (Resolve-Path artifacts/hotfix-runtime/OfflineSubtitles).Path
$Apply = (Resolve-Path artifacts/hotfix-package/apply_hotfix.ps1).Path

foreach ($BaselineName in @('original', 'diagnostic')) {
    Get-ChildItem -LiteralPath $Installed -Directory -Filter '.offline-subtitles-hotfix-*' | Remove-Item -Recurse -Force
    $Before = @{}
    foreach ($Exe in $ExeNames) {
        Copy-Item -LiteralPath (Join-Path $Baselines[$BaselineName] $Exe) -Destination (Join-Path $Installed $Exe) -Force
        $Before[$Exe] = (Get-FileHash (Join-Path $Installed $Exe) -Algorithm SHA256).Hash
    }
    if ($BaselineName -eq 'original') {
        $WorkerPath = Join-Path $Installed 'subtitle-worker.exe'
        (Get-Item -LiteralPath $WorkerPath).IsReadOnly = $true
        $FaultExit = 0
        try {
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Apply -InstalledDirectory $Installed *> public-evidence/failure-rollback.log
            $FaultExit = $LASTEXITCODE
        } catch {
            $FaultExit = $LASTEXITCODE
        } finally {
            (Get-Item -LiteralPath $WorkerPath).IsReadOnly = $false
        }
        if ($FaultExit -eq 0) { throw 'Read-only replacement fault did not fail' }
        foreach ($Exe in $ExeNames) {
            if ((Get-FileHash (Join-Path $Installed $Exe) -Algorithm SHA256).Hash -ne $Before[$Exe]) { throw "Automatic failure rollback mismatch: $Exe" }
        }
        @{failure_returncode=$FaultExit; both_original_exes_restored=1} | ConvertTo-Json | Set-Content public-evidence/failure-rollback.json -Encoding UTF8
        # The injected read-only attribute is also copied into fault-test backups.
        # Start the normal install/rollback checks with fresh, unmodified backups.
        Get-ChildItem -LiteralPath $Installed -Directory -Filter '.offline-subtitles-hotfix-*' | Remove-Item -Recurse -Force
    }
    Invoke-Checked 'powershell.exe' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $Apply, '-InstalledDirectory', $Installed)
    Invoke-Checked 'python' @('scripts/verify_windows.py', '--bundle', $Installed, '--sample-video', 'artifacts/windows-sample.mkv',
        '--track', '2', '--language', 'en', '--device', 'cpu', '--repeat-sample', '2', '--cancel-check', '--block-network',
        '--artifacts', "public-evidence/$BaselineName-apply")
    Invoke-Checked 'powershell.exe' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $Apply, '-InstalledDirectory', $Installed, '-Revert')
    foreach ($Exe in $ExeNames) {
        if ((Get-FileHash (Join-Path $Installed $Exe) -Algorithm SHA256).Hash -ne $Before[$Exe]) { throw "Rollback mismatch: $BaselineName/$Exe" }
    }
    Invoke-Checked 'powershell.exe' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $Apply, '-InstalledDirectory', $Installed)
    foreach ($Exe in $ExeNames) {
        if ((Get-FileHash (Join-Path $Installed $Exe) -Algorithm SHA256).Hash -ne $TargetHashes[$Exe]) { throw "Reapply mismatch: $BaselineName/$Exe" }
    }
    @{baseline=$BaselineName; before=$Before; target=$TargetHashes; rollback_verified=$true; reapply_verified=$true} |
        ConvertTo-Json -Depth 4 | Set-Content "public-evidence/$BaselineName-transaction.json" -Encoding UTF8
}

if ($PrivateSampleReleaseTag) {
    $PrivateResults = 'private-results'
    New-Item -ItemType Directory -Path $PrivateResults, private-inputs -Force | Out-Null
    $DraftConfirmed = $false
    $PrivateFailure = $null
    $Summary = @{private_requested=1; private_passed=0; gpu_validation_run=0}
    try {
        $ReleaseText = & gh release view $PrivateSampleReleaseTag --repo $env:GITHUB_REPOSITORY --json isDraft,body 2> "$PrivateResults/release-read.log"
        if ($LASTEXITCODE -ne 0) { throw 'Private draft lookup failed' }
        $Release = $ReleaseText | ConvertFrom-Json
        if (-not $Release.isDraft) { throw 'Private input requires an unpublished draft release' }
        $DraftConfirmed = $true
        $Release.body | Set-Content private-inputs/envelope.json -Encoding UTF8
        & python scripts/decrypt_validation_input.py --envelope private-inputs/envelope.json --output private-inputs/e1.7z *> "$PrivateResults/decrypt.log"
        if ($LASTEXITCODE -ne 0) { throw 'Private input decryption failed' }
        & $SevenZip x private-inputs/e1.7z -oprivate-inputs/audio -y *> "$PrivateResults/extract.log"
        if ($LASTEXITCODE -ne 0) { throw 'Private input extraction failed' }
        $Audio = @(Get-ChildItem -LiteralPath private-inputs/audio -Recurse -File -Filter e1.wav)
        if ($Audio.Count -ne 1) { throw 'Private validation audio was not found uniquely' }
        & python scripts/verify_windows.py --bundle $Installed --sample-video $Audio[0].FullName --track 0 --language $PrivateSampleLanguage --device cpu --repeat-sample 2 --cancel-check --block-network --artifacts "$PrivateResults/verification" *> "$PrivateResults/verification-console.log"
        if ($LASTEXITCODE -ne 0) { throw 'Private audio verification failed' }
        $Report = Get-Content -LiteralPath "$PrivateResults/verification/report.json" -Raw | ConvertFrom-Json
        $Summary.private_passed = [int][bool]$Report.automated_checks_passed
        $Summary.runs = @(foreach ($Name in @('sample_video_1', 'sample_video_2')) {
            $Check = $Report.checks.$Name
            $Done = @(Get-Content -LiteralPath "$PrivateResults/verification/$Name.stdout.log" | Where-Object { $_ -match '"type":\s*"done"' } | ConvertFrom-Json)
            @{elapsed_seconds=$Check.elapsed_seconds; peak_rss_bytes=$Check.peak_rss_bytes; segments=$Done[-1].segments; passed=[int][bool]$Check.passed}
        })
        $Summary.cancellation = @{elapsed_seconds=$Report.checks.cancel_sample.elapsed_seconds; cooperative=[int]($Report.checks.cancel_sample.cancellation -eq 'cooperative'); forced=[int]($Report.checks.cancel_sample.cancellation -eq 'forced'); passed=[int][bool]$Report.checks.cancel_preserved_input_and_no_srt.passed}
    } catch {
        $PrivateFailure = $_
        $_ | Out-String | Set-Content "$PrivateResults/failure.log" -Encoding UTF8
    } finally {
        $SummaryJson = $Summary | ConvertTo-Json -Depth 4 -Compress
        $SummaryJson | Set-Content public-evidence/aggregate-summary.json -Encoding UTF8
        Write-Host "Validation aggregate $SummaryJson"
        Remove-Item -LiteralPath private-inputs/envelope.json -Force -ErrorAction SilentlyContinue
        if ($DraftConfirmed) {
            $StillDraft = & gh release view $PrivateSampleReleaseTag --repo $env:GITHUB_REPOSITORY --json isDraft --jq .isDraft 2> "$PrivateResults/release-check.log"
            if ($LASTEXITCODE -ne 0 -or $StillDraft -ne 'true') { throw 'Private result upload requires the draft to remain unpublished' }
            $PrivateZip = "private-validation-$($env:GITHUB_RUN_ID).zip"
            Compress-Archive -LiteralPath $PrivateResults -DestinationPath $PrivateZip
            $Digest = (Get-FileHash -LiteralPath $PrivateZip -Algorithm SHA256).Hash.ToLowerInvariant()
            "$Digest  $PrivateZip" | Set-Content "$PrivateZip.sha256" -Encoding ASCII
            & gh release upload $PrivateSampleReleaseTag $PrivateZip "$PrivateZip.sha256" --repo $env:GITHUB_REPOSITORY *> private-result-upload.log
            if ($LASTEXITCODE -ne 0) { throw 'Private result upload failed' }
        }
    }
    if ($PrivateFailure) { throw 'Private audio validation failed. Inspect the unpublished draft diagnostics.' }
}
