param(
    [Parameter(Mandatory=$true)][string]$FfmpegDirectory,
    [Parameter(Mandatory=$true)][string]$FfmpegLicense,
    [ValidateSet('cpu','cuda')][string]$Backend = 'cpu',
    [string]$ModelPath = '',
    [string]$OutputDirectory = 'dist/native-develop'
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Build the native development layout on Windows x64.' }
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $Program $Arguments" }
}
$FfmpegDirectory = (Resolve-Path -LiteralPath $FfmpegDirectory).Path
$FfmpegLicense = (Resolve-Path -LiteralPath $FfmpegLicense).Path
$env:PATH = $FfmpegDirectory + [System.IO.Path]::PathSeparator + $env:PATH
foreach ($Name in @('ffmpeg.exe','ffprobe.exe')) {
    if (-not (Test-Path -LiteralPath (Join-Path $FfmpegDirectory $Name))) { throw "Missing $Name" }
}
$OutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Output exists. Use a new -OutputDirectory for this development build.' }
$EnvironmentDirectory = Join-Path $Root ('.venv-native-backend-' + $Backend)
$Python = Join-Path $EnvironmentDirectory 'Scripts/python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    Invoke-Checked 'py' @('-3.11', '-m', 'venv', $EnvironmentDirectory)
}
Invoke-Checked $Python @('-c', "import struct,sys; assert struct.calcsize('P')==8; assert sys.version_info[:2] in [(3,11),(3,12)]")
$Index = if ($Backend -eq 'cpu') { 'https://download.pytorch.org/whl/cpu' } else { 'https://download.pytorch.org/whl/cu128' }
$TorchRequirement = if ($Backend -eq 'cpu') { 'torch==2.7.1+cpu' } else { 'torch==2.7.1+cu128' }
Invoke-Checked $Python @('-m', 'pip', 'install', $TorchRequirement, '--index-url', $Index)
Invoke-Checked $Python @('-m', 'pip', 'install', '-r', 'requirements-backend-dev.txt')
Invoke-Checked $Python @('-m', 'pip', 'check')
Invoke-Checked $Python @('-c', "import importlib.util; assert importlib.util.find_spec('PySide6') is None, 'Use an isolated backend environment without PySide6'")
Invoke-Checked $Python @('-m', 'pytest', '-q', 'tests/test_core.py', 'tests/test_pipeline.py', 'tests/test_cancel_pipe.py', 'tests/test_backends.py', 'tests/test_worker_initialization.py', 'tests/test_native_validation.py', 'tests/test_timeline.py')
if (-not $ModelPath) {
    Invoke-Checked $Python @('scripts/prepare_assets.py', '--ffmpeg-dir', $FfmpegDirectory, '--ffmpeg-license', $FfmpegLicense)
    $ModelPath = Join-Path $Root 'assets/models/whisper/base.pt'
}
$ModelPath = (Resolve-Path -LiteralPath $ModelPath).Path
if ([System.IO.Path]::GetExtension($ModelPath) -ne '.pt') { throw 'Supply an existing local Whisper .pt model.' }
$Stage = Join-Path $Root ('build/native-layout-' + [guid]::NewGuid().ToString('N'))
$Layout = Join-Path $Stage 'OfflineSubtitlesNative'
$WorkerOutput = Join-Path $Stage 'worker-build'
$Verification = Join-Path $Stage 'verification'
$null = [System.IO.Directory]::CreateDirectory($Stage)
Invoke-Checked 'cmake' @('-S', 'native/windows', '-B', 'build/native-develop', '-A', 'x64', '-DNATIVE_BUILD_TESTS=ON')
Invoke-Checked 'cmake' @('--build', 'build/native-develop', '--config', 'Release', '--parallel', '2')
Invoke-Checked 'ctest' @('--test-dir', 'build/native-develop', '-C', 'Release', '--output-on-failure')
Invoke-Checked 'cmake' @('--install', 'build/native-develop', '--config', 'Release', '--prefix', $Layout)
Invoke-Checked $Python @('-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', $WorkerOutput, '--workpath', 'build/native-worker', 'worker-only.spec')
$BackendDirectory = Join-Path $Layout 'backends/whisper'
$null = [System.IO.Directory]::CreateDirectory((Split-Path -Parent $BackendDirectory))
Move-Item -LiteralPath (Join-Path $WorkerOutput 'subtitle-worker') -Destination $BackendDirectory
Remove-Item -LiteralPath $WorkerOutput
$Assets = Join-Path $BackendDirectory 'assets'
$null = [System.IO.Directory]::CreateDirectory((Join-Path $Assets 'bin'))
foreach ($Name in @('ffmpeg.exe','ffprobe.exe')) {
    Copy-Item -LiteralPath (Join-Path $FfmpegDirectory $Name) -Destination (Join-Path $Assets ('bin/' + $Name))
}
$LicenseDirectory = Join-Path $Assets 'licenses/ffmpeg'
$null = [System.IO.Directory]::CreateDirectory($LicenseDirectory)
Copy-Item -LiteralPath $FfmpegLicense -Destination $LicenseDirectory -Recurse
$ManifestFiles = [ordered]@{}
Get-ChildItem -LiteralPath $Assets -File -Recurse | Sort-Object FullName | ForEach-Object {
    $Relative = $_.FullName.Substring($Assets.Length + 1).Replace('\','/')
    $ManifestFiles[$Relative] = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
}
@{files=$ManifestFiles; sources=@{ffmpeg='user-supplied Windows distribution'}} |
    ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $Assets 'manifest.json') -Encoding UTF8
