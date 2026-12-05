/*
 * Meldet die Dokumenthöhe an den Parent (iframe Auto-Höhe).
 * Live-Embed: Höhe nur wachsen lassen – bei Ruhe/ohne Verkehr nicht kollabieren.
 * Nach Audioanalyse/Spektrum: websdrNotifyEmbedHeight() bzw. Event websdr:embed-resize.
 */
"use strict";
(function () {
  var last = 0;
  var floor = 0;
  function isLiveEmbed() {
    return !!window.WEBSDR_LIVE_EMBED;
  }
  function relayId() {
    if (isLiveEmbed()) return "live";
    return window.WEBSDR_RELAY || "";
  }
  function contentHeight() {
    var h = Math.ceil(
      Math.max(
        document.documentElement.scrollHeight || 0,
        document.body ? document.body.scrollHeight : 0,
        document.documentElement.offsetHeight || 0,
        document.body ? document.body.offsetHeight : 0
      )
    );
    var live = document.getElementById("live-panel");
    if (live && !live.hidden) {
      var lr = live.getBoundingClientRect();
      var top = lr.top || 0;
      h = Math.max(
        h,
        Math.ceil(lr.height + top + 12),
        Math.ceil((live.scrollHeight || 0) + top + 12),
        Math.ceil((live.offsetHeight || 0) + top + 12)
      );
      // Offene Analyse-Hosts explizit einrechnen (nach hidden→sichtbar oft verzögert)
      var hosts = live.querySelectorAll(".live-anal-host:not([hidden]), .anal-panel:not([hidden])");
      for (var i = 0; i < hosts.length; i++) {
        var br = hosts[i].getBoundingClientRect();
        if (br.height > 0) h = Math.max(h, Math.ceil(br.bottom + 12));
      }
    }
    return h;
  }
  function send(force) {
    var h = contentHeight();
    if (isLiveEmbed()) {
      // Mindesthöhe halten; einmal erreichte Höhe nicht wieder verkleinern
      h = Math.max(h, 280, floor);
      floor = Math.max(floor, h);
    }
    if (h < 1 || (!force && h === last)) return;
    last = h;
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(
        { type: "websdr-embed-height", height: h, relay: relayId() },
        "*"
      );
    }
  }
  function tick() {
    send(true);
    requestAnimationFrame(function () { setTimeout(function () { send(true); }, 50); });
  }
  function notify() {
    last = 0;
    send(true);
    requestAnimationFrame(function () {
      send(true);
      setTimeout(function () { send(true); }, 50);
      setTimeout(function () { send(true); }, 220);
    });
  }
  window.websdrNotifyEmbedHeight = notify;
  window.addEventListener("load", tick);
  window.addEventListener("resize", function () { send(true); });
  document.addEventListener("websdr:lang", tick);
  document.addEventListener("websdr:embed-resize", notify);
  if (typeof ResizeObserver !== "undefined") {
    try {
      var ro = new ResizeObserver(function () { send(false); });
      if (document.body) ro.observe(document.body);
      var live = document.getElementById("live-panel");
      if (live) ro.observe(live);
      else {
        document.addEventListener("DOMContentLoaded", function () {
          var el = document.getElementById("live-panel");
          if (el) ro.observe(el);
        });
      }
    } catch (_) {}
  }
  setInterval(function () { send(false); }, 800);
})();
