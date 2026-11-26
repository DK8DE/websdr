#!/usr/bin/env python3
"""Kurzer CPU-/Config-Probe für Performance-Tuning."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

CFG = Path.home() / "aufzeichnen" / "config.json"


def sh(cmd: str) -> str:
    return subprocess.check_output(cmd, shell=True, text=True, errors="replace")


def main() -> None:
    print("uptime:", sh("uptime").strip())
    print("nproc:", sh("nproc").strip())
    print("--- top ---")
    print(sh("ps -eo pcpu,pmem,nice,pid,cmd --sort=-pcpu | head -12"))
    for name in ("multi_rx.py", "ftp_upload.py", "app.py"):
        try:
            out = sh(f"ps -eo pid,cmd | awk '/{name}/ && !/awk/ {{print $1; exit}}'").strip()
        except Exception:
            out = ""
        if not out:
            print(f"PROC {name}: not running")
            continue
        pid = out.split()[0]
        print(f"--- threads {name} pid={pid} ---")
        print(sh(f"ps -L -o pcpu,comm,tid -p {pid} --sort=-pcpu | head -15"))
    raw = json.loads(CFG.read_text(encoding="utf-8"))
    print("--- config ---")
    print("audio:", json.dumps(raw.get("audio", {}), ensure_ascii=False))
    print("sdr:", json.dumps(raw.get("sdr", {}), ensure_ascii=False))
    print("relays:", len(raw.get("relays") or []))
    for r in raw.get("relays") or []:
        print(
            " ",
            r.get("id"),
            "enabled=",
            r.get("enabled", True),
            "freq=",
            r.get("frequency_hz"),
        )
    print("live:", json.dumps(raw.get("live", {}), ensure_ascii=False)[:300])
    print("ftp:", {k: (raw.get("ftp") or {}).get(k) for k in ("enabled", "interval_s", "remote_days")})
    print("retention:", raw.get("retention"))
    # lame / ffmpeg presence
    for bin_name in ("lame", "ffmpeg", "nice"):
        try:
            p = sh(f"command -v {bin_name}").strip()
            print(f"bin {bin_name}: {p}")
        except Exception:
            print(f"bin {bin_name}: MISSING")
    # short CPU sample
    print("--- /proc/stat sample ---")
    def cpu():
        with open("/proc/stat") as f:
            parts = f.readline().split()
        vals = list(map(int, parts[1:8]))
        idle = vals[3] + vals[4]
        total = sum(vals)
        return idle, total
    i1, t1 = cpu()
    time.sleep(1.0)
    i2, t2 = cpu()
    usage = 100.0 * (1.0 - (i2 - i1) / max(1, (t2 - t1)))
    print(f"cpu_usage_1s={usage:.1f}%")

    import sys
    sys.path.insert(0, str(Path.home() / "aufzeichnen" / "bin"))
    from config_loader import load_config

    c = load_config()
    print("--- resolved ---")
    print("sample_rate_hz", c.sample_rate_hz)
    print("audio_rate_hz", c.audio_rate_hz)
    print("center", c.center_freq_hz())
    print("channels", [(ch.id, ch.frequency_hz, ch.record) for ch in c.channels])
    print("upload", c.raw.get("upload"))
    print("storage", c.raw.get("storage"))
    # time one upload run_once section cost markers via sha/index
    idx = Path.home() / "aufzeichnen" / "data"
    t0 = time.perf_counter()
    n = 0
    for p in idx.rglob("*"):
        if p.is_file():
            n += 1
    print(f"index_files={n} scan={time.perf_counter()-t0:.3f}s")
    # FFT channelizer microbench
    from iq_channel import FftChannelizer, bytes_to_iq

    fs = float(c.sample_rate_hz)
    ar = float(c.audio_rate_hz)
    decim = max(1, int(round(fs / ar)))
    offs = [ch.frequency_hz - c.center_freq_hz() for ch in c.channels]
    chz = FftChannelizer(fs, decim, offs)
    block = int(fs * 0.1)
    raw = os.urandom(block * 2)
    # warmup
    for _ in range(3):
        chz.process(bytes_to_iq(raw))
    t0 = time.perf_counter()
    loops = 20
    for _ in range(loops):
        iq = bytes_to_iq(raw)
        chz.process(iq)
    dt = time.perf_counter() - t0
    realtime = loops * 0.1
    print(f"channelizer+convert {loops}x0.1s: wall={dt:.3f}s ({dt/realtime*100:.0f}% realtime)")


if __name__ == "__main__":
    main()
