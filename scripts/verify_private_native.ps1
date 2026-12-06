param(
    [string]$PrivateSampleReleaseTag = '',
    [ValidateSet('en', 'zh')][string]$PrivateSampleLanguage = 'en',
    [string]$Layout = 'dist/qwen-native/OfflineSubtitlesNative',
    [switch]$RestoreOnly
)
# Temporary acceptance only. No private paths, text, draft metadata, exception
# details or subprocess output may be printed to the public Actions log.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-Location (Split-Path -Parent $PSScriptRoot)
$Results = [IO.Path]::GetFullPath('private-results')
$FirewallState = Join-Path $Results 'firewall-state.json'

function Save-PrivateFailure([string]$Name, $Record) {
    try { $Record | Out-String | Set-Content (Join-Path $Results $Name) -Encoding UTF8 }
    catch { } # A diagnostics write must never prevent firewall restoration.
}

function Restore-ValidationFirewall {
    if (-not (Test-Path -LiteralPath $FirewallState)) { return }
    $State = Get-Content -LiteralPath $FirewallState -Raw | ConvertFrom-Json
    $Failures = @()
    try {
        Get-NetFirewallRule -PolicyStore PersistentStore -ErrorAction Stop |
            Where-Object { $_.Name -eq $State.rule_name } | Remove-NetFirewallRule -ErrorAction Stop
        if (@(Get-NetFirewallRule -PolicyStore ActiveStore -ErrorAction Stop |
            Where-Object { $_.Name -eq $State.rule_name }).Count) {
            throw 'Temporary firewall rule remains active'
        }
    } catch { $Failures += $_.Exception.Message }
    foreach ($Profile in $State.profiles) {
        try {
            Set-NetFirewallProfile -Profile $Profile.name -Enabled $Profile.enabled
            if ([string](Get-NetFirewallProfile -PolicyStore PersistentStore -Name $Profile.name).Enabled -ne $Profile.enabled) {
                throw 'Firewall profile restoration mismatch'
            }
        } catch { $Failures += $_.Exception.Message }
    }
    Get-NetFirewallProfile -PolicyStore PersistentStore |
        Select-Object Name, @{Name='Enabled'; Expression={[string]$_.Enabled}} |
        ConvertTo-Json | Set-Content "$Results/firewall-after.json" -Encoding UTF8
    if ($Failures.Count) { throw ($Failures -join '; ') }
}

if ($RestoreOnly) {
    try { Restore-ValidationFirewall *> "$Results/firewall-emergency-restore.log" }
    catch { throw 'Native validation firewall restoration failed; inspect private diagnostics.' }
    return
}

