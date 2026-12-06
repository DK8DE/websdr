# Archiv-Transkription (Windows / Linux → Pi)

Sidecars (`*.transcript.json`) lokal erzeugen und über den Pi in die
Datenbank übernehmen – **ohne** Whisper auf dem Raspberry Pi.

## Voraussetzungen (Entwicklung)

Unter `tools/`:

| Pfad | Inhalt |
|------|--------|
| `tools/bin/ffmpeg.exe` (Windows) bzw. `tools/bin/linux/ffmpeg` | Audio → PCM |
| `tools/bin/whisper-cli` (+ DLLs/SOs) | whisper.cpp |
| `tools/models/ggml-{tiny,base,small}.bin` | whisper.cpp-Modelle |

## PC-GUI (PySide6)

Offene Jobs vom Pi (älteste zuerst) abarbeiten. Audio per **SFTP**, Queue/Claim/Complete per **SSH** (`transcript_remote_cli.py`). SSH/SFTP steckt in **Paramiko** (kein PuTTY/WinSCP nötig).

### Entwicklung starten

```powershell
cd d:\Aufzeichnen
python -m pip install -r tools\transcript_gui\requirements.txt
python -m tools.transcript_gui.main
```

Einstellungen (`%APPDATA%\Aufzeichnen\transcript_gui.json` bzw. `~/.config/Aufzeichnen/`):

- **IP**, **Pi-Benutzer**, **Passwort** → *Verbinden & Speicher ermitteln*
- Speicher: **NAS bevorzugt**, sonst USB/HDD
- Engine/Modell: faster-whisper (Default) oder whisper.cpp; **small**/base/tiny
- **Oberfläche:** System / Deutsch / English (getrennt von Whisper-Sprache)
- Auto-Refresh (Standard 10 s) und Auto-Abarbeiten ab Schwellwert

CUDA: pip-Pakete `nvidia-cublas-cu12` / `nvidia-cuda-runtime-cu12` (siehe `requirements.txt`); ohne GPU → CPU int8.

### Fertigpaket (ohne Python-Install)

**GitHub Release (automatisch):** Bei jedem Tag `v*` baut CI parallel

- Pi-Paket `websdr-….tar.gz`
- Windows-GUI `Aufzeichnen-Transcript-<ver>-windows-x64.tar.gz` (Slim, unter 2 GiB)
- Linux-GUI `Aufzeichnen-Transcript-<ver>-linux-x64.tar.gz` (Slim, unter 2 GiB)

Slim-Builds sind bewusst minimal: nur ffmpeg + faster-whisper + GUI (kein CUDA, kein whisper.cpp, kein vorab geladener Modellcache, kein PyAV – Audio über ffmpeg). Das spart Download-Volumen und bleibt unter dem GitHub-Limit von 2 GiB. Modelle lädt faster-whisper beim ersten Lauf. Engine whisper.cpp zieht `whisper-cli` und ggml-Modelle bei Bedarf automatisch nach.

Workflow: [`.github/workflows/release.yml`](../.github/workflows/release.yml) (auch manuell per *workflow_dispatch*, dann nur Artefakte ohne Release, sofern kein Tag).

**Lokal Windows:**

```powershell
powershell -ExecutionPolicy Bypass -File tools\transcript_gui\build_windows.ps1
```

Ergebnis: `dist/Aufzeichnen-Transcript/` + Zip; fehlende ffmpeg/whisper-cli werden bei Bedarf geholt/gebaut (`ci_fetch_bins.ps1`).

**Lokal Linux:**

```bash
chmod +x tools/transcript_gui/build_linux.sh
./tools/transcript_gui/build_linux.sh
```

Start: `dist/Aufzeichnen-Transcript/Aufzeichnen-Transcript.sh`

NVIDIA-**Treiber** (für GPU) ist nicht im Paket und muss auf dem Ziel-PC ggf. separat installiert sein. CPU-Betrieb braucht keinen Treiber.

**GPU unter Linux:** wie unter Windows – Slim-Release enthält keine CUDA-Libs (~1 GB). Bei NVIDIA-GPU + Treiber verknüpft/lädt die App cuBLAS beim ersten Lauf (lokales `pip`-`nvidia-*` oder Download). Alternativ Full-Build (`TRANSCRIPT_GUI_SLIM=0`) mit `requirements.txt`, oder manuell: `pip install nvidia-cublas-cu12 nvidia-cuda-runtime-cu12 nvidia-cuda-nvrtc-cu12` und Ordner `nvidia/` neben dem Binary bzw. in `LD_LIBRARY_PATH`. Anzeige dann `cuda / float16`.

## Lauf auf dem Share (CLI ohne GUI)

```powershell
$env:PYTHONPATH = "d:\Aufzeichnen\pi"
$env:PATH = "d:\Aufzeichnen\tools\bin;" + $env:PATH
python d:\Aufzeichnen\pi\transcribe_archive.py `
  --root "\\backup\Projekte\RL-Aufzeichnungen\rec"
```

Nützliche Optionen: `--relay`, `--limit`, `--dry-run`, `--force`, `--model tiny|base|small|medium`.  
Log: `tools/logs/transcribe_archive.log`.

## Später: Pi / USB / Suche

1. Sidecars neben den MP3s (GUI schreibt sie über den Pi) bzw. CLI aufs Share spiegeln.
2. Transkript-Dienst / Backfill auf dem Pi, falls nur Sidecars ohne Complete-API vorliegen.
3. Online-Suche: `transcript.publish: true` → Search-SQLite per FTP.

## Abgrenzung

- CLI `transcribe_archive.py` schreibt nur Sidecars aufs Share (keine DB).
- Die **PC-GUI** meldet Ergebnisse per SSH-CLI (`transcript_remote_cli.py`) in die DB und kann fehlende Sidecars auf dem Speicherziel nachziehen.
- Player-Laufschrift: Sidecar + Index / Search-SQLite.
