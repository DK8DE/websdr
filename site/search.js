/*
 * Transkript-Suche: online search.php / lokal /player/api/search.
 * Treffer: Anhören, Download, ZIP; Online-Nachlieferung wie Kalender.
 */
"use strict";

function t(k, p) {
  return (window.WebsdrI18n && WebsdrI18n.t) ? WebsdrI18n.t(k, p) : k;
}

function isLocalPlayer() {
  return !!(typeof window !== "undefined" && window.WEBSDR_LOCAL_PLAYER);
}

function accessProtected() {
  if (isLocalPlayer()) return false;
  const b = (typeof window !== "undefined" && window.WEBSDR_BRANDING) || {};
  return !!b.access_password_enabled;
}

function mediaUrl(path) {
  if (!path || !accessProtected()) return path;
  const p = String(path).replace(/^\.\//, "").replace(/^\/+/, "");
  let tok = "";
  try { tok = sessionStorage.getItem("websdr.player_auth") || ""; } catch (_) {}
  if (p.indexOf("media.php") === 0) {
    if (tok && p.indexOf("auth=") < 0) return p + (p.indexOf("?") >= 0 ? "&" : "?") + "auth=" + encodeURIComponent(tok);
    return p;
  }
  let u = "media.php?f=" + encodeURIComponent(p);
  if (tok) u += "&auth=" + encodeURIComponent(tok);
  return u;
}

function authQuery() {
  if (!accessProtected()) return "";
  let tok = "";
  try { tok = sessionStorage.getItem("websdr.player_auth") || ""; } catch (_) {}
  return tok ? ("auth=" + encodeURIComponent(tok)) : "";
}

function authHeaders(extra) {
  const headers = Object.assign({}, extra || {});
  if (!accessProtected()) return headers;
  let tok = "";
  try { tok = sessionStorage.getItem("websdr.player_auth") || ""; } catch (_) {}
  if (tok) headers.Authorization = "Bearer " + tok;
  return headers;
}

function searchApiUrl(params) {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.from) qs.set("from", params.from);
  if (params.to) qs.set("to", params.to);
  qs.set("limit", String(params.limit || 50));
  const aq = authQuery();
  if (aq) {
    const [k, v] = aq.split("=");
    qs.set(k, decodeURIComponent(v));
  }
  if (isLocalPlayer()) return "api/search?" + qs.toString();
  return "search.php?" + qs.toString();
}

function displayTz() {
  const w = typeof window !== "undefined" ? window : null;
  if (w && w.WEBSDR_TZ) return String(w.WEBSDR_TZ);
  if (w && w.WEBSDR_BRANDING && w.WEBSDR_BRANDING.timezone) {
    return String(w.WEBSDR_BRANDING.timezone);
  }
  return "Europe/Berlin";
}
(function applySearchTitle() {
  function paint(call) {
    call = String(call || "").trim().toUpperCase();
    document.title = call ? t("search.title_call", { call }) : t("search.title");
  }
  if (typeof window !== "undefined" && window.WEBSDR_CALLSIGN) {
    paint(window.WEBSDR_CALLSIGN);
    return;
  }
  fetch(mediaUrl("data/station.json"), { cache: "no-store", credentials: "same-origin" })
    .then((r) => {
      if (r.status === 401) {
        location.href = "index.html";
        return null;
      }
      return r.ok ? r.json() : null;
    })
    .then((d) => { if (d) paint(d.callsign || ""); })
    .catch(() => {});
})();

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

function zparts(ms) {
  const o = {};
  for (const p of zoneFmt().formatToParts(new Date(ms))) {
    if (p.type !== "literal") o[p.type] = p.value;
  }
  return {
    y: +o.year, m: +o.month, d: +o.day,
    h: +o.hour, mi: +o.minute, s: +o.second,
  };
}

