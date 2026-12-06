/*
 * Seite „Markiert“: Liste aus localStorage, Anhören, Einzel-Download, ZIP.
 */
"use strict";

function t(k, p) {
  return (window.WebsdrI18n && WebsdrI18n.t) ? WebsdrI18n.t(k, p) : k;
}

function accessProtected() {
  if (typeof window !== "undefined" && window.WEBSDR_LOCAL_PLAYER) return false;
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

function displayTz() {
  const w = typeof window !== "undefined" ? window : null;
  if (w && w.WEBSDR_TZ) return String(w.WEBSDR_TZ);
  if (w && w.WEBSDR_BRANDING && w.WEBSDR_BRANDING.timezone) {
    return String(w.WEBSDR_BRANDING.timezone);
  }
  return "Europe/Berlin";
}
(function applyMarksTitle() {
  function paint(call) {
    call = String(call || "").trim().toUpperCase();
    const brand = (typeof window !== "undefined" && window.WEBSDR_BRANDING) || {};
    const heading = String(brand.title || "WebSDR").trim() || "WebSDR";
    document.title = call
      ? t("marks.title_call", { call })
      : (heading !== "WebSDR" ? ("Markierte Aufnahmen – " + heading) : t("marks.title"));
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

function fmtDateTime(ms) {
  const p = zparts(ms);
  return `${pad(p.d)}.${pad(p.m)}.${p.y} ${pad(p.h)}:${pad(p.mi)}:${pad(p.s)}`;
}

function fmtDur(s) {
  s = Number(s) || 0;
  return s >= 60
    ? `${Math.floor(s / 60)}:${pad(Math.round(s % 60))}${t("player.dur_min")}`
    : `${Math.round(s)}${t("player.dur_s")}`;
}

function kindLabel(kind) {
  return kind === "input" ? t("player.input") : t("player.output");
}

// ------------------------------------------------------------------ ZIP (store, ohne Kompression)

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

/** Baut eine ZIP-Datei (Methode store) aus { name, data:Uint8Array }[]. */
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

// ------------------------------------------------------------------ Seite

const els = {
  body: document.getElementById("marks-body"),
  table: document.getElementById("marks-table"),
  empty: document.getElementById("marks-empty"),
  selAll: document.getElementById("sel-all"),
  btnZip: document.getElementById("btn-zip"),
  zipLabel: document.getElementById("zip-label"),
  btnRemove: document.getElementById("btn-remove"),
  status: document.getElementById("marks-status"),
};

const preview = new Audio();
preview.preload = "none";
let previewId = null;

function selectedIds() {
  return [...els.body.querySelectorAll("input.row-sel:checked")].map(c => c.value);
}

function setStatus(text) {
  els.status.textContent = text || "";
}

function updateToolbar() {
  const ids = selectedIds();
  const n = ids.length;
  els.btnZip.disabled = n === 0 || els.btnZip.classList.contains("busy");
  els.btnRemove.disabled = n === 0 || els.btnZip.classList.contains("busy");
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

function render() {
  const items = Marks.all();
  stopPreview();
  els.body.textContent = "";
  els.empty.hidden = items.length > 0;
  els.table.hidden = items.length === 0;
  els.selAll.checked = false;
  els.selAll.indeterminate = false;
  if (window.WebsdrI18n && WebsdrI18n.applyDom) WebsdrI18n.applyDom(document);

  for (const m of items) {
    const tr = document.createElement("tr");
    tr.dataset.id = m.id;
    if (m.missing) tr.classList.add("missing");

    const kind = kindLabel(m.kind);
    const kindClass = m.kind === "input" ? "" : " out";

    tr.innerHTML = `
      <td class="col-check"><input type="checkbox" class="row-sel" value="${m.id}"></td>
      <td>
        <span class="relay-name">${escapeHtml(m.relay_name || m.relay_id)}</span>
        <span class="p-kind${kindClass}">${kind}</span>
      </td>
      <td class="col-time">${fmtDateTime(m.start)}</td>
      <td class="col-dur">${fmtDur(m.dur)}</td>
      <td class="col-actions">
        <button type="button" class="btn btn-listen" title="${t("marks.listen")}" data-id="${m.id}">
          <svg viewBox="0 0 24 24"><path d="M7 4v16l13-8z"/></svg>
        </button>
        <button type="button" class="btn btn-one-dl" title="${t("marks.dl_mp3")}" data-id="${m.id}">
          <svg viewBox="0 0 24 24"><path d="M11 3h2v10l3.5-3.5 1.4 1.4L12 16.8l-5.9-5.9 1.4-1.4L11 13zM5 19h14v2H5z"/></svg>
        </button>
        <button type="button" class="btn btn-one-rm" title="${t("marks.unmark")}" data-id="${m.id}">
          <svg viewBox="0 0 24 24"><path d="M6.4 5l5.6 5.6L17.6 5 19 6.4 13.4 12 19 17.6 17.6 19 12 13.4 6.4 19 5 17.6 10.6 12 5 6.4z"/></svg>
        </button>
        <span class="missing-hint" hidden>${t("marks.missing")}</span>
      </td>`;
    els.body.appendChild(tr);
  }
  updateToolbar();
  setStatus(items.length ? t("marks.marked_count", { n: items.length }) : "");
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function findMark(id) {
  return Marks.get(id);
}

els.body.addEventListener("change", e => {
  if (e.target.classList.contains("row-sel")) updateToolbar();
});

els.selAll.addEventListener("change", () => {
  for (const c of els.body.querySelectorAll("input.row-sel")) c.checked = els.selAll.checked;
  updateToolbar();
});

els.body.addEventListener("click", e => {
  const btn = e.target.closest("button");
  if (!btn) return;
  const id = btn.dataset.id;
  const m = findMark(id);
  if (!m) return;

  if (btn.classList.contains("btn-listen")) {
    if (previewId === id && !preview.paused) {
      stopPreview();
      return;
    }
    stopPreview();
    previewId = id;
    preview.src = mediaUrl(m.mp3);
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
    a.href = mediaUrl(m.mp3);
    a.download = m.file || `${m.id}.mp3`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    return;
  }

  if (btn.classList.contains("btn-one-rm")) {
    Marks.remove(id);
  }
});

preview.addEventListener("ended", stopPreview);
preview.addEventListener("error", () => {
  if (!previewId) return;
  const tr = els.body.querySelector(`tr[data-id="${previewId}"]`);
  if (tr) {
    tr.classList.add("missing");
    const hint = tr.querySelector(".missing-hint");
    if (hint) hint.hidden = false;
  }
  setStatus(t("marks.gone"));
  stopPreview();
});

els.btnRemove.addEventListener("click", () => {
  const ids = selectedIds();
  if (!ids.length) return;
  Marks.removeMany(ids);
});

els.btnZip.addEventListener("click", async () => {
  const ids = selectedIds();
  if (!ids.length) return;
  els.btnZip.classList.add("busy");
  els.btnZip.disabled = true;
  els.btnRemove.disabled = true;

  const files = [];
  let missing = 0;
  for (let i = 0; i < ids.length; i++) {
    const m = findMark(ids[i]);
    if (!m) continue;
    setStatus(t("marks.zip_progress", { i: i + 1, n: ids.length }));
    els.zipLabel.textContent = t("marks.zip_progress", { i: i + 1, n: ids.length });
    try {
      const res = await fetch(mediaUrl(m.mp3), { cache: "force-cache", credentials: "same-origin" });
      if (!res.ok) throw new Error(String(res.status));
      const buf = new Uint8Array(await res.arrayBuffer());
      const name = `${m.relay_id || "relay"}/${m.file || `${m.id}.mp3`}`;
      files.push({ name, data: buf });
    } catch (_) {
      missing++;
      const tr = els.body.querySelector(`tr[data-id="${m.id}"]`);
      if (tr) {
        tr.classList.add("missing");
        const hint = tr.querySelector(".missing-hint");
        if (hint) hint.hidden = false;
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
  const blob = buildZip(files);
  downloadBlob(blob, `websdr-markiert-${day}.zip`);
  setStatus(missing
    ? t("marks.zip_done_partial", { n: files.length, m: missing })
    : t("marks.zip_done", { n: files.length }));
});

document.addEventListener("websdr:lang", () => {
  if (window.WebsdrI18n && WebsdrI18n.applyDom) WebsdrI18n.applyDom(document);
  const call = (typeof window !== "undefined" && window.WEBSDR_CALLSIGN) || "";
  document.title = call
    ? t("marks.title_call", { call: String(call).trim().toUpperCase() })
    : t("marks.title");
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

function boot() {
  const start = () => {
    initHelpDialog();
    Marks.onChange(render);
    render();
  };
  if (window.WebsdrI18n && WebsdrI18n.whenReady) WebsdrI18n.whenReady(start);
  else start();
}
boot();