/**
 * Darstellung: ein Button Auto → Hell → Dunkel → Auto (Hell/Dunkel/Auto).
 * Nur RAM – kein Storage. Reload → Auto (System).
 */
(function () {
  "use strict";
  const root = document.documentElement;
  const ORDER = ["system", "light", "dark"];
  const LABELS = {
    system: "Darstellung: Auto – folgt dem System (klicken für Hell)",
    light: "Darstellung: Hell (klicken für Dunkel)",
    dark: "Darstellung: Dunkel (klicken für Auto)",
  };
  let mode = "system";

  function resolved() {
    if (mode === "light" || mode === "dark") return mode;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function apply() {
    root.dataset.themeMode = mode;
    root.dataset.theme = resolved();
    document.querySelectorAll("[data-theme-cycle]").forEach((btn) => {
      btn.dataset.themeMode = mode;
      btn.setAttribute("aria-label", LABELS[mode] || LABELS.system);
      btn.title = LABELS[mode] || LABELS.system;
    });
  }

  function setMode(next) {
    mode = next === "light" || next === "dark" ? next : "system";
    apply();
  }

  function cycle() {
    const i = ORDER.indexOf(mode);
    setMode(ORDER[(i + 1) % ORDER.length]);
  }

  window.WebsdrTheme = { setMode, getMode: () => mode, cycle, apply };

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-theme-cycle]").forEach((btn) => {
      btn.addEventListener("click", cycle);
    });
    apply();
  });

  try {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
      if (mode === "system") apply();
    });
  } catch (_) {}
})();