function fmtDateTime(isoOrMs) {
  let ms = isoOrMs;
  if (typeof isoOrMs === "string") {
    const s = isoOrMs.endsWith("Z") ? isoOrMs : isoOrMs.replace(/([+-]\d{2}:\d{2})$/, "Z");
    ms = Date.parse(s);
  }
  if (!Number.isFinite(ms)) return "—";
  const p = zparts(ms);
  return `${pad(p.d)}.${pad(p.m)}.${p.y} ${pad(p.h)}:${pad(p.mi)}:${pad(p.s)}`;
}

function fmtDur(s) {
  s = Number(s) || 0;
  return s >= 60
    ? `${Math.floor(s / 60)}:${pad(Math.round(s % 60))}${t("player.dur_min")}`
    : `${Math.round(s)}${t("player.dur_s")}`;
}

function highlightHtml(text, q) {
  const raw = String(text || "");
  const esc = escapeHtml(raw);
  const tokens = String(q || "")
    .split(/\s+/)
    .map((t) => t.replace(/[^\wÄÖÜäöüß\-./@]/gi, ""))
    .filter((t) => t.length >= 2);
  if (!tokens.length) return esc;
  // Kompakte Rufzeichen auch als Einzelzeichen-Folge highlighten entfällt — nur Query-Tokens
  const uniq = [...new Set(tokens.map((t) => t.toLowerCase()))];
  let out = esc;
  for (const tok of uniq) {
    const re = new RegExp("(" + tok.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "gi");
    out = out.replace(re, "<mark class=\"search-hl\">$1</mark>");
  }
  return out;
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ------------------------------------------------------------------ ZIP
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
    t[n] = c >>> 0;
  }
  return t;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function u16(n) {
  const b = new Uint8Array(2);
  new DataView(b.buffer).setUint16(0, n, true);
  return b;
}

function u32(n) {
  const b = new Uint8Array(4);
  new DataView(b.buffer).setUint32(0, n >>> 0, true);
  return b;
}

function encodeName(name) {
  return new TextEncoder().encode(name);
}

