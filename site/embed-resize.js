/*
 * Meldet die Dokumenthöhe an den Parent (iframe Auto-Höhe).
 * Live-Embed: Höhe nur wachsen lassen – bei Ruhe/ohne Verkehr nicht kollabieren.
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
  function send() {
    var h = Math.ceil(
      Math.max(
        document.documentElement.scrollHeight || 0,
        document.body ? document.body.scrollHeight : 0,
        document.documentElement.offsetHeight || 0
      )
    );
    var live = document.getElementById("live-panel");
    if (live && !live.hidden) {
      var lr = live.getBoundingClientRect();
      h = Math.max(h, Math.ceil(lr.height + (lr.top || 0) + 8));
    }
    if (isLiveEmbed()) {
      // Mindesthöhe halten; einmal erreichte Höhe nicht wieder verkleinern
      h = Math.max(h, 280, floor);
      floor = Math.max(floor, h);
    }
    if (h < 1 || h === last) return;
    last = h;
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(
        { type: "websdr-embed-height", height: h, relay: relayId() },
        "*"
      );
    }
  }
  function tick() {
    send();
    requestAnimationFrame(function () { setTimeout(send, 50); });
  }
  window.addEventListener("load", tick);
  window.addEventListener("resize", send);
  document.addEventListener("websdr:lang", tick);
  if (typeof ResizeObserver !== "undefined") {
    try {
      var ro = new ResizeObserver(send);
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
  setInterval(send, 800);
})();
