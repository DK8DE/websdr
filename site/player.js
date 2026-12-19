/*
 * Öffentlicher Relais-Player (rein statisch, liest die JSON-Dateien vom Raspberry Pi).
 *
 * Datenquellen (relativ zu dieser Seite):
 *   data/relays.json                    – alle Relais/Kanäle
 *   data/<relay>/days.json              – Tage und belegte UTC-Stunden
 *   data/<relay>/<YYYY-MM-DD>/<HH>.json – Aufnahmen einer UTC-Stunde
 *   rec/<relay>/<YYYY-MM-DD>/…          – MP3 und Waveform (erst bei Bedarf geladen)
 *
 * Mit Online-Kennwort (branding.access_password_enabled): alles über media.php,
 * Session-Cookie von login.php; rec/ und data/ sind per .htaccess gesperrt.
 *
 * Jeder Player ist vollständig unabhängig: eigener Kalender, eigene Zeitleiste,
 * eigenes Audio-Element, eigener Zwischenspeicher.
 */
"use strict";

function t(k, p) {
  return (window.WebsdrI18n && WebsdrI18n.t) ? WebsdrI18n.t(k, p) : k;
}

/** Lokaler Pi-Player (/player/) – nie Online-Kennwort / media.php. */
function isLocalPlayer() {
  return !!(typeof window !== "undefined" && window.WEBSDR_LOCAL_PLAYER);
}

function isEmbedPlayer() {
  return !!(window.WEBSDR_RELAY || window.WEBSDR_LIVE_EMBED
    || (document.documentElement && document.documentElement.classList.contains("embed-mode")));
}

function accessProtected() {
  if (isLocalPlayer()) return false;
  // Branding-Flag ODER Server-Status (login.php) – sonst leere Seite bei veraltetem branding.json
  return !!(brandOpt().access_password_enabled || window.__websdrAuthEnabled);
}

function parentOriginCanon() {
  try {
    const ref = document.referrer || "";
    if (!ref) return "";
    const u = new URL(ref);
    const host = (u.hostname || "").toLowerCase();
    if (!host) return "";
    let port = u.port ? (":" + u.port) : "";
    if (port === ":443" || port === ":80") port = "";
    return "https://" + host + port;
  } catch (_) {
    return "";
  }
}

/** Download-Recht: Site-Flag bzw. Embed-Domain. */
function downloadAllowed() {
  const b = brandOpt();
  if (!isEmbedPlayer()) return b.download_enabled !== false;
  if (b.embed_allow_all !== false) return b.embed_allow_all_download !== false;
  const origin = parentOriginCanon().toLowerCase();
  const sites = Array.isArray(b.embed_sites) ? b.embed_sites : [];
  for (let i = 0; i < sites.length; i++) {
    const s = sites[i] || {};
    if (String(s.origin || "").toLowerCase() === origin) {
      return !!(s.archive && s.download);
    }
  }
  return false;
}

/** Auth-Token nur im Speicher (kein Cookie, keine Consent-Pflicht). */
var _playerAuthToken = "";
try {
  if (isLocalPlayer() && window.__websdrLiveAuthToken) {
    // Lokal: vom Pi injiziert, nur für Live vom öffentlichen Webspace (Online-Kennwort)
    _playerAuthToken = String(window.__websdrLiveAuthToken || "");
  } else if (!isLocalPlayer()) {
    _playerAuthToken = sessionStorage.getItem("websdr.player_auth") || "";
  }
} catch (_) {
  _playerAuthToken = "";
}

function setPlayerAuthToken(tok) {
  _playerAuthToken = tok || "";
  try {
    if (_playerAuthToken) sessionStorage.setItem("websdr.player_auth", _playerAuthToken);
    else sessionStorage.removeItem("websdr.player_auth");
  } catch (_) { /* ignore – Token bleibt im RAM */ }
}

function volumeKey(relayId) {
  return "websdr.player_volume." + String(relayId || "");
}

function loadPlayerVolume(relayId) {
  try {
    const v = parseFloat(localStorage.getItem(volumeKey(relayId)));
    if (Number.isFinite(v)) return Math.min(1, Math.max(0, v));
  } catch (_) { /* ignore */ }
  return 0.9;
}

function savePlayerVolume(relayId, v) {
  try {
    localStorage.setItem(volumeKey(relayId), String(Math.min(1, Math.max(0, Number(v) || 0))));
  } catch (_) { /* ignore */ }
}

/** data/… und rec/… bei Schutz über media.php?f=…&auth=… */
function mediaUrl(path) {
  if (!path || !accessProtected()) return path;
  const p = String(path).replace(/^\.\//, "").replace(/^\/+/, "");
  if (p.indexOf("media.php") === 0) {
    if (_playerAuthToken && p.indexOf("auth=") < 0) {
      return p + (p.indexOf("?") >= 0 ? "&" : "?") + "auth=" + encodeURIComponent(_playerAuthToken);
    }
    return p;
  }
  let u = "media.php?f=" + encodeURIComponent(p);
  if (_playerAuthToken) u += "&auth=" + encodeURIComponent(_playerAuthToken);
  return u;
}

function fetchOpts(extra) {
  const o = Object.assign({ credentials: "same-origin" }, extra || {});
  if (accessProtected() && _playerAuthToken) {
    o.headers = Object.assign({}, o.headers || {}, {
      Authorization: "Bearer " + _playerAuthToken,
    });
  }
  return o;
}

// Anzeige-Zeitzone (Dateien/Metas bleiben UTC).
// Lokal: Inject WEBSDR_TZ; öffentlich: branding.json → branding.js setzt WEBSDR_TZ.
function displayTz() {
  const w = typeof window !== "undefined" ? window : null;
  if (w && w.WEBSDR_TZ) return String(w.WEBSDR_TZ);
  if (w && w.WEBSDR_BRANDING && w.WEBSDR_BRANDING.timezone) {
    return String(w.WEBSDR_BRANDING.timezone);
  }
  return "Europe/Berlin";
}

/* Titel/Überschrift: branding.js (WEBSDR_BRANDING / branding.json). */
const MIN = 60_000;
const HOUR = 60 * MIN;
function brandOpt() {
  return (typeof window !== "undefined" && window.WEBSDR_BRANDING) || {};
}
function startSpanMs() {
  const m = parseInt(brandOpt().start_zoom_min, 10);
  if (!Number.isFinite(m) || m <= 0) return HOUR;
  return Math.min(MAX_SPAN, Math.max(MIN_SPAN, m * MIN));
}
const DEFAULT_SPAN = HOUR;        // Fallback; Start-Zoom: startSpanMs()
const MIN_SPAN = MIN;             // stärkster Zoom: 1 Minute
const MAX_SPAN = 24 * HOUR;       // kleinster Zoom: 24 Stunden
// Stufen der Zoom-Tasten (Minuten)
const ZOOM_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 180, 240, 360, 720, 1440].map(m => m * MIN);
// mögliche Rasterabstände der Zeitachse
const TICK_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200]
  .map(s => s * 1000);
const SMALL_SEG_PX = 3;           // schmalere Aufnahmen ohne Waveform zeichnen (24-h-Ansicht)
const WAVEFORM_VERSION = 2;       // Format der .waveform.json (mit rms)
const RMS_FULL = 0.55;            // Effektivwert, der die volle Höhe füllt (feste Skala für alle)
const RMS_GAMMA = 0.7;            // < 1: leise Stellen etwas anheben, ohne alles zu füllen

/** Effektivwert → relative Balkenhöhe 0…1 (feste Skala, leicht komprimiert). */
const waveHeight = rms => Math.pow(Math.min(1, rms / RMS_FULL), RMS_GAMMA);
const SNAP_PX = 14;               // Einrast-Abstand zum Aufnahmebeginn in Pixeln
const SNAP_INSIDE_MS = 1500;      // innerhalb einer Aufnahme nur so nah am Anfang einrasten
const GAP_HOLD_MS = 1000;         // in einer Lücke nach Scrub kurz warten (weiter zurückschieben)
const WHEEL_FACTOR = 0.3;         // Mausrad/Touchpad-Empfindlichkeit
const REFRESH_MS = 15_000;        // Index + aktuelle Stunde neu laden (neue Aufnahmen)
const LIVE_HOUR_MAX_AGE = 12_000; // Stunden-Dateien der letzten Zeit öfter neu laden
const LIVE_KEEP_MS = 2 * HOUR;    // so lange nach Stundenende noch auf Nachzügler prüfen

// Aktivität je Tag (data/activity.json) – einmal für alle Player laden
let _activityCache = null;
let _activityAt = 0;
async function loadActivity() {
  if (_activityCache && Date.now() - _activityAt < 120000) return _activityCache;
  const j = await fetchJson("data/activity.json", { bust: true });
  _activityCache = (j && j.relays) || {};
  _activityAt = Date.now();
  return _activityCache;
}

function monthName(m) { return t(`player.month.${m}`); }
function weekdayName(i) { return t(`player.wd.${i}`); }
function kindLabel(kind) {
  return { input: t("player.input"), output: t("player.output") }[kind] || "";
}
function localeTag() {
  return (window.WebsdrI18n && WebsdrI18n.localeTag) ? WebsdrI18n.localeTag() : "de-DE";
}

// ------------------------------------------------------------------ Zeit-Helfer

const pad = n => String(n).padStart(2, "0");

let _zoneFmt = null;
let _zoneFmtTz = "";
function zoneFmt() {
  const tz = displayTz();
  if (!_zoneFmt || _zoneFmtTz !== tz) {
    _zoneFmtTz = tz;
    _zoneFmt = new Intl.DateTimeFormat("en-GB", {
      timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    });
  }
  return _zoneFmt;
}

/** Kalender- und Uhrzeitteile eines Zeitpunkts in der Anzeige-Zeitzone. */
function zparts(ms) {
  const o = {};
  for (const p of zoneFmt().formatToParts(new Date(ms))) o[p.type] = p.value;
  return { y: +o.year, m: +o.month, d: +o.day, h: +o.hour, mi: +o.minute, s: +o.second };
}

/** Abstand der Anzeige-Zeitzone zu UTC in ms (Sommer-/Winterzeit). */
function tzOffset(ms) {
  const p = zparts(ms);
  return Date.UTC(p.y, p.m - 1, p.d, p.h, p.mi, p.s) - Math.floor(ms / 1000) * 1000;
}

/** UTC-Zeitpunkt von 00:00 Uhr Ortszeit des angegebenen Tages. */
function localMidnight(y, m, d) {
  const base = Date.UTC(y, m - 1, d);
  let t = base - tzOffset(base);
  t = base - tzOffset(t);
  return t;
}

const dayKey = ms => { const p = zparts(ms); return `${p.y}-${pad(p.m)}-${pad(p.d)}`; };
const fmtClock = ms => { const p = zparts(ms); return `${pad(p.h)}:${pad(p.mi)}:${pad(p.s)}`; };
const fmtHM = ms => { const p = zparts(ms); return `${pad(p.h)}:${pad(p.mi)}`; };
const fmtDate = ms => new Date(ms).toLocaleDateString(localeTag(), {
  timeZone: displayTz(), weekday: "long", day: "2-digit", month: "2-digit", year: "numeric",
});
const fmtDur = s => s >= 60
  ? `${Math.floor(s / 60)}:${pad(Math.round(s % 60))}${t("player.dur_min")}`
  : `${Math.round(s)}${t("player.dur_s")}`;

/** ISO-Zeit mit Mikrosekunden robust einlesen (nicht jeder Browser kann >3 Nachkommastellen). */
const parseTime = s => Date.parse(String(s).replace(/(\.\d{3})\d+/, "$1"));

const hourOf = ms => Math.floor(ms / HOUR) * HOUR;

/** Farben aus player.css (einmal gelesen). */
let colorCache = null;
function themeColors() {
  if (!colorCache) {
    const css = getComputedStyle(document.documentElement);
    const v = name => css.getPropertyValue(name).trim();
    colorCache = {
      accent: v("--accent"), wave: v("--wave"), seg: v("--seg"),
      markSeg: v("--mark-seg") || "#4a1f24",
      markWave: v("--mark-wave") || "#c07078",
      markAccent: v("--mark-accent") || "#e07078",
    };
  }
  return colorCache;
}