function buildZip(files) {
  const locals = [];
  const centrals = [];
  let offset = 0;

  for (const f of files) {
    const name = encodeName(f.name);
    const data = f.data;
    const crc = crc32(data);
    const size = data.length;

    const local = [
      u32(0x04034b50),
      u16(20), u16(0), u16(0),
      u16(0), u16(0),
      u32(crc), u32(size), u32(size),
      u16(name.length), u16(0),
      name, data,
    ];
    const localSize = 30 + name.length + size;
    locals.push(...local);

    const central = [
      u32(0x02014b50),
      u16(20), u16(20), u16(0), u16(0),
      u16(0), u16(0),
      u32(crc), u32(size), u32(size),
      u16(name.length), u16(0), u16(0),
      u16(0), u16(0), u32(0), u32(offset),
      name,
    ];
    centrals.push(...central);
    offset += localSize;
  }

  const centralSize = centrals.reduce((n, p) => n + p.length, 0);
  const end = [
    u32(0x06054b50),
    u16(0), u16(0),
    u16(files.length), u16(files.length),
    u32(centralSize), u32(offset),
    u16(0),
  ];

  return new Blob([...locals, ...centrals, ...end], { type: "application/zip" });
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

// ------------------------------------------------------------------ State

const els = {
  form: document.getElementById("search-form"),
  q: document.getElementById("search-q"),
  from: document.getElementById("search-from"),
  to: document.getElementById("search-to"),
  status: document.getElementById("search-status"),
  empty: document.getElementById("search-empty"),
  table: document.getElementById("search-table"),
  body: document.getElementById("search-body"),
  selAll: document.getElementById("sel-all"),
  btnZip: document.getElementById("btn-zip"),
  zipLabel: document.getElementById("zip-label"),
};

let hits = [];
let lastQuery = "";
let lastMatchMode = "strict";
const hitById = new Map();
const preview = new Audio();
preview.preload = "none";
let previewId = null;

/** relay -> Set(day) online / archive / restored */
const onlineDays = new Map();
const archiveDays = new Map();
const restoredDays = new Map();
let restoreMetaLoaded = false;

function setStatus(text) {
  els.status.textContent = text || "";
}

function selectedIds() {
  return [...els.body.querySelectorAll("input.row-sel:checked")].map(c => c.value);
}

function updateToolbar() {
  const ids = selectedIds();
  const n = ids.length;
  els.btnZip.disabled = n === 0 || els.btnZip.classList.contains("busy");
  els.zipLabel.textContent = n ? t("marks.zip_n", { n }) : t("marks.zip");
  const boxes = [...els.body.querySelectorAll("input.row-sel")];
  els.selAll.checked = boxes.length > 0 && boxes.every(b => b.checked);
  els.selAll.indeterminate = boxes.some(b => b.checked) && !els.selAll.checked;
}

function stopPreview() {
  preview.pause();
  preview.removeAttribute("src");
  previewId = null;
  for (const b of els.body.querySelectorAll(".btn-listen")) {
    b.classList.remove("playing");
    b.title = t("marks.listen");
  }
}

function dayAvailability(relay, day) {
  const key = String(day);
  const on = onlineDays.get(relay);
  if (on && on.has(key)) return "online";
  const rest = restoredDays.get(relay);
  if (rest && rest.has(key)) return "restored";
  const arch = archiveDays.get(relay);
  if (arch && arch.has(key)) return "archive";
  // Ohne Meta: optimistisch online (lokal immer, online bis Fetch fehlschlägt)
  if (!restoreMetaLoaded || isLocalPlayer()) return "online";
  return "unknown";
}

async function loadDayMeta() {
  if (isLocalPlayer()) {
    restoreMetaLoaded = true;
    return;
  }
  const brand = (typeof window !== "undefined" && window.WEBSDR_BRANDING) || {};
  try {
    const relays = await fetch(mediaUrl("data/relays.json"), { cache: "no-store", credentials: "same-origin" })
      .then(r => (r.ok ? r.json() : null))
      .catch(() => null);
    const list = (relays && relays.relays) || [];
    await Promise.all(list.map(async (r) => {
      if (!r || !r.id) return;
      const id = String(r.id);
      try {
        const daysDoc = await fetch(mediaUrl(`data/${id}/days.json`), { cache: "no-store", credentials: "same-origin" })
          .then(res => (res.ok ? res.json() : null));
        const set = new Set();
        for (const d of (daysDoc && daysDoc.days) || []) set.add(String(d));
        onlineDays.set(id, set);
      } catch (_) {
        onlineDays.set(id, new Set());
      }
    }));
  } catch (_) {}

  if (brand.day_restore_enabled) {
    try {
      const [arch, rest] = await Promise.all([
        fetch(mediaUrl("data/archive_days.json"), { cache: "no-store", credentials: "same-origin" }).then(r => r.ok ? r.json() : null),
        fetch(mediaUrl("data/restores.json"), { cache: "no-store", credentials: "same-origin" }).then(r => r.ok ? r.json() : null),
      ]);
      const daysMap = (arch && arch.days) || {};
      for (const [relay, arr] of Object.entries(daysMap)) {
        archiveDays.set(relay, new Set((arr || []).map(String)));
      }
      const now = new Date().toISOString();
      for (const e of (rest && rest.restores) || []) {
        if (!e || !e.relay || !e.day) continue;
        if (String(e.expires_at || "") <= now) continue;
        if (!restoredDays.has(e.relay)) restoredDays.set(e.relay, new Set());
        restoredDays.get(e.relay).add(String(e.day));
      }
    } catch (_) {}
  }
  restoreMetaLoaded = true;
}

function confirmRestoreDay(day) {
  return new Promise((resolve) => {
    const overlay = document.createElement("div");
    overlay.className = "restore-overlay";
    overlay.innerHTML =
      '<div class="restore-dialog" role="dialog" aria-modal="true">' +
      `<p class="restore-msg">${escapeHtml(t("player.restore_confirm"))}</p>` +
      '<div class="restore-actions">' +
      `<button type="button" class="btn restore-no">${escapeHtml(t("common.no"))}</button>` +
      `<button type="button" class="btn restore-yes">${escapeHtml(t("common.yes"))}</button>` +
      "</div></div>";
    document.body.appendChild(overlay);
    const close = (ok) => {
      overlay.remove();
      resolve(ok);
    };
    overlay.querySelector(".restore-yes").addEventListener("click", () => close(true));
    overlay.querySelector(".restore-no").addEventListener("click", () => close(false));
    overlay.addEventListener("click", (e) => { if (e.target === overlay) close(false); });
  });
}

async function requestDayRestore(relay, day) {
  const brand = (typeof window !== "undefined" && window.WEBSDR_BRANDING) || {};
  if (!brand.day_restore_enabled) {
    setStatus(t("player.restore_off"));
    return;
  }
  if (!(await confirmRestoreDay(day))) return;
  try {
    const res = await fetch("restore.php", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ relay, day }),
      cache: "no-store",
      credentials: "same-origin",
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 429 || data.error === "limit") {
      setStatus(t("player.restore_limit"));
      return;
    }
    if (!res.ok || !data.ok) {
      setStatus(t("player.restore_fail"));
      return;
    }
    setStatus(t("player.restore_queued"));
    if (!restoredDays.has(relay)) restoredDays.set(relay, new Set());
    restoredDays.get(relay).add(String(day));
    render();
  } catch (_) {
    setStatus(t("player.restore_fail"));
  }
}

