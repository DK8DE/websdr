/*
 * Markierungen für den öffentlichen Player – nur im eigenen Browser (localStorage).
 * Wird von player.js und marks.js gemeinsam genutzt.
 */
"use strict";

(function (global) {
  const KEY = "websdr.marks";
  const listeners = new Set();

  function storageOk() {
    return !global.WebsdrConsent || global.WebsdrConsent.allowed();
  }

  function load() {
    if (!storageOk()) return {};
    try {
      const raw = localStorage.getItem(KEY);
      if (!raw) return {};
      const data = JSON.parse(raw);
      return data && typeof data === "object" && !Array.isArray(data) ? data : {};
    } catch (_) {
      return {};
    }
  }

  function save(map) {
    if (!storageOk()) {
      notify();
      return false;
    }
    try {
      localStorage.setItem(KEY, JSON.stringify(map));
    } catch (_) { /* privater Modus / voll */ }
    notify();
    return true;
  }

  function notify() {
    for (const fn of listeners) {
      try { fn(); } catch (_) { /* Listener-Fehler ignorieren */ }
    }
  }

  const Marks = {
    all() {
      return Object.values(load()).sort((a, b) => (b.start || 0) - (a.start || 0));
    },

    count() {
      return Object.keys(load()).length;
    },

    has(id) {
      return Boolean(id && load()[id]);
    },

    get(id) {
      return id ? load()[id] || null : null;
    },

    add(entry) {
      if (!storageOk() || !entry || !entry.id) return false;
      const map = load();
      map[entry.id] = {
        id: entry.id,
        relay_id: entry.relay_id || "",
        relay_name: entry.relay_name || entry.relay_id || "",
        kind: entry.kind || "output",
        start: Number(entry.start) || 0,
        dur: Number(entry.dur) || 0,
        mp3: entry.mp3 || "",
        file: entry.file || `${entry.id}.mp3`,
        marked_at: Date.now(),
      };
      return save(map) !== false;
    },

    remove(id) {
      if (!storageOk() || !id) return false;
      const map = load();
      if (!map[id]) return false;
      delete map[id];
      save(map);
      return true;
    },

    removeMany(ids) {
      if (!storageOk()) return 0;
      const map = load();
      let n = 0;
      for (const id of ids || []) {
        if (map[id]) { delete map[id]; n++; }
      }
      if (n) save(map);
      return n;
    },

    /** Setzt oder entfernt die Markierung. Liefert true, wenn jetzt markiert. */
    toggle(entry) {
      if (!storageOk() || !entry || !entry.id) return false;
      if (this.has(entry.id)) {
        this.remove(entry.id);
        return false;
      }
      this.add(entry);
      return true;
    },

    clear() {
      try {
        localStorage.removeItem(KEY);
      } catch (_) {}
      notify();
    },

    storageAllowed() {
      return storageOk();
    },

    onChange(fn) {
      if (typeof fn === "function") listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };

  // Andere Tabs (Player ↔ Markier-Liste) abgleichen
  global.addEventListener("storage", e => {
    if (e.key === KEY) notify();
  });

  global.Marks = Marks;
})(typeof window !== "undefined" ? window : globalThis);
