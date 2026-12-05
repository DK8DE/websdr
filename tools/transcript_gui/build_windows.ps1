#Requires -Version 5.1
<#
.SYNOPSIS
  Baut das Windows-Paket (PyInstaller onedir), möglichst klein für Downloads.

  Slim (CI / TRANSCRIPT_GUI_SLIM=1 / GITHUB_ACTIONS):
    - requirements-slim (kein CUDA, PySide6-Essentials)
    - nur ffmpeg.exe (kein ffprobe, kein whisper-cli/Modelle)
    - kein HF-Cache; faster-whisper lädt Modell beim ersten Lauf
#>
$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Gui = Join-Path $Repo "tools\transcript_gui"
$Bin = Join-Path $Repo "tools\bin"
$Models = Join-Path $Repo "tools\models"
$Staging = Join-Path $Gui "_staging_bin"
$DistRoot = Join-Path $Repo "dist"
$OutName = "Aufzeichnen-Transcript"
$Slim = ($env:TRANSCRIPT_GUI_SLIM -eq "1") -or ($env:GITHUB_ACTIONS -eq "true")
if ($Slim) { $env:TRANSCRIPT_GUI_SLIM = "1" }

Set-Location $Repo
Write-Host "== Repo: $Repo  slim=$Slim"

python -m pip install -q -U pip
if ($Slim) {
  python -m pip install -q -r (Join-Path $Gui "requirements-slim.txt")
} else {
  python -m pip install -q -r (Join-Path $Gui "requirements.txt")
}
python -m pip install -q "pyinstaller>=6.3"

if (-not (Test-Path (Join-Path $Bin "ffmpeg.exe"))) {
  Write-Host "Runtime-Binaries fehlen – ci_fetch_bins.ps1 ..."
  & (Join-Path $Gui "ci_fetch_bins.ps1")
}
if (-not (Test-Path (Join-Path $Bin "ffmpeg.exe"))) {
  throw "tools/bin/ffmpeg.exe fehlt"
}

# Minimales Staging-bin für PyInstaller
if (Test-Path $Staging) { Remove-Item -Recurse -Force $Staging }
New-Item -ItemType Directory -Force -Path $Staging | Out-Null
Copy-Item -Force (Join-Path $Bin "ffmpeg.exe") (Join-Path $Staging "ffmpeg.exe")
if (-not $Slim) {
  if (Test-Path (Join-Path $Bin "ffprobe.exe")) {
    Copy-Item -Force (Join-Path $Bin "ffprobe.exe") (Join-Path $Staging "ffprobe.exe")
  }
  if (Test-Path (Join-Path $Bin "whisper-cli.exe")) {
    Copy-Item -Force (Join-Path $Bin "whisper-cli.exe") (Join-Path $Staging "whisper-cli.exe")
    Get-ChildItem $Bin -Filter "*.dll" | ForEach-Object {
      Copy-Item -Force $_.FullName (Join-Path $Staging $_.Name)
    }
  }
  New-Item -ItemType Directory -Force -Path $Models | Out-Null
  $GgmlBase = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
  foreach ($m in @("tiny", "base", "small")) {
    $dest = Join-Path $Models "ggml-$m.bin"
    if (-not (Test-Path $dest)) {
      Write-Host "Download ggml-$m.bin ..."
      try { Invoke-WebRequest -Uri "$GgmlBase/ggml-$m.bin" -OutFile $dest -UseBasicParsing } catch { Write-Warning $_ }
    }
  }
  Write-Host "Prefetch faster-whisper models ..."
  $env:HF_HOME = Join-Path $Gui "hf_cache"
  $env:HUGGINGFACE_HUB_CACHE = Join-Path $env:HF_HOME "hub"
  New-Item -ItemType Directory -Force -Path $env:HF_HOME | Out-Null
  python -c @"
import os
os.environ['HF_HOME'] = r'$($env:HF_HOME)'
os.environ['HUGGINGFACE_HUB_CACHE'] = r'$($env:HUGGINGFACE_HUB_CACHE)'
from faster_whisper import WhisperModel
for m in ('tiny','base','small'):
    print('load', m); WhisperModel(m, device='cpu', compute_type='int8')
print('ok')
"@
}

Write-Host "PyInstaller ..."
$Work = Join-Path $Gui "build_pyi"
New-Item -ItemType Directory -Force -Path $Work | Out-Null
python -m PyInstaller --noconfirm --clean --distpath $DistRoot --workpath $Work `
  (Join-Path $Gui "Aufzeichnen-Transcript.spec")

$Out = Join-Path $DistRoot $OutName
if (-not (Test-Path (Join-Path $Out "$OutName.exe"))) {
  throw "Build fehlgeschlagen – EXE nicht gefunden unter $Out"
}

if (-not $Slim) {
  $OutModels = Join-Path $Out "models"
  New-Item -ItemType Directory -Force -Path $OutModels | Out-Null
  foreach ($m in @("tiny", "base", "small")) {
    $src = Join-Path $Models "ggml-$m.bin"
    if (Test-Path $src) { Copy-Item -Force $src (Join-Path $OutModels "ggml-$m.bin") }
  }
  $HfSrc = Join-Path $Gui "hf_cache"
  if (Test-Path $HfSrc) { Copy-Item -Recurse -Force $HfSrc (Join-Path $Out "hf_cache") }
}

Copy-Item -Force (Join-Path $Gui "dist_readme.md") (Join-Path $Out "README.md")

# Nachputzen
if ($Slim) {
  python (Join-Path $Gui "prune_bundle.py") $Out
} else {
  python (Join-Path $Gui "prune_bundle.py") $Out --keep-whisper
}

$bytes = (Get-ChildItem $Out -Recurse -File | Measure-Object -Property Length -Sum).Sum
Write-Host "Paketgröße (unpacked): $([math]::Round($bytes/1MB)) MB"

$Tar = Join-Path $DistRoot "$OutName-windows-x64.tar.gz"
if (Test-Path $Tar) { Remove-Item -Force $Tar }
Push-Location $DistRoot
try { tar -czf "$OutName-windows-x64.tar.gz" $OutName } finally { Pop-Location }

$finalBytes = (Get-Item $Tar).Length
Write-Host "Fertig: $Out"
Write-Host "Tar: $Tar ($([math]::Round($finalBytes/1MB)) MB)"
if ($finalBytes -ge 2147483648) {
  throw "Artefakt >= 2 GiB – GitHub-Upload würde scheitern."
}
Remove-Item -Recurse -Force $Staging -ErrorAction SilentlyContinue
Write-Host "Start: $($Out)\$OutName.exe"
