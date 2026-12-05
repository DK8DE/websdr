#Requires -Version 5.1
<#
.SYNOPSIS
  Baut das selbstständige Windows-Paket (PyInstaller onedir).
#>
$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Gui = Join-Path $Repo "tools\transcript_gui"
$Bin = Join-Path $Repo "tools\bin"
$Models = Join-Path $Repo "tools\models"
$DistRoot = Join-Path $Repo "dist"
$OutName = "Aufzeichnen-Transcript"

Set-Location $Repo
Write-Host "== Repo: $Repo"

python -m pip install -q -U pip
python -m pip install -q -r (Join-Path $Gui "requirements.txt")
python -m pip install -q "pyinstaller>=6.3"

# fehlende ggml-Modelle nachladen
New-Item -ItemType Directory -Force -Path $Models | Out-Null
$GgmlBase = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
foreach ($m in @("tiny", "base", "small")) {
  $dest = Join-Path $Models "ggml-$m.bin"
  if (-not (Test-Path $dest)) {
    Write-Host "Download ggml-$m.bin ..."
    try {
      Invoke-WebRequest -Uri "$GgmlBase/ggml-$m.bin" -OutFile $dest -UseBasicParsing
    } catch {
      Write-Warning "Modell ggml-$m.bin fehlte und Download scheiterte: $_"
    }
  }
}

if (-not (Test-Path (Join-Path $Bin "ffmpeg.exe")) -or -not (Test-Path (Join-Path $Bin "whisper-cli.exe"))) {
  Write-Host "Runtime-Binaries fehlen – ci_fetch_bins.ps1 ..."
  & (Join-Path $Gui "ci_fetch_bins.ps1")
}
if (-not (Test-Path (Join-Path $Bin "ffmpeg.exe"))) {
  throw "tools/bin/ffmpeg.exe fehlt"
}
if (-not (Test-Path (Join-Path $Bin "whisper-cli.exe"))) {
  throw "tools/bin/whisper-cli.exe fehlt"
}

# faster-whisper Modelle vorwärmen (Offline-Start)
Write-Host "Prefetch faster-whisper models (tiny/base/small) ..."
$env:HF_HOME = Join-Path $Gui "hf_cache"
$env:HUGGINGFACE_HUB_CACHE = Join-Path $env:HF_HOME "hub"
New-Item -ItemType Directory -Force -Path $env:HF_HOME | Out-Null
python -c @"
from pathlib import Path
import os
os.environ['HF_HOME'] = r'$($env:HF_HOME)'
os.environ['HUGGINGFACE_HUB_CACHE'] = r'$($env:HUGGINGFACE_HUB_CACHE)'
from faster_whisper import WhisperModel
for m in ('tiny','base','small'):
    print('load', m)
    WhisperModel(m, device='cpu', compute_type='int8')
print('ok')
"@

Write-Host "PyInstaller ..."
$Work = Join-Path $Gui "build_pyi"
New-Item -ItemType Directory -Force -Path $Work | Out-Null
python -m PyInstaller `
  --noconfirm `
  --clean `
  --distpath $DistRoot `
  --workpath $Work `
  (Join-Path $Gui "Aufzeichnen-Transcript.spec")

$Out = Join-Path $DistRoot $OutName
if (-not (Test-Path (Join-Path $Out "$OutName.exe"))) {
  throw "Build fehlgeschlagen – EXE nicht gefunden unter $Out"
}

# Modelle + HF-Cache neben EXE (schreibbar / updatebar)
Copy-Item -Recurse -Force $Models (Join-Path $Out "models")
$HfSrc = Join-Path $Gui "hf_cache"
if (Test-Path $HfSrc) {
  Copy-Item -Recurse -Force $HfSrc (Join-Path $Out "hf_cache")
}
Copy-Item -Force (Join-Path $Gui "dist_readme.md") (Join-Path $Out "README.md")

# Zip für GitHub Release
$Zip = Join-Path $DistRoot "$OutName-windows-x64.zip"
if (Test-Path $Zip) { Remove-Item -Force $Zip }
Compress-Archive -Path (Join-Path $Out "*") -DestinationPath $Zip -CompressionLevel Optimal
Write-Host "Fertig: $Out"
Write-Host "Zip: $Zip"
Write-Host "Start: $($Out)\$OutName.exe"
