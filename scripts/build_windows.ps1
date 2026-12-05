param(
    [Parameter(Mandatory=$true)][string]$FfmpegDirectory,
    [Parameter(Mandatory=$true)][string]$FfmpegLicense,
    [string[]]$WhisperModels = @('base'),
    [switch]$SkipDownload,
    [switch]$CpuOnly
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Build on Windows x64; PyInstaller does not cross-compile.' }
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $Program $Arguments" }
}
$FfmpegDirectory = (Resolve-Path $FfmpegDirectory).Path
$FfmpegLicense = (Resolve-Path $FfmpegLicense).Path
foreach ($Name in @('ffmpeg.exe', 'ffprobe.exe')) {
    if (-not (Test-Path (Join-Path $FfmpegDirectory $Name))) { throw "Missing $Name" }
}
if (-not (Test-Path '.venv-win\Scripts\python.exe')) {
    Invoke-Checked 'py' @('-3.11', '-m', 'venv', '.venv-win')
}
$Python = Join-Path $Root '.venv-win\Scripts\python.exe'
Invoke-Checked $Python @('-c', "import struct,sys; assert struct.calcsize('P')==8; assert sys.version_info[:2] in [(3,11),(3,12)]")
Invoke-Checked $Python @('-m', 'pip', 'install', '--upgrade', 'pip')
$Index = if ($CpuOnly) { 'https://download.pytorch.org/whl/cpu' } else { 'https://download.pytorch.org/whl/cu128' }
Invoke-Checked $Python @('-m', 'pip', 'install', '--force-reinstall', 'torch==2.7.1', '--index-url', $Index)
Invoke-Checked $Python @('-m', 'pip', 'install', '-r', 'requirements-dev.txt')
$PrepareArgs = @('scripts\prepare_assets.py', '--ffmpeg-dir', $FfmpegDirectory, '--ffmpeg-license', $FfmpegLicense, '--whisper') + $WhisperModels
if ($SkipDownload) { $PrepareArgs += '--skip-download' }
Invoke-Checked $Python $PrepareArgs
Invoke-Checked $Python @('-m', 'pytest', '-q')
Invoke-Checked $Python @('-m', 'PyInstaller', '--noconfirm', '--clean', 'portable.spec')
$Dest = Join-Path $Root 'dist\OfflineSubtitles'
Copy-Item 'assets' $Dest -Recurse -Force
Copy-Item 'README.md', 'VALIDATION.md', 'LICENSE' $Dest -Force
Invoke-Checked $Python @('scripts\collect_licenses.py', (Join-Path $Dest 'licenses'))
& $Python -m pip freeze | Set-Content (Join-Path $Dest 'build-environment.txt') -Encoding UTF8
if ($LASTEXITCODE -ne 0) { throw 'pip freeze failed' }
Invoke-Checked $Python @('-m', 'pip', 'install', '-r', 'requirements-validation.txt')
Invoke-Checked $Python @('scripts\verify_windows.py', '--bundle', $Dest)
# verify_windows produces evidence only for checks actually run on this machine.
Write-Host "Portable directory: $Dest"
Write-Host 'Copy the WHOLE directory. CUDA hardware and disconnected-machine acceptance remain separate checks.'
