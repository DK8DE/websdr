/*
 * Spektrum-Anzeige:
 *  - Audio (AnalyserNode): Modi "bars" / "wf" (Archiv + Fallback Live)
 *  - HF (IQ-Ausschnitte vom Pi): gleiche Modi, Kanäle als Slices nebeneinander,
 *    dazwischen blauer Nebel; Wasserfall läuft von oben nach unten.
 *
 * Nutzung:
 *   WebsdrSpectrum.create(canvas, getAnalyser, {mode:"bars"})
 *   WebsdrSpectrum.create(canvas, getAnalyser, {mode:"bars", getRf: () => rxGroup|null})
 *
 * Performance: Resize nur bei Größenänderung, RAF gedrosselt, kein DOM/Layout
 * pro Frame, wiederverwendete ImageData-Puffer.
 */
"use strict";

(function () {
  const FMIN = 120;
  const FMAX = 5200;
  // Wasserfall braucht keine 60 fps – spart CPU/GPU und verhindert Langzeit-Ruckeln
  const WF_MIN_MS = 50;
  const BARS_MIN_MS = 33;

  function cssVar(name, fallback) {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }

  function buildPalette() {
    const stops = [
      [0.00, [4, 10, 26]],
      [0.18, [10, 40, 110]],
      [0.40, [0, 150, 200]],
      [0.62, [60, 220, 140]],
      [0.82, [250, 220, 70]],
      [1.00, [255, 250, 235]],
    ];
    const pal = new Array(256);
    for (let i = 0; i < 256; i++) {
      const x = i / 255;
      let k = 0;
      while (k < stops.length - 2 && x > stops[k + 1][0]) k++;
      const [x0, c0] = stops[k];
      const [x1, c1] = stops[k + 1];
      const f = Math.min(1, Math.max(0, (x - x0) / (x1 - x0)));
      pal[i] = [
        Math.round(c0[0] + (c1[0] - c0[0]) * f),
        Math.round(c0[1] + (c1[1] - c0[1]) * f),
        Math.round(c0[2] + (c1[2] - c0[2]) * f),
      ];
    }
    return pal;
  }
  const PALETTE = buildPalette();

  function fmtMhz(hz) {
    if (!hz) return "";
    return (hz / 1e6).toFixed(3);
  }

  function create(canvas, getAnalyser, opts) {
    opts = opts || {};
    let mode = opts.mode === "bars" ? "bars" : "wf";
    const getRf = typeof opts.getRf === "function" ? opts.getRf : null;
    const ctx = canvas.getContext("2d", { alpha: false });
    let raf = 0;
    let hideTimer = 0;
    let running = false;
    let dpr = 1;
    let W = 0;
    let H = 0;
    let peaks = [];
    let smooth = [];
    let freqBuf = null;
    let lastFrameAt = 0;
    let lastWf = 0;
    let lastRfStamp = 0;
    let idlePhase = 0;
    let bandMap = null;
    let bandKey = "";
    let scratch = null;
    let wfPix = null;
    let colPix = null;       // wiederverwendete Spalte (Audio-WF)
    let colStep = 0;
    let timeMarks = [];
    let lastMarkAt = 0;
    const MARK_EVERY_MS = 5000;
    let lastSliceRects = [];
    let rfPeaks = [];
    let rfSmooth = [];
    let rfWfSmooth = [];
    let fogPhase = 0;
    let labelEls = null;
    let labelKey = "";
    let sizeDirty = true;
    let ro = null;

    function ensureLabels(host) {
      if (labelEls && labelEls.parentNode === host) return labelEls;
      let row = host.querySelector(".live-spec-labels");
      if (!row) {
        row = document.createElement("div");
        row.className = "live-spec-labels";
        host.insertBefore(row, canvas);
      }
      labelEls = row;
      return row;
    }

    function setChannelLabels(chs) {
      let key = String(chs.length);
      for (let i = 0; i < chs.length; i++) {
        const ch = chs[i];
        key += `|${ch.relay || ""}:${ch.name || ""}:${ch.open ? 1 : 0}:${ch.freq || 0}`;
      }
      if (key === labelKey) return;
      labelKey = key;
      const host = canvas.parentElement;
      if (!host) return;
      const row = ensureLabels(host);
      const n = chs.length;
      while (row.children.length < n) {
        const s = document.createElement("span");
        row.appendChild(s);
      }
      while (row.children.length > n) row.lastChild.remove();
      for (let i = 0; i < n; i++) {
        const ch = chs[i];
        const el = row.children[i];
        el.textContent = `${ch.name || ch.relay || ""} ${fmtMhz(ch.freq)}`.trim();
        el.classList.toggle("open", !!ch.open);
      }
    }

    function ensureWfPix() {
      if (!wfPix || wfPix.width !== W || wfPix.height !== H) {
        wfPix = ctx.createImageData(W, H);
        for (let i = 0; i < wfPix.data.length; i += 4) {
          const c = PALETTE[48 + ((i / 4) % 11)];
          wfPix.data[i] = c[0];
          wfPix.data[i + 1] = c[1];
          wfPix.data[i + 2] = c[2];
          wfPix.data[i + 3] = 255;
        }
      }
    }

    function ensureColPix(step) {
      if (!colPix || colStep !== step || colPix.height !== H) {
        colPix = ctx.createImageData(step, H);
        colStep = step;
      }
      return colPix;
    }

    function applySize(w, h) {
      if (Math.abs(w - canvas.width) <= 2 && Math.abs(h - canvas.height) <= 2) {
        W = canvas.width;
        H = canvas.height;
        return;
      }
      canvas.width = w;
      canvas.height = h;
      ctx.fillStyle = "#050a14";
      ctx.fillRect(0, 0, w, h);
      scratch = null;
      wfPix = null;
      colPix = null;
      colStep = 0;
      timeMarks = [];
      lastMarkAt = 0;
      lastSliceRects = [];
      labelKey = "";
      W = w;
      H = h;
    }

    function resize() {
      dpr = window.devicePixelRatio || 1;
      const w = Math.max(10, Math.round(canvas.clientWidth * dpr));
      const h = Math.max(10, Math.round(canvas.clientHeight * dpr));
      applySize(w, h);
      sizeDirty = false;
    }

    function bands(an, n) {
      const key = `${an.context.sampleRate}|${an.fftSize}|${n}`;
      if (key === bandKey && bandMap) return bandMap;
      const nyq = an.context.sampleRate / 2;
      const hz = nyq / an.frequencyBinCount;
      const hi = Math.min(FMAX, nyq * 0.98);
      const map = [];
      for (let i = 0; i < n; i++) {
        const f0 = FMIN * Math.pow(hi / FMIN, i / n);
        const f1 = FMIN * Math.pow(hi / FMIN, (i + 1) / n);
        const b0 = Math.max(1, Math.floor(f0 / hz));
        const b1 = Math.max(b0 + 1, Math.ceil(f1 / hz));
        map.push([b0, b1]);
      }
      bandKey = key;
      bandMap = map;
      return map;
    }

    function drawIdle() {
      ctx.fillStyle = "#050a14";
      ctx.fillRect(0, 0, W, H);
      const n = Math.max(24, Math.min(96, Math.floor(W / (7 * dpr))));
      const bw = W / n;
      idlePhase += 0.02;
      ctx.fillStyle = "rgba(120,160,200,.22)";
      for (let i = 0; i < n; i++) {
        const h = (2 + 2.2 * (1 + Math.sin(idlePhase + i * 0.35))) * dpr;
        ctx.fillRect(i * bw + bw * 0.2, H * 0.78 - h, bw * 0.6, h);
      }
    }

    function drawBars(an) {
      const n = Math.max(24, Math.min(96, Math.floor(W / (7 * dpr))));
      if (!freqBuf || freqBuf.length !== an.frequencyBinCount) freqBuf = new Uint8Array(an.frequencyBinCount);
      an.getByteFrequencyData(freqBuf);
      const map = bands(an, n);
      if (smooth.length !== n) { smooth = new Array(n).fill(0); peaks = new Array(n).fill(0); }

      ctx.globalCompositeOperation = "source-over";
      ctx.fillStyle = "rgba(5,10,20,.55)";
      ctx.fillRect(0, 0, W, H);

      const accent = cssVar("--accent", "#3fb6ff");
      const brand = cssVar("--brand-light", "#3fc46f");
      const top = H * 0.80;
      const bw = W / n;
      const gap = Math.max(1, bw * 0.22);
      const grad = ctx.createLinearGradient(0, top, 0, 0);
      grad.addColorStop(0, brand);
      grad.addColorStop(0.55, accent);
      grad.addColorStop(1, "#e9f6ff");

      for (let i = 0; i < n; i++) {
        const [b0, b1] = map[i];
        let m = 0;
        for (let b = b0; b < b1; b++) if (freqBuf[b] > m) m = freqBuf[b];
        let v = Math.min(1, Math.pow(m / 255, 1.35) * (1 + (i / n) * 0.55));
        smooth[i] = v > smooth[i] ? v : smooth[i] * 0.86 + v * 0.14;
        v = smooth[i];
        if (v > peaks[i]) peaks[i] = v; else peaks[i] = Math.max(0, peaks[i] - 0.012);
        const h = Math.max(1.5 * dpr, v * top * 0.97);
        const x = i * bw + gap / 2;
        const w = bw - gap;
        ctx.fillStyle = grad;
        ctx.fillRect(x, top - h, w, h);
        if (peaks[i] > 0.02) {
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(x, top - peaks[i] * top * 0.97 - 3 * dpr, w, 2 * dpr);
        }
      }
      ctx.fillStyle = "rgba(180,200,220,.5)";
      ctx.font = `${Math.round(9 * dpr)}px system-ui, sans-serif`;
      ctx.textBaseline = "bottom";
      const hi = Math.min(FMAX, an.context.sampleRate / 2 * 0.98);
      for (const f of [200, 500, 1000, 2000, 4000]) {
        if (f >= hi) continue;
        const x = (Math.log(f / FMIN) / Math.log(hi / FMIN)) * W;
        const label = f >= 1000 ? `${f / 1000}k` : String(f);
        ctx.fillText(label, x, H - 2 * dpr);
      }
    }

    function drawWaterfall(an, now) {
      if (now - lastWf < WF_MIN_MS) return;
      lastWf = now;
      if (!freqBuf || freqBuf.length !== an.frequencyBinCount) freqBuf = new Uint8Array(an.frequencyBinCount);
      an.getByteFrequencyData(freqBuf);
      const step = Math.max(1, Math.round(2 * dpr));
      if (!scratch) scratch = document.createElement("canvas");
      if (scratch.width !== W || scratch.height !== H) { scratch.width = W; scratch.height = H; }
      const sctx = scratch.getContext("2d", { alpha: false });
      sctx.drawImage(canvas, 0, 0);
      ctx.drawImage(scratch, step, 0, W - step, H, 0, 0, W - step, H);
      const col = ensureColPix(step);
      const nyq = an.context.sampleRate / 2;
      const maxHz = Math.min(4500, nyq);
      const binMax = Math.floor((maxHz / nyq) * an.frequencyBinCount);
      for (let y = 0; y < H; y++) {
        const frac = 1 - y / (H - 1);
        const bin = Math.min(binMax, Math.max(1, Math.floor(frac * binMax)));
        let v = freqBuf[bin];
        v = Math.min(255, Math.round(255 * Math.pow(v / 255, 1.25)));
        const c = PALETTE[v];
        for (let s = 0; s < step; s++) {
          const o = (y * step + s) * 4;
          col.data[o] = c[0]; col.data[o + 1] = c[1]; col.data[o + 2] = c[2]; col.data[o + 3] = 255;
        }
      }
      ctx.putImageData(col, W - step, 0);
    }

    function sliceLayout(n) {
      const gap = Math.max(2 * dpr, Math.min(8 * dpr, W * 0.012));
      const totalGap = Math.max(0, n - 1) * gap;
      const sliceW = Math.max(8 * dpr, (W - totalGap) / Math.max(1, n));
      const rects = [];
      let x = 0;
      for (let i = 0; i < n; i++) {
        rects.push({ x, w: sliceW, gap });
        x += sliceW + gap;
      }
      return rects;
    }

    function drawGap(x0, w, y0, y1) {
      if (w <= 0) return;
      ctx.fillStyle = "#060b16";
      ctx.fillRect(x0, y0, w, y1 - y0);
    }

    function drawRfBars(rx) {
      const chs = rx.ch || [];
      if (!chs.length) { drawIdle(); return; }
      ctx.fillStyle = "#050a14";
      ctx.fillRect(0, 0, W, H);

      setChannelLabels(chs);
      const rects = sliceLayout(chs.length);
      const top = H * 0.88;
      const accent = cssVar("--accent", "#3fb6ff");
      const brand = cssVar("--brand-light", "#3fc46f");

      for (let i = 0; i < chs.length - 1; i++) {
        const r = rects[i];
        drawGap(r.x + r.w, r.gap, 0, top + 4 * dpr);
      }

      if (rfSmooth.length !== chs.length) {
        rfSmooth = chs.map(c => new Array((c.bins || []).length || 128).fill(0));
        rfPeaks = chs.map(c => new Array((c.bins || []).length || 128).fill(0));
      }

      for (let ci = 0; ci < chs.length; ci++) {
        const ch = chs[ci];
        const r = rects[ci];
        const bins = ch.bins || [];
        const n = bins.length || 1;
        if (rfSmooth[ci].length !== n) {
          rfSmooth[ci] = new Array(n).fill(0);
          rfPeaks[ci] = new Array(n).fill(0);
        }
        const open = !!ch.open;
        const dim = open ? 1 : 0.55;
        const bw = r.w / n;
        const gap = Math.max(0.5, bw * 0.15);
        const grad = ctx.createLinearGradient(0, top, 0, 0);
        grad.addColorStop(0, brand);
        grad.addColorStop(0.55, accent);
        grad.addColorStop(1, "#e9f6ff");

        for (let i = 0; i < n; i++) {
          let v = Math.min(1, Math.pow((bins[i] || 0) / 255, 1.15));
          rfSmooth[ci][i] += (v - rfSmooth[ci][i]) * (v >= rfSmooth[ci][i] ? 0.7 : 0.35);
          v = rfSmooth[ci][i] * dim;
          if (v > rfPeaks[ci][i]) rfPeaks[ci][i] = v;
          else rfPeaks[ci][i] = Math.max(0, rfPeaks[ci][i] - 0.01);
          const h = Math.max(1.5 * dpr, v * top * 0.97);
          const x = r.x + i * bw + gap / 2;
          const w = Math.max(1, bw - gap);
          ctx.fillStyle = open ? grad : "rgba(100,150,200,.7)";
          ctx.fillRect(x, top - h, w, h);
          if (rfPeaks[ci][i] > 0.04) {
            ctx.fillStyle = open ? "#fff" : "rgba(200,220,240,.7)";
            ctx.fillRect(x, top - rfPeaks[ci][i] * top * 0.97 - 2 * dpr, w, 2 * dpr);
          }
        }
      }
    }

    function fmtMarkTime(ms) {
      const d = new Date(ms);
      const p = n => (n < 10 ? "0" : "") + n;
      return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
    }

    function paintWfWithMarks() {
      if (!wfPix) return;
      ctx.putImageData(wfPix, 0, 0);
      if (!timeMarks.length || !lastSliceRects.length) return;
      const fs = Math.max(12, Math.round(13 * dpr));
      const tickLen = Math.max(10, Math.round(14 * dpr));
      const pad = Math.max(2, Math.round(2 * dpr));
      ctx.save();
      ctx.font = `700 ${fs}px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`;
      ctx.textBaseline = "top";
      ctx.lineWidth = Math.max(2, Math.round(2 * dpr));
      // Kein shadowBlur – akkumuliert GPU-Last über Stunden
      for (const m of timeMarks) {
        const y = Math.round(m.y) + 0.5;
        if (y < 0 || y >= H) continue;
        for (const r of lastSliceRects) {
          const x0 = Math.round(r.x);
          ctx.strokeStyle = "#000";
          ctx.beginPath();
          ctx.moveTo(x0, y);
          ctx.lineTo(x0 + tickLen, y);
          ctx.stroke();
          ctx.strokeStyle = "#fff";
          ctx.lineWidth = Math.max(1.5, Math.round(1.5 * dpr));
          ctx.beginPath();
          ctx.moveTo(x0, y);
          ctx.lineTo(x0 + tickLen, y);
          ctx.stroke();
          ctx.lineWidth = Math.max(2, Math.round(2 * dpr));
          ctx.fillStyle = "#000";
          ctx.fillText(m.label, x0 + tickLen + pad + 1, y + pad + 1);
          ctx.fillStyle = "#fff";
          ctx.fillText(m.label, x0 + tickLen + pad, y + pad);
        }
      }
      ctx.restore();
    }

    function ensureRfWfSmooth(chs) {
      if (rfWfSmooth.length !== chs.length) {
        rfWfSmooth = chs.map(c => new Array((c.bins || []).length || 96).fill(0));
      }
      for (let ci = 0; ci < chs.length; ci++) {
        const bins = chs[ci].bins || [];
        const n = bins.length || 1;
        if (!rfWfSmooth[ci] || rfWfSmooth[ci].length !== n) {
          rfWfSmooth[ci] = bins.slice();
          continue;
        }
        for (let i = 0; i < n; i++) {
          const t = bins[i] || 0;
          rfWfSmooth[ci][i] += (t - rfWfSmooth[ci][i]) * 0.45;
        }
      }
    }

    function drawRfWaterfall(rx, now) {
      const chs = rx.ch || [];
      if (!chs.length) return;

      // Früher Abbruch bevor DOM/CPU – sonst thrashing bei 60 RAF/s
      const elapsed = now - lastWf;
      if (elapsed < WF_MIN_MS) {
        // Labels nur wenn sich Stamp ändert (Kanal-Open)
        const stamp = rx.stamp || 0;
        if (stamp && stamp !== lastRfStamp) {
          lastRfStamp = stamp;
          setChannelLabels(chs);
        }
        return;
      }
      // Bei Timer-Drosselung (z.B. Cursor-Preview/hidden) mehrere Zeilen nachziehen,
      // sonst bleibt der Wasserfall fast leer und „lahm“.
      const step = Math.max(1, Math.round(dpr));
      const ticks = Math.max(1, Math.min(24, Math.floor(elapsed / WF_MIN_MS)));
      lastWf = now;

      setChannelLabels(chs);
      ensureWfPix();
      ensureRfWfSmooth(chs);

      const stamp = rx.stamp || 0;
      if (stamp && stamp !== lastRfStamp) lastRfStamp = stamp;

      const data = wfPix.data;
      const rowBytes = W * 4;
      const scrollPx = Math.min(H - 1, ticks * step);
      data.copyWithin(scrollPx * rowBytes, 0, (H - scrollPx) * rowBytes);

      for (const m of timeMarks) m.y += scrollPx;
      if (timeMarks.length) timeMarks = timeMarks.filter(m => m.y < H);
      const wall = Date.now();
      if (!lastMarkAt) lastMarkAt = wall - (wall % MARK_EVERY_MS);
      while (wall - lastMarkAt >= MARK_EVERY_MS) {
        lastMarkAt += MARK_EVERY_MS;
        timeMarks.push({ y: 0, label: fmtMarkTime(lastMarkAt) });
      }
      // Sicherheit: nie mehr Marken als sinnvoll (H/step)
      if (timeMarks.length > 64) timeMarks = timeMarks.slice(-32);

      const rects = sliceLayout(chs.length);
      lastSliceRects = rects;
      fogPhase += 0.06 * ticks;

      // Neue Zeilen oben: pro Tick gleiche Spec-Daten (kein frischer Sample) – besser voll als leer
      for (let s = 0; s < scrollPx; s++) {
        for (let x = 0; x < W; x++) {
          const noise = 55 + Math.round(
            18 * Math.sin(fogPhase + x * 0.05 + s * 0.02)
            + 10 * Math.sin(fogPhase * 1.3 + x * 0.017)
          );
          const c = PALETTE[Math.max(40, Math.min(95, noise))];
          const o = (s * W + x) * 4;
          data[o] = c[0]; data[o + 1] = c[1]; data[o + 2] = c[2]; data[o + 3] = 255;
        }
      }

      for (let ci = 0; ci < chs.length; ci++) {
        const ch = chs[ci];
        const r = rects[ci];
        const bins = rfWfSmooth[ci] || ch.bins || [];
        const n = bins.length || 1;
        const open = !!ch.open;
        const dim = open ? 1 : 0.92;
        if (ci < chs.length - 1) {
          const gx0 = Math.floor(r.x + r.w);
          const gx1 = Math.min(W, Math.floor(r.x + r.w + r.gap));
          for (let s = 0; s < scrollPx; s++) {
            for (let x = gx0; x < gx1; x++) {
              const o = (s * W + x) * 4;
              data[o] = 8; data[o + 1] = 16; data[o + 2] = 36; data[o + 3] = 255;
            }
          }
        }
        const x0 = Math.max(0, Math.floor(r.x));
        const x1 = Math.min(W, Math.ceil(r.x + r.w));
        const nw = Math.max(1, n - 1);
        for (let x = x0; x < x1; x++) {
          const t = Math.min(1, Math.max(0, (x - r.x + 0.5) / Math.max(1, r.w)));
          const pos = t * nw;
          const i0 = Math.min(n - 1, Math.floor(pos));
          const i1 = Math.min(n - 1, i0 + 1);
          const f = 0.5 - 0.5 * Math.cos((pos - i0) * Math.PI);
          const raw = (bins[i0] || 0) * (1 - f) + (bins[i1] || 0) * f;
          const v = Math.min(255, Math.round(50 + 205 * Math.pow(raw / 255, 1.05) * dim));
          const c = PALETTE[v];
          for (let s = 0; s < scrollPx; s++) {
            const o = (s * W + x) * 4;
            data[o] = c[0]; data[o + 1] = c[1]; data[o + 2] = c[2]; data[o + 3] = 255;
          }
        }
      }
      paintWfWithMarks();
    }

    function paintFrame(now) {
      const minMs = mode === "wf" ? WF_MIN_MS : BARS_MIN_MS;
      if (now - lastFrameAt < minMs) return false;
      lastFrameAt = now;

      if (sizeDirty) resize();

      const rf = getRf ? getRf() : null;
      if (rf && rf.ch && rf.ch.length) {
        if (mode === "bars") drawRfBars(rf);
        else drawRfWaterfall(rf, now);
      } else if (mode === "wf" && wfPix) {
        // letztes HF-Bild halten
      } else {
        const an = getAnalyser ? getAnalyser() : null;
        if (!an) {
          if (mode === "bars") drawIdle();
          else { ctx.fillStyle = "#070e1c"; ctx.fillRect(0, 0, W, H); }
        } else if (mode === "bars") drawBars(an);
        else drawWaterfall(an, now);
      }
      return true;
    }

    function frame(now) {
      if (!running) return;
      // Hidden: kein RAF (Browser drosselt stark) → Timer mit Wasserfall-Takt,
      // Catch-up in drawRfWaterfall füllt verpasste Zeilen nach.
      if (document.hidden) {
        if (raf) cancelAnimationFrame(raf);
        raf = 0;
        try { paintFrame(performance.now()); } catch (_) { /* ignore */ }
        if (!hideTimer) {
          hideTimer = setTimeout(() => {
            hideTimer = 0;
            if (running) frame(performance.now());
          }, WF_MIN_MS);
        }
        return;
      }

      const minMs = mode === "wf" ? WF_MIN_MS : BARS_MIN_MS;
      if (now - lastFrameAt < minMs) {
        raf = requestAnimationFrame(frame);
        return;
      }
      paintFrame(now);
      raf = requestAnimationFrame(frame);
    }

    function onResize() { sizeDirty = true; }

    return {
      start() {
        if (running) return;
        running = true;
        sizeDirty = true;
        resize();
        if (typeof ResizeObserver !== "undefined") {
          if (!ro) {
            ro = new ResizeObserver(onResize);
            ro.observe(canvas.parentElement || canvas);
          }
        } else if (!canvas._wfResizeBound) {
          window.addEventListener("resize", onResize);
          canvas._wfResizeBound = true;
        }
        if (hideTimer) { clearTimeout(hideTimer); hideTimer = 0; }
        if (raf) cancelAnimationFrame(raf);
        lastFrameAt = 0;
        raf = requestAnimationFrame(frame);
      },
      stop() {
        running = false;
        if (raf) cancelAnimationFrame(raf);
        if (hideTimer) clearTimeout(hideTimer);
        raf = 0;
        hideTimer = 0;
        if (ro) { try { ro.disconnect(); } catch (_) {} ro = null; }
        scratch = null;
        wfPix = null;
        colPix = null;
        colStep = 0;
        timeMarks = [];
        labelKey = "";
      },
      setMode(m) {
        mode = m === "wf" ? "wf" : "bars";
        sizeDirty = true;
        resize();
        ctx.fillStyle = "#050a14";
        ctx.fillRect(0, 0, W, H);
        scratch = null;
        wfPix = null;
        colPix = null;
        colStep = 0;
        timeMarks = [];
        lastMarkAt = 0;
        lastSliceRects = [];
        labelKey = "";
      },
      getMode() { return mode; },
      destroy() { this.stop(); },
    };
  }

  window.WebsdrSpectrum = { create };
})();
