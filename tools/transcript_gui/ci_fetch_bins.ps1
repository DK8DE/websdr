#Requires -Version 5.1
<#
.SYNOPSIS
  Lädt/baut ffmpeg + whisper-cli nach tools/bin (für CI / frische Checkouts).
#>
$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Bin = Join-Path $Repo "tools\bin"
New-Item -ItemType Directory -Force -Path $Bin | Out-Null

function Get-Ffmpeg {
  $ff = Join-Path $Bin "ffmpeg.exe"
  if (Test-Path $ff) { Write-Host "ffmpeg.exe vorhanden"; return }
  $tmp = Join-Path $env:TEMP ("ffmpeg_fetch_" + [guid]::NewGuid().ToString("n"))
  New-Item -ItemType Directory -Force -Path $tmp | Out-Null
  try {
    $url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    $zip = Join-Path $tmp "ffmpeg.zip"
    Write-Host "Download ffmpeg ..."
    Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    $src = Get-ChildItem -Path $tmp -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
    $probe = Get-ChildItem -Path $tmp -Recurse -Filter "ffprobe.exe" | Select-Object -First 1
    if (-not $src) { throw "ffmpeg.exe nicht im Archiv" }
    Copy-Item -Force $src.FullName (Join-Path $Bin "ffmpeg.exe")
    if ($probe) { Copy-Item -Force $probe.FullName (Join-Path $Bin "ffprobe.exe") }
  } finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
  }
}

function Get-WhisperCli {
  $cli = Join-Path $Bin "whisper-cli.exe"
  if (Test-Path $cli) { Write-Host "whisper-cli.exe vorhanden"; return }
  $tmp = Join-Path $env:TEMP ("whisper_build_" + [guid]::NewGuid().ToString("n"))
  New-Item -ItemType Directory -Force -Path $tmp | Out-Null
  try {
    Write-Host "Clone whisper.cpp ..."
    git clone --depth 1 https://github.com/ggml-org/whisper.cpp.git (Join-Path $tmp "src")
    $src = Join-Path $tmp "src"
    Write-Host "cmake whisper.cpp ..."
    $bdir = Join-Path $tmp "build"
    cmake -S $src -B $bdir -DGGML_NATIVE=OFF -DCMAKE_BUILD_TYPE=Release
    cmake --build $bdir --config Release -j 4
    $built = Get-ChildItem -Path $bdir -Recurse -Filter "whisper-cli.exe" |
      Sort-Object FullName | Select-Object -Last 1
    if (-not $built) { throw "whisper-cli.exe Build fehlgeschlagen" }
    Copy-Item -Force $built.FullName $cli
    $dir = $built.DirectoryName
    Get-ChildItem $dir -Filter "*.dll" | ForEach-Object {
      Copy-Item -Force $_.FullName (Join-Path $Bin $_.Name)
    }
  } finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
  }
}

Get-Ffmpeg
Get-WhisperCli
Write-Host "OK tools/bin:" (Get-ChildItem $Bin -Name | Select-Object -First 20)
