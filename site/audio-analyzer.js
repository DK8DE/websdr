/*
 * Ein-/ausblendbare Audio-Signalanalyse (Amateurfunk-Sprechfunk).
 * Messpunkt: AnalyserNode vor dem Lautstärke-Gain (vom Aufrufer bereitgestellt).
 *
 *   WebsdrAudioAnalyzer.create({ getAnalyser, getPlaying, host, t })
 */
"use strict";

(function () {
  const TABS = ["meter", "scope", "env", "fft", "histo", "bands", "vals"];
  const SCOPE_MS = [5, 10, 20, 100];
  const BANDS = [
    [0, 50], [50, 150], [150, 300], [300, 600], [600, 1200],
    [1200, 2400], [2400, 3400], [3400, 5000], [5000, 24000],
  ];
  const BAND_KEYS = [
    "anal.band_0_50", "anal.band_50_150", "anal.band_150_300", "anal.band_300_600",
    "anal.band_600_1200", "anal.band_1200_2400", "anal.band_2400_3400",
    "anal.band_3400_5000", "anal.band_over_5000",
  ];

  function db(x) {
    if (!(x > 0)) return -120;
    return 20 * Math.log10(x);
  }

  function clamp(v, a, b) {
    return Math.max(a, Math.min(b, v));
  }

  function create(opts) {
    opts = opts || {};
    const getAnalyser = opts.getAnalyser;
    const getPlaying = opts.getPlaying || (() => true);
    const host = opts.host;
    const t = typeof opts.t === "function" ? opts.t : (k => k);
    if (!host || typeof getAnalyser !== "function") return null;

    let open = false;
    let tab = "meter";
    let scopeMs = 20;
    let raf = 0;
    let timeBuf = null;
    let freqBuf = null;
    let floatFreq = null;
    let peakHold = null;
    let avgSpec = null;
    let envHist = [];
    let noiseEma = 1e-6;
    let speechEma = 1e-6;
    let clipCount = 0;
    let sampleCount = 0;
    let impulseN = 0;
    let lastPeak = 0;
    let toneHz = 0;
    let humDb = -120;
    let hintHoldUntil = 0;
    let hintHoldText = "";
    let els = null;

    const LEGEND = {
      meter: "anal.legend_meter",
      scope: "anal.legend_scope",
      env: "anal.legend_env",
      fft: "anal.legend_fft",
      histo: "anal.legend_histo",
      bands: "anal.legend_bands",
      vals: "anal.legend_vals",
    };
    const LEGEND_FALLBACK = {
      meter: "Balken Peak: grün→gelb→rot · RMS: blau/grün · KPI: Crest, Reserve, Clipping",
      scope: "Grün = Wellenform (Zeitverlauf der Amplitude)",
      env: "Blau = RMS · Rot = Peak (letzte ~16 s)",
      fft: "Blau = Spektrum · Gelb = Peak-Hold",
      histo: "Grün = Mitte · Rot = Ränder (±Vollaussteuerung)",
      bands: "Balken = Energieanteil je Frequenzband",
      vals: "Kennwerte (* = geschätzt / nicht kalibriert)",
    };

    function tr(key, fallback) {
      const v = t(key);
      return v && v !== key ? v : (fallback || key);
    }

    function build() {
      if (els) return;
      const wrap = document.createElement("div");
      wrap.className = "anal-panel";
      wrap.hidden = true;
      wrap.innerHTML =
        `<div class="anal-head">` +
          `<div class="anal-tabs"></div>` +
        `</div>` +
        `<div class="anal-toolbar" data-anal="scope-tools" hidden></div>` +
        `<canvas class="anal-canvas" width="640" height="160"></canvas>` +
        `<div class="anal-meters" data-anal="meters"></div>` +
        `<div class="anal-vals" data-anal="vals" hidden></div>` +
        `<div class="anal-bands" data-anal="bands" hidden></div>` +
        `<div class="anal-foot">` +
          `<div class="anal-hints" data-anal="hints"></div>` +
          `<div class="anal-legend" data-anal="legend"></div>` +
        `</div>`;
      host.appendChild(wrap);

      const tabs = wrap.querySelector(".anal-tabs");
      for (const id of TABS) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn anal-tab" + (id === tab ? " on" : "");
        b.dataset.tab = id;
        b.textContent = tr("anal.tab_" + id, id);
        b.addEventListener("click", () => setTab(id));
        tabs.appendChild(b);
      }

      const tools = wrap.querySelector("[data-anal=scope-tools]");
      for (const ms of SCOPE_MS) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn anal-chip" + (ms === scopeMs ? " on" : "");
        b.dataset.ms = String(ms);
        b.textContent = ms + " ms";
        b.addEventListener("click", () => {
          scopeMs = ms;
          for (const x of tools.querySelectorAll(".anal-chip")) {
            x.classList.toggle("on", Number(x.dataset.ms) === scopeMs);
          }
        });
        tools.appendChild(b);
      }
      const clr = document.createElement("button");
      clr.type = "button";
      clr.className = "btn anal-chip";
      clr.textContent = tr("anal.reset_hold", "Hold zurück");
      clr.addEventListener("click", () => { peakHold = null; avgSpec = null; });
      tools.appendChild(clr);

      els = {
        wrap,
        canvas: wrap.querySelector(".anal-canvas"),
        meters: wrap.querySelector("[data-anal=meters]"),
        vals: wrap.querySelector("[data-anal=vals]"),
        bands: wrap.querySelector("[data-anal=bands]"),
        hints: wrap.querySelector("[data-anal=hints]"),
        legend: wrap.querySelector("[data-anal=legend]"),
        tools,
        tabs,
      };
      els.ctx = els.canvas.getContext("2d");
      updateLegend();
    }

    function updateLegend() {
      if (!els || !els.legend) return;
      els.legend.textContent = tr(LEGEND[tab] || "", LEGEND_FALLBACK[tab] || "");
    }

    function setTab(id) {
      tab = TABS.includes(id) ? id : "meter";
      if (!els) return;
      for (const b of els.tabs.querySelectorAll(".anal-tab")) {
        b.classList.toggle("on", b.dataset.tab === tab);
      }
      els.tools.hidden = !(tab === "scope" || tab === "fft");
      els.meters.hidden = tab !== "meter";
      els.vals.hidden = tab !== "vals";
      els.bands.hidden = tab !== "bands";
      els.canvas.hidden = tab === "vals" || tab === "bands" || tab === "meter";
      if (tab === "scope" || tab === "fft") {
        for (const x of els.tools.querySelectorAll(".anal-chip[data-ms]")) {
          x.hidden = tab !== "scope";
        }
      }
      updateLegend();
    }

    function ensureBufs(an) {
      const n = an.fftSize;
      const m = an.frequencyBinCount;
      if (!timeBuf || timeBuf.length !== n) timeBuf = new Float32Array(n);
      if (!freqBuf || freqBuf.length !== m) freqBuf = new Uint8Array(m);
      if (!floatFreq || floatFreq.length !== m) floatFreq = new Float32Array(m);
    }

    function measure(an) {
      ensureBufs(an);
      an.getFloatTimeDomainData(timeBuf);
      an.getByteFrequencyData(freqBuf);
      an.getFloatFrequencyData(floatFreq);
      const sr = an.context.sampleRate || 48000;
      const n = timeBuf.length;
      let sum = 0;
      let sumSq = 0;
      let peak = 0;
      let zc = 0;
      let clips = 0;
      let prev = timeBuf[0];
      for (let i = 0; i < n; i++) {
        const x = timeBuf[i];
        sum += x;
        sumSq += x * x;
        const a = Math.abs(x);
        if (a > peak) peak = a;
        if (a >= 0.99) clips += 1;
        if ((prev >= 0 && x < 0) || (prev < 0 && x >= 0)) zc += 1;
        prev = x;
      }
      // grober True Peak: lineare Interpolation
      let tpeak = peak;
      for (let i = 0; i < n - 1; i++) {
        const a = timeBuf[i];
        const b = timeBuf[i + 1];
        const mid = (a + b) * 0.5;
        const am = Math.abs(mid);
        if (am > tpeak) tpeak = am;
      }
      const rms = Math.sqrt(sumSq / n);
      const dc = sum / n;
      const crest = peak > 1e-9 ? db(peak) - db(rms) : 0;
      const headroom = -db(Math.max(peak, 1e-9));
      const clipPct = (clips / n) * 100;
      sampleCount += n;
      clipCount += clips;
      if (peak > 0.85 && lastPeak < 0.5) impulseN += 1;
      lastPeak = peak;

      const speech = rms > 0.02;
      if (speech) speechEma = speechEma * 0.92 + rms * 0.08;
      else noiseEma = noiseEma * 0.97 + Math.max(rms, 1e-7) * 0.03;
      const noiseFloor = db(noiseEma);
      const snr = speechEma > 1e-7 ? db(speechEma) - noiseFloor : 0;

      // Spektrum-Hilfen
      const binHz = sr / an.fftSize;
      let eSum = 0;
      let eMax = 0;
      let eMaxI = 0;
      let geo = 0;
      let arith = 0;
      let cent = 0;
      const m = freqBuf.length;
      if (!peakHold || peakHold.length !== m) peakHold = new Float32Array(m);
      if (!avgSpec || avgSpec.length !== m) avgSpec = new Float32Array(m);
      for (let i = 0; i < m; i++) {
        const v = freqBuf[i] / 255;
        const p = Math.max(1e-8, Math.pow(10, floatFreq[i] / 10));
        if (v > peakHold[i]) peakHold[i] = v;
        else peakHold[i] *= 0.9992;
        avgSpec[i] = avgSpec[i] * 0.95 + v * 0.05;
        eSum += p;
        arith += p;
        geo += Math.log(p);
        cent += p * i * binHz;
        if (p > eMax) { eMax = p; eMaxI = i; }
      }
      const flatness = eSum > 0 ? Math.exp(geo / m) / (arith / m) : 0;
      const centroid = eSum > 0 ? cent / eSum : 0;

      // 99 %-Bandbreite
      let cum = 0;
      const target = eSum * 0.005;
      const targetHi = eSum * 0.995;
      let fLo = 0;
      let fHi = sr / 2;
      let c2 = 0;
      for (let i = 0; i < m; i++) {
        const p = Math.max(0, Math.pow(10, floatFreq[i] / 10));
        c2 += p;
        if (fLo === 0 && c2 >= target) fLo = i * binHz;
        if (c2 >= targetHi) { fHi = i * binHz; break; }
      }

      // Bänder
      const bandE = new Array(BANDS.length).fill(0);
      let bandSum = 0;
      for (let i = 0; i < m; i++) {
        const hz = i * binHz;
        const p = Math.max(0, Math.pow(10, floatFreq[i] / 10));
        for (let b = 0; b < BANDS.length; b++) {
          if (hz >= BANDS[b][0] && hz < BANDS[b][1]) {
            bandE[b] += p;
            bandSum += p;
            break;
          }
        }
      }
      const bandPct = bandE.map(e => (bandSum > 0 ? (100 * e) / bandSum : 0));

      // Brumm / Ton
      function binAt(hz) {
        return clamp(Math.round(hz / binHz), 1, m - 1);
      }
      const humBins = [50, 100, 150, 200, 60, 120, 180, 240];
      let humMax = -120;
      for (const hz of humBins) {
        if (hz >= sr / 2) continue;
        const i = binAt(hz);
        const v = floatFreq[i];
        if (v > humMax) humMax = v;
      }
      humDb = humMax;
      toneHz = eMaxI * binHz;
      const toneStrong = floatFreq[eMaxI] > -35 && flatness < 0.25;

      // LUFS-ähnlich (sehr grob, K-Näherung über Bänder)
      const loud = db(rms) - 0.691; // Pseudo

      envHist.push({ t: performance.now(), rms, peak });
      const cut = performance.now() - 16000;
      while (envHist.length && envHist[0].t < cut) envHist.shift();

      return {
        sr, peak, tpeak, rms, crest, headroom, clipPct, dc, zc: zc / (n / sr),
        noiseFloor, snr, fLo, fHi, centroid, flatness, bandPct, loud,
        toneHz, toneStrong, humDb, impulseN,
        clipTotal: sampleCount ? (100 * clipCount) / sampleCount : 0,
      };
    }

    function resizeCanvas() {
      if (!els || els.canvas.hidden) return;
      const dpr = window.devicePixelRatio || 1;
      const w = Math.max(40, Math.round(els.canvas.clientWidth * dpr));
      const h = Math.max(40, Math.round(els.canvas.clientHeight * dpr));
      if (els.canvas.width !== w || els.canvas.height !== h) {
        els.canvas.width = w;
        els.canvas.height = h;
      }
    }

    function drawScope(m) {
      const ctx = els.ctx;
      const W = els.canvas.width;
      const H = els.canvas.height;
      ctx.fillStyle = "#050a14";
      ctx.fillRect(0, 0, W, H);
      const an = getAnalyser();
      if (!an || !timeBuf) return;
      const sr = m.sr;
      const need = Math.min(timeBuf.length, Math.max(8, Math.round((scopeMs / 1000) * sr)));
      ctx.strokeStyle = "rgba(80,120,160,.35)";
      ctx.beginPath();
      ctx.moveTo(0, H / 2);
      ctx.lineTo(W, H / 2);
      ctx.stroke();
      ctx.strokeStyle = "#3fc46f";
      ctx.lineWidth = Math.max(1, dprLine());
      ctx.beginPath();
      const start = timeBuf.length - need;
      for (let i = 0; i < need; i++) {
        const x = (i / (need - 1)) * W;
        const y = (0.5 - timeBuf[start + i] * 0.48) * H;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }

    function dprLine() {
      return window.devicePixelRatio || 1;
    }

    function drawEnv() {
      const ctx = els.ctx;
      const W = els.canvas.width;
      const H = els.canvas.height;
      ctx.fillStyle = "#050a14";
      ctx.fillRect(0, 0, W, H);
      if (envHist.length < 2) return;
      const t0 = envHist[0].t;
      const t1 = envHist[envHist.length - 1].t || t0 + 1;
      ctx.strokeStyle = "#3fb6ff";
      ctx.beginPath();
      for (let i = 0; i < envHist.length; i++) {
        const x = ((envHist[i].t - t0) / (t1 - t0)) * W;
        const y = H - clamp(db(envHist[i].rms) + 80, 0, 80) / 80 * H * 0.9 - 4;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
      ctx.strokeStyle = "rgba(255,90,90,.7)";
      ctx.beginPath();
      for (let i = 0; i < envHist.length; i++) {
        const x = ((envHist[i].t - t0) / (t1 - t0)) * W;
        const y = H - clamp(db(envHist[i].peak) + 80, 0, 80) / 80 * H * 0.9 - 4;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }

    function drawFft() {
      const ctx = els.ctx;
      const W = els.canvas.width;
      const H = els.canvas.height;
      const dpr = window.devicePixelRatio || 1;
      ctx.fillStyle = "#050a14";
      ctx.fillRect(0, 0, W, H);
      if (!freqBuf || !peakHold) return;
      const an = getAnalyser();
      if (!an || !an.context) return;
      const sr = an.context.sampleRate || 48000;
      const fftSize = an.fftSize || freqBuf.length * 2;
      const hzPerBin = sr / fftSize;
      const m = freqBuf.length;
      // Sprach-/Nutzband logarithmisch über volle Breite (nicht linear bis Nyquist)
      const FMIN = 120;
      const FMAX = Math.min(5200, sr * 0.49);
      if (!(FMAX > FMIN)) return;
      const nBars = Math.max(48, Math.min(140, Math.floor(W / (5 * dpr))));
      const labelH = Math.round(12 * dpr);
      const top = H - labelH - 2 * dpr;
      const bw = W / nBars;
      const gap = Math.max(1, bw * 0.18);
      const grad = ctx.createLinearGradient(0, top, 0, 0);
      grad.addColorStop(0, "#2a9d5c");
      grad.addColorStop(0.45, "#3fb6ff");
      grad.addColorStop(1, "#e9f6ff");

      ctx.beginPath();
      let peakStarted = false;
      for (let i = 0; i < nBars; i++) {
        const f0 = FMIN * Math.pow(FMAX / FMIN, i / nBars);
        const f1 = FMIN * Math.pow(FMAX / FMIN, (i + 1) / nBars);
        const b0 = Math.max(1, Math.floor(f0 / hzPerBin));
        const b1 = Math.max(b0 + 1, Math.min(m, Math.ceil(f1 / hzPerBin)));
        let vMax = 0;
        let pMax = 0;
        for (let b = b0; b < b1; b++) {
          if (freqBuf[b] > vMax) vMax = freqBuf[b];
          if (peakHold[b] > pMax) pMax = peakHold[b];
        }
        // leichte Höhenanhebung für höhere Bänder (wie Mini-Spektrum)
        let v = Math.min(1, Math.pow(vMax / 255, 1.25) * (1 + (i / nBars) * 0.45));
        const h = Math.max(1.5 * dpr, v * top * 0.96);
        const x = i * bw + gap / 2;
        const w = Math.max(1, bw - gap);
        ctx.fillStyle = grad;
        ctx.fillRect(x, top - h, w, h);
        const ph = Math.max(0, Math.min(1, pMax)) * top * 0.96;
        const px = x + w * 0.5;
        const py = top - ph;
        if (!peakStarted) {
          ctx.moveTo(px, py);
          peakStarted = true;
        } else {
          ctx.lineTo(px, py);
        }
      }
      ctx.strokeStyle = "rgba(255,220,120,.9)";
      ctx.lineWidth = Math.max(1, 1.25 * dpr);
      ctx.stroke();

      ctx.fillStyle = "rgba(180,200,220,.55)";
      ctx.font = `${Math.round(9 * dpr)}px system-ui,sans-serif`;
      ctx.textBaseline = "bottom";
      for (const f of [200, 500, 1000, 2000, 4000]) {
        if (f < FMIN || f > FMAX) continue;
        const x = (Math.log(f / FMIN) / Math.log(FMAX / FMIN)) * W;
        const label = f >= 1000 ? `${f / 1000}k` : String(f);
        ctx.fillText(label, Math.min(W - 18 * dpr, Math.max(0, x - 6 * dpr)), H - 1);
      }
    }

    function drawHisto() {
      const ctx = els.ctx;
      const W = els.canvas.width;
      const H = els.canvas.height;
      ctx.fillStyle = "#050a14";
      ctx.fillRect(0, 0, W, H);
      if (!timeBuf) return;
      const bins = 48;
      const hist = new Array(bins).fill(0);
      for (let i = 0; i < timeBuf.length; i++) {
        const x = clamp((timeBuf[i] + 1) * 0.5, 0, 0.999);
        hist[Math.floor(x * bins)] += 1;
      }
      let max = 1;
      for (const v of hist) if (v > max) max = v;
      const bw = W / bins;
      for (let i = 0; i < bins; i++) {
        const h = (hist[i] / max) * H * 0.9;
        ctx.fillStyle = i > bins * 0.92 || i < bins * 0.08 ? "#e07078" : "#3fc46f";
        ctx.fillRect(i * bw, H - h, Math.max(1, bw - 1), h);
      }
    }

    function ensureMetersDom() {
      if (els.meters.dataset.ready === "1") return;
      els.meters.innerHTML =
        `<div class="anal-meter" data-m="peak"><span>Peak</span><i><b></b></i><em></em></div>` +
        `<div class="anal-meter" data-m="rms"><span>RMS</span><i><b class="rms"></b></i><em></em></div>` +
        `<div class="anal-kpis">` +
        `<div data-k="crest"><small>Crest</small><strong></strong></div>` +
        `<div data-k="head"><small>${tr("anal.headroom", "Reserve")}</small><strong></strong></div>` +
        `<div data-k="clip"><small>Clipping</small><strong></strong></div>` +
        `<div data-k="loud"><small>${tr("anal.loud_est", "Lautheit ~")}</small><strong></strong></div>` +
        `</div>`;
      els.meters.dataset.ready = "1";
    }

    function renderMeters(m) {
      ensureMetersDom();
      const peakPct = clamp((db(m.peak) + 60) / 60, 0, 1) * 100;
      const rmsPct = clamp((db(m.rms) + 60) / 60, 0, 1) * 100;
      const peak = els.meters.querySelector('[data-m="peak"]');
      const rms = els.meters.querySelector('[data-m="rms"]');
      if (peak) {
        peak.querySelector("b").style.width = peakPct + "%";
        peak.querySelector("em").textContent = db(m.peak).toFixed(1) + " dBFS";
      }
      if (rms) {
        rms.querySelector("b").style.width = rmsPct + "%";
        rms.querySelector("em").textContent = db(m.rms).toFixed(1) + " dBFS";
      }
      const setK = (k, v) => {
        const el = els.meters.querySelector(`[data-k="${k}"] strong`);
        if (el) el.textContent = v;
      };
      setK("crest", m.crest.toFixed(1) + " dB");
      setK("head", m.headroom.toFixed(1) + " dB");
      setK("clip", m.clipPct.toFixed(2) + " %");
      setK("loud", m.loud.toFixed(1) + " LUFS*");
    }

    function ensureValsDom() {
      if (els.vals.dataset.ready === "1") return;
      const keys = [
        "RMS", "Peak", "True Peak ~", "Crest", "noise", "snr", "bw", "DC-Offset", "ZCR", "Centroid", "Flatness",
      ];
      els.vals.innerHTML = keys.map((k) =>
        `<div class="anal-row" data-v="${k}"><span></span><strong></strong></div>`
      ).join("") + `<p class="anal-note">${tr("anal.est_note", "* geschätzt / nicht kalibriert")}</p>`;
      els.vals.dataset.ready = "1";
    }

    function renderVals(m) {
      ensureValsDom();
      const rows = [
        ["RMS", "RMS", `${db(m.rms).toFixed(1)} dBFS`],
        ["Peak", "Peak", `${db(m.peak).toFixed(1)} dBFS`],
        ["True Peak ~", "True Peak ~", `${db(m.tpeak).toFixed(1)} dBFS`],
        ["Crest", "Crest", `${m.crest.toFixed(1)} dB`],
        ["noise", tr("anal.noise_est", "Rauschen ~"), `${m.noiseFloor.toFixed(1)} dBFS`],
        ["snr", tr("anal.snr_est", "SNR ~"), `${m.snr.toFixed(1)} dB`],
        ["bw", tr("anal.bandwidth", "Bandbreite"), `${Math.round(m.fLo)}–${Math.round(m.fHi)} Hz`],
        ["DC-Offset", "DC-Offset", m.dc.toFixed(4)],
        ["ZCR", "ZCR", `${m.zc.toFixed(0)} /s`],
        ["Centroid", "Centroid", `${Math.round(m.centroid)} Hz`],
        ["Flatness", "Flatness", m.flatness.toFixed(3)],
      ];
      for (const [k, label, val] of rows) {
        const row = els.vals.querySelector(`[data-v="${k}"]`);
        if (!row) continue;
        row.querySelector("span").textContent = label;
        row.querySelector("strong").textContent = val;
      }
    }

    function ensureBandsDom() {
      if (els.bands.dataset.ready === "1") return;
      els.bands.innerHTML = BANDS.map((_, i) =>
        `<div class="anal-band" data-b="${i}"><span></span><i><b></b></i><em></em></div>`
      ).join("");
      els.bands.dataset.ready = "1";
    }

    function renderBands(m) {
      ensureBandsDom();
      m.bandPct.forEach((p, i) => {
        const row = els.bands.querySelector(`[data-b="${i}"]`);
        if (!row) return;
        row.querySelector("span").textContent = tr(BAND_KEYS[i], BANDS[i][0] + "–" + BANDS[i][1]);
        row.querySelector("b").style.width = clamp(p, 0, 100) + "%";
        row.querySelector("em").textContent = p.toFixed(0) + " %";
      });
    }

    function renderHints(m) {
      const hints = [];
      if (m.clipPct > 0.5 || m.clipTotal > 0.2) {
        hints.push(tr("anal.hint_clip", "Übersteuerung / Clipping erkannt"));
      }
      if (m.humDb > -40) {
        hints.push(tr("anal.hint_hum", "Möglicher Netzbrumm (50/60 Hz)"));
      }
      if (m.toneStrong && m.toneHz > 200 && m.toneHz < 5000) {
        hints.push(tr("anal.hint_tone", "Dauerpiepton ~") + " " + Math.round(m.toneHz) + " Hz");
      }
      if (m.impulseN > 0) {
        hints.push(tr("anal.hint_impulse", "Impulse") + ": " + m.impulseN);
      }
      if (m.crest < 6 && m.rms > 0.05) {
        hints.push(tr("anal.hint_compress", "Geringer Crest – starke Kompression möglich"));
      }
      const now = performance.now();
      if (hints.length) {
        hintHoldText = hints.join(" · ");
        hintHoldUntil = now + 6000; // ~6 s lesbar halten
      }
      const showWarn = now < hintHoldUntil && hintHoldText;
      els.hints.textContent = showWarn
        ? hintHoldText
        : tr("anal.hint_ok", "Keine groben Störungen erkannt");
      els.hints.classList.toggle("warn", !!showWarn);
    }

    function idleMetrics() {
      return {
        sr: 16000, peak: 0, tpeak: 0, rms: 0, crest: 0, headroom: 120, clipPct: 0, dc: 0, zc: 0,
        noiseFloor: -120, snr: 0, fLo: 0, fHi: 0, centroid: 0, flatness: 0,
        bandPct: new Array(BANDS.length).fill(0), loud: -120,
        toneHz: 0, toneStrong: false, humDb: -120, impulseN: 0, clipTotal: 0,
      };
    }

    let lastMeterUi = 0;
    function frame(now) {
      if (!open) return;
      raf = requestAnimationFrame(frame);
      if (document.hidden) return;
      const an = getAnalyser();
      const playing = !!getPlaying();
      const tnow = now || performance.now();
      if (!an || !playing) {
        if (els && (!lastMeterUi || tnow - lastMeterUi > 250)) {
          lastMeterUi = tnow;
          const m = idleMetrics();
          resizeCanvas();
          if (tab === "meter") renderMeters(m);
          else if (tab === "vals") renderVals(m);
          else if (tab === "bands") renderBands(m);
          else if (tab === "scope" || tab === "env" || tab === "fft" || tab === "histo") {
            const ctx = els.ctx;
            if (ctx) {
              ctx.fillStyle = "#050a14";
              ctx.fillRect(0, 0, els.canvas.width, els.canvas.height);
            }
          }
          els.hints.textContent = tr("anal.idle", "Keine Wiedergabe");
          els.hints.classList.remove("warn");
        }
        return;
      }
      const m = measure(an);
      resizeCanvas();
      // Canvas-Tabs jedes Frame; Meter/Text ~10 Hz
      const uiDue = !lastMeterUi || tnow - lastMeterUi > 100;
      if (tab === "scope") drawScope(m);
      else if (tab === "env") drawEnv();
      else if (tab === "fft") drawFft();
      else if (tab === "histo") drawHisto();
      else if (uiDue) {
        lastMeterUi = tnow;
        if (tab === "meter") renderMeters(m);
        else if (tab === "vals") renderVals(m);
        else if (tab === "bands") renderBands(m);
      }
      if (uiDue) renderHints(m);
    }

    function setOpen(on) {
      build();
      open = !!on;
      els.wrap.hidden = !open;
      if (open) {
        setTab(tab);
        if (!raf) raf = requestAnimationFrame(frame);
      } else if (raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
    }

    function applyI18n() {
      if (!els) return;
      for (const b of els.tabs.querySelectorAll(".anal-tab")) {
        b.textContent = tr("anal.tab_" + b.dataset.tab, b.dataset.tab);
      }
      updateLegend();
    }

    function destroy() {
      setOpen(false);
      if (els && els.wrap && els.wrap.parentNode) els.wrap.parentNode.removeChild(els.wrap);
      els = null;
    }

    return { setOpen, isOpen: () => open, applyI18n, destroy, resetStats() {
      clipCount = 0; sampleCount = 0; impulseN = 0; peakHold = null; avgSpec = null; envHist = [];
    } };
  }

  window.WebsdrAudioAnalyzer = { create };
})();