function fetchJson(url, { bust = false } = {}) {
  // Index-Dateien: no-store + optional Cache-Bust, sonst bleiben neue Aufnahmen unsichtbar
  let u = mediaUrl(url);
  if (bust) u = `${u}${u.includes("?") ? "&" : "?"}_=${Date.now()}`;
  return fetch(u, fetchOpts({ cache: bust ? "no-store" : "no-cache" }))
    .then(r => {
      // Deny-.htaccess liefert 403; media.php ohne Token eher 401
      if (r.status === 401 || r.status === 403) {
        window.__websdrNeedLogin = true;
        window.__websdrAuthEnabled = true;
        return null;
      }
      return r.ok ? r.json() : null;
    })
    .catch(() => null);
}

async function authStatus() {
  if (isLocalPlayer()) return { ok: true, enabled: false, authed: true };
  try {
    const body = _playerAuthToken ? JSON.stringify({ token: _playerAuthToken }) : undefined;
    const r = await fetch(
      "login.php?action=status" + (_playerAuthToken ? "&auth=" + encodeURIComponent(_playerAuthToken) : ""),
      fetchOpts({
        method: body ? "POST" : "GET",
        headers: body ? { "Content-Type": "application/json" } : undefined,
        body,
        cache: "no-store",
      })
    );
    const j = await r.json();
    if (j && j.enabled) {
      window.__websdrAuthEnabled = true;
      if (window.WEBSDR_BRANDING) window.WEBSDR_BRANDING.access_password_enabled = true;
    }
    if (!accessProtected() && !(j && j.enabled)) {
      return { ok: true, enabled: false, authed: true };
    }
    return j && j.ok ? j : { ok: false, enabled: true, authed: false };
  } catch (_) {
    if (!accessProtected()) return { ok: true, enabled: false, authed: true };
    return { ok: false, enabled: true, authed: false };
  }
}

function ensureLogoutButton() {
  if (!accessProtected()) return;
  const actions = document.querySelector("header.site-head .head-actions");
  if (!actions || actions.querySelector("[data-player-logout]")) return;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "player-logout";
  btn.setAttribute("data-player-logout", "1");
  btn.textContent = t("player.logout");
  btn.addEventListener("click", async () => {
    setPlayerAuthToken("");
    try {
      await fetch("login.php?action=logout", fetchOpts({ method: "POST", cache: "no-store" }));
    } catch (_) { /* ignore */ }
    location.reload();
  });
  actions.appendChild(btn);
}

function setPlayerAuthPending(on) {
  try {
    document.documentElement.classList.toggle("player-auth-pending", !!on);
  } catch (_) { /* ignore */ }
}

function signalPlayerReady() {
  window.__websdrPlayerReady = true;
  try {
    document.dispatchEvent(new Event("websdr:player-ready"));
  } catch (_) { /* ignore */ }
}

function showLoginOverlay() {
  return new Promise(resolve => {
    setPlayerAuthPending(true);
    let overlay = document.getElementById("player-login");
    if (overlay) overlay.remove();
    overlay = document.createElement("div");
    overlay.id = "player-login";
    overlay.className = "player-login";
    overlay.innerHTML =
      `<div class="player-login-card" role="dialog" aria-labelledby="player-login-title">` +
      `<h2 id="player-login-title">${t("player.login_title")}</h2>` +
      `<p class="player-login-body">${t("player.login_body")}</p>` +
      `<label class="player-login-label" for="player-login-user">${t("player.login_username")}</label>` +
      `<input id="player-login-user" type="text" autocomplete="username" maxlength="64">` +
      `<label class="player-login-label" for="player-login-pw">${t("player.login_password")}</label>` +
      `<input id="player-login-pw" type="password" autocomplete="current-password" maxlength="128">` +
      `<p class="player-login-err" hidden></p>` +
      `<button type="button" class="player-login-go">${t("player.login_submit")}</button>` +
      `</div>`;
    document.body.appendChild(overlay);
    const userInput = overlay.querySelector("#player-login-user");
    const input = overlay.querySelector("#player-login-pw");
    const err = overlay.querySelector(".player-login-err");
    const go = overlay.querySelector(".player-login-go");
    async function tryLogin() {
      err.hidden = true;
      try {
        const r = await fetch("login.php?action=login", fetchOpts({
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username: (userInput && userInput.value) || "",
            password: input.value || "",
          }),
          cache: "no-store",
        }));
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) {
          err.textContent = (r.status === 429 || j.error === "locked")
            ? t("player.login_locked")
            : t("player.login_error");
          err.hidden = false;
          input.focus();
          input.select();
          return;
        }
        if (j.token) setPlayerAuthToken(j.token);
        if (window.WebsdrReloadBranding) {
          try { await window.WebsdrReloadBranding(); } catch (_) {}
        }
        overlay.remove();
        setPlayerAuthPending(false);
        resolve(true);
      } catch (_) {
        err.textContent = t("player.login_error");
        err.hidden = false;
      }
    }
    go.addEventListener("click", tryLogin);
    const onEnter = e => { if (e.key === "Enter") tryLogin(); };
    if (userInput) userInput.addEventListener("keydown", onEnter);
    input.addEventListener("keydown", onEnter);
    if (userInput) userInput.focus();
    else input.focus();
  });
}

async function ensurePlayerAccess() {
  if (isLocalPlayer()) return true;
  // Embeds: kein Login – Freigabe über Domain-Liste / Origin
  if (isEmbedPlayer()) return true;
  // Vollseite: Inhalt (inkl. freigegebenem Live) erst nach Auth – kein Durchscheinen
  setPlayerAuthPending(true);
  // Immer login.php fragen – auch wenn branding.json das Flag noch nicht hat
  const st = await authStatus();
  if (!st.enabled) {
    setPlayerAuthPending(false);
    return true;
  }
  if (st.authed) {
    setPlayerAuthPending(false);
    ensureLogoutButton();
    return true;
  }
  await showLoginOverlay();
  ensureLogoutButton();
  return true;
}

// ------------------------------------------------------------------ Player

class RelayPlayer {
  constructor(root, relay) {
    this.relay = relay;
    this.id = relay.id;
    this.root = root;

    this.t = Date.now();          // Zeitposition unter dem Abspielmarker (UTC ms)
    this.hourStarts = [];         // belegte Stunden (UTC ms), sortiert
    this.hourSet = new Set();
    this.localDays = new Set();   // Ortszeit-Tage mit Aufnahmen (für den Kalender)
    this.archiveDays = new Set(); // nur Archiv (rot)
    this.restoredDays = new Set(); // temporär wiederhergestellt (grün)
    this.hourCache = new Map();   // Stunde → { at, promise, recs }
    this.wfCache = new Map();     // Aufnahme-id → Waveform | "loading" | "error"

    this.current = null;          // gerade gespielte/ausgewählte Aufnahme
    this.playing = false;         // Wunsch des Benutzers (Play gedrückt)
    this.awaitingNext = false;    // Play an, aber keine weitere Aufnahme – warte auf neue
    this.group = null;            // gekoppelte Ausgabe/Eingabe (PlayerGroup)
    this.clock = null;            // stilles Weiterlaufen, solange nur der Partner eine Aufnahme hat
    this.scrubbing = false;       // Zeitleiste wird gerade bewegt
    this.drag = null;
    this.pointers = new Map();    // aktive Finger/Mauszeiger (für Zwei-Finger-Zoom)
    this.pinch = null;
    this.span = DEFAULT_SPAN;     // sichtbarer Zeitraum (zoombar)
    this.dirty = true;
    this.shownDay = "";
    this.calMonth = null;         // { y, m } des angezeigten Kalendermonats
    this._lastPlayDirty = 0;      // Wiedergabe: Zeichnen drosseln (~12 fps)
    this._refreshBusy = false;

    this.audio = new Audio();
    this.audio.preload = "none";  // MP3 erst beim Abspielen laden
    this._vol = loadPlayerVolume(this.id);
    this.audio.volume = 1; // Lautstärke über GainNode (Messpunkt davor)
    this.audio.addEventListener("ended", () => this.onEnded());
    // Pause/Play von außen (Medientasten, Headset, Browser-/Windows-Mediensteuerung)
    // übernehmen, sonst startet das nächste Verschieben die Wiedergabe wieder
    this.audio.addEventListener("pause", () => {
      if (this.internalAudio || this.scrubbing || this.clock || this.audio.ended || !this.playing) return;
      this.playing = false;
      this.updateUi();
    });
    this.audio.addEventListener("play", () => {
      if (this.internalAudio || this.playing) return;
      this.playing = true;
      this.updateUi();
    });
    this.audio.addEventListener("error", () => {
      if (!this.audio.getAttribute("src")) return;
      this.playing = false;
      this.setInfo(t("player.mp3_fail"));
      this.updateUi();
    });

    this.buildDom();
  }

  // ---------------------------------------------------------------- Aufbau

  buildDom() {
    const q = sel => this.root.querySelector(sel);
    q(".p-name").textContent = this.relay.name || this.id;
    q(".p-freq").textContent = this.relay.frequency_hz
      ? `${(this.relay.frequency_hz / 1e6).toFixed(4).replace(".", ",").replace(/0$/, "")} MHz` : "";
    const kind = q(".p-kind");
    kind.textContent = kindLabel(this.relay.kind);
    kind.classList.toggle("out", this.relay.kind === "output");
    if (window.WebsdrI18n && WebsdrI18n.applyDom) WebsdrI18n.applyDom(this.root);

    this.el = {
      calTitle: q(".cal-title"), calGrid: q(".cal-grid"),
      date: q(".tl-date"), time: q(".tl-time"),
      tl: q(".tl"), canvas: q("canvas"), empty: q(".tl-empty"), now: q(".tl-now"),
      play: q(".btn-play"), prev: q(".btn-prev"), next: q(".btn-next"), live: q(".btn-live"),
      dl: q(".btn-dl"), mark: q(".btn-mark"), markLabel: q(".mark-label"),
      info: q(".rec-info"), sound: q(".p-sound"),
      zoomIn: q(".btn-zoom-in"), zoomOut: q(".btn-zoom-out"), zoomLabel: q(".zoom-label"),
      calToggle: q(".cal-toggle"), calToggleDate: q(".cal-toggle-date"),
      trBox: q(".p-transcript"), trText: q(".p-transcript-text"),
    };
    this._trCache = new Map(); // id → {text, segments}
    this._trShown = "";
    this._trSegKey = ""; // aktives Segment (recId|start|end)
    this._trSegStart = 0;
    this._trSegEnd = 0;
    this._trMode = ""; // "sync" | "free"
    this._trX = 0;
    this._trRaf = 0;
    this._trLastTick = 0;
    this._trFreeUntil = 0; // performance.now()-Deadline für Kurztext ohne Segmente
    this.el.calToggle.addEventListener("click", () => this.setCalOpen(!this.root.classList.contains("cal-open")));
    this.el.zoomIn.addEventListener("click", () => this.zoomStep(1));
    this.el.zoomOut.addEventListener("click", () => this.zoomStep(-1));
    this.setSpan(startSpanMs());
    this.ctx = this.el.canvas.getContext("2d");

    q(".cal-prev").addEventListener("click", () => this.shiftMonth(-1));
    q(".cal-next").addEventListener("click", () => this.shiftMonth(1));
    this.el.play.addEventListener("click", () => this.togglePlay());
    this.el.prev.addEventListener("click", () => this.jumpPrev());
    this.el.next.addEventListener("click", () => this.jumpNext());
    if (this.el.live) this.el.live.addEventListener("click", () => this.jumpLive());
    this.el.dl.addEventListener("click", () => this.download());
    this.el.mark.addEventListener("click", () => this.toggleMark());
    this.el.specBtn = q(".btn-spec");
    this.el.spec = q(".p-spec");
    if (this.el.specBtn && this.el.spec) {
      this.el.specBtn.addEventListener("click", () => this.toggleSpec());
    }
    this.el.analBtn = q(".btn-anal");
    this.el.analHost = q(".p-anal");
    if (this.el.analBtn && this.el.analHost) {
      this.el.analBtn.addEventListener("click", () => this.toggleAnal());
    }
    this.el.vol = q(".p-vol-range");
    if (this.el.vol) {
      this.el.vol.value = String(this._vol);
      this.el.vol.addEventListener("input", e => {
        const v = Math.min(1, Math.max(0, parseFloat(e.target.value) || 0));
        this._vol = v;
        if (this.volumeGain) this.volumeGain.gain.value = v;
        else this.audio.volume = v;
        savePlayerVolume(this.id, v);
      });
    }

    // Zeitleiste ziehen (Maus, Touch, Stift)
    const tl = this.el.tl;
    tl.addEventListener("pointerdown", e => this.onPointerDown(e));
    tl.addEventListener("pointermove", e => this.onPointerMove(e));
    tl.addEventListener("pointerup", e => this.onPointerUp(e));
    tl.addEventListener("pointercancel", e => this.onPointerUp(e));
    tl.addEventListener("wheel", e => this.onWheel(e), { passive: false });

    new ResizeObserver(() => this.resize()).observe(tl);
  }

