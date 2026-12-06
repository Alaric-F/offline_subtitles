param(
    [Parameter(Mandatory=$true)][string]$FfmpegDirectory,
    [Parameter(Mandatory=$true)][string]$FfmpegLicense,
    [ValidateSet('cpu','cuda')][string]$Backend = 'cpu',
    [string]$OutputDirectory = 'dist/qwen-native',
    [switch]$SkipPackages
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
function Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $Program" }
}
if ($env:OS -ne 'Windows_NT') { throw 'Build on Windows x64.' }
Checked 'powershell.exe' @('-NoProfile','-ExecutionPolicy','Bypass','-File','scripts/test_program_update.ps1')
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path $OutputDirectory) { throw 'Use a new output directory.' }
$FfmpegDirectory = (Resolve-Path $FfmpegDirectory).Path
$FfmpegLicense = (Resolve-Path $FfmpegLicense).Path
$env:PATH = $FfmpegDirectory + [IO.Path]::PathSeparator + $env:PATH
$Venv = '.venv-qwen-' + $Backend
Checked 'py' @('-3.11','-m','venv',$Venv)
$Python = [IO.Path]::GetFullPath((Join-Path $Venv 'Scripts/python.exe'))
$Index = if ($Backend -eq 'cpu') { 'cpu' } else { 'cu128' }
Checked $Python @('-m','pip','install',"torch==2.7.1+$Index",'--index-url',"https://download.pytorch.org/whl/$Index")
Checked $Python @('-m','pip','install','-r','requirements-qwen.txt','pyinstaller==6.13.0','pytest==8.3.5','psutil==7.2.2')
# The SDK also declares dependencies for its web demos and vLLM service. Install
# its pinned original inference code with the desktop dependencies above.
Checked $Python @('-m','pip','install','--no-deps','git+https://github.com/QwenLM/Qwen3-ASR.git@7c6daf77a2421100f5fb066495372c00129d39ff')
Checked $Python @('-c',"import qwen_asr; from pathlib import Path; assert (Path(qwen_asr.__file__).parent/'inference/assets/korean_dict_jieba.dict').is_file()")
Checked $Python @('-m','pytest','-q','tests/test_qwen3.py','tests/test_qwen_attention.py','tests/test_worker_initialization.py','tests/test_core.py','tests/test_pipeline.py','tests/test_cancel_pipe.py','tests/test_native_validation.py','tests/test_timeline.py')
$Layout = Join-Path $OutputDirectory 'OfflineSubtitlesNative'
$Worker = Join-Path $Layout 'backends/qwen3'
$Models = Join-Path $Layout 'models/qwen3'
$Verification = Join-Path $OutputDirectory 'verification'
$null = New-Item -ItemType Directory -Path $Layout,$Verification -Force
Checked 'cmake' @('-S','native/windows','-B','build/qwen-native','-A','x64','-DNATIVE_BUILD_TESTS=ON')
Checked 'cmake' @('--build','build/qwen-native','--config','Release','--parallel','2')
Checked 'ctest' @('--test-dir','build/qwen-native','-C','Release','--output-on-failure')
Checked 'cmake' @('--install','build/qwen-native','--config','Release','--prefix',$Layout)
Checked $Python @('scripts/download_qwen_models.py','--output',$Models)
Checked $Python @('-m','PyInstaller','--noconfirm','--clean','--distpath','build/qwen-frozen','--workpath','build/qwen-pyinstaller','qwen-worker.spec')
$null = New-Item -ItemType Directory -Path (Split-Path -Parent $Worker) -Force
Move-Item build/qwen-frozen/subtitle-worker $Worker
Copy-Item build/qwen-runtime-compatibility.json "$Worker/runtime-compatibility.json"
$Assets = Join-Path $Worker 'assets'
$null = New-Item -ItemType Directory -Path "$Assets/bin","$Assets/licenses/ffmpeg" -Force
foreach ($Name in @('ffmpeg.exe','ffprobe.exe')) { Copy-Item (Join-Path $FfmpegDirectory $Name) "$Assets/bin/$Name" }
Copy-Item $FfmpegLicense "$Assets/licenses/ffmpeg" -Recurse
$Manifest = [ordered]@{}
Get-ChildItem $Assets -File -Recurse | Sort-Object FullName | ForEach-Object {
    $Manifest[$_.FullName.Substring($Assets.Length+1).Replace('\','/')] = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
}
@{files=$Manifest} | ConvertTo-Json -Depth 4 | Set-Content "$Assets/manifest.json" -Encoding utf8
Checked $Python @('scripts/collect_licenses.py',"$Worker/licenses")
& $Python -m pip freeze | Set-Content "$Worker/build-environment.txt" -Encoding utf8
if ($LASTEXITCODE -ne 0) { throw 'Dependency inventory failed' }
Checked "$Worker/subtitle-worker.exe" @('--capabilities')
$Gui = Start-Process -FilePath "$Layout/offline-subtitles-native.exe" -ArgumentList @('--gui-smoke', "$Verification/gui-qwen3.bmp") -PassThru
if (-not $Gui.WaitForExit(30000)) { Stop-Process -Id $Gui.Id -Force; throw 'GUI screenshot timed out' }
if ($Gui.ExitCode -ne 0 -or -not (Test-Path "$Verification/gui-qwen3.bmp")) { throw 'GUI screenshot failed' }
Checked $Python @('scripts/prepare_test_video.py','--ffmpeg',"$Assets/bin/ffmpeg.exe",'--output',"$Verification/fixture/sample.mkv")
Checked $Python @('scripts/verify_native_ui.py','--layout',$Layout,'--model',"$Models/Qwen3-ASR-0.6B",'--sample',"$Verification/fixture/sample.mkv",'--recognizer','qwen3','--repeat','2','--output',"$Verification/native-ui")
if (-not $SkipPackages) {
    Checked $Python @('scripts/package_native_components.py',$Layout,'--backend',$Backend,'--recognizer','qwen3','--output-dir',"$OutputDirectory/packages")
}
Write-Host 'Qwen3 Windows components built; public CPU GUI acceptance completed. Private audio and GPU acceptance are separate.'
