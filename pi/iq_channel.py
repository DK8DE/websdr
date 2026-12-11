#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ZF-Kanalfilter + Dezimierung (FIR, polyphas via upfirdn).

Ohne scharfen Anti-Alias vor der Dezimierung aliasiert ein Nachbarkanal
(z.B. 75 kHz Abstand) in den Demodulator und öffnet fälschlich den Squelch.
Bei hoher Abtastrate zweistufig: kurzes FIR auf ~128 kS/s, dann der
eigentliche Kanalfilter – das spart auf dem Pi 2 viel CPU.
"""

from __future__ import annotations

import numpy as np

# RTL-SDR liefert I/Q als uint8-Paare; Tabelle über das uint16-Paar → complex64
_IQ_LUT: np.ndarray | None = None


def bytes_to_iq(raw: bytes | np.ndarray) -> np.ndarray:
    """uint8-IQ-Bytes → complex64 (schneller als pyrtlsdr read_samples)."""
    global _IQ_LUT
    if _IQ_LUT is None:
        idx = np.arange(65536, dtype=np.uint32)
        lo = (idx & 0xFF).astype(np.float32)
        hi = (idx >> 8).astype(np.float32)
        # little-endian: niedriges Byte = I, hohes Byte = Q
        _IQ_LUT = ((lo - 127.5) / 127.5 + 1j * (hi - 127.5) / 127.5).astype(np.complex64)
    buf = np.frombuffer(raw, dtype=np.uint8)
    buf = buf[: len(buf) - (len(buf) % 2)]
    return _IQ_LUT[buf.view("<u2")]


class _FirStage:
    """Eine FIR-Dezimierstufe mit Zustand über Blockgrenzen."""

    def __init__(self, h: np.ndarray, decim: int):
        self.h = h.astype(np.float32)
        self.decim = int(decim)
        n_hist = len(self.h) - 1
        self._hist_len = int(np.ceil(n_hist / self.decim) * self.decim)
        self._hist = np.zeros(self._hist_len, dtype=np.complex64)

    def process(self, x_in: np.ndarray) -> np.ndarray:
        from scipy.signal import upfirdn

        n = (len(x_in) // self.decim) * self.decim
        if n == 0:
            return np.zeros(0, dtype=np.complex64)
        x = np.concatenate((self._hist, x_in[:n].astype(np.complex64, copy=False)))
        y = upfirdn(self.h, x, up=1, down=self.decim)
        start = self._hist_len // self.decim
        out = y[start : start + n // self.decim]
        self._hist = x[-self._hist_len :]
        return out.astype(np.complex64, copy=False)


def _cic_taps(decim: int, order: int) -> np.ndarray:
    """Kaskadiertes Rechteckfilter: Nullstellen genau auf den Alias-Bändern."""
    h = np.ones(decim)
    for _ in range(order - 1):
        h = np.convolve(h, np.ones(decim))
    return h / h.sum()


class IqDecimator:
    """Komplexer FIR-Kanalfilter mit Dezimierung auf die Audiorate."""

    def __init__(
        self,
        sample_rate: float,
        decim: int,
        cutoff_hz: float = 6250.0,
        taps: int = 129,
    ):
        from scipy.signal import firwin

        self.decim = max(1, int(decim))
        fs = float(sample_rate)
        out_nyq = fs / self.decim / 2.0
        cut = max(1000.0, min(float(cutoff_hz), out_nyq * 0.95))
        self.cutoff_hz = cut
        self.stages: list[_FirStage] = []

        # Grobe CIC-Vordezimierung möglichst groß (HackRF 2 MS/s → sonst FIR zu teuer)
        pre = 1
        for d in (32, 16, 8, 4, 2):
            if self.decim % d == 0 and self.decim // d >= 4:
                pre = d
                break
        if pre > 1:
            # Ordnung 3: starke Alias-Dämpfung, wenige Taps
            self.stages.append(_FirStage(_cic_taps(pre, 3), pre))
            fs = fs / pre
        h2 = firwin(int(taps), cut, fs=fs)
        self.stages.append(_FirStage(h2, self.decim // pre))

    def process(self, mixed: np.ndarray) -> np.ndarray:
        """Eingang: Länge Vielfaches von decim. Ausgang: len/decim Samples."""
        y = mixed
        for st in self.stages:
            y = st.process(y)
        return y


class MixerBank:
    """
    Wenige Kanäle: Mischen + FIR-Dezimierung (günstiger als große FFT bei ≥2 MS/s).
    """

    def __init__(
        self,
        sample_rate: float,
        decim: int,
        offsets_hz: list[float],
        cutoff_hz: float | list[float] = 6250.0,
        taps: int = 65,
    ):
        self.fs = float(sample_rate)
        self.decim = max(1, int(decim))
        n_ch = len(offsets_hz)
        if isinstance(cutoff_hz, (list, tuple)):
            cuts = [float(c) for c in cutoff_hz]
            if len(cuts) != n_ch:
                raise ValueError("cutoff_hz-Liste muss zur Kanalanzahl passen")
        else:
            cuts = [float(cutoff_hz)] * n_ch
        self._dphi = [-2.0 * np.pi * float(o) / self.fs for o in offsets_hz]
        self._phase = [0.0] * n_ch
        # Weniger Taps bei hoher Rate – Pi-CPU
        tap_n = int(taps) if self.fs < 1_500_000 else min(int(taps), 49)
        self._dec = [
            IqDecimator(self.fs, self.decim, cut, taps=tap_n) for cut in cuts
        ]
        self._lo_cache: dict[tuple[int, int], np.ndarray] = {}

    def process(self, iq: np.ndarray) -> list[np.ndarray]:
        x = iq.astype(np.complex64, copy=False)
        n = len(x)
        # Länge auf Vielfaches der Dezimierung
        n_use = (n // self.decim) * self.decim
        if n_use <= 0:
            return [np.zeros(0, dtype=np.complex64) for _ in self._dec]
        x = x[:n_use]
        out: list[np.ndarray] = []
        for i, dec in enumerate(self._dec):
            dphi = self._dphi[i]
            if abs(dphi) < 1e-15:
                mixed = x
            else:
                lo = self._lo_table(i, n_use)
                mixed = x * lo
                self._phase[i] = (self._phase[i] + dphi * n_use) % (2.0 * np.pi)
            out.append(dec.process(mixed))
        return out

    def set_offset(self, i: int, offset_hz: float) -> None:
        """Kanal-ZF zur Laufzeit verschieben (AFC), Phase läuft weiter."""
        self._dphi[i] = -2.0 * np.pi * float(offset_hz) / self.fs
        self._lo_cache = {k: v for k, v in self._lo_cache.items() if k[0] != i}

    def _lo_table(self, i: int, n: int) -> np.ndarray:
        key = (i, n)
        tab = self._lo_cache.get(key)
        if tab is None:
            tab = np.exp(1j * self._dphi[i] * np.arange(n)).astype(np.complex64)
            self._lo_cache[key] = tab
            if len(self._lo_cache) > 8:
                self._lo_cache.pop(next(iter(self._lo_cache)))
        return tab * np.complex64(np.exp(1j * self._phase[i]))


class FftChannelizer:
    """
    Alle Kanäle aus einem gemeinsamen FFT-Spektrum (Overlap-Save).

    Pro Block nur eine große FFT für alle Kanäle; je Kanal werden die Bins um
    die Kanalfrequenz mit dem FIR-Frequenzgang gewichtet und mit einer kleinen
    IFFT direkt auf Audiorate zurückgerechnet. Mischen und Filtern bei voller
    Abtastrate entfällt – die Last wächst pro Kanal kaum noch.
    """

    def __init__(
        self,
        sample_rate: float,
        decim: int,
        offsets_hz: list[float],
        cutoff_hz: float | list[float] = 6250.0,
        nfft: int = 8192,
    ):
        from scipy.signal import firwin

        self.fs = float(sample_rate)
        self.decim = max(1, int(decim))
        self.n = int(nfft)
        self.overlap = self.n // 8
        if self.n % self.decim or self.overlap % self.decim:
            raise ValueError(f"Dezimierung {self.decim} passt nicht zu FFT {self.n}")
        self.hop = self.n - self.overlap
        self.band = self.n // self.decim
        out_nyq = self.fs / self.decim / 2.0
        n_ch = len(offsets_hz)
        if isinstance(cutoff_hz, (list, tuple)):
            cuts = [float(c) for c in cutoff_hz]
            if len(cuts) != n_ch:
                raise ValueError("cutoff_hz-Liste muss zur Kanalanzahl passen")
        else:
            cuts = [float(cutoff_hz)] * n_ch
        cuts = [max(800.0, min(c, out_nyq * 0.95)) for c in cuts]
        self.cutoff_hz = cuts[0] if cuts else 6250.0
        self.cutoffs_hz = cuts

        rel = np.arange(-self.band // 2, self.band // 2)
        self._hb: list[np.ndarray] = []
        for cut in cuts:
            h = firwin(self.overlap + 1, cut, fs=self.fs)
            H = np.fft.fft(h, self.n)
            self._hb.append(H[rel % self.n].astype(np.complex64))

        bin_hz = self.fs / self.n
        self._bins: list[np.ndarray] = []
        self._c: list[int] = []
        self._dphi: list[float] = []      # Rest-Frequenzfehler je Ausgangssample (rad)
        self._phase: list[float] = []
        self._rot_tab: dict[tuple[int, int], np.ndarray] = {}
        for off in offsets_hz:
            c = int(round(off / bin_hz))
            resid = off - c * bin_hz
            self._c.append(c)
            self._bins.append((c + rel) % self.n)
            self._dphi.append(-2.0 * np.pi * resid * self.decim / self.fs)
            self._phase.append(0.0)

        # scipy.fft: 1 Worker – bei 2 MS/s + mehreren Kanälen sind 2 Worker auf dem Pi kontraproduktiv
        try:
            import scipy.fft as _fft

            self._fft = lambda a: _fft.fft(a, axis=1, workers=1)
            self._ifft = lambda a: _fft.ifft(a, axis=1, workers=1)
        except ImportError:
            self._fft = lambda a: np.fft.fft(a, axis=1)
            self._ifft = lambda a: np.fft.ifft(a, axis=1)

        self._buf = np.zeros(self.overlap, dtype=np.complex64)
        self._pos = -self.overlap  # globaler Index von _buf[0]

    def process(self, iq: np.ndarray) -> list[np.ndarray]:
        """Eingang: beliebig lange IQ-Blöcke. Ausgang: Audiorate-IQ je Kanal."""
        buf = np.concatenate((self._buf, iq.astype(np.complex64, copy=False)))
        frames = (len(buf) - self.overlap) // self.hop
        if frames <= 0:
            self._buf = buf
            return [np.zeros(0, dtype=np.complex64) for _ in self._c]

        # direkt (frames × n): eine volle sliding_window_view sprengt auf 32-Bit-Pi den Adressraum
        win = np.lib.stride_tricks.as_strided(
            buf,
            shape=(frames, self.n),
            strides=(self.hop * buf.strides[0], buf.strides[0]),
            writeable=False,
        )
        spec = self._fft(win)
        starts = self._pos + np.arange(frames, dtype=np.int64) * self.hop
        skip = self.overlap // self.decim

        out: list[np.ndarray] = []
        for i, c in enumerate(self._c):
            yb = spec[:, self._bins[i]] * self._hb[i]
            y = self._ifft(np.fft.ifftshift(yb, axes=1))[:, skip:]
            # Phase der Bin-Verschiebung je Rahmen (ganzzahlig, ohne Drift)
            frame_ph = np.exp(-2j * np.pi * ((c * starts) % self.n) / self.n).astype(np.complex64)
            y = (y * frame_ph[:, None]).ravel()
            # Rest-Frequenzfehler (< halbe Binbreite) bei Audiorate nachmischen
            dphi = self._dphi[i]
            if dphi:
                y = y * self._rotation(i, len(y))
                self._phase[i] = (self._phase[i] + dphi * len(y)) % (2 * np.pi)
            out.append(y.astype(np.complex64, copy=False))

        used = frames * self.hop
        self._buf = buf[used:]
        self._pos += used
        return out

    def set_offset(self, i: int, offset_hz: float) -> None:
        """Kanal-ZF zur Laufzeit verschieben (AFC), ohne Neuaufbau des Filters."""
        bin_hz = self.fs / self.n
        rel = np.arange(-self.band // 2, self.band // 2)
        c = int(round(float(offset_hz) / bin_hz))
        resid = float(offset_hz) - c * bin_hz
        self._c[i] = c
        self._bins[i] = (c + rel) % self.n
        self._dphi[i] = -2.0 * np.pi * resid * self.decim / self.fs
        self._rot_tab = {k: v for k, v in self._rot_tab.items() if k[0] != i}

    def _rotation(self, i: int, n: int) -> np.ndarray:
        """Mischtabelle für n Samples ab der aktuellen Phase (Grundtabelle gecacht)."""
        key = (i, n)
        tab = self._rot_tab.get(key)
        if tab is None:
            tab = np.exp(1j * self._dphi[i] * np.arange(n)).astype(np.complex64)
            self._rot_tab[key] = tab
        return tab * np.complex64(np.exp(1j * self._phase[i]))


def cutoff_from_channel_bw(
    channel_bw_hz: float, *, modulation: str = "nfm"
) -> float:
    """Einseitige ZF-Bandbreite ≈ Kanalbreite / 2."""
    bw = float(channel_bw_hz) if channel_bw_hz else 12500.0
    mod = str(modulation or "nfm").lower()
    if mod in ("usb", "lsb"):
        return max(800.0, bw * 0.5)
    return max(3000.0, bw * 0.5)


# Standard-Kanalbandbreiten (RF) je Modulation
MODULATION_BW_HZ = {
    "nfm": 12_500.0,   # Schmalband-FM (12,5 kHz)
    "wfm": 25_000.0,   # Breit-FM Amateurfunk (25 kHz)
    "usb": 2_800.0,
    "lsb": 2_800.0,
}


def normalize_modulation(mod: str) -> str:
    m = str(mod or "nfm").strip().lower()
    aliases = {
        "fm": "nfm",
        "nbfm": "nfm",
        "narrow": "nfm",
        "wide": "wfm",
        "wbfm": "wfm",
        "fm-wide": "wfm",
    }
    m = aliases.get(m, m)
    if m not in MODULATION_BW_HZ:
        return "nfm"
    return m


def default_bw_for_modulation(modulation: str) -> float:
    return float(MODULATION_BW_HZ.get(normalize_modulation(modulation), 12_500.0))
