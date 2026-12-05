/**
 * Cookie-/Speicher-Einwilligung nur für den öffentlichen Player.
 * Speichert Sprache (Cookie/localStorage) und Markierungen nur nach „Ja“.
 * Entscheidung selbst: localStorage websdr.consent = yes|no
 */
(function () {
  "use strict";

  var KEY = "websdr.consent";
  var decision = null; // "yes" | "no" | null
  var banner = null;

  function read() {
    try {
      var v = localStorage.getItem(KEY);
      if (v === "yes" || v === "no") return v;
    } catch (_) {}
    return null;
  }

  function write(val) {
    try {
      localStorage.setItem(KEY, val);
    } catch (_) {}
    decision = val;
  }

  function t(key, fallback) {
    if (window.WebsdrI18n && typeof window.WebsdrI18n.t === "function") {
      var s = window.WebsdrI18n.t(key);
      if (s && s !== key) return s;
    }
    return fallback;
  }

  function allowed() {
    if (decision === null) decision = read();
    return decision === "yes";
  }

  function decided() {
    if (decision === null) decision = read();
    return decision === "yes" || decision === "no";
  }

  function clearPrefs() {
    try {
      localStorage.removeItem("websdr.lang");
      localStorage.removeItem("websdr.marks");
    } catch (_) {}
    try {
      document.cookie =
        "websdr_lang=; path=/; max-age=0; SameSite=Lax";
    } catch (_) {}
    if (window.Marks && typeof window.Marks.clear === "function") {
      window.Marks.clear();
    }
  }

  function emit() {
    try {
      document.dispatchEvent(
        new CustomEvent("websdr:consent", { detail: { allowed: allowed() } })
      );
    } catch (_) {}
  }

  function hideBanner() {
    if (banner && banner.parentNode) banner.parentNode.removeChild(banner);
    banner = null;
    document.documentElement.classList.remove("consent-open");
  }

  function applyBannerText() {
    if (!banner) return;
    var title = banner.querySelector("[data-consent-title]");
    var body = banner.querySelector("[data-consent-body]");
    var yes = banner.querySelector("[data-consent-yes]");
    var no = banner.querySelector("[data-consent-no]");
    if (title)
      title.textContent = t("consent.title", "Cookies & lokale Speicherung");
    if (body)
      body.textContent = t(
        "consent.body",
        "Wir speichern in diesem Browser deine Spracheinstellung und die von dir markierten Aufnahmen (Cookie/localStorage). Ohne Zustimmung funktioniert Markieren nicht, und die Sprache wird nicht gemerkt."
      );
    if (yes) yes.textContent = t("consent.yes", "Ja, speichern");
    if (no) no.textContent = t("consent.no", "Nein");
  }

  function accept() {
    write("yes");
    hideBanner();
    emit();
    if (window.WebsdrI18n && typeof window.WebsdrI18n.persistNow === "function") {
      window.WebsdrI18n.persistNow();
    }
  }

  function decline() {
    write("no");
    clearPrefs();
    hideBanner();
    emit();
  }

  function showBanner() {
    if (banner || decided()) return;
    document.documentElement.classList.add("consent-open");
    banner = document.createElement("div");
    banner.className = "consent-banner";
    banner.setAttribute("role", "dialog");
    banner.setAttribute("aria-live", "polite");
    banner.innerHTML =
      '<div class="consent-inner">' +
      '<div class="consent-text">' +
      '<strong data-consent-title></strong>' +
      '<p data-consent-body></p>' +
      "</div>" +
      '<div class="consent-actions">' +
      '<button type="button" class="btn" data-consent-yes></button>' +
      '<button type="button" class="btn secondary" data-consent-no></button>' +
      "</div></div>";
    applyBannerText();
    banner.querySelector("[data-consent-yes]").addEventListener("click", accept);
    banner.querySelector("[data-consent-no]").addEventListener("click", decline);
    document.body.appendChild(banner);
  }

  function boot() {
    // Embeds: keine Markierungen / kein Nutzen vom Banner – deckt im iframe die Steuerung ab
    var embed = !!(window.WEBSDR_LIVE_EMBED || window.WEBSDR_RELAY
      || (document.documentElement && document.documentElement.classList.contains("embed-mode")));
    decision = read();
    if (embed) {
      if (!decided()) decision = "no";
      return;
    }
    if (!decided()) {
      if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", showBanner);
      } else {
        showBanner();
      }
    }
    document.addEventListener("websdr:lang", applyBannerText);
  }

  window.WebsdrConsent = {
    allowed: allowed,
    decided: decided,
    accept: accept,
    decline: decline,
    show: showBanner,
  };

  boot();
})();
