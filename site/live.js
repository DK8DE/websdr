/*
 * Öffentliches Live-Hören (ohne offenen Pi-Port).
 *
 * Der Pi pusht MP3-Segmente nach live/<relay>/seg-N.mp3 (+ index.json) und Status nach
 * live/status.json. HF-Spektrum kommt als live/spec.json (Ausschnitte je SDR), wenn in der
 * Webplayer-Config freigeschaltet. Wasserfall/Balken sind dann immer sichtbar (kein UI-Schalter).
 * Audio-Analyse (FFT/Scope/…) läuft lokal im Browser.
 *
 * Abhängigkeiten aus player.js: t(), isLocalPlayer(), accessProtected(), mediaUrl(), fetchOpts().
 */
"use strict";

(function () {
  const STATUS_MS = 2000;
  const INDEX_MS = 600;
  const LISTEN_MS = 2500;       // Want-Files frisch halten + Spektrum anstoßen
  const SPEC_MS = 300;          // Spec-JSON (Audio-Push hat Vorrang)
  const STALE_MS = 12000;
  const SPEC_HIST_MS = 8000;    // Ringpuffer
  const SPEC_BURST_MS = 180;    // nach Start Spec aggressiv pollen
  // Trägeranzeige + Wasserfall: Versatz aus Webplayer-Config (live_av_delay_s, Default 4)
  const STATUS_HIST_MS = 32000;
  const SPEC_DELAY_HIST_MS = 32000;
      const SPEC_HIST_MAX = 36;       // Ringpuffer hart begrenzen (Bins sind groß)
  const MAX_AHEAD_S = 2.8;

  const brand = () => window.WEBSDR_BRANDING || {};
  function avDelayMs() {
    const s = Number(brand().live_av_delay_s);
    const sec = Number.isFinite(s) ? s : 4;
    return Math.max(0, Math.min(30, Math.round(sec))) * 1000;
  }
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  function liveUrl(path) {
    // Lokal: immer media.php auf public_https_base (live/ ist bei Kennwort gesperrt; CORS)
    if (isLocalPlayer()) {
      const base = String(brand().live_base || "").replace(/\/?$/, "/");
      if (!base || base === "/") return mediaUrl(path);
      let u = base + "media.php?f=" + encodeURIComponent(path);
      if (typeof _playerAuthToken === "string" && _playerAuthToken) {
        u += "&auth=" + encodeURIComponent(_playerAuthToken);
      }
      return u;
    }
    return mediaUrl(path);
  }

  function ingestUrl(act, relay, extra) {
    let u = (isLocalPlayer() ? String(brand().live_base || "") : "") +
      `live-ingest.php?act=${act}&relay=${encodeURIComponent(relay)}`;
    if (extra) {
      for (const [k, v] of Object.entries(extra)) {
        u += `&${encodeURIComponent(k)}=${encodeURIComponent(v)}`;
      }
    }
    if (typeof _playerAuthToken === "string" && _playerAuthToken) {
      u += "&auth=" + encodeURIComponent(_playerAuthToken);
    }
    return u;
  }

  async function getJson(path) {
    try {
      const bust = (!isLocalPlayer() && !accessProtected() && path.indexOf("?") < 0)
        ? `?t=${Date.now()}` : "";
      const r = await fetch(liveUrl(path) + bust,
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
      // Pro Kanal eigener Analysator (vor dem Mix)
      this.analyser = ctx.createAnalyser();
      this.analyser.fftSize = 2048;
      this.analyser.smoothingTimeConstant = 0.55;
      this.analyser.minDecibels = -95;
      this.analyser.maxDecibels = -28;
      this.gain.connect(this.analyser);
      this.analyser.connect(this.mgr.master);
      this.running = true;
      this.lastNewAt = Date.now();
      this.loop();
    }

    stop() {
      this.running = false;
      for (const s of this.sources) { try { s.stop(); } catch (_) { /* ignore */ } }
      this.sources.clear();
      try { this.gain.disconnect(); } catch (_) { /* ignore */ }
      try { this.analyser && this.analyser.disconnect(); } catch (_) { /* ignore */ }
      this.analyser = null;
    }

    /** Nach Rauschsperre-Umschaltung: geplante Segmente verwerfen, neu anbinden. */
    flushSchedule() {
      for (const s of this.sources) { try { s.stop(); } catch (_) { /* ignore */ } }
      this.sources.clear();
      this.next = 0;
      this.last = null;
      this.warmStart = true;
      this.lastNewAt = Date.now();
      this.setState("connecting");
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
        const ok = await this.playSegment(seg);
        if (ok === "ahead") break; // Puffer voll → last unverändert, nächster Poll
        this.last = seg.s;
      }
    }

    /** @returns {Promise<true|"ahead"|false>} */
    async playSegment(seg) {
      const ctx = this.mgr.ctx;
      const now0 = ctx.currentTime;
      // Zu weit voraus: nicht verbrauchen – beim nächsten Poll erneut versuchen
      if (this.next > 0 && this.next - now0 > MAX_AHEAD_S) return "ahead";
      const r = await fetch(liveUrl(`live/${this.id}/seg-${seg.s}.mp3`),
        isLocalPlayer() ? { cache: "no-store" } : fetchOpts({ cache: "no-store" }));
      if (!r.ok) return false;
      const ab = await r.arrayBuffer();
      let buf;
      try { buf = await ctx.decodeAudioData(ab); } catch (_) { return false; }
      if (!this.running) return false;
      const dur = Math.min(buf.duration, seg.dur || buf.duration);
      const offset = Math.max(0, buf.duration - dur);
      const now = ctx.currentTime;
      if (this.next > 0 && this.next - now > MAX_AHEAD_S) return "ahead";
      let when = this.next;
      // Warm kurz / kalt ~2 s Vorlauf; Unterlauf nur kurzes Lead-in
      if (when < now + 0.03) {
        when = now + (this.next === 0 ? (this.warmStart ? 0.3 : 2.0) : 0.08);
      }
      // Abgelaufene Sources entsorgen (onended fehlt manchmal im Hintergrund-Tab)
      const nowPrune = ctx.currentTime;
      for (const s of [...this.sources]) {
        if (s._endAt != null && s._endAt < nowPrune - 0.25) {
          try { s.disconnect(); } catch (_) { /* ignore */ }
          this.sources.delete(s);
        }
      }
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(this.gain);
      src.start(when, offset, dur);
      src._endAt = when + dur;
      this.next = when + dur;
      this.sources.add(src);
      src.onended = () => {
        try { src.disconnect(); } catch (_) { /* ignore */ }
        this.sources.delete(src);
      };
      this.setState("live");
      return true;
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
    _renderDirty: true,
    _lastRenderKey: "",
    volume: 0.9,
    mode: "wf", // immer Wasserfall – kein Balken-/„Spektrum“-Umschalter
    beat: 0,
    rows: new Map(),
    // Pro Kanal: Rauschsperre an = Standard (wie Statusseite)
    squelchById: new Map(),
    specData: null,
    specSeen: 0,
    specHist: [],
    specPanels: new Map(),

    /** Wasserfall/Spektrum laut Config (Webplayer + Embed) – Anzeige ohne Ein/Aus-Schalter. */
    spectrumAllowed() {
      return brand().live_spectrum === true;
    },

    /** Kanal-Filter nur für Live-iframe / Einzel-Embed – nicht auf der vollen Player-Seite. */
    embedAllowSet() {
      if (window.WEBSDR_LIVE_RELAY_ONLY) {
        return new Set([String(window.WEBSDR_LIVE_RELAY_ONLY)]);
      }
      if (typeof isLocalPlayer === "function" && isLocalPlayer()) return null;
      if (brand().live_local_all) return null;
      const embedPage = !!(window.WEBSDR_LIVE_EMBED || window.WEBSDR_RELAY);
      if (!embedPage) return null;
      const ids = brand().live_embed_relays;
      if (!Array.isArray(ids) || !ids.length) return null;
      return new Set(ids.map(String));
    },

    filterEmbedRelays(relays) {
      const allow = this.embedAllowSet();
      let src = relays || {};
      // Lokal: fehlende konfigurierte Kanäle (z. B. Eingaben) als Platzhalter ergänzen
      if ((typeof isLocalPlayer === "function" && isLocalPlayer()) || brand().live_local_all) {
        const want = brand().live_local_relays;
        if (Array.isArray(want) && want.length) {
          src = Object.assign({}, src);
          for (const id of want) {
            const sid = String(id);
            if (!sid || src[sid]) continue;
            src[sid] = {
              name: sid,
              freq: 0,
              open: false,
              level: 0,
              thr: 0,
              rec: false,
              idle: 0,
              offline: true,
            };
          }
        }
      }
      if (!allow) return src;
      const out = {};
      for (const id of Object.keys(src)) {
        if (allow.has(id)) out[id] = src[id];
      }
      return out;
    },

    /** Relais-Status für die UI: Open/Pegel immer um AV_DELAY verzögert. */
    displayRelays() {
      const live = this.filterEmbedRelays((this.status && this.status.relays) || {});
      if (!this.statusHist.length) return live;
      const want = Date.now() - avDelayMs();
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
      // Mix → Analysator (Messpunkt) → Lautstärke → Ausgang
      this.master = this.ctx.createGain();
      this.master.gain.value = 1;
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 2048;
      this.analyser.smoothingTimeConstant = 0.55;
      this.analyser.minDecibels = -95;
      this.analyser.maxDecibels = -28;
      this.volumeGain = this.ctx.createGain();
      this.volumeGain.gain.value = this.volume;
      this.master.connect(this.analyser);
      this.analyser.connect(this.volumeGain);
      this.volumeGain.connect(this.ctx.destination);
    },

    applyGain() {
      if (!this.master) return;
      const n = this.chans.size;
      const mix = n > 1 ? 1 / Math.sqrt(n) * 1.15 : 1;
      this.master.gain.value = Math.min(1, mix);
      if (this.volumeGain) this.volumeGain.gain.value = this.volume;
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
      if (this.spectrumAllowed()) this.burstSpec();
      this.render();
    },

    /** Nach dem Einschalten Spec kurz häufig abholen. */
    burstSpec() {
      if (!this.spectrumAllowed()) return;
      let n = 0;
      const tick = async () => {
        if (!this.spectrumAllowed()) return;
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
      if (this.chans.has(id)) {
        this.heartbeat();
        // Want-Flag mehrfach setzen, bis der Pi umgeschaltet hat
        let n = 0;
        const poke = () => {
          if (!this.chans.has(id) || n >= 8) return;
          this.heartbeat();
          n += 1;
          setTimeout(poke, 400);
        };
        setTimeout(poke, 400);
        // Alten Puffer (Stille/Rauschen) verwerfen – sonst Sekunden Verzögerung
        const ch = this.chans.get(id);
        if (ch && typeof ch.flushSchedule === "function") ch.flushSchedule();
      }
    },

    heartbeat() {
      for (const id of this.chans.keys()) {
        const extra = { noise: this.squelchOn(id) ? "0" : "1" };
        fetch(ingestUrl("listen", id, extra), { cache: "no-store" }).catch(() => {});
      }
      if (this.spectrumAllowed()) {
        fetch(ingestUrl("listen", "_spec"), { cache: "no-store" }).catch(() => {});
      }
    },

    /** Wasserfall: immer um AV_DELAY verzögert (auch ohne Mithören). */
    displaySpec() {
      if (this.specHist.length) {
        const want = Date.now() - avDelayMs();
        let snap = null;
        for (let i = this.specHist.length - 1; i >= 0; i--) {
          if (this.specHist[i].t <= want) { snap = this.specHist[i]; break; }
        }
        if (!snap) snap = this.specHist[0];
        if (snap && snap.data && snap.data.rx && snap.data.rx.length) return snap.data;
      }
      if (this.specData && this.specData.rx && this.specData.rx.length
          && (Date.now() - this.specSeen) < 20000) {
        return this.specData;
      }
      return null;
    },

    syncSpecUi() {
      if (!this.panel) return;
      const wrap = this.panel.querySelector(".live-spec-wrap");
      if (wrap) wrap.hidden = !this.spectrumAllowed();
    },

    /** Eingabe (kind input/in) immer direkt unter ihre Ausgabe – nie A–Z. */
    isInputRelay(r) {
      const k = String((r && r.kind) || "");
      return k === "input" || k === "in";
    },

    orderedRelayIds(relays) {
      const ids = Object.keys(relays || {});
      const outs = [];
      const byParent = new Map();
      const orphans = [];
      for (const id of ids) {
        const r = relays[id] || {};
        if (this.isInputRelay(r) || /-in$/i.test(id)) {
          let p = String(r.parent || r.parent_id || "");
          if (!p && /-in$/i.test(id)) p = id.slice(0, -3);
          if (p && relays[p]) {
            if (!byParent.has(p)) byParent.set(p, []);
            byParent.get(p).push(id);
          } else {
            orphans.push(id);
          }
        } else {
          outs.push(id);
        }
      }
      const hasOrd = outs.some(id => relays[id] && relays[id].ord != null);
      if (hasOrd) {
        outs.sort((a, b) => {
          const oa = Number((relays[a] || {}).ord);
          const ob = Number((relays[b] || {}).ord);
          if (oa === oa && ob === ob && oa !== ob) return oa - ob;
          return String(a).localeCompare(String(b));
        });
      }
      const out = [];
      const seen = new Set();
      for (const id of outs) {
        out.push(id);
        seen.add(id);
        const kids = (byParent.get(id) || []).slice();
        if (hasOrd) {
          kids.sort((a, b) => {
            const oa = Number((relays[a] || {}).ord);
            const ob = Number((relays[b] || {}).ord);
            if (oa === oa && ob === ob && oa !== ob) return oa - ob;
            return String(a).localeCompare(String(b));
          });
        }
        for (const iid of kids) {
          out.push(iid);
          seen.add(iid);
        }
      }
      for (const id of orphans) if (!seen.has(id)) out.push(id);
      for (const id of ids) if (!seen.has(id)) out.push(id);
      return out;
    },

    relayOrderIndex() {
      const order = this.orderedRelayIds(this.displayRelays());
      const idx = new Map();
      order.forEach((id, i) => idx.set(String(id), i));
      return idx;
    },

    filterRfGroup(g) {
      if (!g) return null;
      const allow = this.embedAllowSet();
      let ch = g.ch || [];
      if (allow) ch = ch.filter(c => allow.has(String(c.relay)));
      if (!ch.length) return null;
      const order = this.relayOrderIndex();
      ch = ch.slice().sort((a, b) => {
        const ia = order.has(String(a.relay)) ? order.get(String(a.relay)) : 9999;
        const ib = order.has(String(b.relay)) ? order.get(String(b.relay)) : 9999;
        if (ia !== ib) return ia - ib;
        return String(a.relay || "").localeCompare(String(b.relay || ""));
      });
      return Object.assign({}, g, { ch: ch, stamp: g.stamp || 0 });
    },

    syncSpecPanels() {
      const host = this.panel && this.panel.querySelector("[data-live=spec-host]");
      if (!host || !window.WebsdrSpectrum || !this.spectrumAllowed()) return;

      const disp = this.displaySpec();
      const stamp = (disp && (disp._recv || disp.updated)) || 0;
      const order = this.relayOrderIndex();
      // Ein Panel pro Kanal → gleiche Breite + flex-wrap auf schmalen Displays
      const channels = [];
      for (const raw of (disp && disp.rx) || []) {
        const g = this.filterRfGroup(Object.assign({}, raw, { stamp }));
        if (!g) continue;
        for (const ch of g.ch || []) {
          const rid = String(ch.relay || "");
          if (!rid) continue;
          channels.push({
            id: rid,
            rxId: String(g.id || "rx"),
            ch,
            meta: {
              id: g.id,
              label: g.label,
              center: g.center,
              rate: g.rate,
              stamp,
            },
          });
        }
      }
      channels.sort((a, b) => {
        const ia = order.has(a.id) ? order.get(a.id) : 9999;
        const ib = order.has(b.id) ? order.get(b.id) : 9999;
        if (ia !== ib) return ia - ib;
        return a.id.localeCompare(b.id);
      });
      if (!channels.length) return;
      const ids = channels.map(c => c.id);

      for (const entry of channels) {
        const id = entry.id;
        if (this.specPanels.has(id)) continue;
        const wrap = document.createElement("div");
        wrap.className = "live-spec-panel";
        wrap.dataset.relay = id;
        wrap.dataset.rx = entry.rxId;
        wrap.innerHTML = `<div class="live-spec-title"></div><canvas></canvas>`;
        host.appendChild(wrap);
        const canvas = wrap.querySelector("canvas");
        const relayId = id;
        let rfCache = { key: "", g: null };
        const spectrum = WebsdrSpectrum.create(
          canvas,
          () => (this.chans.size ? this.analyser : null),
          {
            mode: "wf",
            getRf: () => {
              const d = this.displaySpec();
              if (!d) return null;
              const st = d._recv || d.updated || 0;
              let mark = `${st}|${relayId}`;
              try {
                for (const g of d.rx || []) {
                  for (const c of g.ch || []) {
                    if (String(c.relay) === relayId && c.bins && c.bins.length) {
                      const b = c.bins;
                      mark += `|${b.length}:${b[0] | 0}:${b[b.length >> 1] | 0}`;
                      break;
                    }
                  }
                }
              } catch (_) { /* ignore */ }
              if (mark === rfCache.key) return rfCache.g;
              for (const raw of d.rx || []) {
                const g = this.filterRfGroup(Object.assign({}, raw, { stamp: st }));
                if (!g) continue;
                const ch = (g.ch || []).find(c => String(c.relay) === relayId);
                if (!ch) continue;
                const out = {
                  id: g.id,
                  label: g.label,
                  center: g.center,
                  rate: g.rate,
                  stamp: st,
                  ch: [ch],
                };
                rfCache = { key: mark, g: out };
                return out;
              }
              rfCache = { key: mark, g: null };
              return null;
            },
          }
        );
        this.specPanels.set(id, { wrap, canvas, spectrum });
        spectrum.start();
      }
      for (const [id, p] of [...this.specPanels]) {
        if (!ids.includes(id)) {
          p.spectrum.destroy();
          p.wrap.remove();
          this.specPanels.delete(id);
        }
      }
      // Panel-DOM in Listenreihenfolge; flex-wrap bricht auf schmalen Viewports um
      let prev = null;
      for (const id of ids) {
        const p = this.specPanels.get(id);
        if (!p) continue;
        if (prev) prev.after(p.wrap);
        else host.prepend(p.wrap);
        prev = p.wrap;
        const title = p.wrap.querySelector(".live-spec-title");
        if (title) { title.textContent = ""; title.hidden = true; }
      }
    },

    build() {
      const p = document.getElementById("live-panel");
      if (!p) return null;
      this.closeAllAnal();
      this.rows.clear();
      this.specPanels.forEach(sp => { try { sp.spectrum.destroy(); } catch (_) {} });
      this.specPanels.clear();
      p.innerHTML = `
        <div class="live-head">
          <h2><span class="live-dot"></span><span data-live="title"></span></h2>
          <span class="live-sub" data-live="sub"></span>
          <div class="live-master">
            <label class="live-vol"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9v6h4l5 4V5L7 9zm13.5 3a4.5 4.5 0 0 0-2.5-4v8a4.5 4.5 0 0 0 2.5-4z"/></svg>
              <input type="range" min="0" max="1" step="0.01" value="${this.volume}" data-live="vol"></label>
          </div>
        </div>
        <div class="live-spec-wrap" hidden>
          <div class="live-spec-host" data-live="spec-host"></div>
        </div>
        <div class="live-list" data-live="list"></div>`;
      p.querySelector("[data-live=vol]").addEventListener("input", e => {
        this.volume = parseFloat(e.target.value);
        this.applyGain();
      });
      this.panel = p;
      this.applyI18n();
      this.syncSpecUi();
      return p;
    },

    closeAllAnal() {
      for (const [id, entry] of this.rows) {
        if (entry && entry.audioAnal) {
          try { entry.audioAnal.destroy(); } catch (_) {}
          entry.audioAnal = null;
        }
        if (entry && entry.analHost) entry.analHost.hidden = true;
        if (entry && entry.analBtn) {
          entry.analBtn.classList.remove("on");
          entry.analBtn.setAttribute("aria-pressed", "false");
        }
      }
    },

    notifyEmbedResize() {
      try {
        if (typeof window.websdrNotifyEmbedHeight === "function") {
          window.websdrNotifyEmbedHeight();
        } else {
          document.dispatchEvent(new Event("websdr:embed-resize"));
        }
      } catch (_) { /* ignore */ }
    },

    toggleChannelAnal(id) {
      if (!window.WebsdrAudioAnalyzer) return;
      this.ensureAudio();
      const entry = this.rows.get(id);
      if (!entry || !entry.analHost || !entry.analBtn) return;
      const on = entry.analHost.hidden;
      if (on && !entry.audioAnal) {
        const chanId = id;
        const mgr = this;
        entry.audioAnal = WebsdrAudioAnalyzer.create({
          host: entry.analHost,
          getAnalyser: () => {
            const ch = mgr.chans.get(chanId);
            if (ch && ch.analyser) return ch.analyser;
            // Fallback: Mix-Analyser, falls Kanalknoten kurz fehlt
            return mgr.chans.has(chanId) ? (mgr.analyser || null) : null;
          },
          getPlaying: () => mgr.chans.has(chanId),
          t,
        });
      }
      entry.analHost.hidden = !on;
      entry.analBtn.classList.toggle("on", on);
      entry.analBtn.setAttribute("aria-pressed", String(on));
      if (entry.audioAnal) entry.audioAnal.setOpen(on);
      // iframe scrolling=no: Höhe nachklappen, sonst ist die Analyse unsichtbar
      this.notifyEmbedResize();
    },

    applyI18n() {
      if (!this.panel) return;
      const q = s => this.panel.querySelector(s);
      q("[data-live=title]").textContent = t("live.title");
      for (const entry of this.rows.values()) {
        if (entry.analBtn) {
          entry.analBtn.title = t("anal.toggle");
          entry.analBtn.setAttribute("aria-label", t("anal.toggle"));
        }
        if (entry.audioAnal) entry.audioAnal.applyI18n();
      }
      this.syncSpecUi();
      this.render();
    },

    markRenderDirty() {
      this._renderDirty = true;
    },

    render() {
      const p = this.panel;
      if (!p) return;
      const st = this.status;
      const online = !!st && (Date.now() - this.statusUpdated) < STALE_MS;
      const relays = this.displayRelays();
      const ids = Object.keys(relays);
      // Nur bei Änderung / Dirty neuzeichnen (kein Blind-250-ms-DOM)
      let key = `${online ? 1 : 0}|${ids.length}|${this.chans.size}`;
      try {
        for (const id of ids) {
          const r = relays[id] || {};
          const ch = this.chans.get(id);
          key += `|${id}:${r.open ? 1 : 0}:${r.rec ? 1 : 0}:${Math.round((r.level || 0) * 10)}:${ch ? ch.state : "-"}`;
        }
      } catch (_) { /* ignore */ }
      if (!this._renderDirty && key === this._lastRenderKey) return;
      this._renderDirty = false;
      this._lastRenderKey = key;
      p.hidden = !(st || this.statusTried);
      p.classList.toggle("offline", !online);
      p.classList.toggle("has-listen", this.chans.size > 0);
      p.querySelector("[data-live=sub]").textContent = online ? "" : t("live.offline");
      this.syncSpecUi();

      // Ausgaben zuerst, Eingabe darunter – gleiche Reihenfolge wie Wasserfall-Slices
      const ordered = this.orderedRelayIds(relays);

      const list = p.querySelector("[data-live=list]");
      let prevWrap = null;
      for (const id of ordered) {
        const r = relays[id];
        let entry = this.rows.get(id);
        if (!entry) {
          const wrap = document.createElement("div");
          wrap.className = "live-stream";
          wrap.dataset.id = id;
          wrap.innerHTML = `
            <div class="live-row">
              <span class="dot"></span>
              <span class="nm"><span class="kind"></span><b></b> <span class="fq"></span></span>
              <span class="vu"><i></i></span>
              <span class="st"></span>
              <label class="live-squelch">
                <input type="checkbox" class="live-squelch-cb" checked>
                <span class="live-squelch-lab"></span>
              </label>
              <button type="button" class="btn btn-anal live-anal-btn" aria-pressed="false"
                title="${esc(t("anal.toggle"))}" aria-label="${esc(t("anal.toggle"))}">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 3h2v18H3zM8 10h2v11H8zM13 6h2v15h-2zM18 13h2v8h-2z"/></svg>
              </button>
              <button type="button" class="btn btn-play listen"></button>
            </div>
            <div class="live-anal-host" hidden></div>`;
          const row = wrap.querySelector(".live-row");
          const analBtn = wrap.querySelector(".live-anal-btn");
          const analHost = wrap.querySelector(".live-anal-host");
          row.querySelector("button.listen").addEventListener("click", () => this.toggle(id));
          analBtn.addEventListener("click", () => this.toggleChannelAnal(id));
          row.querySelector(".live-squelch-cb").addEventListener("change", e => {
            this.setSquelch(id, !!e.target.checked);
          });
          list.appendChild(wrap);
          entry = { wrap, row, analBtn, analHost, audioAnal: null };
          this.rows.set(id, entry);
        }
        const { wrap, row } = entry;
        if (wrap.parentNode !== list) list.appendChild(wrap);
        else if (prevWrap ? wrap.previousElementSibling !== prevWrap : wrap !== list.firstElementChild) {
          if (prevWrap) prevWrap.after(wrap);
          else list.prepend(wrap);
        }
        prevWrap = wrap;
        const ch = this.chans.get(id);
        row.classList.toggle("open", !!r.open);
        row.classList.toggle("rec", !!r.rec);
        row.classList.toggle("listening", !!ch);
        const isIn = this.isInputRelay(r);
        row.classList.toggle("input", isIn);
        const kindEl = row.querySelector(".kind");
        if (kindEl) {
          const k = String(r.kind || "");
          kindEl.textContent = isIn ? t("live.kind_in")
            : (k === "fmnet" ? "FM"
              : (k === "output" || k === "out" ? t("live.kind_out") : ""));
          kindEl.hidden = !(isIn || k === "fmnet" || k === "output" || k === "out");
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
        if (entry.analBtn) {
          entry.analBtn.title = t("anal.toggle");
          entry.analBtn.setAttribute("aria-label", t("anal.toggle"));
        }
        const btn = row.querySelector("button.listen");
        const label = ch ? t("live.stop") : t("live.listen");
        if (btn.textContent !== label) btn.textContent = label;
        btn.classList.toggle("on", !!ch);
        btn.disabled = false;
      }
      for (const [id, entry] of this.rows) {
        if (!relays[id]) {
          if (entry.audioAnal) { try { entry.audioAnal.destroy(); } catch (_) {} }
          entry.wrap.remove();
          this.rows.delete(id);
        }
      }
      if (this.spectrumAllowed()) this.syncSpecPanels();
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
        this.markRenderDirty();
      }
      this.render();
    },

    async pollSpec() {
      if (!this.spectrumAllowed()) return;
      const j = await getJson("live/spec.json");
      if (j && Array.isArray(j.rx)) {
        const now = Date.now();
        // Billige Dedup statt JSON.stringify der gesamten Bins
        let mark = String(j.updated || "");
        try {
          mark += "|" + j.rx.length;
          for (const g of j.rx) {
            mark += `:${g.id || ""}:${(g.ch && g.ch.length) || 0}`;
            if (g.ch && g.ch[0] && g.ch[0].bins) {
              const b = g.ch[0].bins;
              mark += `:${b.length}:${b[0]|0}:${b[b.length >> 1]|0}:${b[b.length - 1]|0}`;
            }
          }
        } catch (_) { mark = String(j.updated || now); }
        if (mark && mark === this._specMark) {
          this.specSeen = now;
          return;
        }
        this._specMark = mark;
        j._recv = now;
        this.specData = j;
        this.specSeen = now;
        this.specHist.push({ t: now, data: j });
        const cut = now - Math.max(SPEC_HIST_MS, SPEC_DELAY_HIST_MS);
        while (this.specHist.length && this.specHist[0].t < cut) this.specHist.shift();
        while (this.specHist.length > SPEC_HIST_MAX) this.specHist.shift();
        this.syncSpecPanels();
        this.markRenderDirty();
      }
    },

    start() {
      if (this.started) return;
      if (!this.build()) return;
      this.started = true;
      const tick = async () => {
        try {
          await this.pollStatus();
        } catch (err) {
          try { console.error("[live] status", err); } catch (_) { /* ignore */ }
        }
        setTimeout(tick, STATUS_MS);
      };
      tick();
      const specTick = async () => {
        try {
          await this.pollSpec();
        } catch (err) {
          try { console.error("[live] spec", err); } catch (_) { /* ignore */ }
        }
        setTimeout(specTick, SPEC_MS);
      };
      specTick();
      if (this.spectrumAllowed()) this.burstSpec();
      setInterval(() => {
        try { this.heartbeat(); } catch (_) { /* ignore */ }
      }, LISTEN_MS);
      // Verzögerte Träger-/VU-Anzeige – nur bei Dirty/Änderung (nicht blind DOM)
      setInterval(() => {
        // Auch bei hidden weiterzeichnen (Cursor-Preview / Hintergrund-Tab)
        try { this.render(); } catch (_) { /* ignore */ }
      }, 400);
      document.addEventListener("websdr:lang", () => this.applyI18n());
      document.addEventListener("websdr:branding", () => {
        if (brand().live_enabled) {
          if (this.spectrumAllowed()) this.burstSpec();
          this.markRenderDirty();
        }
      });
      document.addEventListener("visibilitychange", () => {
        this.markRenderDirty();
      });
    },
  };

  window.WebsdrLive = M;

  function boot() {
    const go = () => {
      const run = () => {
        const start = () => { if (brand().live_enabled) M.start(); };
        // Vollseite + Live-iframe: erst nach player.js (Login-Gate), sonst Live hinter dem Modal
        let kicked = false;
        const once = () => { if (kicked) return; kicked = true; start(); };
        if (window.__websdrPlayerReady) {
          once();
          return;
        }
        document.addEventListener("websdr:player-ready", once, { once: true });
        // Fallback: Embed ohne player.js / lokaler Player ohne Gate
        const fallbackMs = window.WEBSDR_LIVE_EMBED ? 2500 : 4000;
        setTimeout(() => {
          if (kicked) return;
          if (window.WEBSDR_LIVE_EMBED || window.WEBSDR_LOCAL_PLAYER) once();
          // Vollseite mit Kennwort: kein Start ohne Gate
          const pw = !!(brand().access_password_enabled || window.__websdrAuthEnabled);
          if (!pw) once();
        }, fallbackMs);
      };
      if (window.WebsdrI18n && WebsdrI18n.whenReady) WebsdrI18n.whenReady(run); else run();
    };
    if (window.WEBSDR_BRANDING && window.WEBSDR_BRANDING.title !== undefined) { go(); return; }
    let done = false;
    const once = () => { if (done) return; done = true; go(); };
    document.addEventListener("websdr:branding", once, { once: true });
    document.addEventListener("websdr:branding", () => {
      // Nur nachziehen wenn Live schon freigegeben gestartet wurde – kein Start hinter Login
      if (brand().live_enabled && (M.started || window.__websdrPlayerReady)) M.start();
    });
    setTimeout(once, 1200);
  }
  boot();
})();
