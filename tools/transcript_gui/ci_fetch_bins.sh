#!/usr/bin/env bash
# Lädt/baut ffmpeg (+ optional whisper-cli) nach tools/bin/linux (CI / frische Checkouts).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BIN="$ROOT/tools/bin/linux"
mkdir -p "$BIN"

# Slim-CI braucht nur ffmpeg; whisper.cpp wird zur Laufzeit nachgezogen.
# Ausnahme armv7: faster-whisper fehlt → whisper-cli muss mitgebaut werden.
SKIP_WHISPER=0
if [[ "${TRANSCRIPT_GUI_SLIM:-}" == "1" || "${SKIP_WHISPER:-}" == "1" ]]; then
  SKIP_WHISPER=1
fi

ARCH="$(uname -m 2>/dev/null || echo x86_64)"
case "$ARCH" in
  aarch64|arm64) FF_ARCH="arm64" ;;
  armv7l|armv6l|armhf) FF_ARCH="armv7" ;;
  *) FF_ARCH="x64" ;;
esac

if [[ "$FF_ARCH" == "armv7" && "${FORCE_WHISPER_BUILD:-}" == "1" ]]; then
  SKIP_WHISPER=0
fi

_is_xz() {
  # xz-Magic: FD 37 7A 58 5A 00
  local f="$1"
  [[ -f "$f" ]] || return 1
  local magic
  magic="$(od -An -tx1 -N6 "$f" 2>/dev/null | tr -d ' \n' || true)"
  [[ "$magic" == "fd377a585a00" ]]
}

_download() {
  local url="$1" dest="$2"
  echo "  GET $url"
  curl -fL --retry 3 --retry-delay 2 -o "$dest" "$url"
}

_ffmpeg_wrong_arch() {
  local info="$1"
  case "$FF_ARCH" in
    arm64)
      echo "$info" | grep -qiE 'x86-64|Intel 80386|ARM, EABI5|armv7'
      ;;
    armv7)
      echo "$info" | grep -qiE 'x86-64|Intel 80386|aarch64'
      ;;
    *)
      echo "$info" | grep -qiE 'aarch64|ARM, EABI5|armv7|ARM'
      ;;
  esac
}

fetch_ffmpeg() {
  if [[ -x "$BIN/ffmpeg" ]]; then
    if command -v file >/dev/null 2>&1; then
      local info
      info="$(file -b "$BIN/ffmpeg" 2>/dev/null || true)"
      if _ffmpeg_wrong_arch "$info"; then
        echo "ffmpeg falsch für $FF_ARCH – neu laden"
        rm -f "$BIN/ffmpeg" "$BIN/ffprobe"
      else
        echo "ffmpeg vorhanden ($FF_ARCH)"
        return
      fi
    else
      echo "ffmpeg vorhanden"
      return
    fi
  fi
  local tmp archive
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN
  archive="$tmp/ffmpeg.tar.xz"

  local urls=()
  if [[ "$FF_ARCH" == "arm64" ]]; then
    urls=(
      "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-linuxarm64-gpl-8.1.tar.xz"
      "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linuxarm64-gpl.tar.xz"
      "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz"
    )
  elif [[ "$FF_ARCH" == "armv7" ]]; then
    urls=(
      "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-armhf-static.tar.xz"
    )
  else
    urls=(
      "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-linux64-gpl-8.1.tar.xz"
      "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz"
      "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"
    )
  fi

  local ok=0
  local url
  for url in "${urls[@]}"; do
    echo "Download ffmpeg static ($FF_ARCH) ..."
    if ! _download "$url" "$archive"; then
      echo "  Download fehlgeschlagen, nächste Quelle …"
      rm -f "$archive"
      continue
    fi
    if ! _is_xz "$archive"; then
      echo "  Kein xz-Archiv (evtl. HTML/Fehlerseite), nächste Quelle …"
      head -c 120 "$archive" | tr -cd '[:print:]\n' || true
      echo
      rm -f "$archive"
      continue
    fi
    ok=1
    break
  done
  [[ "$ok" -eq 1 ]] || { echo "ffmpeg-Download fehlgeschlagen (alle Quellen)"; exit 1; }

  tar -xJf "$archive" -C "$tmp"
  local ff fp
  ff="$(find "$tmp" -type f -name ffmpeg | head -n1)"
  fp="$(find "$tmp" -type f -name ffprobe | head -n1)"
  [[ -n "$ff" ]] || { echo "ffmpeg nicht im Archiv"; exit 1; }
  cp -f "$ff" "$BIN/ffmpeg"
  chmod +x "$BIN/ffmpeg"
  if [[ -n "$fp" ]]; then
    cp -f "$fp" "$BIN/ffprobe"
    chmod +x "$BIN/ffprobe"
  fi
  echo "ffmpeg OK → $BIN/ffmpeg ($FF_ARCH)"
}

build_whisper() {
  if [[ "$SKIP_WHISPER" -eq 1 ]]; then
    echo "whisper-cli übersprungen (Slim)"
    return
  fi
  if [[ -x "$BIN/whisper-cli" ]]; then
    echo "whisper-cli vorhanden"
    return
  fi
  local tmp
  tmp="$(mktemp -d)"
  echo "Clone/build whisper.cpp ..."
  git clone --depth 1 https://github.com/ggml-org/whisper.cpp.git "$tmp/src"
  cmake -S "$tmp/src" -B "$tmp/build" -DGGML_NATIVE=OFF -DCMAKE_BUILD_TYPE=Release
  cmake --build "$tmp/build" -j"$(nproc 2>/dev/null || echo 2)"
  local cli
  cli="$(find "$tmp/build" -type f -name whisper-cli | head -n1)"
  [[ -n "$cli" ]] || { echo "whisper-cli Build fehlgeschlagen"; exit 1; }
  cp -f "$cli" "$BIN/whisper-cli"
  chmod +x "$BIN/whisper-cli"
  find "$tmp/build" -type f \( -name 'libwhisper*.so*' -o -name 'libggml*.so*' \) \
    -exec cp -a {} "$BIN/" \;
  rm -rf "$tmp"
}

echo "== ci_fetch_bins arch=$ARCH ($FF_ARCH) skip_whisper=$SKIP_WHISPER"
fetch_ffmpeg
build_whisper
echo "OK tools/bin/linux:"
ls -la "$BIN" | head -n 30
