#!/usr/bin/env bash
# Lädt/baut ffmpeg + whisper-cli nach tools/bin/linux (CI / frische Checkouts).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BIN="$ROOT/tools/bin/linux"
mkdir -p "$BIN"

fetch_ffmpeg() {
  if [[ -x "$BIN/ffmpeg" ]]; then
    echo "ffmpeg vorhanden"
    return
  fi
  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  echo "Download ffmpeg static ..."
  curl -fsSL -o "$tmp/ffmpeg.tar.xz" \
    "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"
  tar -xJf "$tmp/ffmpeg.tar.xz" -C "$tmp"
  local ff
  ff="$(find "$tmp" -type f -name ffmpeg | head -n1)"
  local fp
  fp="$(find "$tmp" -type f -name ffprobe | head -n1)"
  [[ -n "$ff" ]] || { echo "ffmpeg nicht im Archiv"; exit 1; }
  cp -f "$ff" "$BIN/ffmpeg"
  chmod +x "$BIN/ffmpeg"
  if [[ -n "$fp" ]]; then
    cp -f "$fp" "$BIN/ffprobe"
    chmod +x "$BIN/ffprobe"
  fi
}

build_whisper() {
  if [[ -x "$BIN/whisper-cli" ]]; then
    echo "whisper-cli vorhanden"
    return
  fi
  local tmp
  tmp="$(mktemp -d)"
  echo "Clone/build whisper.cpp ..."
  git clone --depth 1 https://github.com/ggml-org/whisper.cpp.git "$tmp/src"
  cmake -S "$tmp/src" -B "$tmp/build" -DGGML_NATIVE=OFF -DCMAKE_BUILD_TYPE=Release
  cmake --build "$tmp/build" -j"$(nproc)"
  local cli
  cli="$(find "$tmp/build" -type f -name whisper-cli | head -n1)"
  [[ -n "$cli" ]] || { echo "whisper-cli Build fehlgeschlagen"; exit 1; }
  cp -f "$cli" "$BIN/whisper-cli"
  chmod +x "$BIN/whisper-cli"
  # Shared libs neben CLI
  find "$tmp/build" -type f \( -name 'libwhisper*.so*' -o -name 'libggml*.so*' \) \
    -exec cp -a {} "$BIN/" \;
  rm -rf "$tmp"
}

fetch_ffmpeg
build_whisper
echo "OK tools/bin/linux:"
ls -la "$BIN" | head -n 30
