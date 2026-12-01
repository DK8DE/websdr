/* Relais-Liste: sofort speichern, Index/Upload in der Queue */
(function () {
  var list = document.getElementById("relay-list");
  if (!list) return;
  var statusEl = document.getElementById("relay-order-status");
  var queueEl = document.getElementById("relay-order-queue");
  var csrf = list.getAttribute("data-csrf") || "";
  var url = list.getAttribute("data-reorder") || "";
  var msgSaving = list.getAttribute("data-msg-saving") || "Speichert …";
  var msgSaved = list.getAttribute("data-msg-saved") || "Gespeichert.";
  var msgBad = list.getAttribute("data-msg-bad") || "Fehler";
  var dragEl = null;
  var saveTimer = null;
  var hideTimer = null;
  var queueFadeTimer = null;
  var queueHideTimer = null;
  var startOrder = "";
  var dirty = false;

  function blocks() {
    return Array.prototype.slice.call(list.querySelectorAll(":scope > .relay-block"));
  }

  function orderKey() {
    return blocks().map(function (b) { return b.getAttribute("data-id"); }).filter(Boolean).join(",");
  }

  function blockOf(node) {
    return (node && node.closest && node.closest(".relay-block")) || node;
  }

  function clearQueueTimers() {
    if (queueFadeTimer) {
      clearTimeout(queueFadeTimer);
      queueFadeTimer = null;
    }
    if (queueHideTimer) {
      clearTimeout(queueHideTimer);
      queueHideTimer = null;
    }
  }

  function setQueue(lines) {
    if (!queueEl) return;
    clearQueueTimers();
    queueEl.classList.remove("fade-out");
    queueEl.textContent = "";
    if (!lines || !lines.length) {
      queueEl.hidden = true;
      return;
    }
    lines.forEach(function (line) {
      var li = document.createElement("li");
      li.textContent = line;
      queueEl.appendChild(li);
    });
    queueEl.hidden = false;
    // Kurz sichtbar, dann langsam ausblenden
    queueFadeTimer = setTimeout(function () {
      queueEl.classList.add("fade-out");
      queueHideTimer = setTimeout(function () {
        queueEl.hidden = true;
        queueEl.classList.remove("fade-out");
        queueEl.textContent = "";
      }, 2200);
    }, 7000);
  }

  function setStatus(text, ok) {
    if (!statusEl) return;
    if (hideTimer) {
      clearTimeout(hideTimer);
      hideTimer = null;
    }
    statusEl.hidden = !text;
    statusEl.textContent = text || "";
    statusEl.className = "relay-order-status muted"
      + (ok === false ? " flash err" : ok === true ? " flash ok" : text ? " flash warn" : "");
    if (ok === true && text) {
      hideTimer = setTimeout(function () {
        statusEl.hidden = true;
        statusEl.textContent = "";
        statusEl.className = "relay-order-status muted";
      }, 5000);
    }
  }

  function saveOrder() {
    var order = blocks().map(function (b) { return b.getAttribute("data-id"); }).filter(Boolean);
    if (!order.length || !url) return;
    var key = order.join(",");
    if (key === startOrder && !dirty) return;
    setStatus(msgSaving, null);
    fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ csrf: csrf, order: order }),
      credentials: "same-origin",
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (x) {
        if (x.ok && x.j && x.j.ok) {
          startOrder = (x.j.order || order).join(",");
          dirty = false;
          setStatus((x.j.message) || msgSaved, true);
          setQueue(x.j.queue || []);
        } else {
          setStatus((x.j && x.j.error) || msgBad, false);
        }
      })
      .catch(function () { setStatus("Netzwerkfehler", false); });
  }

  function scheduleSave() {
    dirty = true;
    if (saveTimer) clearTimeout(saveTimer);
    setStatus(msgSaving, null);
    // Sofort speichern – kein langes Warten
    saveTimer = setTimeout(saveOrder, 50);
  }

  list.addEventListener("dragstart", function (e) {
    var row = e.target.closest && e.target.closest(".relay-row");
    if (!row || !list.contains(row)) return;
    if (e.target.closest && e.target.closest("a,button,input,label")) {
      e.preventDefault();
      return;
    }
    startOrder = orderKey();
    dirty = false;
    dragEl = blockOf(row);
    dragEl.classList.add("dragging");
    try {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", dragEl.getAttribute("data-id") || "");
    } catch (_) {}
  });

  list.addEventListener("dragend", function () {
    if (dragEl) dragEl.classList.remove("dragging");
    dragEl = null;
    blocks().forEach(function (b) { b.classList.remove("drag-over"); });
    if (orderKey() !== startOrder) scheduleSave();
  });

  list.addEventListener("dragover", function (e) {
    e.preventDefault();
    var row = e.target.closest && e.target.closest(".relay-row, .relay-input-row");
    var block = blockOf(row);
    if (!dragEl || !block || block === dragEl || !list.contains(block)) return;
    blocks().forEach(function (b) { b.classList.toggle("drag-over", b === block); });
    var rect = block.getBoundingClientRect();
    var before = (e.clientY - rect.top) < rect.height / 2;
    if (before) list.insertBefore(dragEl, block);
    else list.insertBefore(dragEl, block.nextSibling);
  });

  list.addEventListener("drop", function (e) {
    e.preventDefault();
    blocks().forEach(function (b) { b.classList.remove("drag-over"); });
    if (orderKey() !== startOrder) scheduleSave();
  });
})();