function render() {
  stopPreview();
  els.body.textContent = "";
  els.empty.hidden = hits.length > 0;
  els.table.hidden = hits.length === 0;
  els.selAll.checked = false;
  els.selAll.indeterminate = false;
  if (window.WebsdrI18n && WebsdrI18n.applyDom) WebsdrI18n.applyDom(document);

  for (const h of hits) {
    const tr = document.createElement("tr");
    tr.dataset.id = h.id;
    const avail = dayAvailability(h.relay_id, h.day);
    if (avail === "archive") tr.classList.add("needs-restore");
    if (avail === "unknown") tr.classList.add("missing");

    let actions = `
      <button type="button" class="btn btn-listen" title="${t("marks.listen")}" data-id="${escapeHtml(h.id)}">
        <svg viewBox="0 0 24 24"><path d="M7 4v16l13-8z"/></svg>
      </button>
      <button type="button" class="btn btn-one-dl" title="${t("marks.dl_mp3")}" data-id="${escapeHtml(h.id)}">
        <svg viewBox="0 0 24 24"><path d="M11 3h2v10l3.5-3.5 1.4 1.4L12 16.8l-5.9-5.9 1.4-1.4L11 13zM5 19h14v2H5z"/></svg>
      </button>`;
    if (avail === "archive" && !isLocalPlayer()) {
      actions += `
      <button type="button" class="btn btn-restore" title="${t("search.restore")}" data-id="${escapeHtml(h.id)}">
        <svg viewBox="0 0 24 24"><path d="M12 5v3l4-4-4-4v3a8 8 0 1 0 8 8h-2a6 6 0 1 1-6-6z"/></svg>
      </button>`;
    }
    actions += `<span class="missing-hint" ${avail === "archive" ? "" : "hidden"}>${t("search.needs_restore")}</span>`;

    const full = String(h.text || h.text_snip || "").trim();
    const snip = String(h.text_snip || full).trim();
    const canExpand = full.length > snip.length || full.length > 120;
    const snipHl = highlightHtml(snip, lastQuery);
    const fullHl = highlightHtml(full, lastQuery);
    const snipHtml = canExpand
      ? `<button type="button" class="snip-toggle" aria-expanded="false"
            title="${escapeHtml(t("search.expand"))}" aria-label="${escapeHtml(t("search.expand"))}"
            data-id="${escapeHtml(h.id)}">
           <span class="snip-preview">${snipHl}${full.length > snip.length ? "…" : ""}</span>
           <span class="snip-chevron" aria-hidden="true">▾</span>
         </button>
         <div class="snip-full" hidden>${fullHl}</div>`
      : `<span class="snip-preview">${snipHl || fullHl}</span>`;

    tr.innerHTML = `
      <td class="col-check"><input type="checkbox" class="row-sel" value="${escapeHtml(h.id)}" ${avail === "archive" ? "disabled" : ""}></td>
      <td><span class="relay-name">${escapeHtml(h.relay_name || h.relay_id)}</span></td>
      <td class="col-time">${fmtDateTime(h.start_utc)}</td>
      <td class="col-dur">${fmtDur(h.duration_s)}</td>
      <td class="col-snip">${snipHtml}</td>
      <td class="col-actions">${actions}</td>`;
    els.body.appendChild(tr);
  }
  updateToolbar();
}

