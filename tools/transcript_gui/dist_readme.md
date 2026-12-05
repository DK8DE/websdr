# Aufzeichnen – PC-Transkript

Selbstständiges Paket: ffmpeg, whisper-cli, Modelle, SSH/SFTP (Paramiko) und
CUDA-Runtime-DLLs sind enthalten. **Kein** Python-, ffmpeg- oder PuTTY-Install nötig.

## Start

- **Windows:** `Aufzeichnen-Transcript.exe`
- **Linux:** `./Aufzeichnen-Transcript.sh` (oder die Binärdatei im Ordner)

## Einrichtung

1. Einstellungen → IP des Raspberry Pi, Benutzer, Passwort
2. „Verbinden & Speicher ermitteln“ (NAS bevorzugt)
3. Engine/Modell wählen, ggf. Auto-Abarbeiten

Oberflächensprache: System / Deutsch / English (getrennt von Whisper-Sprache).

## GPU

Wenn ein NVIDIA-Treiber installiert ist, nutzt faster-whisper CUDA (float16).
Ohne Treiber oder ohne passende GPU läuft die Erkennung auf CPU (int8).
Der Grafiktreiber selbst ist **nicht** im Paket.

## Hinweise

- Einstellungen: `%APPDATA%\Aufzeichnen\transcript_gui.json` (Windows) bzw. `~/.config/Aufzeichnen/`
- HuggingFace-Cache (faster-whisper): Ordner `hf_cache/` neben der EXE
- Modelle (ggml / Whisper): Ordner `models/` neben der EXE
