/**
 * DE/EN Umschaltung: localStorage websdr.lang + Cookie websdr_lang.
 * Kataloge: window.WEBSDR_I18N_CATALOGS oder Fetch von i18n/{lang}.json
 */
(function () {
  "use strict";

  var STORAGE_KEY = "websdr.lang";
  var COOKIE_NAME = "websdr_lang";
  var DEFAULT_LANG = "de";
  var catalogs = (typeof window !== "undefined" && window.WEBSDR_I18N_CATALOGS) || {};
  var current = DEFAULT_LANG;
  var ready = false;
  var readyWaiters = [];

  function normalize(lang) {
    if (!lang) return DEFAULT_LANG;
    var s = String(lang).toLowerCase();
    if (s.indexOf("en") === 0) return "en";
    if (s.indexOf("de") === 0) return "de";
    return DEFAULT_LANG;
  }

  function storageAllowed() {
    // Config-UI ohne consent.js: immer erlaubt. Player: nur nach Zustimmung.
    if (!window.WebsdrConsent) return true;
    return window.WebsdrConsent.allowed();
  }

  function readStored() {
    if (storageAllowed()) {
      try {
        var v = localStorage.getItem(STORAGE_KEY);
        if (v) return normalize(v);
      } catch (_) {}
    }
    if (typeof window !== "undefined" && window.WEBSDR_LANG) {
      return normalize(window.WEBSDR_LANG);
    }
    if (typeof window !== "undefined" && window.WEBSDR_DEFAULT_LANG) {
      return normalize(window.WEBSDR_DEFAULT_LANG);
    }
    return null;
  }

  function stationDefaultUrl() {
    var scripts = document.getElementsByTagName("script");
    for (var i = 0; i < scripts.length; i++) {
      var src = scripts[i].src || "";
      if (src.indexOf("lang.js") >= 0) {
        return src.replace(/[^/]+$/, "") + "data/station.json";
      }
    }
    return "data/station.json";
  }

  function writeCookie(lang) {
    if (!storageAllowed()) return;
    try {
      document.cookie =
        COOKIE_NAME +
        "=" +
        encodeURIComponent(lang) +
        "; path=/; max-age=31536000; SameSite=Lax";
    } catch (_) {}
  }

  function persistNow() {
    if (!storageAllowed()) return;
    try {
      localStorage.setItem(STORAGE_KEY, current);
    } catch (_) {}
    writeCookie(current);
  }

  function format(str, params) {
    if (!params) return str;
    return String(str).replace(/\{(\w+)\}/g, function (_, name) {
      return params[name] != null ? String(params[name]) : "{" + name + "}";
    });
  }

  function t(key, params) {
    var cat = catalogs[current] || {};
    var text = cat[key];
    if (text == null && current !== DEFAULT_LANG) {
      text = (catalogs[DEFAULT_LANG] || {})[key];
    }
    if (text == null) text = key;
    return format(text, params);
  }

  function applyDom(root) {
    var scope = root || document;
    if (!scope.querySelectorAll) return;
    scope.querySelectorAll("[data-i18n]").forEach(function (el) {
      var key = el.getAttribute("data-i18n");
      if (!key) return;
      var html = el.getAttribute("data-i18n-html");
      if (html === "1") el.innerHTML = t(key);
      else el.textContent = t(key);
    });
    scope.querySelectorAll("[data-i18n-title]").forEach(function (el) {
      var key = el.getAttribute("data-i18n-title");
      if (key) el.title = t(key);
    });
    scope.querySelectorAll("[data-i18n-aria]").forEach(function (el) {
      var key = el.getAttribute("data-i18n-aria");
      if (key) el.setAttribute("aria-label", t(key));
    });
    scope.querySelectorAll("[data-i18n-placeholder]").forEach(function (el) {
      var key = el.getAttribute("data-i18n-placeholder");
      if (key) el.setAttribute("placeholder", t(key));
    });
    document.documentElement.lang = current;
    document.querySelectorAll("[data-lang-toggle]").forEach(function (btn) {
      btn.dataset.lang = current;
      btn.setAttribute(
        "aria-label",
        current === "en" ? t("lang.switch_en") : t("lang.switch")
      );
      btn.title = current === "en" ? t("lang.switch_en") : t("lang.switch");
      var de = btn.querySelector("[data-lang-de]");
      var en = btn.querySelector("[data-lang-en]");
      if (de) de.classList.toggle("active", current === "de");
      if (en) en.classList.toggle("active", current === "en");
    });
  }

  function emit() {
    try {
      document.dispatchEvent(
        new CustomEvent("websdr:lang", { detail: { lang: current } })
      );
    } catch (_) {}
    if (window.WebsdrTheme && typeof window.WebsdrTheme.apply === "function") {
      window.WebsdrTheme.apply();
    }
  }

  function setLang(lang, opts) {
    opts = opts || {};
    current = normalize(lang);
    if (storageAllowed()) {
      try {
        localStorage.setItem(STORAGE_KEY, current);
      } catch (_) {}
      writeCookie(current);
    }
    applyDom(document);
    emit();
    if (opts.reload || document.documentElement.getAttribute("data-i18n-server") === "1") {
      if (!opts.skipReload) {
        // Cookie ist gesetzt – Reload ohne sticky ?lang=
        var url = new URL(window.location.href);
        url.searchParams.delete("lang");
        window.location.replace(url.pathname + url.search + url.hash);
        return;
      }
    }
  }

  function cycle() {
    setLang(current === "de" ? "en" : "de");
  }

  function catalogUrl(lang) {
    var scripts = document.getElementsByTagName("script");
    var base = "";
    for (var i = 0; i < scripts.length; i++) {
      var src = scripts[i].src || "";
      if (src.indexOf("lang.js") >= 0) {
        base = src.replace(/[^/]+$/, "");
        break;
      }
    }
    return base + "i18n/" + lang + ".json";
  }

  function loadOne(lang) {
    if (catalogs[lang]) return Promise.resolve(catalogs[lang]);
    return fetch(catalogUrl(lang), { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("i18n " + lang);
        return r.json();
      })
      .then(function (data) {
        catalogs[lang] = data || {};
        return catalogs[lang];
      })
      .catch(function () {
        catalogs[lang] = catalogs[lang] || {};
        return catalogs[lang];
      });
  }

  function whenReady(cb) {
    if (ready) cb();
    else readyWaiters.push(cb);
  }

  function markReady() {
    ready = true;
    applyDom(document);
    emit();
    readyWaiters.splice(0).forEach(function (cb) {
      try {
        cb();
      } catch (_) {}
    });
  }

  function finishBoot() {
    if (storageAllowed()) writeCookie(current);
    document.documentElement.lang = current;
    var need = ["de", "en"].filter(function (l) {
      return !catalogs[l];
    });
    if (!need.length) {
      markReady();
      return;
    }
    Promise.all(need.map(loadOne)).then(markReady);
  }

  function boot() {
    var stored = readStored();
    if (stored) {
      current = stored;
      finishBoot();
      return;
    }
    // Öffentlicher Player: Default aus data/station.json (FTP), sonst DE
    fetch(stationDefaultUrl(), { cache: "no-store" })
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (d) {
        if (d && d.default_lang) current = normalize(d.default_lang);
        else current = DEFAULT_LANG;
      })
      .catch(function () {
        current = DEFAULT_LANG;
      })
      .then(finishBoot);
  }

  window.WebsdrI18n = {
    t: t,
    getLang: function () {
      return current;
    },
    setLang: setLang,
    cycle: cycle,
    applyDom: applyDom,
    whenReady: whenReady,
    persistNow: persistNow,
    storageAllowed: storageAllowed,
    localeTag: function () {
      return current === "en" ? "en-GB" : "de-DE";
    },
    bindFormValidation: bindFormValidation,
  };

  function localizeValidity(el) {
    if (!el || !el.validity) return;
    var v = el.validity;
    if (v.valid) {
      el.setCustomValidity("");
      return;
    }
    if (v.valueMissing) el.setCustomValidity(t("validation.required"));
    else if (v.typeMismatch) el.setCustomValidity(t("validation.type"));
    else if (v.patternMismatch) el.setCustomValidity(t("validation.pattern"));
    else if (v.rangeUnderflow)
      el.setCustomValidity(t("validation.min", { min: el.min }));
    else if (v.rangeOverflow)
      el.setCustomValidity(t("validation.max", { max: el.max }));
    else if (v.stepMismatch) el.setCustomValidity(t("validation.step"));
    else if (v.badInput) el.setCustomValidity(t("validation.number"));
    else if (v.tooShort) el.setCustomValidity(t("validation.too_short"));
    else if (v.tooLong) el.setCustomValidity(t("validation.too_long"));
    else el.setCustomValidity(t("validation.invalid"));
  }

  function bindFormValidation(root) {
    var scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll("form").forEach(function (form) {
      if (form.getAttribute("data-i18n-validity") === "0") return;
      if (form.getAttribute("data-i18n-validity-bound") === "1") return;
      form.setAttribute("data-i18n-validity-bound", "1");
      form.querySelectorAll("input, select, textarea").forEach(function (el) {
        el.addEventListener("invalid", function () {
          localizeValidity(el);
        });
        el.addEventListener("input", function () {
          el.setCustomValidity("");
        });
        el.addEventListener("change", function () {
          el.setCustomValidity("");
        });
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-lang-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        cycle();
      });
    });
    whenReady(function () {
      bindFormValidation(document);
    });
  });

  boot();
})();