async function runSearch(ev) {
  if (ev) ev.preventDefault();
  const q = (els.q.value || "").trim();
  if (!q) return;
  setStatus(t("search.searching"));
  els.btnZip.disabled = true;
  try {
    const url = searchApiUrl({
      q,
      from: els.from.value || "",
      to: els.to.value || "",
      limit: 50,
    });
    const res = await fetch(url, { cache: "no-store", credentials: "same-origin" });
    if (res.status === 401) {
      location.href = "index.html";
      return;
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      setStatus(t("search.fail"));
      hits = [];
      hitById.clear();
      render();
      return;
    }
    hits = Array.isArray(data.hits) ? data.hits : [];
    lastQuery = q;
    lastMatchMode = String(data.match_mode || (hits[0] && hits[0].match_mode) || "strict");
    hitById.clear();
    for (const h of hits) hitById.set(h.id || h.stem, h);
    let status = hits.length ? t("search.hits_n", { n: hits.length }) : t("search.empty");
    if (hits.length && (lastMatchMode === "soft" || lastMatchMode === "callsign")) {
      status += " · " + t("search.match_" + lastMatchMode);
    }
    setStatus(status);
    render();
  } catch (_) {
    setStatus(t("search.fail"));
    hits = [];
    hitById.clear();
    render();
  }
}

els.body.addEventListener("change", e => {
  if (e.target.classList.contains("row-sel")) updateToolbar();
});

els.selAll.addEventListener("change", () => {
  for (const c of els.body.querySelectorAll("input.row-sel:not(:disabled)")) {
    c.checked = els.selAll.checked;
  }
  updateToolbar();
});

els.body.addEventListener("click", e => {
  const btn = e.target.closest("button");
  if (!btn) return;

  if (btn.classList.contains("snip-toggle")) {
    const cell = btn.closest(".col-snip");
    const full = cell && cell.querySelector(".snip-full");
    if (!full) return;
    const open = btn.getAttribute("aria-expanded") === "true";
    const next = !open;
    btn.setAttribute("aria-expanded", next ? "true" : "false");
    full.hidden = !next;
    btn.classList.toggle("is-open", next);
    const label = t(next ? "search.collapse" : "search.expand");
    btn.title = label;
    btn.setAttribute("aria-label", label);
    return;
  }

  const id = btn.dataset.id;
  const h = hitById.get(id);
  if (!h) return;

  if (btn.classList.contains("btn-restore")) {
    requestDayRestore(h.relay_id, h.day);
    return;
  }

  if (btn.classList.contains("btn-listen")) {
    if (previewId === id && !preview.paused) {
      stopPreview();
      return;
    }
    stopPreview();
    previewId = id;
    preview.src = mediaUrl(h.mp3_url || h.mp3);
    btn.classList.add("playing");
    btn.title = t("marks.stop");
    preview.play().catch(() => {
      setStatus(t("marks.play_fail"));
      stopPreview();
    });
    return;
  }

  if (btn.classList.contains("btn-one-dl")) {
    const a = document.createElement("a");
    a.href = mediaUrl(h.mp3_url || h.mp3);
    a.download = h.mp3 || `${h.id}.mp3`;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }
});

