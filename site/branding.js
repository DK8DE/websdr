/*
 * Webplayer-Branding: Titel, Footer, Header, Marks, Theme-Defaults.
 * Quelle: window.WEBSDR_BRANDING oder branding.json / station.json.
 */
"use strict";

(function applyBranding() {
  function readAuthToken() {
    try { return sessionStorage.getItem("websdr.player_auth") || ""; } catch (_) { return ""; }
  }

  function parentOriginCanon() {
    try {
      var ref = document.referrer || "";
      if (!ref) return "";
      var u = new URL(ref);
      var host = (u.hostname || "").toLowerCase();
      if (!host) return "";
      var port = u.port ? (":" + u.port) : "";
      if (port === ":443" || port === ":80") port = "";
      return "https://" + host + port;
    } catch (_) {
      return "";
    }
  }

  function downloadAllowedFromBrand(b, isEmbed) {
    b = b || {};
    if (!isEmbed) return b.download_enabled !== false;
    if (b.embed_allow_all !== false) return b.embed_allow_all_download !== false;
    var origin = parentOriginCanon();
    var sites = Array.isArray(b.embed_sites) ? b.embed_sites : [];
    for (var i = 0; i < sites.length; i++) {
      var s = sites[i] || {};
      if (String(s.origin || "").toLowerCase() === origin.toLowerCase()) {
        return !!(s.archive && s.download);
      }
    }
    return false;
  }

  function fetchOpts(extra) {
    var tok = readAuthToken();
    var opt = Object.assign({ cache: "no-store", credentials: "same-origin" }, extra || {});
    opt.headers = Object.assign({}, opt.headers || {});
    if (tok) {
      opt.headers.Authorization = "Bearer " + tok;
    }
    return opt;
  }

  function fetchJson(url, extra) {
    return fetch(url, fetchOpts(extra))
      .then(function (r) { return r.ok ? r.json() : null; });
  }

  function paint(b) {
    b = b || {};
    var heading = String(b.title || b.heading || "WebSDR").trim() || "WebSDR";
    var call = String(b.callsign || window.WEBSDR_CALLSIGN || "").trim().toUpperCase();
    var copyright = String(b.copyright || "").trim();
    var hideHead = !!b.hide_header;
    var hideFoot = !!b.hide_footer;
    var isEmbed = !!(window.WEBSDR_RELAY || window.WEBSDR_LIVE_EMBED
      || (document.documentElement && document.documentElement.classList.contains("embed-mode")));
    var marksOn = isEmbed ? false : (b.marks_enabled !== false);
    var downloadOn = b.download_enabled !== false;
    var showTranscripts = b.show_transcripts !== false;
    var searchOn = !!b.search_enabled;
    var logoV = parseInt(b.logo_v, 10) || 0;
    var theme = String(b.default_theme || "system").toLowerCase();
    if (theme !== "dark" && theme !== "light") theme = "system";

    window.WEBSDR_BRANDING = Object.assign({}, b, {
      title: heading,
      hide_header: hideHead,
      hide_footer: hideFoot,
      marks_enabled: marksOn,
      download_enabled: downloadOn,
      embed_allow_all: b.embed_allow_all !== false,
      embed_allow_all_download: b.embed_allow_all_download !== false,
      embed_sites: Array.isArray(b.embed_sites) ? b.embed_sites : [],
      show_transcripts: showTranscripts,
      search_enabled: searchOn,
      calendar_open: !!b.calendar_open,
      start_zoom_min: parseInt(b.start_zoom_min, 10) || 60,
      default_theme: theme,
      timezone: String(b.timezone || "").trim() || "Europe/Berlin",
      access_password_enabled: !!b.access_password_enabled,
    });
    // Anzeige-Zeitzone für Player/Suche/Markiert (öffentlich aus branding.json)
    if (!window.WEBSDR_TZ) {
      window.WEBSDR_TZ = window.WEBSDR_BRANDING.timezone || "Europe/Berlin";
    }
    if (!window.WEBSDR_DEFAULT_THEME) window.WEBSDR_DEFAULT_THEME = theme;

    var docTitle = heading;
    if (call && heading.toUpperCase().indexOf(call) < 0) {
      docTitle = heading + " · " + call;
    }
    var h1 = document.querySelector("header.site-head h1[data-brand-heading]");
    if (h1) h1.textContent = docTitle;
    if (!document.body || !document.body.classList.contains("marks-body")) {
      if (!window.WEBSDR_RELAY) document.title = docTitle;
    }

    // Logos nur einfügen, wenn die Dateien existieren – kein leeres <img> im Markup
    var brand = document.querySelector("header.site-head .brand");
    if (brand) {
      brand.querySelectorAll("img").forEach(function (img) { img.remove(); });
      var hasDark = !!b.logo_dark;
      var hasLight = !!b.logo_light;
      function addLogo(cls, file) {
        var img = document.createElement("img");
        img.className = cls;
        img.src = logoV ? file + "?v=" + logoV : file;
        img.alt = heading;
        img.width = 150;
        img.height = 45;
        brand.appendChild(img);
      }
      if (hasDark) addLogo("logo-dark", "logo-dark.jpg");
      if (hasLight) addLogo("logo-light", "logo-light.jpg");
      // Nur ein Logo vorhanden → für beide Themes nutzen
      if (hasDark && !hasLight) addLogo("logo-light", "logo-dark.jpg");
      if (hasLight && !hasDark) addLogo("logo-dark", "logo-light.jpg");
      brand.hidden = !(hasDark || hasLight);
    }

    var foot = document.getElementById("site-footer-copy");
    if (foot && copyright) foot.textContent = copyright;

    var root = document.documentElement;
    root.classList.toggle("hide-site-head", hideHead);
    root.classList.toggle("hide-site-footer", hideFoot);
    root.classList.toggle("marks-disabled", !marksOn);
    root.classList.toggle("download-disabled", !downloadAllowedFromBrand(window.WEBSDR_BRANDING, isEmbed));
    root.classList.toggle("transcripts-disabled", !showTranscripts);
    root.classList.toggle("search-disabled", !searchOn);
    root.classList.toggle("bg-transparent", !!b.bg_transparent);
    // Vollseite mit Kennwort: Inhalt sofort ausblenden (Live/Archiv), bis player.js Auth bestätigt
    if (!isEmbed && !window.WEBSDR_LOCAL_PLAYER && !!b.access_password_enabled && !readAuthToken()
        && !window.__websdrPlayerReady) {
      root.classList.add("player-auth-pending");
    }

    if (window.WebsdrTheme && typeof window.WebsdrTheme.setMode === "function") {
      // Nur Default setzen, wenn Nutzer noch nicht umgeschaltet hat
      if (!window.WEBSDR_THEME_USER) {
        window.WebsdrTheme.setMode(theme);
      }
    }
    try {
      document.dispatchEvent(new CustomEvent("websdr:branding"));
    } catch (_) {}
  }

  if (typeof window !== "undefined" && window.WEBSDR_LOCAL_PLAYER) {
    // Lokaler Pi-Player: Inject aus /player/ behalten (live_base, Token-Kontext)
    var localBrand = Object.assign({}, window.WEBSDR_BRANDING || {}, {
      access_password_enabled: false,
    });
    paint(localBrand);
    return;
  }

  if (typeof window !== "undefined" && window.WEBSDR_BRANDING && window.WEBSDR_BRANDING.title !== undefined) {
    paint(window.WEBSDR_BRANDING);
    return;
  }

  function fromStation(d) {
    if (!d) return;
    if (window.WEBSDR_LOCAL_PLAYER) return;
    paint({
      title: d.heading || d.title || "WebSDR",
      callsign: d.callsign || "",
      copyright: d.copyright || "",
      hide_header: d.hide_header,
      hide_footer: d.hide_footer,
      marks_enabled: d.marks_enabled,
      show_transcripts: d.show_transcripts,
      calendar_open: d.calendar_open,
      start_zoom_min: d.start_zoom_min,
      default_theme: d.default_theme,
      bg_transparent: d.bg_transparent,
      colors: d.colors,
      logo_v: d.logo_v,
      logo_dark: d.logo_dark,
      logo_light: d.logo_light,
    });
  }

  function paintDefault(authEnabled) {
    paint({ title: "WebSDR", access_password_enabled: !!authEnabled });
  }

  function loadBranding() {
    return fetchJson("login.php?action=status")
      .then(function (st) {
        var enabled = !!(st && st.enabled);
        return fetchJson("media.php?f=data/branding.json")
          .then(function (b) {
            if (b) {
              b.access_password_enabled = enabled || !!b.access_password_enabled;
              paint(b);
              return true;
            }
            if (!enabled) {
              return fetchJson("data/station.json").then(function (d) {
                if (d) fromStation(d);
                else paintDefault(false);
                return true;
              });
            }
            paintDefault(true);
            return false;
          });
      })
      .catch(function () {
        paintDefault(false);
        return false;
      });
  }

  if (typeof window !== "undefined") {
    window.WebsdrReloadBranding = loadBranding;
  }
  loadBranding();
})();