  /** Web-Audio-Kette: Media → Analysator → Lautstärke → Ausgang (Messpunkt vor Gain). */
  ensureAudioGraph() {
    if (this.specCtx) {
      if (this.specCtx.state === "suspended") this.specCtx.resume();
      return true;
    }
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      this.specCtx = new AC();
      const src = this.specCtx.createMediaElementSource(this.audio);
      this.analyser = this.specCtx.createAnalyser();
      this.analyser.fftSize = 2048;
      this.analyser.smoothingTimeConstant = 0.55;
      this.analyser.minDecibels = -95;
      this.analyser.maxDecibels = -28;
      this.volumeGain = this.specCtx.createGain();
      this.volumeGain.gain.value = this._vol != null ? this._vol : 0.9;
      this.audio.volume = 1;
      src.connect(this.analyser);
      this.analyser.connect(this.volumeGain);
      this.volumeGain.connect(this.specCtx.destination);
      return true;
    } catch (_) {
      this.specCtx = null;
      this.analyser = null;
      this.volumeGain = null;
      return false;
    }
  }

  /** Mini-Spektrum zur Archiv-Wiedergabe (Web Audio, nur gleiche Herkunft). */
  toggleSpec() {
    const on = !this.root.classList.contains("spec-on");
    this.root.classList.toggle("spec-on", on);
    this.el.specBtn.classList.toggle("on", on);
    this.el.specBtn.setAttribute("aria-pressed", String(on));
    if (!on) {
      if (this.spectrum) this.spectrum.stop();
      return;
    }
    if (!this.ensureAudioGraph()) {
      this.root.classList.remove("spec-on");
      this.el.specBtn.classList.remove("on");
      return;
    }
    if (!this.spectrum && window.WebsdrSpectrum) {
      this.spectrum = WebsdrSpectrum.create(this.el.spec, () => (this.playing ? this.analyser : null), { mode: "bars" });
    }
    if (this.spectrum) this.spectrum.start();
  }

  /** Ein-/ausblendbare Signalanalyse. */
  toggleAnal() {
    if (!this.el.analHost || !window.WebsdrAudioAnalyzer) return;
    const on = !this.root.classList.contains("anal-on");
    if (on && !this.ensureAudioGraph()) return;
    this.root.classList.toggle("anal-on", on);
    this.el.analBtn.classList.toggle("on", on);
    this.el.analBtn.setAttribute("aria-pressed", String(on));
    this.el.analHost.hidden = !on;
    if (!this.audioAnal) {
      this.audioAnal = WebsdrAudioAnalyzer.create({
        host: this.el.analHost,
        getAnalyser: () => this.analyser,
        getPlaying: () => this.playing,
        t,
      });
    }
    if (this.audioAnal) this.audioAnal.setOpen(on);
  }

  applyStaticI18n() {
    const kind = this.root.querySelector(".p-kind");
    if (kind) kind.textContent = kindLabel(this.relay.kind);
    if (window.WebsdrI18n && WebsdrI18n.applyDom) WebsdrI18n.applyDom(this.root);
    if (this.audioAnal) this.audioAnal.applyI18n();
    this.lastDateText = "";
    this.renderCalendar();
    this.updateUi();
    this.dirty = true;
  }

  async init() {
    await this.loadIndex();
    // Start: Beginn der neuesten Aufnahme
    const last = this.hourStarts[this.hourStarts.length - 1];
    if (last !== undefined) {
      const recs = await this.getHour(last);
      this.t = recs.length ? recs[recs.length - 1].start : last;
    }
    this.dirty = true;
    this.updateUi();
    setInterval(() => this.refreshLive(), REFRESH_MS);
  }

  /** Alte Stunden-/Waveform-/Transkript-Caches begrenzen (Langzeit-Speicher). */
  pruneCaches() {
    const keep = new Set();
    const from = hourOf(this.t - this.span) - HOUR;
    const to = hourOf(this.t + this.span) + HOUR;
    const nowH = hourOf(Date.now());
    for (let hs = from; hs <= to; hs += HOUR) keep.add(hs);
    keep.add(nowH - HOUR);
    keep.add(nowH);
    keep.add(nowH + HOUR);
    for (const hs of [...this.hourCache.keys()]) {
      if (!keep.has(hs)) this.hourCache.delete(hs);
    }
    const visible = new Set();
    try {
      for (const r of this.visibleRecs() || []) {
        if (r && r.id) visible.add(r.id);
      }
    } catch (_) { /* ignore */ }
    if (this.current && this.current.id) visible.add(this.current.id);
    for (const id of [...this.wfCache.keys()]) {
      if (!visible.has(id)) this.wfCache.delete(id);
    }
    if (this._trCache) {
      for (const id of [...this._trCache.keys()]) {
        if (!visible.has(id) && (!this.current || this.current.id !== id)) {
          this._trCache.delete(id);
        }
      }
      while (this._trCache.size > 40) {
        const first = this._trCache.keys().next().value;
        this._trCache.delete(first);
      }
    }
    while (this.wfCache.size > 80) {
      const first = this.wfCache.keys().next().value;
      this.wfCache.delete(first);
    }
  }

  // ---------------------------------------------------------------- Daten

  /** Index + Stunden um „jetzt“ aktiv nachladen (unabhängig vom Zeichen-dirty). */
  async refreshLive() {
    if (this._refreshBusy) return;
    this._refreshBusy = true;
    try {
      await this.loadIndex();
      const now = Date.now();
      const want = new Set([hourOf(now) - HOUR, hourOf(now)]);
      // Sichtbare Stunden ebenfalls auffrischen, falls der Nutzer dort steht
      const from = hourOf(this.t - this.span / 2) - HOUR;
      const to = hourOf(this.t + this.span / 2) + HOUR;
      for (let hs = from; hs <= to; hs += HOUR) want.add(hs);
      // Am Live-Ende: aktuelle Stunde immer mitprüfen (neue Aufnahme nach Stopp-Punkt)
      if (this.playing && this.awaitingNext) {
        want.add(hourOf(this.t));
        want.add(hourOf(this.t) + HOUR);
      }
      await Promise.all([...want].map(hs => this.getHour(hs, true)));
      this.pruneCaches();
      this.dirty = true;
      // Play bleibt an: sobald eine neuere Aufnahme da ist, sofort starten
      if (this.playing && this.awaitingNext) {
        if (!this.group || this.group.active === this) {
          await this.continueAt(this.t);
        }
      }
    } finally {
      this._refreshBusy = false;
    }
  }

  async loadIndex() {
    const dj = await fetchJson(`data/${this.id}/days.json`, { bust: true });
    if (!dj) return;
    let hours = dj.hours;
    if (!hours) {
      // älteres Format ohne Stundenliste: aus den Tagesdateien ermitteln
      hours = {};
      for (const d of dj.days || []) {
        const dd = await fetchJson(`data/${this.id}/${d}.json`, { bust: true });
        hours[d] = dd ? Object.keys(dd.hours || {}) : [];
      }
    }
    const hs = [];
    for (const [d, list] of Object.entries(hours)) {
      for (const h of list) hs.push(Date.parse(`${d}T${h}:00:00Z`));
    }
    hs.sort((a, b) => a - b);
    this.hourStarts = hs;
    this.hourSet = new Set(hs);
    // Ortszeit-Offsets sind ganze Stunden → jede UTC-Stunde liegt in genau einem Ortstag
    this.localDays = new Set(hs.map(dayKey));
    // Kalender-Heatmap: belegte Stunden je Ortstag
    this.dayHours = new Map();
    for (const h of hs) { const k = dayKey(h); this.dayHours.set(k, (this.dayHours.get(k) || 0) + 1); }
    // Kalender-Heatmap: Aufnahmen je Tag aus data/activity.json (falls vorhanden)
    const act = await loadActivity();
    this.activity = act[this.id] || null;
    this.actMax = 0;
    if (this.activity) for (const v of Object.values(this.activity)) this.actMax = Math.max(this.actMax, v[0] || 0);
    await this.loadArchiveMeta();
    this.renderCalendar();
    this.dirty = true;
  }

  async loadArchiveMeta() {
    const brand = (typeof window !== "undefined" && window.WEBSDR_BRANDING) || {};
    if (!brand.day_restore_enabled) {
      this.archiveDays = new Set();
      this.restoredDays = new Set();
      return;
    }
    const [arch, rest] = await Promise.all([
      fetchJson("data/archive_days.json", { bust: true }),
      fetchJson("data/restores.json", { bust: true }),
    ]);
    const ad = new Set();
    const days = arch && arch.days && arch.days[this.id];
    if (Array.isArray(days)) days.forEach((d) => ad.add(String(d)));
    const rd = new Set();
    const now = new Date().toISOString();
    for (const e of (rest && rest.restores) || []) {
      if (!e || e.relay !== this.id) continue;
      if (String(e.expires_at || "") > now) rd.add(String(e.day));
    }
    for (const d of this.localDays) ad.delete(d);
    for (const d of rd) ad.delete(d);
    this.archiveDays = ad;
    this.restoredDays = rd;
  }

  ensureRestoreOverlay() {
    if (this._restoreOverlay) return this._restoreOverlay;
    const host = this.root.closest(".relay-group") || this.root;
    const overlay = document.createElement("div");
    overlay.className = "restore-overlay";
    overlay.hidden = true;
    overlay.innerHTML =
      '<div class="restore-dialog" role="dialog" aria-modal="true">' +
      '<p class="restore-msg"></p>' +
      '<div class="restore-actions">' +
      '<button type="button" class="btn restore-no"></button>' +
      '<button type="button" class="btn restore-yes"></button>' +
      "</div></div>";
    host.appendChild(overlay);
    this._restoreOverlay = overlay;
    this._restoreHost = host;
    return overlay;
  }

  confirmRestoreDay(day) {
    const overlay = this.ensureRestoreOverlay();
    const msg = overlay.querySelector(".restore-msg");
    const btnYes = overlay.querySelector(".restore-yes");
    const btnNo = overlay.querySelector(".restore-no");
    msg.textContent = t("player.restore_confirm");
    btnYes.textContent = t("common.yes");
    btnNo.textContent = t("common.no");
    overlay.hidden = false;
    if (this._restoreHost) this._restoreHost.classList.add("restore-open");

    return new Promise((resolve) => {
      const close = (ok) => {
        overlay.hidden = true;
        if (this._restoreHost) this._restoreHost.classList.remove("restore-open");
        btnYes.removeEventListener("click", onYes);
        btnNo.removeEventListener("click", onNo);
        overlay.removeEventListener("click", onBg);
        document.removeEventListener("keydown", onKey);
        resolve(ok);
      };
      const onYes = () => close(true);
      const onNo = () => close(false);
      const onBg = (e) => {
        if (e.target === overlay) close(false);
      };
      const onKey = (e) => {
        if (e.key === "Escape") close(false);
        if (e.key === "Enter") close(true);
      };
      btnYes.addEventListener("click", onYes);
      btnNo.addEventListener("click", onNo);
      overlay.addEventListener("click", onBg);
      document.addEventListener("keydown", onKey);
      btnYes.focus();
    });
  }

  async requestDayRestore(day) {
    const brand = (typeof window !== "undefined" && window.WEBSDR_BRANDING) || {};
    if (!brand.day_restore_enabled) {
      this.setInfo(t("player.restore_off"));
      return;
    }
    if (!(await this.confirmRestoreDay(day))) return;
    try {
      const res = await fetch("restore.php", fetchOpts({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ relay: this.id, day }),
        cache: "no-store",
      }));
      const data = await res.json().catch(() => ({}));
      if (res.status === 429 || data.error === "limit") {
        this.setInfo(t("player.restore_limit"));
        return;
      }
      if (!res.ok || !data.ok) {
        this.setInfo(t("player.restore_fail"));
        return;
      }
      this.setInfo(t("player.restore_queued"));
    } catch (_) {
      this.setInfo(t("player.restore_fail"));
    }
  }

  /** Aufnahmen einer UTC-Stunde (gecacht; laufende Stunden werden aufgefrischt). */
  getHour(hs, force = false) {
    if (!this.hourSet.has(hs)) return Promise.resolve([]);
    const old = this.hourCache.get(hs);
    if (old && !force) {
      // Nach Stundenende noch LIVE_KEEP_MS auf Upload-Nachzügler prüfen
      const finished = hs + HOUR < Date.now() - LIVE_KEEP_MS;
      if (!old.recs || finished || Date.now() - old.at < LIVE_HOUR_MAX_AGE) return old.promise;
    }
    const d = new Date(hs);
    const day = d.toISOString().slice(0, 10);
    const entry = { at: Date.now(), recs: old ? old.recs : null, promise: null };
    entry.promise = fetchJson(
      `data/${this.id}/${day}/${pad(d.getUTCHours())}.json`,
      { bust: true }
    ).then(j => {
      const recs = ((j && j.recordings) || [])
        .map(e => this.makeRec(e, day))
        .filter(r => Number.isFinite(r.start))
        .sort((a, b) => a.start - b.start);
      entry.recs = recs;
      this.dirty = true;
      return recs;
    });
    this.hourCache.set(hs, entry);
    return entry.promise;
  }

  makeRec(e, day) {
    const start = parseTime(e.start_utc);
    let dur = (+e.duration_s || 0) * 1000;
    if (!dur && e.end_utc) dur = parseTime(e.end_utc) - start;
    const base = `rec/${this.id}/${day}`;
    const mp3Path = e.mp3_url || `${base}/${e.mp3}`;
    const wfPath = e.waveform_url || (e.waveform ? `${base}/${e.waveform}` : "");
    const trPath = e.transcript_url || (e.transcript ? `${base}/${e.transcript}` : "");
    return {
      id: e.id,
      start,
      end: start + Math.max(dur, 1),
      dur: dur / 1000,
      mp3: mediaUrl(mp3Path),
      wf: wfPath ? mediaUrl(wfPath) : "",
      transcript: trPath ? mediaUrl(trPath) : "",
      transcriptShort: e.transcript_short || "",
      file: e.mp3,
    };
  }

  cachedRecs(hs) {
    const c = this.hourCache.get(hs);
    return (c && c.recs) || [];
  }

  /** Aufnahmen im sichtbaren Bereich; lädt fehlende Stunden (inkl. davor/danach) nach. */
  visibleRecs() {
    const from = hourOf(this.t - this.span / 2) - HOUR;  // Stunde davor: lange Aufnahmen ragen hinein
    const to = hourOf(this.t + this.span / 2) + HOUR;    // Stunde danach im Hintergrund vorladen
    const out = [];
    for (let hs = from; hs <= to; hs += HOUR) {
      this.getHour(hs);
      out.push(...this.cachedRecs(hs));
    }
    return out;
  }

  /** Aufnahme, in der der Zeitpunkt liegt (aus dem Cache). */
  recAt(t) {
    for (const hs of [hourOf(t), hourOf(t) - HOUR]) {
      const r = this.cachedRecs(hs).find(r => r.start <= t && t <= r.end);
      if (r) return r;
    }
    return null;
  }

  /** Erste Aufnahme, die nach `after` beginnt – auch über Tage hinweg. */
  async nextRec(after) {
    const h0 = hourOf(after);
    for (const hs of this.hourStarts) {
      if (hs < h0) continue;
      const r = (await this.getHour(hs)).find(r => r.start > after);
      if (r) return r;
    }
    return null;
  }

  /** Letzte Aufnahme, die vor `before` beginnt. */
  async prevRec(before) {
    for (let i = this.hourStarts.length - 1; i >= 0; i--) {
      const hs = this.hourStarts[i];
      if (hs > before) continue;
      const recs = await this.getHour(hs);
      for (let k = recs.length - 1; k >= 0; k--) if (recs[k].start < before) return recs[k];
    }
    return null;
  }

  waveform(rec) {
    const c = this.wfCache.get(rec.id);
    if (c !== undefined) return typeof c === "object" ? c : null;
    if (!rec.wf) { this.wfCache.set(rec.id, "error"); return null; }
    this.wfCache.set(rec.id, "loading");
    // ?v=: Waveform-Dateien werden lange gecacht; bei neuem Format Version erhöhen
    fetch(rec.wf + (rec.wf.includes("?") ? "&" : "?") + "v=" + WAVEFORM_VERSION, fetchOpts())
      .then(r => (r.ok ? r.json() : null)).then(j => {
      if (!j || !Array.isArray(j.min)) throw new Error();
      // Effektivwert je Abschnitt; ältere Dateien ohne rms: aus Min/Max abschätzen
      const rms = Array.isArray(j.rms) && j.rms.length === j.min.length
        ? j.rms
        : j.min.map((lo, i) => (j.max[i] - lo) * 0.2);
      this.wfCache.set(rec.id, { rms, n: rms.length });
      this.dirty = true;
    }).catch(() => this.wfCache.set(rec.id, "error"));
    return null;
  }

  // ---------------------------------------------------------------- Wiedergabe

  async togglePlay() {
    // Play beim stummen Partner: Ton wechselt hierher, die Zeit läuft weiter
    if (this.activate()) return this.play();
    if (this.playing) this.pause();
    else await this.play();
  }

  /**
   * Gekoppelte Player: dieser wird der mit Ton, übernimmt Zeit und Play-Zustand.
   * Liefert true, wenn umgeschaltet wurde.
   */
  activate() {
    const g = this.group;
    if (!g || g.active === this) return false;
    const old = g.active;
    this.t = old.t;
    this.playing = old.playing;
    if (old.anim) { cancelAnimationFrame(old.anim); old.anim = null; }
    clearTimeout(old.wheelTimer);
    clearTimeout(old.gapHoldTimer);
    old.gapHoldTimer = null;
    old.playing = false;
    old.scrubbing = false;
    old.drag = null;
    old.clock = null;
    old.audio.pause();
    g.active = this;
    for (const m of g.members) { m.dirty = true; m.updateUi(); }
    return true;
  }

  /** Andere Relais anhalten (gekoppelte Ausgabe/Eingabe bleibt synchron). */
  silenceOthers() {
    for (const p of window.relayPlayers || []) {
      if (p === this) continue;
      if (this.group && p.group === this.group) continue;
      if (!p.playing && !p.scrubbing && !p.clock && p.audio.paused) continue;
      if (p.anim) { cancelAnimationFrame(p.anim); p.anim = null; }
      clearTimeout(p.wheelTimer);
      clearTimeout(p.gapHoldTimer);
      p.gapHoldTimer = null;
      p.playing = false;
      p.awaitingNext = false;
      p.scrubbing = false;
      p.drag = null;
      p.clock = null;
      p.pinch = null;
      p.pointers.clear();
      p.el.tl.classList.remove("dragging");
      p.audio.pause();
      p.updateUi();
    }
  }

  pause() {
    this.playing = false;
    this.awaitingNext = false;
    clearTimeout(this.gapHoldTimer);
    this.gapHoldTimer = null;
    this.clock = null;
    this.audio.pause();
    this.updateUi();
  }

  /** Ab der Markerposition spielen; in einer Lücke die nächste Aufnahme wählen. */
  async play() {
    this.silenceOthers();
    this.playing = true;
    this.awaitingNext = false;
    this.updateUi();
    await this.continueAt(this.t);
  }

  /**
   * Wiedergabe bei Zeitpunkt t fortsetzen. Eigene Aufnahme → mit Ton; hat nur der
   * gekoppelte Partner dort eine Aufnahme → still weiterlaufen; sonst zur nächsten
   * Aufnahme (in der Gruppe: der nächsten von Ausgabe oder Eingabe).
   */
  async continueAt(t) {
    const members = this.group ? this.group.members : [this];
    await Promise.all(members.flatMap(m => [m.getHour(hourOf(t)), m.getHour(hourOf(t) - HOUR)]));
    if (!this.playing) return;  // inzwischen pausiert
    const live = m => { const r = m.recAt(t); return r && t < r.end - 50 ? r : null; };
    const own = live(this);
    if (own) {
      this.t = t;
      this.startRec(own, (t - own.start) / 1000);
      return;
    }
    if (members.some(m => m !== this && live(m))) {
      this.t = t;
      this.startClock();
      return;
    }
    const nexts = await Promise.all(members.map(m => m.nextRec(t)));
    if (!this.playing) return;
    const n = nexts.filter(Boolean).sort((a, b) => a.start - b.start)[0];
    if (!n) {
      // Kein Stop: Play-Wunsch behalten und auf neue Aufnahme warten (refreshLive)
      this.awaitingNext = true;
      this.current = null;
      this.clock = null;
      this.audio.pause();
      try { this.audio.removeAttribute("src"); this.audio.load(); } catch (_) {}
      delete this.audio.dataset.id;
      this.t = t;
      this.setInfo(t("player.awaiting_next"));
      this.updateUi();
      return;
    }
    this.awaitingNext = false;
    return this.continueAt(n.start);
  }

  startClock() {
    this.audio.pause();
    this.clock = { wall: performance.now(), t: this.t };
    this.dirty = true;
    this.updateUi();
  }

  /** Stilles Weiterlaufen: eigene Aufnahme erreicht → Ton; Partner fertig → nächste suchen. */
  tickClock() {
    const t = this.clock.t + (performance.now() - this.clock.wall);
    this.t = t;
    this.dirty = true;
    const own = this.recAt(t);
    const partnerBusy = this.group.members.some(m => {
      if (m === this) return false;
      const r = m.recAt(t);
      return r && t < r.end - 50;
    });
    if ((own && t < own.end - 50) || !partnerBusy) {
      this.clock = null;
      this.continueAt(t);
    }
  }

  startRec(rec, offsetS) {
    const a = this.audio;
    this.clock = null;
    this.awaitingNext = false;
    this.current = rec;
    this.internalAudio = true;
    if (a.dataset.id !== rec.id) {
      a.src = rec.mp3;
      a.dataset.id = rec.id;
    }
    const seek = () => {
      try { a.currentTime = Math.max(0, offsetS); } catch (_) { /* noch nicht bereit */ }
    };
    if (a.readyState >= 1) seek();
    else a.addEventListener("loadedmetadata", seek, { once: true });
    a.play().then(() => {
      this.internalAudio = false;
      // inzwischen Pause gedrückt, während die MP3 noch lud
      if (!this.playing) a.pause();
    }).catch(err => {
      this.internalAudio = false;
      if (err.name === "AbortError") return;
      this.playing = false;
      // Browser erlauben Ton erst nach einem Klick/Tipp auf die Seite (Mausrad zählt nicht)
      this.setInfo(err.name === "NotAllowedError"
        ? t("player.click_timeline")
        : t("marks.play_fail"));
      this.updateUi();
    });
    this.dirty = true;
    this.updateUi();
  }

  /** Aufnahme zu Ende: Lücke überspringen und die nächste starten (auch am nächsten Tag). */
  async onEnded() {
    const cur = this.current;
    if (!cur || !this.playing || this.scrubbing) return;
    await this.continueAt(cur.end);
  }

  /** Bezugsaufnahme für Vor/Zurück/Download. */
  selected() {
    const r = this.recAt(this.t);
    if (r) return r;
    return this.playing ? this.current : null;
  }

  async jumpPrev() {
    this.activate();
    const cur = this.selected();
    // Mehr als 3 s in einer Aufnahme: erst an deren Anfang, sonst zur vorherigen
    if (cur && this.t - cur.start > 3000) return this.goTo(cur);
    const r = await this.prevRec(cur ? cur.start : this.t);
    if (r) this.goTo(r);
  }

  async jumpNext() {
    this.activate();
    const cur = this.selected();
    const r = await this.nextRec(cur ? cur.start : this.t);
    if (r) this.goTo(r);
  }

  /** Ans Live-Ende: Marker auf jetzt (aktuelle Zeit). */
  async jumpLive() {
    this.activate();
    await this.loadIndex();
    const now = Date.now();
    this.t = now;
    this.current = null;
    this.awaitingNext = false;
    await Promise.all([this.getHour(hourOf(now) - HOUR), this.getHour(hourOf(now))]);
    const at = this.recAt(now);
    if (at) this.current = at;
    this.dirty = true;
    if (this.playing) {
      await this.continueAt(now);
    } else {
      this.updateUi();
    }
    // Gekoppelte Eingabe/Ausgabe mitziehen
    if (this.group) {
      for (const m of this.group.members) {
        if (m === this) continue;
        m.t = now;
        m.current = m.recAt(now);
        m.dirty = true;
        m.updateUi();
      }
    }
  }

  goTo(rec) {
    this.t = rec.start;
    this.current = rec;
    this.dirty = true;
    if (this.playing) this.startRec(rec, 0);
    else this.updateUi();
  }

  download() {
    if (!downloadAllowed()) return;
    const r = this.selected() || this.current;
    if (!r) return;
    const raw = String(r.mp3 || "").replace(/^\.\//, "").replace(/^\/+/, "");
    if (!raw) return;
    const eo = parentOriginCanon();
    let href = "";
    try {
      const u = raw.indexOf("media.php") >= 0
        ? new URL(raw, window.location.href)
        : new URL("media.php", window.location.href);
      if (raw.indexOf("media.php") < 0) {
        u.searchParams.set("f", raw.split("?")[0].split("#")[0]);
      }
      u.searchParams.set("download", "1");
      if (eo) u.searchParams.set("eo", eo);
      if (accessProtected() && _playerAuthToken && !u.searchParams.get("auth")) {
        u.searchParams.set("auth", _playerAuthToken);
      }
      // Immer relativer media.php-Link (gleicher Ordner wie der Player)
      href = "media.php?" + u.searchParams.toString();
    } catch (_) {
      href = "media.php?f=" + encodeURIComponent(raw) + "&download=1"
        + (eo ? "&eo=" + encodeURIComponent(eo) : "")
        + (accessProtected() && _playerAuthToken ? "&auth=" + encodeURIComponent(_playerAuthToken) : "");
    }
    const name = r.file || `${r.id}.mp3`;
    this.setInfo(t("player.download_start", "Download wird vorbereitet …"));
    this.infoUntil = Date.now() + 8000;
    // fetch+Blob: zuverlässiger als <a download> (Bearer-Auth, Fehler sichtbar)
    fetch(href, fetchOpts({ cache: "no-store" }))
      .then(async (res) => {
        if (!res.ok) {
          let err = "http_" + res.status;
          try {
            const j = await res.json();
            if (j && j.error) err = String(j.error);
          } catch (_) { /* ignore */ }
          throw new Error(err);
        }
        const ct = (res.headers.get("content-type") || "").toLowerCase();
        if (ct.indexOf("json") >= 0) throw new Error("download_denied");
        return res.blob();
      })
      .then((blob) => {
        if (!blob || blob.size < 32) throw new Error("empty");
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = name;
        a.rel = "noopener";
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
        this.setInfo(t("player.download_ok", "Download gestartet."));
        this.infoUntil = Date.now() + 4000;
      })
      .catch((e) => {
        const code = (e && e.message) ? String(e.message) : "fail";
        if (code === "download_denied" || code === "http_403") {
          this.setInfo(t("player.download_denied", "Download nicht erlaubt."));
        } else if (code === "auth" || code === "http_401") {
          this.setInfo(t("player.login_needed", "Anmeldung erforderlich."));
        } else {
          this.setInfo(t("player.download_fail", "Download fehlgeschlagen."));
        }
        this.infoUntil = Date.now() + 5000;
      });
  }

  /** Aufnahme unter dem Marker (oder die gerade gespielte) markieren/entfernen. */
  toggleMark() {
    const r = this.selected() || this.current;
    if (!r || typeof Marks === "undefined") return;
    if (typeof Marks.storageAllowed === "function" && !Marks.storageAllowed()) {
      this.setInfo(t("consent.marks_blocked", "Markieren erfordert Cookie-Zustimmung"));
      if (window.WebsdrConsent && typeof window.WebsdrConsent.show === "function") {
        window.WebsdrConsent.show();
      }
      return;
    }
    Marks.toggle({
      id: r.id,
      relay_id: this.id,
      relay_name: this.relay.name || this.id,
      kind: this.relay.kind || "output",
      start: r.start,
      dur: r.dur,
      mp3: r.mp3,
      file: r.file || `${r.id}.mp3`,
    });
    this.dirty = true;
    this.updateUi();
  }

  // ---------------------------------------------------------------- Zeitleiste bedienen

  get msPerPx() {
    return this.span / Math.max(1, this.el.tl.clientWidth);
  }

  // ---------------------------------------------------------------- Zoom

  /** Sichtbaren Zeitraum setzen (1 min … 24 h); gezoomt wird um den Marker. */
  setSpan(span, fromGroup = false) {
    this.span = Math.min(MAX_SPAN, Math.max(MIN_SPAN, span));
    if (this.group && !fromGroup) {
      for (const m of this.group.members) if (m !== this) m.setSpan(this.span, true);
    }
    const s = this.span;
    let label;
    if (s < MIN) label = `${Math.round(s / 1000)}${t("player.dur_s")}`;
    else if (s < 2 * HOUR) label = `${Math.round(s / MIN)}${t("player.dur_min")}`;
    else label = `${(Math.round(s / HOUR * 10) / 10).toString().replace(".", ",")} h`;
    this.el.zoomLabel.textContent = label;
    this.el.zoomIn.disabled = s <= MIN_SPAN;
    this.el.zoomOut.disabled = s >= MAX_SPAN;
    this.dirty = true;
  }

  /** Zoom-Tasten: zur nächsten Stufe (dir > 0 = hineinzoomen). */
  zoomStep(dir) {
    const s = this.span;
    const next = dir > 0
      ? [...ZOOM_STEPS].reverse().find(z => z < s * 0.99)
      : ZOOM_STEPS.find(z => z > s * 1.01);
    if (next) this.setSpan(next);
  }

  /** Benutzer bewegt die Zeitleiste: Wiedergabe startet automatisch. */
  beginScrub() {
    this.activate();
    this.silenceOthers();
    this.scrubbing = true;
    clearTimeout(this.gapHoldTimer);
    this.gapHoldTimer = null;
    this.clock = null;
    this.lastScrubT = this.t;
    if (this.anim) cancelAnimationFrame(this.anim);
    if (!this.playing) {
      this.playing = true;
      this.infoText = "";
      this.updateUi();
    }
  }

  /**
   * Während des Verschiebens bei laufender Wiedergabe: immer das spielen, was
   * unter dem Marker liegt; in einer Lücke ist es still.
   */
  followScrub() {
    const now = performance.now();
    if (this.lastScrubSeek && now - this.lastScrubSeek < 120) return;
    const a = this.audio;
    const r = this.recAt(this.t);
    if (!r) {
      if (!a.paused) a.pause();
      return;
    }
    const offset = (this.t - r.start) / 1000;
    const sameRec = this.current && this.current.id === r.id && a.dataset.id === r.id;
    // Zeitleiste steht still (Maus gedrückt, aber nicht bewegt): einfach weiterlaufen lassen
    if (sameRec && !a.paused && Math.abs(this.t - this.lastScrubT) < 300) return;
    this.lastScrubSeek = now;
    this.lastScrubT = this.t;
    this.startRec(r, offset);
  }

  /** Nach dem Verschieben: sanft einrasten, dann ggf. an der neuen Stelle weiterspielen. */
  settle() {
    // vor dem Beginn großzügig einrasten, innerhalb der Aufnahme nur ganz am Anfang,
    // damit jede Stelle einer Aufnahme erreichbar bleibt
    const tolBefore = SNAP_PX * this.msPerPx;
    const tolInside = Math.min(tolBefore, SNAP_INSIDE_MS);
    let target = null;
    for (const r of this.visibleRecs()) {
      const d = r.start - this.t;
      const ok = d >= 0 ? d <= tolBefore : -d <= tolInside;
      if (ok && (target === null || Math.abs(d) < Math.abs(target - this.t))) target = r.start;
    }
    if (target !== null && this.recAt(this.t) && this.recAt(this.t).start !== target) target = null;
    const done = () => {
      this.scrubbing = false;
      const r = this.recAt(this.t);
      if (r) {
        // direkt auf einer MP3: sofort abspielen wie bisher
        this.current = r;
        if (this.playing) this.play();
        this.updateUi();
        return;
      }
      // in einer Lücke: kurz halten, damit man (bes. am Handy) weiter zurückschieben kann,
      // bevor zur nächsten Aufnahme gesprungen wird
      if (this.playing) {
        clearTimeout(this.gapHoldTimer);
        this.gapHoldTimer = setTimeout(() => {
          this.gapHoldTimer = null;
          if (!this.playing || this.scrubbing || this.drag) return;
          this.play();
        }, GAP_HOLD_MS);
      }
      this.updateUi();
    };
    if (target === null) return done();
    const from = this.t;
    const t0 = performance.now();
    const step = now => {
      const k = Math.min(1, (now - t0) / 160);
      this.t = from + (target - from) * (1 - Math.pow(1 - k, 3));
      this.dirty = true;
      if (k < 1) this.anim = requestAnimationFrame(step);
      else { this.anim = null; done(); }
    };
    this.anim = requestAnimationFrame(step);
  }

  /** Abstand zweier Finger (für Pinch-Zoom). */
  pinchDist(a, b) {
    return Math.max(20, Math.hypot(a.x - b.x, a.y - b.y));
  }

  onPointerDown(e) {
    if (e.button !== 0) return;
    this.activate();
    this.el.tl.setPointerCapture(e.pointerId);
    this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (this.pointers.size === 2) {
      // zweiter Finger: Ziehen abbrechen, stattdessen zoomen
      const [a, b] = [...this.pointers.values()];
      this.pinch = { dist: this.pinchDist(a, b), span: this.span };
      if (this.drag) {
        this.t = this.drag.t0;
        if (this.drag.startedPlay) { this.playing = false; this.audio.pause(); }
        this.drag = null;
      }
      this.scrubbing = false;
      this.el.tl.classList.remove("dragging");
      this.updateUi();
      return;
    }
    if (this.pinch) return;
    this.el.tl.classList.add("dragging");
    this.drag = { x: e.clientX, t0: this.t, moved: false, startedPlay: !this.playing };
    this.beginScrub();
  }

  onPointerMove(e) {
    if (this.pointers.has(e.pointerId)) this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (this.pinch && this.pointers.size === 2) {
      const [a, b] = [...this.pointers.values()];
      this.setSpan(this.pinch.span * this.pinch.dist / this.pinchDist(a, b));
      return;
    }
    if (!this.drag) return;
    const dx = e.clientX - this.drag.x;
    if (Math.abs(dx) > 3) this.drag.moved = true;
    if (!this.drag.moved) return;
    this.t = this.drag.t0 - dx * this.msPerPx;
    this.dirty = true;
  }

  onPointerUp(e) {
    this.pointers.delete(e.pointerId);
    if (this.pinch) {
      if (this.pointers.size === 0) this.pinch = null;
      return;
    }
    if (!this.drag) return;
    this.el.tl.classList.remove("dragging");
    if (!this.drag.moved && e.type === "pointerup") {
      // einfacher Klick: angeklickte Zeit unter den Marker holen
      const rect = this.el.tl.getBoundingClientRect();
      this.t = this.drag.t0 + (e.clientX - rect.left - rect.width / 2) * this.msPerPx;
    }
    this.drag = null;
    this.dirty = true;
    this.settle();
  }

  onWheel(e) {
    e.preventDefault();
    const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? this.el.tl.clientWidth : 1;
    if (e.ctrlKey) {
      // Strg + Mausrad (und Touchpad-Pinch, den Browser als Strg+Rad melden): zoomen
      this.setSpan(this.span * Math.exp(e.deltaY * unit * 0.002));
      return;
    }
    const delta = (Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY) * unit;
    if (!this.scrubbing) this.beginScrub();
    // gedämpft: eine Mausrad-Raste (100 px) ≈ 2 Minuten statt 6–7 Minuten
    this.t += delta * this.msPerPx * WHEEL_FACTOR;
    this.dirty = true;
    clearTimeout(this.wheelTimer);
    this.wheelTimer = setTimeout(() => this.settle(), 250);
  }

  // ---------------------------------------------------------------- Kalender

  shiftMonth(delta) {
    let { y, m } = this.calMonth;
    m += delta;
    if (m < 1) { m = 12; y--; }
    if (m > 12) { m = 1; y++; }
    this.calMonth = { y, m };
    this.renderCalendar();
  }

  /** Handy: Kalender über der Zeitleiste auf-/zuklappen (Desktop: immer sichtbar). */
  setCalOpen(open) {
    this.root.classList.toggle("cal-open", open);
    this.el.calToggle.setAttribute("aria-expanded", String(open));
  }

  /** Tag gewählt: Zeitleiste auf 00:00 Uhr dieses Tages. */
  /**
   * Tag gewählt: Marker auf die aktuelle Uhrzeit an diesem Tag; kommt danach an dem
   * Tag keine Aufnahme mehr, auf die letzte Aufnahme des Tages (heute: die neueste).
   */
  async selectDay(y, m, d) {
    this.activate();
    this.setCalOpen(false);
    if (this.playing) this.pause();
    this.current = null;
    const now = zparts(Date.now());
    let target = localMidnight(y, m, d) + ((now.h * 60 + now.mi) * 60 + now.s) * 1000;
    const day = `${y}-${pad(m)}-${pad(d)}`;
    if (dayKey(target) !== day) target = localMidnight(y, m, d);  // Zeitumstellung
    this.t = target;
    this.dirty = true;
    this.updateUi();

    const [prev, next] = await Promise.all([this.prevRec(target + 1), this.nextRec(target)]);
    if (this.t !== target) return;  // inzwischen bewegt
    const laterToday = next && dayKey(next.start) === day;
    if (!laterToday && prev && dayKey(prev.start) === day && prev.end < target) {
      this.t = prev.start;
      this.current = prev;
      this.dirty = true;
      this.updateUi();
    }
  }

  renderCalendar() {
    const sel = zparts(this.t);
    if (!this.calMonth) this.calMonth = { y: sel.y, m: sel.m };
    const { y, m } = this.calMonth;
    this.el.calTitle.textContent = `${monthName(m)} ${y}`;

    const grid = this.el.calGrid;
    grid.textContent = "";
    for (let wi = 0; wi < 7; wi++) {
      const s = document.createElement("span");
      s.className = "wd";
      s.textContent = weekdayName(wi);
      grid.appendChild(s);
    }
    const firstWd = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;  // Montag = 0
    for (let i = 0; i < firstWd; i++) grid.appendChild(document.createElement("span"));

    const days = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const today = dayKey(Date.now());
    const selKey = dayKey(this.t);
    for (let d = 1; d <= days; d++) {
      const key = `${y}-${pad(m)}-${pad(d)}`;
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = d;
      if (this.restoredDays.has(key)) {
        b.classList.add("restored");
        b.title = t("player.restored_day");
      } else if (this.localDays.has(key)) {
        b.classList.add("has", "heat");
        const a = this.activity && this.activity[key];
        if (a && this.actMax > 0) {
          b.style.setProperty("--heat", (Math.log1p(a[0]) / Math.log1p(this.actMax)).toFixed(2));
          b.title = t("player.heat_title", { n: a[0], min: Math.max(1, Math.round(a[1] / 60)) });
        } else {
          const hn = (this.dayHours && this.dayHours.get(key)) || 1;
          b.style.setProperty("--heat", Math.min(1, hn / 24).toFixed(2));
          b.title = `${t("player.has_recordings")} · ${hn} h`;
        }
      } else if (this.archiveDays.has(key)) {
        b.classList.add("archive");
        b.title = t("player.archive_day");
      }
      if (key === today) b.classList.add("today");
      if (key === selKey) b.classList.add("sel");
      b.addEventListener("click", () => {
        if (this.archiveDays.has(key) && !this.localDays.has(key) && !this.restoredDays.has(key)) {
          this.requestDayRestore(key);
          return;
        }
        this.selectDay(y, m, d);
      });
      grid.appendChild(b);
    }
    this.shownDay = selKey;
  }

  // ---------------------------------------------------------------- Anzeige

  setInfo(text) {
    this.infoText = text;
    this.infoUntil = Date.now() + 3000;
    this.updateUi();
  }

  updateUi() {
    this.root.classList.toggle("playing", this.playing);
    if (this.group) {
      const active = this.group.active === this;
      this.root.classList.toggle("muted", !active);
      this.el.sound.hidden = false;
      this.el.sound.textContent = active ? t("player.sound_on") : t("player.sound_off");
      this.el.sound.title = active ? t("player.sound_title") : t("player.sound_partner");
    }
    const playLabel = this.playing ? t("player.pause") : t("player.play");
    this.el.play.title = playLabel;
    this.el.play.setAttribute("aria-label", playLabel);
    const has = this.hourStarts.length > 0;
    this.el.prev.disabled = !has;
    this.el.next.disabled = !has;
    this.el.play.disabled = !has;
    this.el.empty.hidden = has;

    const r = this.scrubbing ? null : this.selected();
    this.el.dl.disabled = !r;
    const marksOk = !window.WebsdrConsent || window.WebsdrConsent.allowed();
    this.el.mark.disabled = !r;
    this.el.mark.classList.toggle("consent-blocked", Boolean(r && !marksOk));
    const marked = Boolean(r && marksOk && typeof Marks !== "undefined" && Marks.has(r.id));
    this.el.mark.classList.toggle("marked", marked);
    this.el.mark.setAttribute("aria-pressed", String(marked));
    this.el.mark.title = !marksOk
      ? t("consent.marks_blocked", "Markieren erfordert Cookie-Zustimmung")
      : (marked ? t("player.unmark") : t("player.mark_title"));
    this.el.markLabel.textContent = marked ? t("player.marked") : t("player.mark");
    if (this.infoText && Date.now() < this.infoUntil) this.el.info.textContent = this.infoText;
    else if (r) this.el.info.textContent = t("player.rec_info", { clock: fmtClock(r.start), dur: fmtDur(r.dur) });
    else this.el.info.textContent = has ? t("player.no_rec_here") : "";
    this.updateTranscriptMarquee();
  }

  _stopTranscriptMarquee() {
    if (this._trRaf) {
      cancelAnimationFrame(this._trRaf);
      this._trRaf = 0;
    }
    this._trLastTick = 0;
    this._trShown = "";
    this._trSegKey = "";
    this._trSegStart = 0;
    this._trSegEnd = 0;
    this._trMode = "";
    this._trX = 0;
    this._trFreeUntil = 0;
    const box = this.el.trBox;
    const span = this.el.trText;
    if (span) {
      span.textContent = "";
      span.style.transform = "translateX(0)";
    }
    if (box) box.hidden = true;
  }

  /** Fortschritt 0…1 im aktuellen Segment → X-Position (rechts rein, links raus). */
  _transcriptProgressX(boxW, textW, progress) {
    const p = Math.max(0, Math.min(1, progress));
    const travel = Math.max(1, boxW + textW);
    return boxW - p * travel;
  }

  _ensureTranscriptMarqueeTick() {
    if (this._trRaf) return;
    this._trLastTick = 0;
    const step = (now) => {
      this._trRaf = 0;
      const box = this.el.trBox;
      const span = this.el.trText;
      if (!box || !span || box.hidden || !this._trShown) return;

      if (this._trMode === "sync") {
        // Jedes Frame an Audio/Playhead – unabhängig vom Timeline-Throttle (~80 ms)
        let offsetS = 0;
        const r = this.current;
        const a = this.audio;
        if (r && this.playing && a && !a.paused && !a.seeking && a.readyState >= 2) {
          offsetS = Math.max(0, a.currentTime);
        } else if (r) {
          offsetS = Math.max(0, (this.t - r.start) / 1000);
        }
        const dur = Math.max(0.05, this._trSegEnd - this._trSegStart);
        const progress = (offsetS - this._trSegStart) / dur;
        if (progress > 1.05) {
          // Segment vorbei – nächstes Update räumt auf / wechselt
          this._trRaf = requestAnimationFrame(step);
          return;
        }
        const boxW = box.clientWidth || 0;
        const textW = span.offsetWidth || 0;
        this._trX = this._transcriptProgressX(boxW, textW, progress);
        span.style.transform = `translateX(${this._trX}px)`;
        this._trRaf = requestAnimationFrame(step);
        return;
      }

      // Fallback ohne Segmente: feste Lesegeschwindigkeit, Deadline aus Textlänge
      const last = this._trLastTick || now;
      this._trLastTick = now;
      const dt = Math.min(0.05, Math.max(0, (now - last) / 1000));
      const textW = span.offsetWidth || 0;
      const boxW = box.clientWidth || 0;
      const remainMs = Math.max(0, (this._trFreeUntil || 0) - now);
      const remainPx = Math.max(0, this._trX + textW);
      const speed = remainMs > 40 ? remainPx / (remainMs / 1000) : 90;
      this._trX -= Math.max(36, Math.min(220, speed)) * dt;
      span.style.transform = `translateX(${this._trX}px)`;
      if (this._trX + textW <= 0 || (this._trFreeUntil && now >= this._trFreeUntil)) {
        this._stopTranscriptMarquee();
        return;
      }
      this._trRaf = requestAnimationFrame(step);
    };
    this._trRaf = requestAnimationFrame(step);
  }

  /**
   * Segment an Playhead koppeln: Textwechsel sofort, Scroll-Position = Anteil start…end.
   */
  _applySyncedTranscript(line, startS, endS, offsetS, forceRestart) {
    const box = this.el.trBox;
    const span = this.el.trText;
    if (!box || !span) return;
    const text = String(line || "").trim();
    if (!text) {
      this._stopTranscriptMarquee();
      return;
    }
    const a = Math.max(0, +startS || 0);
    let b = Math.max(a + 0.05, +endS || a);
    // Sehr kurze Segmente etwas strecken, damit der Text lesbar bleibt
    if (b - a < 1.2) b = a + 1.2;
    const key = `${a.toFixed(2)}|${b.toFixed(2)}|${text}`;
    const changed = forceRestart || key !== this._trSegKey || this._trMode !== "sync";
    box.hidden = false;
    span.style.animation = "none";
    if (changed) {
      span.textContent = text;
      this._trShown = text;
      this._trSegKey = key;
      this._trMode = "sync";
    }
    this._trSegStart = a;
    this._trSegEnd = b;
    const dur = Math.max(0.05, b - a);
    const progress = (offsetS - a) / dur;
    const boxW = box.clientWidth || 0;
    const textW = span.offsetWidth || 0;
    this._trX = this._transcriptProgressX(boxW, textW, progress);
    span.style.transform = `translateX(${this._trX}px)`;
    this._ensureTranscriptMarqueeTick();
  }

  /** Kurztext ohne Segmente: einmal von rechts durchlaufen (Dauer ~ Textlänge). */
  _startFreeTranscript(line, forceRestart) {
    const box = this.el.trBox;
    const span = this.el.trText;
    if (!box || !span) return;
    const text = String(line || "").trim();
    if (!text) {
      this._stopTranscriptMarquee();
      return;
    }
    if (!forceRestart && this._trMode === "free" && text === this._trShown) {
      this._ensureTranscriptMarqueeTick();
      return;
    }
    box.hidden = false;
    span.style.animation = "none";
    span.textContent = text;
    this._trShown = text;
    this._trSegKey = "";
    this._trMode = "free";
    const boxW = box.clientWidth || 0;
    this._trX = boxW;
    span.style.transform = `translateX(${this._trX}px)`;
    // ~13 Zeichen/s Lesetempo, mind. 4 s / max. 45 s
    const secs = Math.max(4, Math.min(45, text.length / 13));
    this._trFreeUntil = performance.now() + secs * 1000;
    this._trLastTick = 0;
    this._ensureTranscriptMarqueeTick();
  }

  /** Transkript-Laufschrift: Segment-Scroll exakt an Playhead, sonst Kurztext. */
  updateTranscriptMarquee() {
    const box = this.el.trBox;
    const span = this.el.trText;
    if (!box || !span) return;
    const showTr = !(window.WEBSDR_BRANDING && window.WEBSDR_BRANDING.show_transcripts === false);
    if (!showTr) {
      this._stopTranscriptMarquee();
      return;
    }
    const r = this.current || this.selected();
    if (!r || (!r.transcript && !r.transcriptShort)) {
      this._stopTranscriptMarquee();
      return;
    }
    const forceRestart = Boolean(this.scrubbing || this.drag);
    const apply = (data) => {
      if (!data) {
        this._stopTranscriptMarquee();
        return;
      }
      const offsetS = Math.max(0, (this.t - r.start) / 1000);
      const segs = Array.isArray(data.segments) ? data.segments : [];
      let active = null;
      for (const s of segs) {
        const a = +s.start_s || 0;
        const b = +s.end_s || a;
        const t = String(s.text || "").trim();
        if (!t) continue;
        // Knappes Fenster um die gesprochene Zeit – kein 12-s-Nachlauf mehr
        if (offsetS >= a - 0.12 && offsetS <= b + 0.2) {
          active = { text: t, start: a, end: Math.max(a + 0.05, b) };
          break;
        }
      }
      if (!active && segs.length) {
        // Kurze Lücke: letztes Segment noch zu Ende scrollen lassen (max. ~0,8 s)
        let lastPast = null;
        let nextUp = null;
        for (const s of segs) {
          const a = +s.start_s || 0;
          const b = +s.end_s || a;
          const t = String(s.text || "").trim();
          if (!t) continue;
          if (b <= offsetS) lastPast = { text: t, start: a, end: Math.max(a + 0.05, b) };
          if (!nextUp && a > offsetS) nextUp = { text: t, start: a, end: Math.max(a + 0.05, b) };
        }
        if (lastPast && offsetS - lastPast.end <= 0.8) active = lastPast;
        else if (nextUp && nextUp.start - offsetS <= 0.25) active = nextUp;
      }
      if (active) {
        this._applySyncedTranscript(active.text, active.start, active.end, offsetS, forceRestart);
        return;
      }
      // Mit Segmenten, aber Pause dazwischen → Laufschrift aus (kein veralteter Text)
      if (segs.length) {
        this._stopTranscriptMarquee();
        return;
      }
      const short = String(r.transcriptShort || data.text || "").trim();
      if (short) this._startFreeTranscript(short, forceRestart);
      else this._stopTranscriptMarquee();
    };
    if (r.transcriptShort && !r.transcript) {
      apply({ text: r.transcriptShort, segments: [] });
      return;
    }
    const cached = this._trCache.get(r.id);
    if (cached) {
      apply(cached);
      return;
    }
    if (r.transcriptShort) apply({ text: r.transcriptShort, segments: [] });
    if (!r.transcript) return;
    fetch(r.transcript, { cache: "force-cache" })
      .then(res => (res.ok ? res.json() : null))
      .then(data => {
        if (!data) return;
        this._trCache.set(r.id, {
          text: String(data.text || ""),
          segments: Array.isArray(data.segments) ? data.segments : [],
        });
        if ((this.current && this.current.id === r.id) || (this.selected() && this.selected().id === r.id)) {
          apply(this._trCache.get(r.id));
        }
      })
      .catch(() => {});
  }

  resize() {
    const dpr = window.devicePixelRatio || 1;
    const c = this.el.canvas;
    const w = Math.round(this.el.tl.clientWidth * dpr);
    const h = Math.round(this.el.tl.clientHeight * dpr);
    // Gleiche Größe nicht neu setzen (Canvas-Clear + Dauer-Dirty)
    if (c.width === w && c.height === h) return;
    c.width = w;
    c.height = h;
    this.dirty = true;
  }

  /**
   * Grüner „Jetzt“-Strich: Wanduhrzeit auf der Zeitleiste (wie Mitternacht-Raster).
   * Unabhängig vom roten Abspielmarker; nur sichtbar, wenn „jetzt“ im Fenster liegt.
   */
  updateNowLine(force = false) {
    const el = this.el && this.el.now;
    if (!el) return;
    const nowP = performance.now();
    if (!force && this._lastNowLine && nowP - this._lastNowLine < 200) return;
    this._lastNowLine = nowP;
    const now = Date.now();
    const span = this.span;
    if (!(span > 0) || !Number.isFinite(this.t)) {
      el.hidden = true;
      return;
    }
    const t0 = this.t - span / 2;
    const t1 = t0 + span;
    if (now < t0 || now > t1) {
      el.hidden = true;
      return;
    }
    el.hidden = false;
    el.style.left = `${((now - t0) / span) * 100}%`;
  }

  /** Wird pro Bildschirmbild aufgerufen. */
  frame() {
    const a = this.audio;
    const lead = this.group && this.group.active !== this ? this.group.active : null;
    if (lead) {
      // stummer Partner: Zeit des Players mit Ton übernehmen
      if (lead.t !== this.t) {
        this.t = lead.t;
        this.dirty = true;
        const r = this.recAt(this.t);
        if (r) this.current = r;
      }
    } else if (this.playing && this.scrubbing) {
      this.followScrub();
    } else if (this.playing && this.clock) {
      this.tickClock();
    } else if (this.playing && this.current && !a.paused && !a.seeking && a.readyState >= 2) {
      this.t = this.current.start + a.currentTime * 1000;
      // Nicht jedes RAF (~60 fps) neu zeichnen – Zeitleiste reicht ~12 fps
      const nowP = performance.now();
      if (!this._lastPlayDirty || nowP - this._lastPlayDirty >= 80) {
        this._lastPlayDirty = nowP;
        this.dirty = true;
      } else {
        // Uhrzeit + Transkript-Segmentwechsel trotz Timeline-Throttle
        if (this.el.time) this.el.time.textContent = fmtClock(this.t);
        this.updateNowLine();
        this.updateTranscriptMarquee();
        return;
      }
    }
    // Now-Linie auch im Pausebetrieb nachführen (ohne Canvas-Redraw)
    this.updateNowLine();
    if (!this.dirty) return;
    this.dirty = false;

    // Tageswechsel (Ziehen über Mitternacht, Autoplay): Kalender mitführen
    const key = dayKey(this.t);
    if (key !== this.shownDay) {
      const p = zparts(this.t);
      this.calMonth = { y: p.y, m: p.m };
      this.renderCalendar();
    }
    const dateText = fmtDate(this.t);
    if (dateText !== this.lastDateText) {
      this.lastDateText = dateText;
      if (this.el.date) this.el.date.textContent = dateText;
      if (this.el.calToggleDate) this.el.calToggleDate.textContent = dateText;
    }
    if (this.el.time) this.el.time.textContent = fmtClock(this.t);
    const now = performance.now();
    if (!this.lastUi || now - this.lastUi > 250) {
      this.lastUi = now;
      this.updateUi();
    } else if (this.playing) {
      this.updateTranscriptMarquee();
    }
    this.draw();
  }

  draw() {
    const ctx = this.ctx;
    const dpr = window.devicePixelRatio || 1;
    const W = this.el.canvas.width / dpr;
    const H = this.el.canvas.height / dpr;
    if (W <= 0 || H <= 0) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const span = this.span;
    const msPx = span / W;
    const t0 = this.t - span / 2;
    const axisH = 20;
    const waveH = H - axisH;
    const mid = waveH / 2;

    ctx.fillStyle = "#101921";
    ctx.fillRect(0, 0, W, H);

    // Raster passend zur Zoomstufe: Linien ≥ 16 px, Beschriftungen ≥ 72 px auseinander.
    // Ausgerichtet an der Ortszeit (volle Stunde betont, Mitternacht mit Datum).
    const minor = TICK_STEPS.find(s => s / msPx >= 16) || TICK_STEPS[TICK_STEPS.length - 1];
    const major = TICK_STEPS.find(s => s >= minor && s % minor === 0 && s / msPx >= 72)
      || TICK_STEPS[TICK_STEPS.length - 1];
    const iter = Math.min(minor, HOUR);  // Ortszeit-Offset ist eine ganze Stunde
    ctx.font = "11px system-ui, sans-serif";
    ctx.textBaseline = "middle";
    ctx.textAlign = "center";
    for (let tick = Math.ceil(t0 / iter) * iter; tick <= t0 + span; tick += iter) {
      const p = zparts(tick);
      const msOfDay = ((p.h * 60 + p.mi) * 60 + p.s) * 1000;
      if (msOfDay % minor !== 0) continue;
      const x = Math.round((tick - t0) / msPx) + 0.5;
      const isHour = msOfDay % HOUR === 0;
      const isMidnight = msOfDay === 0;
      ctx.strokeStyle = isMidnight ? "#7a5a2a" : isHour ? "#2f4152" : "#1b2733";
      ctx.lineWidth = isMidnight ? 2 : 1;
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, waveH);
      ctx.stroke();
      if (msOfDay % major === 0 || isMidnight) {
        ctx.fillStyle = isMidnight ? "#f0c674" : isHour ? "#c3ced8" : "#71828f";
        let label = major < MIN ? fmtClock(tick) : fmtHM(tick);
        if (isMidnight) label = major >= 6 * HOUR ? `${pad(p.d)}.${pad(p.m)}.` : `${pad(p.d)}.${pad(p.m)}. 00:00`;
        ctx.fillText(label, x, waveH + axisH / 2);
      }
    }
    ctx.strokeStyle = "#273544";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, waveH + 0.5);
    ctx.lineTo(W, waveH + 0.5);
    ctx.stroke();

    // Aufnahmen als Waveform-Segmente an ihrer echten Position
    const { accent, wave, seg, markSeg, markWave, markAccent } = themeColors();
    const amp = mid - 6;
    for (const r of this.visibleRecs()) {
      const x0 = (r.start - t0) / msPx;
      const x1 = Math.max(x0 + 1, (r.end - t0) / msPx);
      if (x1 < 0 || x0 > W) continue;
      const isCur = this.current && this.current.id === r.id;
      const isMark = typeof Marks !== "undefined" && Marks.has(r.id);
      if (x1 - x0 < SMALL_SEG_PX) {
        // zu schmal für eine Waveform (z.B. 24-h-Ansicht): nur ein Balken, nichts nachladen
        ctx.fillStyle = isMark ? markAccent : isCur ? accent : wave;
        ctx.fillRect(Math.floor(x0), mid - amp * 0.6, Math.max(1, Math.round(x1 - x0)), amp * 1.2);
        continue;
      }
      ctx.fillStyle = isMark ? markSeg : seg;
      ctx.fillRect(x0, 2, x1 - x0, waveH - 4);
      if (isMark || isCur) {
        ctx.strokeStyle = isMark ? markAccent : accent;
        ctx.lineWidth = isMark ? 1.5 : 1;
        ctx.strokeRect(x0 + 0.5, 2.5, x1 - x0 - 1, waveH - 5);
        ctx.lineWidth = 1;
      }

      const wf = this.waveform(r);
      const playedX = (this.t - t0) / msPx;
      const pxFrom = Math.max(0, Math.floor(x0));
      const pxTo = Math.min(W, Math.ceil(x1));
      for (let px = pxFrom; px < pxTo; px++) {
        let h = 0.08;  // Platzhalter, bis die Waveform geladen ist
        if (wf) {
          const i0 = Math.max(0, Math.floor(((px - x0) / (x1 - x0)) * wf.n));
          const i1 = Math.min(wf.n, Math.max(i0 + 1, Math.ceil(((px + 1 - x0) / (x1 - x0)) * wf.n)));
          let v = 0;
          for (let i = i0; i < i1; i++) if (wf.rms[i] > v) v = wf.rms[i];
          h = waveHeight(v);
        }
        const played = isCur && px < playedX;
        ctx.fillStyle = isMark
          ? (played ? markAccent : markWave)
          : (played ? accent : wave);
        const half = Math.max(0.5, h * amp);
        ctx.fillRect(px, mid - half, 1, half * 2);
      }
    }
  }
}