preview.addEventListener("ended", stopPreview);
preview.addEventListener("error", () => {
  if (!previewId) return;
  const tr = els.body.querySelector(`tr[data-id="${previewId}"]`);
  if (tr) {
    tr.classList.add("missing");
    const hint = tr.querySelector(".missing-hint");
    if (hint) {
      hint.hidden = false;
      hint.textContent = t("marks.missing");
    }
  }
  setStatus(t("marks.gone"));
  stopPreview();
});

els.btnZip.addEventListener("click", async () => {
  const ids = selectedIds();
  if (!ids.length) return;
  els.btnZip.classList.add("busy");
  els.btnZip.disabled = true;
  const files = [];
  let missing = 0;
  for (let i = 0; i < ids.length; i++) {
    const h = hitById.get(ids[i]);
    if (!h) continue;
    setStatus(t("marks.zip_progress", { i: i + 1, n: ids.length }));
    els.zipLabel.textContent = t("marks.zip_progress", { i: i + 1, n: ids.length });
    try {
      const res = await fetch(mediaUrl(h.mp3_url || h.mp3), { cache: "force-cache", credentials: "same-origin" });
      if (!res.ok) throw new Error(String(res.status));
      const buf = new Uint8Array(await res.arrayBuffer());
      const name = `${h.relay_id || "relay"}/${h.mp3 || `${h.id}.mp3`}`;
      files.push({ name, data: buf });
    } catch (_) {
      missing++;
      const tr = els.body.querySelector(`tr[data-id="${h.id}"]`);
      if (tr) {
        tr.classList.add("missing");
        const hint = tr.querySelector(".missing-hint");
        if (hint) {
          hint.hidden = false;
          hint.textContent = t("marks.missing");
        }
      }
    }
  }
  els.btnZip.classList.remove("busy");
  updateToolbar();
  if (!files.length) {
    setStatus(missing ? t("marks.zip_fail", { n: missing }) : t("marks.zip_empty"));
    return;
  }
  const day = (() => {
    const p = zparts(Date.now());
    return `${p.y}-${pad(p.m)}-${pad(p.d)}`;
  })();
  downloadBlob(buildZip(files), `websdr-suche-${day}.zip`);
  setStatus(missing
    ? t("marks.zip_done_partial", { n: files.length, m: missing })
    : t("marks.zip_done", { n: files.length }));
});

els.form.addEventListener("submit", runSearch);

document.addEventListener("websdr:lang", () => {
  if (window.WebsdrI18n && WebsdrI18n.applyDom) WebsdrI18n.applyDom(document);
  const call = (typeof window !== "undefined" && window.WEBSDR_CALLSIGN) || "";
  document.title = call
    ? t("search.title_call", { call: String(call).trim().toUpperCase() })
    : t("search.title");
  render();
});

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

function todayInputValue() {
  const p = zparts(Date.now());
  return `${p.y}-${pad(p.m)}-${pad(p.d)}`;
}

function boot() {
  const start = async () => {
    initHelpDialog();
    await loadDayMeta();
    const today = todayInputValue();
    const params = new URLSearchParams(location.search || "");
    // Datumsbereich standardmäßig heute (Stationszeitzone); URL-Parameter überschreiben
    els.from.value = params.get("from") || today;
    els.to.value = params.get("to") || today;
    if (params.get("q")) {
      els.q.value = params.get("q") || "";
      runSearch();
    }
  };
  if (window.WebsdrI18n && WebsdrI18n.whenReady) WebsdrI18n.whenReady(start);
  else start();
}
boot();
