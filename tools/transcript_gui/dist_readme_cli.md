# Transcript CLI (Linux)

Console version without GUI: setup TUI, run queue, status.

Three release packages:

| Package | Architecture | Typical devices |
|---|---|---|
| `…-linux-x64` | Intel/AMD (x86_64) | Desktop/server PC |
| `…-linux-arm64` | ARM64 (aarch64) | Raspberry Pi with **64-bit** OS (`getconf LONG_BIT` = 64) |
| `…-linux-armv7` | ARM 32-bit (armhf) | Raspberry Pi with **32-bit** OS (even if `uname -m` = `aarch64`) |

Important: some Pis report `uname -m` = `aarch64` but run 32-bit userspace (`dpkg --print-architecture` = `armhf`) → use **armv7**, not arm64.  
Wrong package → clear hint from the start script.

Includes: **ffmpeg**, **Paramiko**, **Textual**. x64/arm64: frozen binary + **faster-whisper**.  
**armv7:** portable package (Python sources + armhf-ffmpeg); first start creates `.venv`. Speech: once `./build-whisper.sh` (engine whisper.cpp).

## Commands

```bash
./Transcript-cli.sh setup    # settings (Pis, engine)
./Transcript-cli.sh run      # process queue
./Transcript-cli.sh status   # open jobs
```

Run without `sudo`. Without config, `run`/`status` ask for `setup` first.

Config (shared with GUI): `~/.config/Transcript/transcript_gui.json`

Stop during `run`: **Ctrl+C**

On start the CLI checks GitHub for a newer release and prints a one-line notice with a link (no auto-download).

## Models

- **x64 / arm64:** faster-whisper loads models on first run into `hf_cache/`.
- **armv7:** ggml models under `models/`; default engine whisper.cpp.
