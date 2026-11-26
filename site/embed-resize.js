/*
 * Meldet die Dokumenthöhe an den Parent (iframe Auto-Höhe).
 */
"use strict";
(function () {
  var last = 0;
  function send() {
    var h = Math.ceil(
      Math.max(
        document.documentElement.scrollHeight || 0,
        document.body ? document.body.scrollHeight : 0,
        document.documentElement.offsetHeight || 0
      )
    );
    if (h < 1 || h === last) return;
    last = h;
    if (window.parent && window.parent !== window) {
      window.parent.postMessage(
        { type: "websdr-embed-height", height: h, relay: window.WEBSDR_RELAY || "" },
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
  if (typeof ResizeObserver !== "undefined" && document.body) {
    try {
      new ResizeObserver(send).observe(document.body);
    } catch (_) {}
  }
  setInterval(send, 800);
})();