// ------------------------------------------------------------------ Start

async function main() {
  initHelpDialog();
  const box = document.getElementById("players");
  const tpl = document.getElementById("player-tpl");
  await ensurePlayerAccess();
  if (!isEmbedPlayer() && window.__websdrNeedLogin) {
    window.__websdrNeedLogin = false;
    await showLoginOverlay();
  }
  // Live erst nach Login-Gate (auch wenn Live öffentlich freigegeben ist)
  if (!isEmbedPlayer()) signalPlayerReady();
  try {
    document.documentElement.classList.toggle("download-disabled", !downloadAllowed());
  } catch (_) {}
  const idx = await fetchJson("data/relays.json");
  if (!idx || !Array.isArray(idx.relays)) {
    if (window.__websdrNeedLogin) {
      window.__websdrNeedLogin = false;
      await showLoginOverlay();
      return main();
    }
    box.innerHTML = `<p class="loading">${t("player.no_data")}</p>`;
    return;
  }

  const only = (typeof window !== "undefined" && window.WEBSDR_RELAY)
    ? String(window.WEBSDR_RELAY).trim().toLowerCase()
    : "";
  let relays = Array.isArray(idx.relays) ? idx.relays.slice() : [];
  if (only) {
    relays = relays.filter(r => r.id === only || r.parent_id === only);
  }
  // Eingabe immer direkt unter ihre Ausgabe (Index-Reihenfolge der Ausgaben beibehalten)
  {
    const outs = [];
    const byParent = new Map();
    const rest = [];
    for (const r of relays) {
      if (!r || !r.id) continue;
      if (r.kind === "input" && r.parent_id) {
        if (!byParent.has(r.parent_id)) byParent.set(r.parent_id, []);
        byParent.get(r.parent_id).push(r);
      } else if (r.kind === "input") {
        rest.push(r);
      } else {
        outs.push(r);
      }
    }
    const ordered = [];
    const seen = new Set();
    for (const o of outs) {
      ordered.push(o);
      seen.add(o.id);
      for (const inn of (byParent.get(o.id) || [])) {
        ordered.push(inn);
        seen.add(inn.id);
      }
    }
    for (const r of relays) {
      if (r && r.id && !seen.has(r.id)) ordered.push(r);
    }
    for (const r of rest) {
      if (r && r.id && !seen.has(r.id)) ordered.push(r);
    }
    relays = ordered;
  }

  box.textContent = "";
  const players = [];
  for (const relay of relays) {
    // Lokal: alle konfigurierten Kanäle (inkl. Eingaben) immer anzeigen.
    // Öffentlich / deaktiviert: nur wenn noch Aufnahmen vorhanden.
    if (!relay.enabled) {
      if (!isLocalPlayer() || !relay.configured) {
        const dj = await fetchJson(`data/${relay.id}/days.json`);
        if (!dj || !(dj.days || []).length) continue;
      }
    }
    const root = tpl.content.firstElementChild.cloneNode(true);
    box.appendChild(root);
    const p = new RelayPlayer(root, relay);
    players.push(p);
    p.init();
  }
  if (!players.length) box.innerHTML = `<p class="loading">${t("player.no_relays")}</p>`;

  // Eingabe direkt unter ihre Ausgabe hängen und beide koppeln
  for (const p of players) {
    if (p.relay.kind !== "input" || !p.relay.parent_id) continue;
    const parent = players.find(o => o.id === p.relay.parent_id);
    if (!parent || parent.group) continue;
    // Gruppe: Ausgabe, Klappknopf, Eingabe (beim Laden immer eingeklappt)
    const wrap = document.createElement("div");
    wrap.className = "relay-group";
    parent.root.before(wrap);
    const toggle = document.createElement("div");
    toggle.className = "in-toggle";
    toggle.innerHTML = `<button type="button" aria-expanded="false" title="${t("player.toggle_input")}">`
      + '<svg viewBox="0 0 24 24"><path d="M7 10l5 5 5-5z"/></svg>'
      + `<span>${t("player.input")}</span></button>`;
    wrap.append(parent.root, toggle, p.root);
    parent.root.classList.add("linked-top");
    p.root.classList.add("linked-bottom");
    const btn = toggle.querySelector("button");
    btn.addEventListener("click", () => {
      const open = !wrap.classList.contains("open");
      wrap.classList.toggle("open", open);
      btn.setAttribute("aria-expanded", String(open));
      // eingeklappt: Ton gehört wieder der Ausgabe
      if (!open) parent.activate();
    });
    const g = { members: [parent, p], active: parent };
    parent.group = g;
    p.group = g;
    p.setSpan(parent.span, true);
    parent.updateUi();
    p.updateUi();
  }

  // Desktop: Kalender seitlich wegklappen (bei Ausgabe + Eingabe für beide zusammen)
  for (const p of players) {
    if (p.root.classList.contains("linked-bottom")) continue;
    const scope = p.root.closest(".relay-group") || p.root;
    const side = document.createElement("button");
    side.type = "button";
    side.className = "cal-side";
    side.title = t("player.toggle_cal");
    side.setAttribute("aria-label", t("player.toggle_cal"));
    // Standard: zugeklappt; nur bei explizitem Branding-Flag geöffnet
    const calOpen = brandOpt().calendar_open === true;
    side.setAttribute("aria-expanded", String(calOpen));
    if (!calOpen) scope.classList.add("cal-closed");
    else scope.classList.remove("cal-closed");
    scope.classList.add("cal-ready");
    // Bei Relais-Gruppen auch die Player markieren (CSS: .player:not(.cal-ready) …)
    if (scope.classList.contains("relay-group")) {
      scope.querySelectorAll(".player").forEach(pl => pl.classList.add("cal-ready"));
    }
    side.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 2h2v2h6V2h2v2h3a1 1 0 0 1 1 1v15a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h3zm12 8H5v9h14zM5 6v2h14V6z"/></svg>';
    side.addEventListener("click", () => {
      const closed = scope.classList.toggle("cal-closed");
      side.setAttribute("aria-expanded", String(!closed));
    });
    scope.append(side);
  }
  window.relayPlayers = players;  // für die Fehlersuche in der Browser-Konsole

  // Zähler „Markiert (N)“ im Kopf; bei Änderung Zeitleisten neu zeichnen
  const marksCount = document.querySelector(".marks-count");
  const refreshMarks = () => {
    if (marksCount && typeof Marks !== "undefined") {
      marksCount.textContent = `(${Marks.count()})`;
    }
    for (const p of players) { p.dirty = true; p.updateUi(); }
  };
  if (typeof Marks !== "undefined") {
    Marks.onChange(refreshMarks);
    refreshMarks();
  }
  document.addEventListener("websdr:consent", () => {
    refreshMarks();
  });

  // Neue/entfernte Relais (z.B. Eingabe aktiviert) ohne manuelles Neuladen übernehmen;
  // während der Wiedergabe warten, damit nichts abbricht
  const signature = j => JSON.stringify((j.relays || []).map(r => [r.id, r.kind, r.enabled, r.parent_id]));
  const known = signature(idx);
  let changed = false;
  setInterval(async () => {
    if (!changed) {
      const j = await fetchJson("data/relays.json");
      if (j && Array.isArray(j.relays) && signature(j) !== known) changed = true;
    }
    if (changed && !players.some(p => p.playing || p.scrubbing)) location.reload();
  }, REFRESH_MS);

  let loopScheduled = false;
  const loop = () => {
    loopScheduled = false;
    scheduleLoop();
    // Auch bei document.hidden weiterzeichnen (Cursor-Preview, Hintergrund-Tabs).
    // Player mit Ton zuerst, damit stumme Partner im selben Bild dieselbe Zeit zeigen.
    // try/catch pro Kanal: ein Fehler darf die RAF-Schleife nicht killen (sonst leere Zeitleisten).
    const run = (p) => {
      try {
        p.frame();
      } catch (err) {
        try {
          console.error("[player] frame", p && p.id, err);
        } catch (_) { /* ignore */ }
      }
    };
    try {
      for (const p of players) if (!p.group || p.group.active === p) run(p);
      for (const p of players) if (p.group && p.group.active !== p) run(p);
    } catch (err) {
      try {
        console.error("[player] loop", err);
      } catch (_) { /* ignore */ }
    }
  };
  const scheduleLoop = () => {
    if (loopScheduled) return;
    loopScheduled = true;
    // Hidden: kein RAF (Browser drosselt) → Timer, aber Frames laufen weiter
    // (Cursor-Preview / Hintergrund-Tab; ~10 Hz reicht für Zeitleiste/Now-Linie)
    if (document.hidden) {
      setTimeout(loop, 100);
      return;
    }
    requestAnimationFrame(loop);
  };
  scheduleLoop();
  // Watchdog: wenn die Schleife stirbt, neu anstoßen (leere Zeitleisten/Wasserfall-Symptom)
  setInterval(() => {
    if (!loopScheduled) scheduleLoop();
    const stuck = players.filter((p) => p && p.dirty);
    if (stuck.length === players.length && players.length) {
      for (const p of players) {
        try {
          p.frame();
        } catch (_) { /* ignore */ }
      }
      scheduleLoop();
    }
  }, 2000);
  document.addEventListener("visibilitychange", () => {
    for (const p of players) p.dirty = true;
    scheduleLoop();
  });
}

