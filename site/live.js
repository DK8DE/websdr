/*
 * Öffentliches Live-Hören (ohne offenen Pi-Port).
 *
 * Der Pi pusht MP3-Segmente nach live/<relay>/seg-N.mp3 (+ index.json) und Status nach
 * live/status.json. HF-Spektrum kommt als live/spec.json (Ausschnitte je SDR).
 * Mehrere Kanäle laufen parallel (Mix). Spektrum: Balken oder Wasserfall (oben→unten).
 *
 * Abhängigkeiten aus player.js: t(), isLocalPlayer(), accessProtected(), mediaUrl(), fetchOpts().
 */
"use strict";

(function () {
  const STATUS_MS = 2000;
  const INDEX_MS = 600;
  const LISTEN_MS = 2500;       // Want-Files frisch halten + Spektrum schnell anstoßen
  const SPEC_MS = 300;          // Spec-JSON abholen
  const STALE_MS = 12000;
  const SPEC_STALE_MS = 3000;   // älter → Audio-Fallback
  const SPEC_DELAY_MS = 2000;   // Wasserfall ~2 s hinter Echtzeit (mit Audio)
  const SPEC_HIST_MS = 8000;    // Ringpuffer für verzögerte Anzeige
  const SPEC_BURST_MS = 180;    // nach Einschalten Spec aggressiv pollen
  // Open/VU in den Zeilen ebenfalls ~2 s verzögern
  const UI_DELAY_MS = 2000;
  const STATUS_HIST_MS = 8000;
  const MAX_AHEAD_S = 2.8;

  const brand = () => window.WEBSDR_BRANDING || {};
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function liveUrl(path) {
    if (isLocalPlayer()) return (brand().live_base || "") + path;
    return mediaUrl(path);
  }

  function ingestUrl(act, relay, extra) {
    let u = (isLocalPlayer() ? (brand().live_base || "") : "") +
      `live-ingest.php?act=${act}&relay=${encodeURIComponent(relay)}`;
    if (extra) {
      for (const [k, v] of Object.entries(extra)) {
        u += `&${encodeURIComponent(k)}=${encodeURIComponent(v)}`;
      }
    }
    if (accessProtected() && typeof _playerAuthToken === "string" && _playerAuthToken) {
      u += "&auth=" + encodeURIComponent(_playerAuthToken);
    }
    return u;
  }

  async function getJson(path) {
    try {
      const r = await fetch(liveUrl(path) + (path.indexOf("?") < 0 && !accessProtected() ? `?t=${Date.now()}` : ""),
        isLocalPlayer() ? { cache: "no-store" } : fetchOpts({ cache: "no-store" }));
      if (!r.ok) return null;
      return await r.json();
    } catch (_) { return null; }
  }

  function fmtFreq(hz) {
    if (!hz) return "";
    return hz >= 1e6 ? `${(hz / 1e6).toFixed(3)} MHz` : `${(hz / 1e3).toFixed(1)} kHz`;
  }

  // ------------------------------------------------------------------ Kanal-Pipeline

  class LiveChannel {
    constructor(mgr, id) {
      this.mgr = mgr;
      this.id = id;
      this.running = false;
      this.last = null;
      this.next = 0;
      this.gain = null;
      this.sources = new Set();
      this.state = "connecting";
      this.lastNewAt = 0;
      this.lastSeq = null;
      this.warmStart = false;
    }

    start() {
      const ctx = this.mgr.ctx;
      this.gain = ctx.createGain();
      this.gain.gain.value = 1;
      this.gain.connect(this.mgr.master);
      this.running = true;
      this.lastNewAt = Date.now();
      this.loop();
    }

    stop() {
      this.running = false;
      for (const s of this.sources) { try { s.stop(); } catch (_) { /* ignore */ } }
      this.sources.clear();
      try { this.gain.disconnect(); } catch (_) { /* ignore */ }
    }

    async loop() {
      while (this.running) {
        try { await this.poll(); } catch (_) { /* nächster Versuch */ }
        await sleep(INDEX_MS);
      }
    }

    setState(s) {
      if (this.state === s) return;
      this.state = s;
      this.mgr.render();
    }

    async poll() {
      const idx = await getJson(`live/${this.id}/index.json`);
      if (!this.running) return;
      if (!idx || !Array.isArray(idx.segs) || !idx.segs.length) {
        if (Date.now() - this.lastNewAt > 6000) this.setState("stalled");
        return;
      }
      const segs = idx.segs.slice().sort((a, b) => a.s - b.s);
      const newest = segs[segs.length - 1].s;
      if (newest !== this.lastSeq) { this.lastSeq = newest; this.lastNewAt = Date.now(); }
      else if (Date.now() - this.lastNewAt > 6000) this.setState("stalled");
      if (this.last === null) {
        // Warmer Index: aus den letzten ~2 s starten (Puffer schon auf dem Webspace)
        const age = idx.updated ? (Date.now() / 1000 - Number(idx.updated)) : 999;
        if (age <= 8 && segs.length >= 2) {
          let acc = 0;
          let from = segs.length - 1;
          for (let i = segs.length - 1; i >= 0; i--) {
            acc += Number(segs[i].dur) || 1;
            from = i;
            if (acc >= 2.0) break;
          }
          this.last = segs[from].s - 1;
          this.warmStart = true;
        } else {
          this.last = newest - 1;
          this.warmStart = false;
        }
      }
      for (const seg of segs) {
        if (!this.running) return;
        if (seg.s <= this.last) continue;
        this.last = seg.s;
        await this.playSegment(seg, idx);
      }
    }

    async playSegment(seg, idx) {
      const ctx = this.mgr.ctx;
      const r = await fetch(liveUrl(`live/${this.id}/seg-${seg.s}.mp3`),
        isLocalPlayer() ? { cache: "no-store" } : fetchOpts({ cache: "no-store" }));
      if (!r.ok) return;
      const ab = await r.arrayBuffer();
      let buf;
      try { buf = await ctx.decodeAudioData(ab); } catch (_) { return; }
      if (!this.running) return;
      const dur = Math.min(buf.duration, seg.dur || buf.duration);
      const offset = Math.max(0, buf.duration - dur);
      const now = ctx.currentTime;
      if (this.next - now > MAX_AHEAD_S) return;
      let when = this.next;
      // Warm: Puffer schon da → kurz starten; kalt: ~2 s Vorlauf; Lücke: 1 s nachfüllen
      if (when < now + 0.03) {
        when = now + (this.next === 0 ? (this.warmStart ? 0.3 : 2.0) : 1.0);
      }
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(this.gain);
      src.start(when, offset, dur);
      this.next = when + dur;
      this.sources.add(src);
      src.onended = () => this.sources.delete(src);
      this.setState("live");
    }
  }

  // ------------------------------------------------------------------ Manager / UI

  const M = {
    started: false,
    panel: null,
    ctx: null,
    master: null,
    analyser: null,
    chans: new Map(),
    status: null,
    statusSeen: 0,
    statusUpdated: 0,
    statusTried: false,
    statusHist: [],         // {t, relays} – Open/VU verzögert ans Audio
    volume: 0.9,
    mode: "wf",
    beat: 0,
    rows: new Map(),
    // Pro Kanal: Rauschsperre an = Standard (wie Statusseite)
    squelchById: new Map(),
    specData: null,
    specSeen: 0,
    specHist: [],           // {t, data} – verzögert anzeigen wenn Audio läuft
    specPanels: new Map(),  // rxId -> {wrap, canvas, spectrum}
    specVisible: false,

    /** Wasserfall/Spektrum laut Config (Webplayer + Embed). */
    spectrumAllowed() {
      return brand().live_spectrum !== false;
    },

    /** Anzeige-Filter: Ausgabe/Eingabe aus der Webplayer-Config (überall, nicht nur Embed). */
    embedAllowSet() {
      const ids = brand().live_embed_relays;
      if (!Array.isArray(ids)) return null;
      return new Set(ids.map(String));
    },

    filterEmbedRelays(relays) {
      const allow = this.embedAllowSet();
      if (!allow) return relays || {};
      const out = {};
      for (const id of Object.keys(relays || {})) {
        if (allow.has(id)) out[id] = relays[id];
      }
      return out;
    },

    /** Relais-Status für die UI: beim Mithören Open/Pegel verzögert. */
    displayRelays() {
      const live = this.filterEmbedRelays((this.status && this.status.relays) || {});
      if (!this.chans.size || !this.statusHist.length) return live;
      const want = Date.now() - UI_DELAY_MS;
      let snap = null;
      for (let i = this.statusHist.length - 1; i >= 0; i--) {
        if (this.statusHist[i].t <= want) { snap = this.statusHist[i]; break; }
      }
      if (!snap) snap = this.statusHist[0];
      if (!snap || !snap.relays) return live;
      const out = {};
      for (const id of Object.keys(live)) {
        const cur = live[id] || {};
        const old = snap.relays[id] || {};
        out[id] = Object.assign({}, cur, {
          open: !!old.open,
          level: old.level != null ? old.level : cur.level,
          idle: old.idle != null ? old.idle : cur.idle,
          thr: old.thr != null ? old.thr : cur.thr,
          rec: !!old.rec,
        });
      }
      return out;
    },

    ensureAudio(sr) {
      if (this.ctx) {
        if (this.ctx.state === "suspended") this.ctx.resume();
        return;
      }
      const AC = window.AudioContext || window.webkitAudioContext;
      try { this.ctx = new AC({ sampleRate: sr || 16000, latencyHint: "interactive" }); }
      catch (_) { this.ctx = new AC(); }
      this.master = this.ctx.createGain();
      this.master.gain.value = this.volume;
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 1024;
      this.analyser.smoothingTimeConstant = 0.55;
      this.analyser.minDecibels = -95;
      this.analyser.maxDecibels = -28;
      this.master.connect(this.analyser);
      this.analyser.connect(this.ctx.destination);
    },

    applyGain() {
      if (!this.master) return;
      const n = this.chans.size;
      const mix = n > 1 ? 1 / Math.sqrt(n) * 1.15 : 1;
      this.master.gain.value = this.volume * Math.min(1, mix);
    },

    toggle(id) {
      const allow = this.embedAllowSet();
      if (allow && !allow.has(id)) return;
      if (this.chans.has(id)) { this.stopChannel(id); return; }
      this.ensureAudio(16000);
      const ch = new LiveChannel(this, id);
      this.chans.set(id, ch);
      ch.start();
      this.applyGain();
      this.heartbeat();
      // Wasserfall nur wenn Config es erlaubt
      if (this.spectrumAllowed()) {
        this.setSpecVisible(true);
        this.burstSpec();
      } else {
        this.setSpecVisible(false);
      }
      this.render();
    },

    /** Nach dem Einschalten Spec kurz häufig abholen (sonst oft erst bei nächster Aussendung sichtbar). */
    burstSpec() {
      let n = 0;
      const tick = async () => {
        if (!this.specVisible) return;
        this.heartbeat();
        await this.pollSpec();
        this.syncSpecPanels();
        n += 1;
        if (n < 12) setTimeout(tick, SPEC_BURST_MS);
      };
      tick();
    },

    stopChannel(id) {
      const ch = this.chans.get(id);
      if (!ch) return;
      ch.stop();
      this.chans.delete(id);
      this.applyGain();
      this.render();
    },

    stopAll() { for (const id of [...this.chans.keys()]) this.stopChannel(id); },

    squelchOn(id) {
      if (this.squelchById.has(id)) return this.squelchById.get(id);
      try {
        const v = localStorage.getItem("websdr.live_squelch." + id);
        if (v === "0") return false;
        if (v === "1") return true;
      } catch (_) {}
      return true; // Standard: Rauschen unterdrücken
    },

    setSquelch(id, on) {
      this.squelchById.set(id, !!on);
      try { localStorage.setItem("websdr.live_squelch." + id, on ? "1" : "0"); } catch (_) {}
      if (this.chans.has(id)) this.heartbeat();
    },

    heartbeat() {
      for (const id of this.chans.keys()) {
        const extra = { noise: this.squelchOn(id) ? "0" : "1" };
        fetch(ingestUrl("listen", id, extra), { cache: "no-store" }).catch(() => {});
      }
      // Spektrum nur anfordern, wenn Config + UI es erlauben
      if (this.spectrumAllowed() && this.specVisible) {
        fetch(ingestUrl("listen", "_spec"), { cache: "no-store" }).catch(() => {});
      }
    },

    /** Spektrum-Frame für die Anzeige: mit Audio-Delay, sonst live. */
    displaySpec() {
      // Neuestes Bild sofort zeigen (nicht erst nach Audio-Verzögerung)
      if (this.specData && this.specData.rx && this.specData.rx.length
          && (Date.now() - this.specSeen) < 20000) {
        return this.specData;
      }
      const last = this.specHist.length ? this.specHist[this.specHist.length - 1] : null;
      if (last && last.data && last.data.rx && last.data.rx.length) return last.data;
      return null;
    },

    rfFresh() {
      return !!this.displaySpec();
    },

    setSpecVisible(on) {
      this.specVisible = !!on && this.spectrumAllowed();
      const wrap = this.panel && this.panel.querySelector(".live-spec-wrap");
      if (wrap) wrap.hidden = !this.specVisible;
      if (this.specVisible) {
        this.heartbeat();
        this.syncSpecPanels();
        for (const p of this.specPanels.values()) if (p.spectrum) p.spectrum.start();
      } else {
        for (const p of this.specPanels.values()) if (p.spectrum) p.spectrum.stop();
      }
      this.syncModeUi();
    },

    setMode(m) {
      this.mode = m === "bars" ? "bars" : "wf";
      for (const p of this.specPanels.values()) {
        if (p.spectrum && typeof p.spectrum.setMode === "function") p.spectrum.setMode(this.mode);
      }
      this.syncModeUi();
    },

    syncModeUi() {
      if (!this.panel) return;
      const modeBox = this.panel.querySelector("[data-live=mode]");
      if (modeBox) modeBox.hidden = !this.spectrumAllowed() || !this.specVisible;
      for (const btn of this.panel.querySelectorAll("[data-live-mode]")) {
        btn.classList.toggle("on", btn.getAttribute("data-live-mode") === this.mode);
      }
      const vis = this.panel.querySelector("[data-live=spec-tog]");
      if (vis) vis.classList.toggle("on", this.specVisible);
    },

    /** Kanäle laut Config-Auswahl (Ausgabe/Eingabe). */
    filterRfGroup(g) {
      if (!g) return null;
      const allow = this.embedAllowSet();
      let ch = g.ch || [];
      if (allow) ch = ch.filter(c => allow.has(String(c.relay)));
      if (!ch.length) return null;
      return Object.assign({}, g, { ch: ch, stamp: g.stamp || 0 });
    },

    syncSpecPanels() {
      const host = this.panel && this.panel.querySelector("[data-live=spec-host]");
      if (!host || !window.WebsdrSpectrum) return;

      const disp = this.displaySpec();
      const stamp = (disp && (disp._recv || disp.updated)) || 0;
      const groups = ((disp && disp.rx) || [])
        .map(g => this.filterRfGroup(Object.assign({}, g, { stamp: stamp })))
        .filter(Boolean);
      if (!groups.length) return;
      const ids = groups.map(g => g.id || "rx");

      for (const id of ids) {
        if (this.specPanels.has(id)) continue;
        const wrap = document.createElement("div");
        wrap.className = "live-spec-panel";
        wrap.dataset.rx = id;
        wrap.innerHTML = `<div class="live-spec-title"></div><canvas></canvas>`;
        host.appendChild(wrap);
        const canvas = wrap.querySelector("canvas");
        const rxId = id;
        const spectrum = WebsdrSpectrum.create(
          canvas,
          () => (this.chans.size ? this.analyser : null),
          {
            mode: this.mode,
            getRf: () => {
              const d = this.displaySpec();
              if (!d) return null;
              const g = (d.rx || []).find(x => (x.id || "rx") === rxId);
              if (!g) return null;
              return this.filterRfGroup(Object.assign({}, g, { stamp: d._recv || d.updated || 0 }));
            },
          }
        );
        this.specPanels.set(id, { wrap, canvas, spectrum });
        if (this.specVisible) spectrum.start();
      }
      for (const [id, p] of [...this.specPanels]) {
        if (!ids.includes(id)) {
          p.spectrum.destroy();
          p.wrap.remove();
          this.specPanels.delete(id);
        }
      }
      // Keine Sammelzeile über dem Wasserfall – Kanalnamen stehen in den Slice-Labels
      for (const g of groups) {
        const p = this.specPanels.get(g.id || "rx");
        if (!p) continue;
        const title = p.wrap.querySelector(".live-spec-title");
        if (title) { title.textContent = ""; title.hidden = true; }
      }
      const audioP = this.specPanels.get("_audio");
      if (audioP) {
        const title = audioP.wrap.querySelector(".live-spec-title");
        if (title) {
          title.hidden = false;
          title.textContent = t("live.spec_audio");
        }
      }
    },

    build() {
      const p = document.getElementById("live-panel");
      if (!p) return null;
      this.rows.clear();
      this.specPanels.forEach(sp => { try { sp.spectrum.destroy(); } catch (_) {} });
      this.specPanels.clear();
      p.innerHTML = `
        <div class="live-head">
          <h2><span class="live-dot"></span><span data-live="title"></span></h2>
          <span class="live-sub" data-live="sub"></span>
          <div class="live-master">
            <button type="button" class="live-spec-tog" data-live="spec-tog"></button>
            <span class="live-mode" data-live="mode" hidden>
              <button type="button" class="live-mode-btn on" data-live-mode="wf"></button>
              <button type="button" class="live-mode-btn" data-live-mode="bars"></button>
            </span>
            <button type="button" class="live-stop" data-live="stop" hidden></button>
            <label class="live-vol"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9v6h4l5 4V5L7 9zm13.5 3a4.5 4.5 0 0 0-2.5-4v8a4.5 4.5 0 0 0 2.5-4z"/></svg>
              <input type="range" min="0" max="1" step="0.01" value="${this.volume}" data-live="vol"></label>
          </div>
        </div>
        <div class="live-now" data-live="now"></div>
        <div class="live-spec-wrap" hidden>
          <div class="live-spec-host" data-live="spec-host"></div>
        </div>
        <div class="live-list" data-live="list"></div>`;
      p.querySelector("[data-live=vol]").addEventListener("input", e => {
        this.volume = parseFloat(e.target.value);
        this.applyGain();
      });
      p.querySelector("[data-live=stop]").addEventListener("click", () => this.stopAll());
      p.querySelector("[data-live=spec-tog]").addEventListener("click", () => {
        if (!this.spectrumAllowed()) return;
        this.setSpecVisible(!this.specVisible);
      });
      for (const btn of p.querySelectorAll("[data-live-mode]")) {
        btn.addEventListener("click", () => {
          if (!this.spectrumAllowed()) return;
          const m = btn.getAttribute("data-live-mode") === "bars" ? "bars" : "wf";
          if (!this.specVisible) this.setSpecVisible(true);
          this.setMode(m);
        });
      }
      this.panel = p;
      this.applyI18n();
      return p;
    },

    applyI18n() {
      if (!this.panel) return;
      const q = s => this.panel.querySelector(s);
      q("[data-live=title]").textContent = t("live.title");
      q("[data-live=stop]").textContent = t("live.stop_all");
      q("[data-live=spec-tog]").textContent = t("live.spec_toggle");
      const wf = this.panel.querySelector('[data-live-mode="wf"]');
      const bars = this.panel.querySelector('[data-live-mode="bars"]');
      if (wf) wf.textContent = t("live.mode_wf");
      if (bars) bars.textContent = t("live.mode_bars");
      this.syncModeUi();
      this.render();
    },

    render() {
      const p = this.panel;
      if (!p) return;
      const st = this.status;
      const online = !!st && (Date.now() - this.statusUpdated) < STALE_MS;
      const relays = this.displayRelays();
      const ids = Object.keys(relays);
      p.hidden = !(st || this.statusTried);
      p.classList.toggle("offline", !online);
      p.classList.toggle("has-listen", this.chans.size > 0);
      p.querySelector("[data-live=sub]").textContent = online ? "" : t("live.offline");
      p.querySelector("[data-live=stop]").hidden = this.chans.size === 0;
      const specBtn = p.querySelector("[data-live=spec-tog]");
      const specOk = this.spectrumAllowed();
      if (specBtn) {
        specBtn.hidden = !specOk;
        specBtn.disabled = !specOk;
      }
      if (!specOk && this.specVisible) this.setSpecVisible(false);
      this.syncModeUi();

      const active = ids.filter(id => relays[id].open);
      const now = p.querySelector("[data-live=now]");
      if (!online) {
        now.className = "live-now idle";
        now.textContent = t("live.pi_offline");
      } else if (active.length) {
        now.className = "live-now active";
        now.innerHTML = `<span class="pulse"></span><b>${esc(t("live.now_active"))}:</b> ` +
          active.map(id => `${esc(relays[id].name)} <span class="muted">${esc(fmtFreq(relays[id].freq))}</span>`).join(" · ");
      } else {
        now.className = "live-now idle";
        now.textContent = t("live.now_quiet");
      }

      // Ausgaben zuerst, Eingabe direkt unter ihre Ausgabe
      const ordered = ids.slice().sort((a, b) => {
        const ra = relays[a], rb = relays[b];
        const pa = ra.kind === "input" ? (ra.parent || a) : a;
        const pb = rb.kind === "input" ? (rb.parent || b) : b;
        if (pa !== pb) return String(pa).localeCompare(String(pb));
        const ka = ra.kind === "input" ? 1 : 0;
        const kb = rb.kind === "input" ? 1 : 0;
        return ka - kb;
      });

      const list = p.querySelector("[data-live=list]");
      let prevRow = null;
      for (const id of ordered) {
        const r = relays[id];
        let row = this.rows.get(id);
        if (!row) {
          row = document.createElement("div");
          row.className = "live-row";
          row.dataset.id = id;
          row.innerHTML = `<span class="dot"></span>
            <span class="nm"><span class="kind"></span><b></b> <span class="fq"></span></span>
            <span class="vu"><i></i></span>
            <span class="st"></span>
            <label class="live-squelch">
              <input type="checkbox" class="live-squelch-cb" checked>
              <span class="live-squelch-lab"></span>
            </label>
            <button type="button" class="listen"></button>`;
          row.querySelector("button.listen").addEventListener("click", () => this.toggle(id));
          row.querySelector(".live-squelch-cb").addEventListener("change", e => {
            this.setSquelch(id, !!e.target.checked);
          });
          list.appendChild(row);
          this.rows.set(id, row);
        }
        // Nur verschieben, wenn die Zeile nicht schon an dieser Stelle sitzt
        // (sonst bricht ein Klick auf Mithören ab)
        if (row.parentNode !== list) list.appendChild(row);
        else if (prevRow ? row.previousElementSibling !== prevRow : row !== list.firstElementChild) {
          if (prevRow) prevRow.after(row);
          else list.prepend(row);
        }
        prevRow = row;
        const ch = this.chans.get(id);
        row.classList.toggle("open", !!r.open);
        row.classList.toggle("rec", !!r.rec);
        row.classList.toggle("listening", !!ch);
        row.classList.toggle("input", r.kind === "input");
        const kindEl = row.querySelector(".kind");
        if (kindEl) {
          kindEl.textContent = r.kind === "input" ? t("live.kind_in") : (r.kind === "output" ? t("live.kind_out") : "");
          kindEl.hidden = !r.kind;
        }
        row.querySelector("b").textContent = r.name;
        row.querySelector(".fq").textContent = fmtFreq(r.freq);
        let pct = 0;
        if (r.thr > 0 && r.idle > 0 && r.idle !== r.thr) {
          const f = r.idle > r.thr ? (r.idle - r.level) / (r.idle - r.thr) : (r.level - r.idle) / (r.thr - r.idle);
          pct = Math.max(0, Math.min(100, Math.round(f * 70)));
        } else if (r.open) pct = 80;
        if (r.open) pct = Math.max(pct, 70);
        row.querySelector(".vu i").style.width = (online ? pct : 0) + "%";
        row.querySelector(".st").textContent = ch
          ? (ch.state === "live" ? t("live.state_live") : (ch.state === "stalled" ? t("live.state_stalled") : t("live.state_connecting")))
          : (r.open ? t("live.state_open") : "");
        const sq = row.querySelector(".live-squelch");
        const sqCb = row.querySelector(".live-squelch-cb");
        const sqLab = row.querySelector(".live-squelch-lab");
        if (sq) sq.title = t("live.squelch_hint");
        if (sqLab) sqLab.textContent = t("live.squelch");
        if (sqCb && document.activeElement !== sqCb) sqCb.checked = this.squelchOn(id);
        const btn = row.querySelector("button.listen");
        const label = ch ? t("live.stop") : t("live.listen");
        if (btn.textContent !== label) btn.textContent = label;
        btn.classList.toggle("on", !!ch);
        btn.disabled = false;
      }
      for (const [id, row] of this.rows) {
        if (!relays[id]) { row.remove(); this.rows.delete(id); }
      }
      if (this.specVisible) this.syncSpecPanels();
    },

    async pollStatus() {
      const j = await getJson("live/status.json");
      this.statusTried = true;
      if (j && j.relays) {
        const nextN = Object.keys(j.relays).length;
        const prevN = this.status && this.status.relays ? Object.keys(this.status.relays).length : 0;
        // Leeren Status nicht übernehmen – sonst verschwinden alle Stationszeilen
        if (nextN === 0 && prevN > 0) {
          this.render();
          return;
        }
        if (!this.status || j.updated !== this.status.updated) this.statusUpdated = Date.now();
        this.status = j;
        this.statusSeen = Date.now();
        this.statusHist.push({ t: Date.now(), relays: j.relays });
        const cut = Date.now() - STATUS_HIST_MS;
        while (this.statusHist.length && this.statusHist[0].t < cut) this.statusHist.shift();
      }
      this.render();
    },

    async pollSpec() {
      if (!this.spectrumAllowed() || !this.specVisible) return;
      const j = await getJson("live/spec.json");
      if (j && Array.isArray(j.rx)) {
        const now = Date.now();
        let mark = "";
        try { mark = JSON.stringify(j.rx); } catch (_) { mark = String(j.updated || now); }
        if (mark && mark === this._specMark) {
          this.specSeen = now;
          return;
        }
        this._specMark = mark;
        j._recv = now;
        this.specData = j;
        this.specSeen = now;
        this.specHist.push({ t: now, data: j });
        const cut = now - SPEC_HIST_MS;
        while (this.specHist.length && this.specHist[0].t < cut) this.specHist.shift();
        this.syncSpecPanels();
      }
    },

    start() {
      if (this.started) return;
      if (!this.build()) return;
      this.started = true;
      const tick = async () => {
        await this.pollStatus();
        setTimeout(tick, STATUS_MS);
      };
      tick();
      const specTick = async () => {
        await this.pollSpec();
        setTimeout(specTick, SPEC_MS);
      };
      specTick();
      if (this.spectrumAllowed()) {
        this.setSpecVisible(true);
        this.burstSpec();
      }
      setInterval(() => this.heartbeat(), LISTEN_MS);
      // Verzögerte Open/VU-Anzeige weiterschieben, auch ohne neuen Status-Push
      setInterval(() => { if (this.chans.size) this.render(); }, 250);
      document.addEventListener("websdr:lang", () => this.applyI18n());
    },
  };

  window.WebsdrLive = M;

  function boot() {
    const go = () => {
      const run = () => {
        const start = () => { if (brand().live_enabled) M.start(); };
        // Live-iframe: Auth (player.js) zuerst abwarten – nur einmal starten
        if (window.WEBSDR_LIVE_EMBED) {
          let kicked = false;
          const once = () => { if (kicked) return; kicked = true; start(); };
          document.addEventListener("websdr:player-ready", once, { once: true });
          setTimeout(once, 2500);
          return;
        }
        start();
      };
      if (window.WebsdrI18n && WebsdrI18n.whenReady) WebsdrI18n.whenReady(run); else run();
    };
    if (window.WEBSDR_BRANDING && window.WEBSDR_BRANDING.title !== undefined) { go(); return; }
    let done = false;
    const once = () => { if (done) return; done = true; go(); };
    document.addEventListener("websdr:branding", once, { once: true });
    setTimeout(once, 1200);
  }
  boot();
})();
