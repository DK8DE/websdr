# Aufzeichnen – PC-Transkript CLI (Linux)

Konsolenversion ohne GUI: Setup-TUI, Abarbeiten, Status.

Es gibt drei Release-Pakete:

| Paket | Architektur | Typische Geräte |
|---|---|---|
| `…-linux-x64` | Intel/AMD (x86_64) | Desktop/Server-PC |
| `…-linux-arm64` | ARM64 (aarch64) | Raspberry Pi 4/5 mit **64-bit** OS |
| `…-linux-armv7` | ARM 32-bit (armv7l / armhf) | Raspberry Pi mit **32-bit** OS |

Falsches Paket → Hinweis vom Startskript bzw. `Exec format error`. Prüfen: `uname -m` (`x86_64` / `aarch64` / `armv7l`).

Enthalten: **ffmpeg**, **Paramiko**, **Textual**. x64/arm64: frozen Binary + **faster-whisper**.  
**armv7:** portables Paket (Python-Quellen + armhf-ffmpeg); beim ersten Start entsteht ein `.venv`. Spracherkennung: einmalig `./build-whisper.sh` (Engine whisper.cpp).

## Befehle

```bash
./Aufzeichnen-Transcript-cli.sh setup    # Einstellungen (Pis, Engine)
./Aufzeichnen-Transcript-cli.sh run      # Warteschlange abarbeiten
./Aufzeichnen-Transcript-cli.sh status   # Offene Jobs
```

Ohne `sudo` starten. Ohne Config meldet `run`/`status`, dass zuerst `setup` nötig ist.

Config-Datei (gemeinsam mit der GUI): `~/.config/Aufzeichnen/transcript_gui.json`

Stop während `run`: **Ctrl+C**

## Modelle

- **x64 / arm64:** faster-whisper lädt Modelle beim ersten Lauf nach `hf_cache/`.
- **armv7:** ggml-Modelle liegen unter `models/`; Engine standardmäßig whisper.cpp.
