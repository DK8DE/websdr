/**
 * Theme-fähiger Datums-/Zeit-Picker (ersetzt natives datetime-local-Popup).
 * Wert-Format: YYYY-MM-DDTHH:MM (wie datetime-local).
 */
(function (global) {
  "use strict";

  var WEEK_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
  var WEEK_EN = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
  var MONTH_DE = [
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
  ];
  var MONTH_EN = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
  ];

  function lang() {
    var l = (global.WEBSDR_LANG || document.documentElement.lang || "de").toLowerCase();
    return l.indexOf("en") === 0 ? "en" : "de";
  }

  function t(key, fallback) {
    try {
      if (global.WebsdrI18n && typeof global.WebsdrI18n.t === "function") {
        var s = global.WebsdrI18n.t(key);
        if (s && s !== key) return s;
      }
    } catch (_) {}
    return fallback || key;
  }

  function pad(n) {
    return n < 10 ? "0" + n : String(n);
  }

  function parseValue(raw) {
    raw = String(raw || "").trim().replace(" ", "T");
    var m = raw.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
    if (!m) return null;
    return {
      y: +m[1],
      mo: +m[2],
      d: +m[3],
      h: +m[4],
      mi: +m[5],
    };
  }

  function formatValue(p) {
    return (
      p.y +
      "-" +
      pad(p.mo) +
      "-" +
      pad(p.d) +
      "T" +
      pad(p.h) +
      ":" +
      pad(p.mi)
    );
  }

  function daysInMonth(y, mo) {
    return new Date(y, mo, 0).getDate();
  }

  /** Montag=0 … Sonntag=6 */
  function mondayIndex(y, mo, d) {
    var wd = new Date(y, mo - 1, d).getDay(); // So=0
    return wd === 0 ? 6 : wd - 1;
  }

  function closeAll(except) {
    document.querySelectorAll(".dt-pop").forEach(function (pop) {
      if (except && pop === except) return;
      pop.hidden = true;
    });
    document.querySelectorAll(".dt-wrap.is-open").forEach(function (w) {
      if (except && w.contains(except)) return;
      w.classList.remove("is-open");
    });
  }

  function buildPicker(wrap) {
    var input = wrap.querySelector(".dt-input");
    var btn = wrap.querySelector(".dt-toggle");
    var pop = wrap.querySelector(".dt-pop");
    if (!input || !btn || !pop) return;

    var view = parseValue(input.value) || (function () {
      var n = new Date();
      return {
        y: n.getUTCFullYear(),
        mo: n.getUTCMonth() + 1,
        d: n.getUTCDate(),
        h: n.getUTCHours(),
        mi: n.getUTCMinutes(),
      };
    })();
    var sel = Object.assign({}, view);

    function render() {
      var L = lang();
      var weeks = L === "en" ? WEEK_EN : WEEK_DE;
      var months = L === "en" ? MONTH_EN : MONTH_DE;
      var first = mondayIndex(view.y, view.mo, 1);
      var dim = daysInMonth(view.y, view.mo);
      var html = "";
      html += '<div class="dt-pop-head">';
      html +=
        '<button type="button" class="dt-nav" data-nav="-1" aria-label="Prev">&lsaquo;</button>';
      html +=
        '<div class="dt-month">' +
        months[view.mo - 1] +
        " " +
        view.y +
        "</div>";
      html +=
        '<button type="button" class="dt-nav" data-nav="1" aria-label="Next">&rsaquo;</button>';
      html += "</div>";
      html += '<div class="dt-weekdays">';
      weeks.forEach(function (w) {
        html += "<span>" + w + "</span>";
      });
      html += "</div>";
      html += '<div class="dt-days">';
      var i;
      for (i = 0; i < first; i++) html += '<span class="dt-day is-empty"></span>';
      for (i = 1; i <= dim; i++) {
        var cls = "dt-day";
        if (i === sel.d && view.mo === sel.mo && view.y === sel.y) cls += " is-selected";
        html +=
          '<button type="button" class="' +
          cls +
          '" data-day="' +
          i +
          '">' +
          i +
          "</button>";
      }
      html += "</div>";
      html += '<div class="dt-time">';
      html +=
        '<label>' +
        t("logs.hour", "Std") +
        ' <input type="number" class="dt-hour" min="0" max="23" value="' +
        sel.h +
        '"></label>';
      html +=
        '<label>' +
        t("logs.minute", "Min") +
        ' <input type="number" class="dt-minute" min="0" max="59" value="' +
        sel.mi +
        '"></label>';
      html += "</div>";
      html += '<div class="dt-pop-foot">';
      html +=
        '<button type="button" class="btn secondary small dt-clear">' +
        t("logs.dt_clear", "Löschen") +
        "</button>";
      html +=
        '<button type="button" class="btn secondary small dt-today">' +
        t("logs.dt_today", "Heute") +
        "</button>";
      html +=
        '<button type="button" class="btn small dt-apply">' +
        t("common.ok", "OK") +
        "</button>";
      html += "</div>";
      pop.innerHTML = html;
    }

    function open() {
      closeAll(pop);
      var cur = parseValue(input.value);
      if (cur) {
        view = { y: cur.y, mo: cur.mo, d: cur.d, h: cur.h, mi: cur.mi };
        sel = Object.assign({}, cur);
      }
      render();
      pop.hidden = false;
      wrap.classList.add("is-open");
    }

    function apply() {
      var hEl = pop.querySelector(".dt-hour");
      var mEl = pop.querySelector(".dt-minute");
      sel.h = Math.max(0, Math.min(23, parseInt(hEl && hEl.value, 10) || 0));
      sel.mi = Math.max(0, Math.min(59, parseInt(mEl && mEl.value, 10) || 0));
      input.value = formatValue(sel);
      input.dispatchEvent(new Event("change", { bubbles: true }));
      pop.hidden = true;
      wrap.classList.remove("is-open");
    }

    btn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (!pop.hidden) {
        pop.hidden = true;
        wrap.classList.remove("is-open");
      } else {
        open();
      }
    });

    input.addEventListener("focus", function () {
      /* Klick ins Feld öffnet ebenfalls */
    });
    input.addEventListener("click", function () {
      if (pop.hidden) open();
    });

    pop.addEventListener("click", function (e) {
      e.stopPropagation();
      var nav = e.target.closest("[data-nav]");
      if (nav) {
        var delta = parseInt(nav.getAttribute("data-nav"), 10) || 0;
        view.mo += delta;
        if (view.mo < 1) {
          view.mo = 12;
          view.y -= 1;
        } else if (view.mo > 12) {
          view.mo = 1;
          view.y += 1;
        }
        var maxD = daysInMonth(view.y, view.mo);
        if (sel.d > maxD) sel.d = maxD;
        if (sel.mo !== view.mo || sel.y !== view.y) {
          /* Monat gewechselt – Auswahl bleibt Tagnummer wenn möglich */
        }
        render();
        return;
      }
      var dayBtn = e.target.closest("[data-day]");
      if (dayBtn) {
        sel.y = view.y;
        sel.mo = view.mo;
        sel.d = parseInt(dayBtn.getAttribute("data-day"), 10);
        render();
        return;
      }
      if (e.target.closest(".dt-apply")) {
        apply();
        return;
      }
      if (e.target.closest(".dt-today")) {
        var n = new Date();
        sel = {
          y: n.getUTCFullYear(),
          mo: n.getUTCMonth() + 1,
          d: n.getUTCDate(),
          h: n.getUTCHours(),
          mi: n.getUTCMinutes(),
        };
        view = { y: sel.y, mo: sel.mo, d: sel.d, h: sel.h, mi: sel.mi };
        render();
        return;
      }
      if (e.target.closest(".dt-clear")) {
        input.value = "";
        pop.hidden = true;
        wrap.classList.remove("is-open");
      }
    });
  }

  function enhance(root) {
    (root || document).querySelectorAll("[data-dt-picker]").forEach(buildPicker);
  }

  document.addEventListener("click", function () {
    closeAll(null);
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeAll(null);
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      enhance(document);
    });
  } else {
    enhance(document);
  }

  global.WebsdrDateTime = { enhance: enhance };
})(window);
