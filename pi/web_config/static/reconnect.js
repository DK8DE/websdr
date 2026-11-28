/**
 * Warte-Overlay + Health-Polling nach Update/Dienst-Neustart.
 * Verhindert die leere Browserseite, wenn Waitress kurz weg ist.
 */
(function (global) {
  "use strict";

  var overlay = null;

  function t(key, fallback) {
    try {
      if (global.WebsdrI18n && typeof global.WebsdrI18n.t === "function") {
        var s = global.WebsdrI18n.t(key);
        if (s && s !== key) return s;
      }
    } catch (_) {}
    return fallback || key;
  }

  function ensureOverlay() {
    if (overlay && overlay.parentNode) return overlay;
    overlay = document.createElement("div");
    overlay.id = "websdr-reconnect-overlay";
    overlay.setAttribute("role", "alertdialog");
    overlay.setAttribute("aria-live", "assertive");
    overlay.innerHTML =
      '<div class="websdr-reconnect-card">' +
      '<div class="websdr-reconnect-spinner" aria-hidden="true"></div>' +
      '<h2 class="websdr-reconnect-title"></h2>' +
      '<p class="websdr-reconnect-body"></p>' +
      "</div>";
    document.body.appendChild(overlay);
    return overlay;
  }

  function show(opts) {
    opts = opts || {};
    var el = ensureOverlay();
    el.querySelector(".websdr-reconnect-title").textContent =
      opts.title || t("update.wait_title", "Update / Neustart");
    el.querySelector(".websdr-reconnect-body").textContent =
      opts.body || t("update.wait_body", "Bitte warten – die Seite lädt automatisch neu.");
    el.hidden = false;
    document.documentElement.classList.add("websdr-reconnect-active");
  }

  function hide() {
    if (overlay) overlay.hidden = true;
    document.documentElement.classList.remove("websdr-reconnect-active");
  }

  function sleep(ms) {
    return new Promise(function (resolve) {
      setTimeout(resolve, ms);
    });
  }

  /**
   * @param {{ healthUrl?: string, minWaitMs?: number, timeoutMs?: number, intervalMs?: number }} opts
   * @returns {Promise<boolean>} true wenn wieder erreichbar
   */
  async function waitUntilUp(opts) {
    opts = opts || {};
    var healthUrl = opts.healthUrl || "/api/health";
    var minWaitMs = opts.minWaitMs != null ? opts.minWaitMs : 4500;
    var timeoutMs = opts.timeoutMs != null ? opts.timeoutMs : 120000;
    var intervalMs = opts.intervalMs != null ? opts.intervalMs : 1000;
    var started = Date.now();

    show(opts);
    if (minWaitMs > 0) await sleep(minWaitMs);

    while (Date.now() - started < timeoutMs) {
      try {
        var r = await fetch(healthUrl, {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
        });
        if (r.ok) {
          hide();
          return true;
        }
      } catch (_) {
        /* Dienst noch down – weiter pollen */
      }
      await sleep(intervalMs);
    }
    hide();
    return false;
  }

  /**
   * Apply-Fetch ausführen, Overlay halten, dann neu laden.
   * Netzwerkfehler nach erfolgreichem Apply gelten als erwarteter Neustart.
   */
  async function runUpdateApply(fetchPromise, opts) {
    opts = opts || {};
    show({
      title: t("update.wait_title", "Update läuft …"),
      body: t("update.wait_body", "Bitte warten – die Seite lädt automatisch neu."),
    });
    var applyOk = false;
    var message = "";
    try {
      var r = await fetchPromise;
      try {
        var d = await r.json();
        applyOk = !!d.ok;
        message = d.message || "";
      } catch (_) {
        // Antwort abgeschnitten durch Neustart
        applyOk = true;
      }
    } catch (_) {
      applyOk = true;
    }

    if (!applyOk) {
      hide();
      return { ok: false, message: message || t("dash.update_failed", "Update fehlgeschlagen") };
    }

    var up = await waitUntilUp({
      healthUrl: opts.healthUrl,
      minWaitMs: opts.minWaitMs != null ? opts.minWaitMs : 4500,
      timeoutMs: opts.timeoutMs,
      title: t("update.wait_title", "Neustart …"),
      body: t("update.wait_restart", "Webdienst startet neu. Die Seite lädt automatisch."),
    });
    if (up) {
      global.location.reload();
      return { ok: true, message: message };
    }
    hide();
    return {
      ok: false,
      message: t("update.wait_timeout", "Zeitüberschreitung – bitte Seite manuell neu laden."),
    };
  }

  global.WebsdrReconnect = {
    show: show,
    hide: hide,
    waitUntilUp: waitUntilUp,
    runUpdateApply: runUpdateApply,
  };
})(window);