function onLangChange() {
  document.querySelectorAll(".in-toggle button").forEach(btn => {
    btn.title = t("player.toggle_input");
    const span = btn.querySelector("span");
    if (span) span.textContent = t("player.input");
  });
  document.querySelectorAll(".cal-side").forEach(btn => {
    btn.title = t("player.toggle_cal");
    btn.setAttribute("aria-label", t("player.toggle_cal"));
  });
  for (const p of window.relayPlayers || []) p.applyStaticI18n();
}

document.addEventListener("websdr:lang", onLangChange);

/** Hilfe-Dialog (Fragezeichen neben dem Logo). */
function initHelpDialog() {
  const dlg = document.getElementById("help-dialog");
  const openBtn = document.getElementById("help-open");
  if (!dlg || !openBtn) return;
  const closeBtn = dlg.querySelector("[data-help-close]");
  const open = () => {
    if (typeof dlg.showModal === "function") dlg.showModal();
    else dlg.setAttribute("open", "");
  };
  const close = () => {
    if (typeof dlg.close === "function") dlg.close();
    else dlg.removeAttribute("open");
  };
  openBtn.addEventListener("click", open);
  if (closeBtn) closeBtn.addEventListener("click", close);
  dlg.addEventListener("click", (e) => { if (e.target === dlg) close(); });
  dlg.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
}

function boot() {
  // Live-iframe: nur Auth, kein Archiv-Player
  const startLiveEmbed = () => {
    const run = async () => {
      // Live-Embed: kein Site-Login
      document.dispatchEvent(new Event("websdr:player-ready"));
    };
    if (window.WebsdrI18n && WebsdrI18n.whenReady) WebsdrI18n.whenReady(run);
    else run();
  };
  const start = () => {
    if (window.WEBSDR_LIVE_EMBED) { startLiveEmbed(); return; }
    if (window.WebsdrI18n && WebsdrI18n.whenReady) WebsdrI18n.whenReady(main);
    else main();
  };
  // Branding (Zoom/Kalender/…) abwarten, falls nur per branding.json geladen
  if (window.WEBSDR_BRANDING && window.WEBSDR_BRANDING.title !== undefined) {
    start();
    return;
  }
  let done = false;
  const once = () => { if (done) return; done = true; start(); };
  document.addEventListener("websdr:branding", once, { once: true });
  setTimeout(once, 900);
}
boot();
