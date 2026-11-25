#!/usr/bin/env python3
"""CPU-Test der Kanal-DSP: Anteile je Stufe und Parallelisierung über Threads."""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

sys.path.insert(0, ".")
from iq_channel import IqDecimator, bytes_to_iq  # noqa: E402

FS = int(sys.argv[1]) if len(sys.argv) > 1 else 1_024_000
N_CH = int(sys.argv[2]) if len(sys.argv) > 2 else 3
AUDIO = 16000
DECIM = FS // AUDIO
BLOCK = int(FS * 0.1) // DECIM * DECIM
SECONDS = 4.0


def stage_times() -> None:
    raw = np.random.randint(0, 255, BLOCK * 2, dtype=np.uint8).tobytes()
    lo = np.exp(-2j * np.pi * 300_000 / FS * np.arange(BLOCK)).astype(np.complex64)
    dec = IqDecimator(FS, DECIM, 6250.0)
    blocks = int(SECONDS / 0.1)
    t = {"convert": 0.0, "mix": 0.0, "fir": 0.0, "demod": 0.0}
    for _ in range(blocks):
        a = time.perf_counter()
        iq = bytes_to_iq(raw)
        b = time.perf_counter()
        mixed = iq * lo
        c = time.perf_counter()
        bb = dec.process(mixed)
        d = time.perf_counter()
        np.angle(bb[1:] * np.conj(bb[:-1]))
        e = time.perf_counter()
        t["convert"] += b - a
        t["mix"] += c - b
        t["fir"] += d - c
        t["demod"] += e - d
    for k, v in t.items():
        print(f"  {k:8s} {v/SECONDS*100:5.1f} % eines Kerns")


def threaded() -> None:
    raw = np.random.randint(0, 255, BLOCK * 2, dtype=np.uint8).tobytes()
    los = [
        np.exp(-2j * np.pi * off / FS * np.arange(BLOCK)).astype(np.complex64)
        for off in np.linspace(-0.3 * FS, 0.3 * FS, N_CH)
    ]
    decs = [IqDecimator(FS, DECIM, 6250.0) for _ in range(N_CH)]

    def work(i, iq):
        bb = decs[i].process(iq * los[i])
        return np.angle(bb[1:] * np.conj(bb[:-1]))

    blocks = int(SECONDS / 0.1)
    with ThreadPoolExecutor(max_workers=N_CH) as pool:
        t0 = time.perf_counter()
        for _ in range(blocks):
            iq = bytes_to_iq(raw)
            list(pool.map(lambda i: work(i, iq), range(N_CH)))
        dt = time.perf_counter() - t0
    print(f"Threads, {N_CH} Kanäle: Wandzeit {dt/SECONDS*100:.0f} % der Echtzeit")


if __name__ == "__main__":
    print(f"{FS/1e6:.3f} MS/s, Stufen je Kanal:")
    stage_times()
    threaded()