New-Item -ItemType Directory -Path $Results, private-inputs -Force | Out-Null
$Summary = [ordered]@{
    private_requested=1; private_passed=0; input_preserved=0; model_preserved=0
    firewall_worker_observations=0; firewall_restored=0; gpu_validation_run=0; runs=@()
}
$DraftConfirmed = $false
$Failure = $false
$Monitor = $null
$MonitorStop = Join-Path $Results 'stop-firewall-monitor'
try {
    if ($PrivateSampleReleaseTag -notmatch '^[a-zA-Z0-9._-]{1,128}$') { throw 'An unpublished validation draft is required' }
    $ReleaseText = & gh release view $PrivateSampleReleaseTag --repo $env:GITHUB_REPOSITORY --json isDraft,body,tagName,apiUrl 2> "$Results/release-read.log"
    if ($LASTEXITCODE -ne 0) { throw 'Private draft lookup failed' }
    $Release = $ReleaseText | ConvertFrom-Json
    if (-not $Release.isDraft -or $Release.tagName -ne $PrivateSampleReleaseTag) { throw 'The requested draft must remain unpublished' }
    $ApiPrefix = "https://api.github.com/repos/$env:GITHUB_REPOSITORY/releases/"
    $ApiUrl = [string]$Release.apiUrl
    if (-not $ApiUrl.StartsWith($ApiPrefix, [StringComparison]::OrdinalIgnoreCase) -or
        $ApiUrl.Substring($ApiPrefix.Length) -notmatch '^[0-9]+$') { throw 'Private draft identity is invalid' }
    $ReleaseId = [long]$ApiUrl.Substring($ApiPrefix.Length)
    $DraftConfirmed = $true

    # Keep public build screenshots and checks in the same private handoff; do
    # not upload a large component archive or any artifact containing this tree.
    foreach ($Evidence in @('dist/qwen-native/verification', 'dist/qwen-native/packages/native-dev-components.json', 'build/qwen-native/Testing/Temporary/LastTest.log',
        'build/qwen-native/native-layout-report.json')) {
        if (Test-Path -LiteralPath $Evidence) {
            Copy-Item -LiteralPath $Evidence -Destination (Join-Path $Results ([IO.Path]::GetFileName($Evidence))) -Recurse
        }
    }
    foreach ($Stage in @(Get-ChildItem -Path build/native-layout-* -Directory -ErrorAction SilentlyContinue)) {
        if (Test-Path -LiteralPath (Join-Path $Stage.FullName 'verification')) {
            Copy-Item -LiteralPath (Join-Path $Stage.FullName 'verification') -Destination (Join-Path $Results $Stage.Name) -Recurse
        }
    }
    if ($PrivateSampleLanguage -ne 'en') { throw 'The real native GUI verifier currently supports English only' }
    $Layout = (Resolve-Path -LiteralPath $Layout).Path
    $Worker = Join-Path $Layout 'backends/qwen3/subtitle-worker.exe'
    $Model = Join-Path $Layout 'models/qwen3/Qwen3-ASR-0.6B'
    if (-not (Test-Path -LiteralPath $Worker -PathType Leaf) -or -not (Test-Path -LiteralPath $Model -PathType Container)) {
        throw 'Built CPU worker or base model is missing'
    }
    $Worker = (Resolve-Path -LiteralPath $Worker).Path
    $Model = (Resolve-Path -LiteralPath $Model).Path
    $Release.body | Set-Content private-inputs/envelope.json -Encoding UTF8
    $Release = $null
    $ReleaseText = $null
    & python scripts/decrypt_validation_input.py --envelope private-inputs/envelope.json --output private-inputs/e1.7z *> "$Results/decrypt.log"
    if ($LASTEXITCODE -ne 0) { throw 'Private input decryption failed' }
    & 7z x private-inputs/e1.7z -oprivate-inputs/audio -y *> "$Results/extract.log"
    if ($LASTEXITCODE -ne 0) { throw 'Private input extraction failed' }
    $Audio = @(Get-ChildItem -LiteralPath private-inputs/audio -Recurse -File -Filter e1.wav)
    if ($Audio.Count -ne 1) { throw 'Private audio was not found uniquely' }
    $InputBefore = (Get-FileHash -LiteralPath $Audio[0].FullName -Algorithm SHA256).Hash
    $ModelBefore = (Get-FileHash -LiteralPath (Join-Path $Model 'model.safetensors') -Algorithm SHA256).Hash
    $Aligner = Join-Path (Split-Path -Parent $Model) 'Qwen3-ForcedAligner-0.6B/model.safetensors'
    $AlignerBefore = (Get-FileHash -LiteralPath $Aligner -Algorithm SHA256).Hash
    @{commit=$env:GITHUB_SHA; input_sha256=$InputBefore; model_sha256=$ModelBefore; aligner_sha256=$AlignerBefore;
      worker_sha256=(Get-FileHash -LiteralPath $Worker -Algorithm SHA256).Hash} |
        ConvertTo-Json | Set-Content "$Results/input-provenance.json" -Encoding UTF8

    if ((Get-Service MpsSvc).Status -ne 'Running') { throw 'Windows Firewall service is not running' }
    $RuleName = 'OfflineSubtitlesNativePrivate-' + $env:GITHUB_RUN_ID + '-' + [guid]::NewGuid().ToString('N')
    @{rule_name=$RuleName; profiles=@(Get-NetFirewallProfile -PolicyStore PersistentStore |
        ForEach-Object { @{name=[string]$_.Name; enabled=[string]$_.Enabled} })} |
        ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $FirewallState -Encoding UTF8
    Set-NetFirewallProfile -Profile Domain,Public,Private -Enabled True
    $Connections = @(Get-NetConnectionProfile)
    if (-not $Connections.Count) { throw 'No active network profile is available' }
    $ActiveNames = @($Connections | ForEach-Object {
        if ([string]$_.NetworkCategory -eq 'DomainAuthenticated') { 'Domain' } else { [string]$_.NetworkCategory }
    } | Sort-Object -Unique)
    $Profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore -Name $ActiveNames)
    if ($Profiles.Count -ne $ActiveNames.Count -or @($Profiles | Where-Object {
        [string]$_.Enabled -ne 'True' -or [string]$_.AllowLocalFirewallRules -eq 'False'
    }).Count) { throw 'Active firewall profiles do not enforce local rules' }
    New-NetFirewallRule -Name $RuleName -DisplayName $RuleName -Program $Worker -Direction Outbound -Action Block -Profile Any -Enabled True | Out-Null
    $Rule = Get-NetFirewallRule -PolicyStore ActiveStore -Name $RuleName
    if ([string]$Rule.Enabled -ne 'True' -or [string]$Rule.Action -ne 'Block' -or [string]$Rule.Direction -ne 'Outbound' -or
        ($Rule | Get-NetFirewallApplicationFilter).Program -ne $Worker) { throw 'Worker outbound block is not active' }
    @{worker=$Worker; rule_name=$RuleName; profiles=@($Profiles | Select-Object Name,Enabled,AllowLocalFirewallRules);
      enabled=[string]$Rule.Enabled; direction=[string]$Rule.Direction; action=[string]$Rule.Action} |
        ConvertTo-Json -Depth 4 | Set-Content "$Results/firewall-before-run.json" -Encoding UTF8

    # Observe the exact frozen executable while it runs. Each observed PID must
    # have the matching ActiveStore block and enabled active profiles.
    $Monitor = Start-Job -ArgumentList $Worker,$RuleName,$Results,$MonitorStop,$ActiveNames -ScriptBlock {
        param($Worker,$RuleName,$Results,$Stop,$ActiveNames)
        $ErrorActionPreference = 'Stop'
        $Seen = @{}
        try {
            while (-not (Test-Path -LiteralPath $Stop)) {
                foreach ($Process in @(Get-Process -Name subtitle-worker -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Worker })) {
                    if ($Seen.ContainsKey($Process.Id)) { continue }
                    $Rule = Get-NetFirewallRule -PolicyStore ActiveStore -Name $RuleName
                    $Profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore -Name $ActiveNames)
                    if ([string]$Rule.Enabled -ne 'True' -or [string]$Rule.Action -ne 'Block' -or [string]$Rule.Direction -ne 'Outbound' -or
                        ($Rule | Get-NetFirewallApplicationFilter).Program -ne $Worker -or $Profiles.Count -ne $ActiveNames.Count -or
                        @($Profiles | Where-Object { [string]$_.Enabled -ne 'True' -or [string]$_.AllowLocalFirewallRules -eq 'False' }).Count) {
                        throw 'Worker isolation changed during a real process'
                    }
                    if (Get-Process -Id $Process.Id -ErrorAction SilentlyContinue) {
                        @{pid=$Process.Id; timestamp_utc=[DateTime]::UtcNow.ToString('o'); outbound_block_verified=1} |
                            ConvertTo-Json -Compress | Add-Content "$Results/firewall-worker-observations.jsonl" -Encoding UTF8
                        $Seen[$Process.Id] = $true
                    }
                }
                Start-Sleep -Milliseconds 1000
            }
        } catch {
            $_ | Out-String | Set-Content "$Results/firewall-monitor-error.log" -Encoding UTF8
            throw
        }
    }
    & python scripts/verify_native_ui.py --layout $Layout --model $Model --sample $Audio[0].FullName --track 0 --repeat 1 --recognizer qwen3 --timeout 6000 --output "$Results/native-ui" *> "$Results/native-ui-console.log"
    $VerifierExit = $LASTEXITCODE
    if (Test-Path -LiteralPath "$Results/native-ui/native-ui-report.json") {
        $Report = Get-Content -LiteralPath "$Results/native-ui/native-ui-report.json" -Raw | ConvertFrom-Json
        foreach ($Name in @('window_visible_seconds', 'component_ready_seconds', 'startup_poll_interval_seconds')) {
            if ($null -ne $Report.$Name) { $Summary[$Name] = [double]$Report.$Name }
        }
        $Summary.ux_checks = [ordered]@{}
        foreach ($Name in @('default_filename_and_hidden_cleanup', 'default_video_directory',
            'overwrite_no_default_and_preservation', 'changed_confirmation_target_rejected',
            'custom_output_filename_and_confirmed_overwrite', 'cancel_preserved_existing_subtitle',
            'original_input_preserved', 'user_model_preserved', 'media_copy_preserved')) {
            if ($null -ne $Report.checks.$Name) { $Summary.ux_checks[$Name] = [int][bool]$Report.checks.$Name }
        }
        $Summary.runs = @(foreach ($Run in $Report.runs) {
            $Aggregate = [ordered]@{cancel=[int][bool]$Run.cancel; elapsed_seconds=[double]$Run.elapsed_seconds;
                peak_worker_rss_bytes=[long]$Run.peak_worker_rss_bytes; remaining_children=[int]$Run.remaining_children;
                ui_ready_for_repeat=[int][bool]$Run.ui_ready_for_repeat}
            foreach ($Name in @('eta_observed', 'overwrite')) {
                if ($null -ne $Run.$Name) { $Aggregate[$Name] = [int][bool]$Run.$Name }
            }
            if ($Run.cancel) { $Aggregate.cancel_exit_seconds = [double]$Run.cancel_exit_seconds }
            else { $Aggregate.subtitle_bytes = [long]$Run.subtitle_bytes }
            $Aggregate
        })
    }
    $Summary.input_preserved = [int]((Get-FileHash -LiteralPath $Audio[0].FullName -Algorithm SHA256).Hash -eq $InputBefore)
    $Summary.model_preserved = [int](((Get-FileHash -LiteralPath (Join-Path $Model 'model.safetensors') -Algorithm SHA256).Hash -eq $ModelBefore) -and ((Get-FileHash -LiteralPath $Aligner -Algorithm SHA256).Hash -eq $AlignerBefore))
    if ($VerifierExit -ne 0 -or -not $Report.passed) { throw 'Private native GUI verification failed' }
    if (-not $Summary.input_preserved -or -not $Summary.model_preserved) { throw 'Private input or model changed' }
} catch {
    $Failure = $true
    Save-PrivateFailure 'failure.log' $_
} finally {
    if ($Monitor) {
        try {
            New-Item -ItemType File -Path $MonitorStop -Force | Out-Null
            $null = Wait-Job $Monitor -Timeout 30
            if ($Monitor.State -ne 'Completed') { $Failure = $true }
            Receive-Job $Monitor -ErrorAction Continue *> "$Results/firewall-monitor-console.log"
        } catch {
            $Failure = $true
            Save-PrivateFailure 'firewall-monitor-cleanup-error.log' $_
        } finally {
            try {
                Stop-Job $Monitor -ErrorAction SilentlyContinue
                Remove-Job $Monitor -Force -ErrorAction SilentlyContinue
            } catch { $Failure = $true }
        }
    }
    try {
        if (Test-Path -LiteralPath "$Results/firewall-worker-observations.jsonl") {
            $Summary.firewall_worker_observations = @(Get-Content "$Results/firewall-worker-observations.jsonl").Count
        }
    } catch { $Failure = $true }
    if (-not $Summary.firewall_worker_observations -or (Test-Path "$Results/firewall-monitor-error.log")) { $Failure = $true }
    try {
        Restore-ValidationFirewall *> "$Results/firewall-restore.log"
        if (Test-Path -LiteralPath $FirewallState) { $Summary.firewall_restored = 1 }
    } catch {
        $Failure = $true
        Save-PrivateFailure 'firewall-restore-error.log' $_
    }
    Remove-Item -LiteralPath private-inputs/envelope.json -Force -ErrorAction SilentlyContinue
    $Summary.private_passed = [int](-not $Failure)
    try {
        $Summary | ConvertTo-Json -Depth 5 | Set-Content "$Results/aggregate-summary.json" -Encoding UTF8
    } catch { $Failure = $true; $Summary.private_passed = 0 }
    $Uploaded = 0
    if ($DraftConfirmed) {
        try {
            $DestinationText = & gh api "repos/$env:GITHUB_REPOSITORY/releases/$ReleaseId" --jq '{draft:.draft,tag_name:.tag_name}' 2> "$Results/release-check.log"
            if ($LASTEXITCODE -ne 0) { throw 'Private destination draft lookup failed' }
            $Destination = $DestinationText | ConvertFrom-Json
            if (-not $Destination.draft -or $Destination.tag_name -ne $PrivateSampleReleaseTag) { throw 'Private destination is no longer the same unpublished draft' }
            $PrivateZip = "private-native-validation-$($env:GITHUB_RUN_ID)-$($env:GITHUB_RUN_ATTEMPT).zip"
            Compress-Archive -LiteralPath $Results -DestinationPath $PrivateZip *> private-archive.log
            $Digest = (Get-FileHash -LiteralPath $PrivateZip -Algorithm SHA256).Hash.ToLowerInvariant()
            "$Digest  $PrivateZip" | Set-Content "$PrivateZip.sha256" -Encoding ASCII
            & gh release upload $PrivateSampleReleaseTag $PrivateZip "$PrivateZip.sha256" --repo $env:GITHUB_REPOSITORY *> private-result-upload.log
            if ($LASTEXITCODE -ne 0) { throw 'Private result upload failed' }
            $Uploaded = 1
        } catch {
            $Failure = $true
            $Summary.private_passed = 0
            Save-PrivateFailure 'result-upload-error.log' $_
        }
    }
    $Summary.results_uploaded = $Uploaded
    Write-Host ('Native validation aggregate ' + ($Summary | ConvertTo-Json -Depth 5 -Compress))
}
if ($Failure) { throw 'Private native acceptance failed. Inspect the unpublished draft diagnostics.' }
