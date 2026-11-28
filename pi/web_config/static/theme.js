/**
 * Darstellung: ein Button Auto → Hell → Dunkel → Auto.
 * Auswahl bleibt in localStorage (websdr.theme) über Seitenwechsel erhalten.
 */
(function () {
  "use strict";
  const STORAGE_KEY = "websdr.theme";
  const root = document.documentElement;
  const ORDER = ["system", "light", "dark"];
  const FALLBACK = {
    system: "Darstellung: Auto – folgt dem System (klicken für Hell)",
    light: "Darstellung: Hell (klicken für Dunkel)",
    dark: "Darstellung: Dunkel (klicken für Auto)",
  };

  function readStored() {
    try {
      const v = localStorage.getItem(STORAGE_KEY);
      if (v === "light" || v === "dark" || v === "system") return v;
    } catch (_) {}
    return "system";
  }

  function writeStored(m) {
    try {
      localStorage.setItem(STORAGE_KEY, m);
    } catch (_) {}
  }

  let mode = readStored();

  function labelFor(m) {
    const key = m === "light" ? "theme.light" : m === "dark" ? "theme.dark" : "theme.system";
    if (window.WebsdrI18n && typeof window.WebsdrI18n.t === "function") {
      return window.WebsdrI18n.t(key);
    }
    return FALLBACK[m] || FALLBACK.system;
  }

  function resolved() {
    if (mode === "light" || mode === "dark") return mode;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function apply() {
    root.dataset.themeMode = mode;
    root.dataset.theme = resolved();
    document.querySelectorAll("[data-theme-cycle]").forEach((btn) => {
      btn.dataset.themeMode = mode;
      const lab = labelFor(mode);
      btn.setAttribute("aria-label", lab);
      btn.title = lab;
    });
  }

  function setMode(next) {
    mode = next === "light" || next === "dark" ? next : "system";
    writeStored(mode);
    apply();
  }

  function cycle() {
    const i = ORDER.indexOf(mode);
    setMode(ORDER[(i + 1) % ORDER.length]);
  }

  window.WebsdrTheme = { setMode, getMode: () => mode, cycle, apply };

  // Sofort anwenden (vermeidet kurzes Flimmern beim Laden)
  apply();

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-theme-cycle]").forEach((btn) => {
      btn.addEventListener("click", cycle);
    });
    apply();
  });

  document.addEventListener("websdr:lang", () => apply());

  try {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
      if (mode === "system") apply();
    });
  } catch (_) {}
})();
