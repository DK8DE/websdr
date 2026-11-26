/**
 * Darstellung: ein Button Auto → Hell → Dunkel → Auto (Hell/Dunkel/Auto).
 * Nur RAM – kein Storage. Reload → Auto (System).
 * Labels über WebsdrI18n wenn vorhanden.
 */
(function () {
  "use strict";
  const root = document.documentElement;
  const ORDER = ["system", "light", "dark"];
  const FALLBACK = {
    system: "Darstellung: Auto – folgt dem System (klicken für Hell)",
    light: "Darstellung: Hell (klicken für Dunkel)",
    dark: "Darstellung: Dunkel (klicken für Auto)",
  };
  function defaultMode() {
    const d = (typeof window !== "undefined" && (window.WEBSDR_DEFAULT_THEME || (window.WEBSDR_BRANDING && window.WEBSDR_BRANDING.default_theme))) || "system";
    return d === "light" || d === "dark" ? d : "system";
  }

  let mode = defaultMode();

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

  function setMode(next, fromUser) {
    mode = next === "light" || next === "dark" ? next : "system";
    if (fromUser) window.WEBSDR_THEME_USER = true;
    apply();
  }

  function cycle() {
    const i = ORDER.indexOf(mode);
    setMode(ORDER[(i + 1) % ORDER.length], true);
  }

  window.WebsdrTheme = { setMode, getMode: () => mode, cycle, apply };

  document.addEventListener("DOMContentLoaded", () => {
    if (!window.WEBSDR_THEME_USER) mode = defaultMode();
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