$Models = Join-Path $Layout 'models/whisper'
$null = [System.IO.Directory]::CreateDirectory($Models)
$BundledModel = Join-Path $Models ([System.IO.Path]::GetFileName($ModelPath))
Copy-Item -LiteralPath $ModelPath -Destination $BundledModel
Invoke-Checked $Python @('scripts/collect_licenses.py', (Join-Path $BackendDirectory 'licenses'))
& $Python -m pip freeze | Set-Content -LiteralPath (Join-Path $BackendDirectory 'build-environment.txt') -Encoding UTF8
if ($LASTEXITCODE -ne 0) { throw 'pip freeze failed' }
Invoke-Checked $Python @('-m', 'pip', 'install', '-r', 'requirements-validation.txt')
Copy-Item -LiteralPath 'NATIVE_DEVELOP.md' -Destination (Join-Path $Layout 'NATIVE_DEVELOP.md')
$null = [System.IO.Directory]::CreateDirectory($Verification)
Invoke-Checked $Python @('scripts/prepare_test_video.py', '--ffmpeg', (Join-Path $Assets 'bin/ffmpeg.exe'), '--output', (Join-Path $Verification 'fixture/sample.mkv'))
$PreviousAssets = $env:SUBTITLE_APP_ASSETS
try {
    Remove-Item Env:SUBTITLE_APP_ASSETS -ErrorAction SilentlyContinue
    Invoke-Checked $Python @('scripts/verify_native_windows.py', '--layout', $Layout, '--model', $BundledModel, '--sample-video', (Join-Path $Verification 'fixture/sample.mkv'), '--output', $Verification)
} finally {
    if ($null -eq $PreviousAssets) { Remove-Item Env:SUBTITLE_APP_ASSETS -ErrorAction SilentlyContinue }
    else { $env:SUBTITLE_APP_ASSETS = $PreviousAssets }
}
Invoke-Checked $Python @('scripts/package_native_components.py', $Layout, '--backend', $Backend, '--output-dir', (Join-Path $Stage 'packages'))
$null = [System.IO.Directory]::CreateDirectory((Split-Path -Parent $OutputDirectory))
[System.IO.Directory]::Move($Stage, $OutputDirectory)
Write-Host "Native development build: $OutputDirectory"
$Components = Get-Content -LiteralPath (Join-Path $OutputDirectory 'packages/native-dev-components.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$Validation = Get-Content -LiteralPath (Join-Path $OutputDirectory 'verification/report.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$PublicEvidence = [ordered]@{
    native_executable_bytes = (Get-Item -LiteralPath (Join-Path $OutputDirectory 'OfflineSubtitlesNative/offline-subtitles-native.exe')).Length
    worker_executable_bytes = (Get-Item -LiteralPath (Join-Path $OutputDirectory 'OfflineSubtitlesNative/backends/whisper/subtitle-worker.exe')).Length
    components = $Components.components
    validation = [ordered]@{
        execution = $Validation.execution
        automated_checks_passed = $Validation.automated_checks_passed
        checks = $Validation.checks
        manual_gpu_and_clean_machine_acceptance = $Validation.manual_gpu_and_clean_machine_acceptance
    }
}
Write-Host ($PublicEvidence | ConvertTo-Json -Depth 10)
Write-Host 'Choose app, one backend component, and a model component. GPU hardware acceptance is separate.'
