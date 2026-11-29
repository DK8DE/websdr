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

  function setBody(text) {
    if (!overlay) return;
    var p = overlay.querySelector(".websdr-reconnect-body");
    if (p) p.textContent = text;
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
   * @param {{ healthUrl?: string, versionUrl?: string, expectCurrent?: string, beforeCurrent?: string, minWaitMs?: number, timeoutMs?: number, intervalMs?: number }} opts
   * @returns {Promise<boolean>} true wenn wieder erreichbar
   */
  async function waitUntilUp(opts) {
    opts = opts || {};
    var healthUrl = opts.healthUrl || "/api/health";
    var versionUrl = opts.versionUrl || "/api/update/version";
    var expectCurrent = opts.expectCurrent || "";
    var beforeCurrent = opts.beforeCurrent || "";
    var minWaitMs = opts.minWaitMs != null ? opts.minWaitMs : 10000;
    var timeoutMs = opts.timeoutMs != null ? opts.timeoutMs : 180000;
    var intervalMs = opts.intervalMs != null ? opts.intervalMs : 1200;
    var started = Date.now();
    var sawDown = false;
    var stableOk = 0;

    show(opts);
    if (minWaitMs > 0) await sleep(minWaitMs);

    while (Date.now() - started < timeoutMs) {
      var healthOk = false;
      try {
        var r = await fetch(healthUrl, {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store",
        });
        healthOk = !!r.ok;
      } catch (_) {
        sawDown = true;
        stableOk = 0;
        await sleep(intervalMs);
        continue;
      }

      if (!healthOk) {
        sawDown = true;
        stableOk = 0;
        await sleep(intervalMs);
        continue;
      }

      // Version prüfen: nach Apply soll die neue VERSION sichtbar sein
      var versionOk = true;
      if (expectCurrent || beforeCurrent) {
        try {
          var vr = await fetch(versionUrl, {
            method: "GET",
            credentials: "same-origin",
            cache: "no-store",
          });
          if (vr.ok) {
            var vd = await vr.json();
            var cur = String((vd && vd.current) || "");
            if (expectCurrent) {
              versionOk = cur === String(expectCurrent);
            } else if (beforeCurrent) {
              versionOk = cur && cur !== String(beforeCurrent);
            }
          } else {
            versionOk = false;
          }
        } catch (_) {
          versionOk = false;
        }
      }

      if (healthOk && versionOk) {
        stableOk += 1;
        // Nach erkanntem Neustart 2× OK abwarten; ohne Down reicht 1× nach minWait
        if (stableOk >= (sawDown ? 2 : 1)) {
          hide();
          return true;
        }
      } else {
        stableOk = 0;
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
      body: t(
        "update.wait_body",
        "Bitte warten – Pakete werden geladen. Das kann einige Minuten dauern. Die Seite lädt danach automatisch neu."
      ),
    });
    var applyOk = false;
    var message = "";
    var newCurrent = "";
    var beforeCurrent = "";
    try {
      var br = await fetch(opts.versionUrl || "/api/update/version", {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
      });
      if (br.ok) {
        var bd = await br.json();
        beforeCurrent = String((bd && bd.current) || "");
      }
    } catch (_) {}

    try {
      var r = await fetchPromise;
      try {
        var d = await r.json();
        applyOk = !!d.ok;
        message = d.message || "";
        newCurrent = String(d.current || "");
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

    setBody(
      t(
        "update.wait_restart",
        "Update fertig. Webdienst startet neu – die Seite lädt automatisch."
      )
    );

    var up = await waitUntilUp({
      healthUrl: opts.healthUrl,
      versionUrl: opts.versionUrl || "/api/update/version",
      expectCurrent: newCurrent || "",
      beforeCurrent: beforeCurrent || "",
      minWaitMs: opts.minWaitMs != null ? opts.minWaitMs : 10000,
      timeoutMs: opts.timeoutMs != null ? opts.timeoutMs : 180000,
      title: t("update.wait_title", "Neustart …"),
      body: t(
        "update.wait_restart",
        "Update fertig. Webdienst startet neu – die Seite lädt automatisch."
      ),
    });
    if (up) {
      // Frische GitHub-Prüfung / Session bereinigen
      var dest = opts.reloadUrl || (global.location.pathname + "?updated=1");
      if (dest.indexOf("updated=") < 0) {
        dest += (dest.indexOf("?") >= 0 ? "&" : "?") + "updated=1";
      }
      global.location.href = dest;
      return { ok: true, message: message };
    }
    hide();
    // Timeout: trotzdem Reload mit updated=1, damit Status nicht „veraltet“ klebt
    try {
      global.location.href =
        (opts.reloadUrl || global.location.pathname) +
        ((opts.reloadUrl || global.location.pathname).indexOf("?") >= 0 ? "&" : "?") +
        "updated=1";
    } catch (_) {}
    return {
      ok: false,
      message: t(
        "update.wait_timeout",
        "Zeitüberschreitung – bitte die Seite neu laden und unter Update erneut prüfen."
      ),
    };
  }

  global.WebsdrReconnect = {
    show: show,
    hide: hide,
    waitUntilUp: waitUntilUp,
    runUpdateApply: runUpdateApply,
  };
})(window);
