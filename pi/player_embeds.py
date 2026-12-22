#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Einzelne Relais-Player als einbettbare HTML-Dateien (iframe)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME

EMBED_NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]*\.html$")
ASSET_V = "68"
ANAL_JS_V = "7"
LIVE_EMBED_NAME = "live.html"
LIVE_CHAN_EMBED_RE = re.compile(r"^live-[a-z0-9_-]+\.html$", re.IGNORECASE)
LIVE_ASSET = {
    "player_css": "68",
    "live_css": "30",
    "player_js": "64",
    "spectrum_js": "20",
    "live_js": "71",
    "anal_js": ANAL_JS_V,
    "embed_resize": "5",
}

LIVE_EMBED_HTML = """\
<!DOCTYPE html>
<html lang="de" class="embed-mode" data-theme="dark" data-theme-mode="system">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title}</title>
<link rel="icon" href="favicon.ico" type="image/x-icon">
<link rel="stylesheet" href="player.css?v={player_css}">
<link rel="stylesheet" href="theme-colors.css?v=1">
<link rel="stylesheet" href="live.css?v={live_css}">
<script>window.WEBSDR_LIVE_EMBED=true;</script>
<script src="consent.js?v=2"></script>
<script src="lang.js?v=3"></script>
<script src="theme.js?v=4"></script>
<script src="branding.js?v=8"></script>
</head>
<body>
<section id="live-panel" class="live-panel" hidden></section>
<script src="audio-analyzer.js?v={anal_js}"></script>
<script src="player.js?v={player_js}"></script>
<script src="spectrum.js?v={spectrum_js}"></script>
<script src="live.js?v={live_js}"></script>
<script src="embed-resize.js?v={embed_resize}"></script>
</body>
</html>
"""

LIVE_CHANNEL_EMBED_HTML = """\
<!DOCTYPE html>
<html lang="de" class="embed-mode" data-theme="dark" data-theme-mode="system">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title}</title>
<link rel="icon" href="favicon.ico" type="image/x-icon">
<link rel="stylesheet" href="player.css?v={player_css}">
<link rel="stylesheet" href="theme-colors.css?v=1">
<link rel="stylesheet" href="live.css?v={live_css}">
<script>window.WEBSDR_LIVE_EMBED=true;window.WEBSDR_LIVE_RELAY_ONLY={relay_js};</script>
<script src="consent.js?v=2"></script>
<script src="lang.js?v=3"></script>
<script src="theme.js?v=4"></script>
<script src="branding.js?v=8"></script>
</head>
<body>
<section id="live-panel" class="live-panel" hidden></section>
<script src="audio-analyzer.js?v={anal_js}"></script>
<script src="player.js?v={player_js}"></script>
<script src="spectrum.js?v={spectrum_js}"></script>
<script src="live.js?v={live_js}"></script>
<script src="embed-resize.js?v={embed_resize}"></script>
</body>
</html>
"""

EMBED_HTML = """\
<!DOCTYPE html>
<html lang="de" class="embed-mode" data-theme="dark" data-theme-mode="system">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title}</title>
<link rel="icon" href="favicon.ico" type="image/x-icon">
<link rel="stylesheet" href="player.css?v={v}">
<link rel="stylesheet" href="theme-colors.css?v={v}">
<script>window.WEBSDR_RELAY={relay_js};</script>
<script src="consent.js?v=2"></script>
<script src="lang.js?v=3"></script>
<script src="theme.js?v=4"></script>
<script src="branding.js?v=8"></script>
</head>
<body>
<main id="players"><p class="loading" data-i18n="player.loading">Lade Relais …</p></main>

<template id="player-tpl">
  <section class="player">
    <header class="player-head">
      <h2 class="p-name"></h2>
      <span class="p-freq"></span>
      <span class="p-kind"></span>
      <span class="p-sound" hidden></span>
    </header>
    <div class="player-body">
      <button type="button" class="cal-toggle" data-i18n-title="player.toggle_cal" data-i18n-aria="player.toggle_cal" aria-expanded="false">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 2h2v2h6V2h2v2h3a1 1 0 0 1 1 1v15a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h3zm12 8H5v9h14zM5 6v2h14V6z"/></svg>
        <span class="cal-toggle-date"></span>
      </button>
      <div class="cal">
        <div class="cal-head">
          <button type="button" class="cal-prev" data-i18n-title="player.prev_month" data-i18n-aria="player.prev_month" title="Vorheriger Monat" aria-label="Vorheriger Monat">‹</button>
          <span class="cal-title"></span>
          <button type="button" class="cal-next" data-i18n-title="player.next_month" data-i18n-aria="player.next_month" title="Nächster Monat" aria-label="Nächster Monat">›</button>
        </div>
        <div class="cal-grid"></div>
      </div>
      <div class="main">
        <div class="tl-info">
          <span class="tl-date"></span>
          <span class="tl-time"></span>
        </div>
        <div class="tl">
          <canvas></canvas>
          <div class="tl-marker"></div>
          <div class="tl-empty" hidden data-i18n="player.no_recordings">Noch keine Aufnahmen</div>
        </div>
        <div class="controls">
          <button type="button" class="btn btn-prev" data-i18n-title="player.prev_rec" data-i18n-aria="player.prev_rec" title="Vorherige Aufnahme" aria-label="Vorherige Aufnahme">
            <svg viewBox="0 0 24 24"><path d="M6 5h2v14H6zM20 5v14L9 12z"/></svg>
          </button>
          <button type="button" class="btn btn-play" data-i18n-title="player.play" data-i18n-aria="player.play" title="Abspielen" aria-label="Abspielen">
            <svg class="i-play" viewBox="0 0 24 24"><path d="M7 4v16l13-8z"/></svg>
            <svg class="i-pause" viewBox="0 0 24 24"><path d="M6 4h4v16H6zM14 4h4v16h-4z"/></svg>
          </button>
          <button type="button" class="btn btn-next" data-i18n-title="player.next_rec" data-i18n-aria="player.next_rec" title="Nächste Aufnahme" aria-label="Nächste Aufnahme">
            <svg viewBox="0 0 24 24"><path d="M16 5h2v14h-2zM4 5v14l11-7z"/></svg>
          </button>
          <button type="button" class="btn btn-live" data-i18n-title="player.jump_live" data-i18n-aria="player.jump_live" title="Zur aktuellen Zeit" aria-label="Zur aktuellen Zeit">
            <svg viewBox="0 0 24 24"><path d="M4 5v14l8-7zM14 5v14l8-7z"/></svg>
          </button>
          <button type="button" class="btn btn-dl" data-i18n-title="player.download_mp3" title="Aufnahme als MP3 herunterladen">
            <svg viewBox="0 0 24 24"><path d="M11 3h2v10l3.5-3.5 1.4 1.4L12 16.8l-5.9-5.9 1.4-1.4L11 13zM5 19h14v2H5z"/></svg>
            <span data-i18n="common.download">Download</span>
          </button>
          <button type="button" class="btn btn-anal" data-i18n-title="anal.toggle" data-i18n-aria="anal.toggle" title="Audioanalyse" aria-label="Audioanalyse" aria-pressed="false">
            <svg viewBox="0 0 24 24"><path d="M3 3h2v18H3zM8 10h2v11H8zM13 6h2v15h-2zM18 13h2v8h-2z"/></svg>
          </button>
          <span class="zoom" data-i18n-title="player.zoom_help" title="Zoom: Strg + Mausrad oder zwei Finger">
            <button type="button" class="btn btn-zoom-out" data-i18n-title="player.zoom_out_title" data-i18n-aria="player.zoom_out" title="Mehr Zeit anzeigen (bis 24 h)" aria-label="Herauszoomen">
              <svg viewBox="0 0 24 24"><path d="M10 3a7 7 0 0 1 5.6 11.2l5.1 5.1-1.4 1.4-5.1-5.1A7 7 0 1 1 10 3zm0 2a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM7 9h6v2H7z"/></svg>
            </button>
            <span class="zoom-label"></span>
            <button type="button" class="btn btn-zoom-in" data-i18n-title="player.zoom_in_title" data-i18n-aria="player.zoom_in" title="Weniger Zeit anzeigen (bis 1 min)" aria-label="Hineinzoomen">
              <svg viewBox="0 0 24 24"><path d="M10 3a7 7 0 0 1 5.6 11.2l5.1 5.1-1.4 1.4-5.1-5.1A7 7 0 1 1 10 3zm0 2a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM9 7h2v2h2v2h-2v2H9v-2H7V9h2z"/></svg>
            </button>
          </span>
          <span class="rec-info"></span>
        </div>
        <div class="p-anal" hidden></div>
      </div>
    </div>
  </section>
</template>

<script src="audio-analyzer.js?v={anal_js}"></script>
<script src="player.js?v={v}"></script>
<script src="embed-resize.js?v=1"></script>

</body>
</html>
"""


def site_dir() -> Path:
    return HOME / "site"


def embed_filename(relay_id: str) -> str:
    rid = re.sub(r"[^a-z0-9_-]", "", str(relay_id or "").strip().lower())
    return f"{rid.upper()}.html" if rid else ""


def is_embed_html_name(name: str) -> bool:
    n = Path(name).name
    if n in ("index.html", "marks.html", "search.html"):
        return False
    return bool(EMBED_NAME_RE.match(n))


def output_relay_ids(raw: Optional[dict[str, Any]] = None, cfg=None) -> list[str]:
    """Aktivierte Output-Relais-IDs inkl. FM-Funknetz-Kanäle."""
    ids: list[str] = []
    if cfg is not None:
        for r in getattr(cfg, "relays", None) or []:
            if getattr(r, "enabled", True):
                ids.append(str(r.id))
    else:
        for e in (raw or {}).get("relays") or []:
            if not isinstance(e, dict):
                continue
            rid = str(e.get("id") or "").strip().lower()
            if rid and e.get("enabled", True):
                ids.append(rid)
    try:
        from fmnet_config import fmnet_embed_relays

        src = raw or (cfg.raw if cfg else {}) or {}
        for r in fmnet_embed_relays(src):
            rid = str(r.id).strip().lower()
            if rid and rid not in ids:
                ids.append(rid)
    except Exception:
        pass
    return ids


def remove_embed(relay_id: str) -> bool:
    """Lokale Embed-HTML löschen. True wenn Datei entfernt wurde."""
    name = embed_filename(relay_id)
    if not name:
        return False
    path = site_dir() / name
    if path.is_file():
        path.unlink()
        return True
    return False


def write_embed_html(relay_id: str, *, title: str = "WebSDR") -> Optional[Path]:
    rid = re.sub(r"[^a-z0-9_-]", "", str(relay_id or "").strip().lower())
    if not rid:
        return None
    name = embed_filename(rid)
    heading = (title or "WebSDR").strip() or "WebSDR"
    page_title = f"{heading} · {rid.upper()}"
    html = EMBED_HTML.format(
        title=page_title,
        v=ASSET_V,
        anal_js=ANAL_JS_V,
        relay_js=json.dumps(rid),
    )
    out = site_dir() / name
    out.parent.mkdir(parents=True, exist_ok=True)
    # Unverändert → mtime nicht anfassen (sonst Upload-Dirty-Check jedes Mal)
    try:
        if out.is_file() and out.read_text(encoding="utf-8") == html:
            return out
    except OSError:
        pass
    tmp = out.with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(out)
    return out


def sync_embed_pages(
    raw: Optional[dict[str, Any]] = None,
    cfg=None,
    *,
    player: Optional[dict[str, Any]] = None,
) -> list[str]:
    """
    Embed-HTMLs für aktive Output-Relais schreiben, verwaiste löschen.
    Gibt Liste der aktuellen Dateinamen zurück.
    """
    from player_sources import get_player_cfg

    pl = player or get_player_cfg(raw or (cfg.raw if cfg else {}) or {})
    title = str(pl.get("title") or "WebSDR")
    wanted: set[str] = set()
    notes: list[str] = []
    for rid in output_relay_ids(raw, cfg):
        path = write_embed_html(rid, title=title)
        if path:
            wanted.add(path.name)
            notes.append(path.name)

    site = site_dir()
    if site.is_dir():
        for p in site.glob("*.html"):
            if is_embed_html_name(p.name) and p.name not in wanted:
                try:
                    p.unlink()
                except OSError:
                    pass
    return notes


def iframe_snippet(base_url: str, relay_id: str) -> str:
    """Kopierbarer Embed-Code inkl. Auto-Höhe."""
    rid = re.sub(r"[^a-z0-9_-]", "", str(relay_id or "").strip().lower())
    name = embed_filename(rid)
    base = (base_url or "").rstrip("/") or "https://IHRE-DOMAIN.example/websdr"
    src = f"{base}/{name}"
    label = rid.upper()
    return (
        f'<iframe id="websdr-{rid}" src="{src}" title="{label}" loading="lazy" '
        f'allow="autoplay" scrolling="no" '
        f'style="width:100%;border:0;overflow:hidden;display:block;min-height:420px"></iframe>\n'
        f"<script>(function(){{var i=document.getElementById('websdr-{rid}');"
        f"if(!i)return;window.addEventListener('message',function(e){{"
        f"if(!e.data||e.data.type!=='websdr-embed-height')return;"
        f"if(e.data.relay&&e.data.relay!=='{rid}')return;"
        f"var h=+e.data.height;if(h>0)i.style.height=h+'px';}});}})();</script>"
    )


def live_embed_enabled(player: Optional[dict[str, Any]] = None) -> bool:
    pl = player or {}
    return bool(
        pl.get("live_public_enabled")
        and pl.get("live_secret")
        and (pl.get("live_public_relays") or [])
    )


def write_live_embed_html(*, title: str = "WebSDR", player: Optional[dict[str, Any]] = None) -> Optional[Path]:
    """live.html für iframe-Einbettung schreiben oder entfernen."""
    site = site_dir()
    out = site / LIVE_EMBED_NAME
    if not live_embed_enabled(player):
        if out.is_file():
            try:
                out.unlink()
            except OSError:
                pass
        return None
    heading = (title or "WebSDR").strip() or "WebSDR"
    page_title = f"{heading} · Live"
    html = LIVE_EMBED_HTML.format(title=page_title, **LIVE_ASSET)
    site.mkdir(parents=True, exist_ok=True)
    try:
        if out.is_file() and out.read_text(encoding="utf-8") == html:
            return out
    except OSError:
        pass
    tmp = out.with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(out)
    return out


def sync_live_embed(
    raw: Optional[dict[str, Any]] = None,
    *,
    player: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Live-Embed synchronisieren. Gibt Dateiname oder None zurück."""
    from player_sources import get_player_cfg

    pl = player or get_player_cfg(raw or {})
    title = str(pl.get("title") or "WebSDR")
    path = write_live_embed_html(title=title, player=pl)
    sync_live_channel_embeds(raw, cfg=None, player=pl)
    return path.name if path else None


def live_channel_embed_enabled(player: Optional[dict[str, Any]] = None) -> bool:
    return live_embed_enabled(player)


def live_channel_embed_filename(relay_id: str) -> str:
    rid = re.sub(r"[^a-z0-9_-]", "", str(relay_id or "").strip().lower())
    return f"live-{rid}.html" if rid else ""


def write_live_channel_embed_html(
    relay_id: str,
    *,
    title: str = "WebSDR",
) -> Optional[Path]:
    rid = re.sub(r"[^a-z0-9_-]", "", str(relay_id or "").strip().lower())
    if not rid:
        return None
    name = live_channel_embed_filename(rid)
    heading = (title or "WebSDR").strip() or "WebSDR"
    page_title = f"{heading} · Live"
    html = LIVE_CHANNEL_EMBED_HTML.format(
        title=page_title,
        relay_js=json.dumps(rid),
        **LIVE_ASSET,
    )
    out = site_dir() / name
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if out.is_file() and out.read_text(encoding="utf-8") == html:
            return out
    except OSError:
        pass
    tmp = out.with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(out)
    return out


def sync_live_channel_embeds(
    raw: Optional[dict[str, Any]] = None,
    cfg=None,
    *,
    player: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Einzelkanal-Live-HTMLs (live-<id>.html) für öffentliche iframe-Einbindung."""
    from config_loader import load_config
    from fmnet_config import parse_channels
    from live_publish import expand_live_relay_ids
    from player_sources import get_player_cfg

    pl = player or get_player_cfg(raw or (cfg.raw if cfg else {}) or {})
    notes: list[str] = []
    want_files: set[str] = set()
    if cfg is None:
        try:
            cfg = load_config()
        except Exception:
            cfg = None
    src = (cfg.raw if cfg else raw) or {}
    fm_by_id = {ch.id: ch for ch in parse_channels(src)}
    hf_set = {str(c.id) for c in (getattr(cfg, "channels", None) or [])}

    if live_channel_embed_enabled(pl):
        for rid in expand_live_relay_ids(pl, cfg):
            ch = fm_by_id.get(rid)
            if ch is not None and not ch.live:
                continue
            if ch is None and rid not in hf_set and not rid.endswith("-in"):
                continue
            label = ch.name if ch else rid
            path = write_live_channel_embed_html(rid, title=str(label or rid))
            if path:
                want_files.add(path.name)
                notes.append(path.name)

    site = site_dir()
    if site.is_dir():
        for p in site.glob("live-*.html"):
            if LIVE_CHAN_EMBED_RE.match(p.name) and p.name not in want_files:
                try:
                    p.unlink()
                except OSError:
                    pass
    return notes


def live_channel_iframe_snippet(base_url: str, relay_id: str, *, title: str = "") -> str:
    rid = re.sub(r"[^a-z0-9_-]", "", str(relay_id or "").strip().lower())
    name = live_channel_embed_filename(rid)
    base = (base_url or "").rstrip("/") or "https://IHRE-DOMAIN.example/websdr"
    src = f"{base}/{name}"
    label = (title or rid).strip() or rid.upper()
    dom_id = re.sub(r"[^a-z0-9_-]", "", rid) or "live"
    return (
        f'<iframe id="websdr-live-{dom_id}" src="{src}" title="{label}" loading="lazy" '
        f'allow="autoplay" scrolling="no" '
        f'style="width:100%;border:0;overflow:hidden;display:block;min-height:320px"></iframe>\n'
        f"<script>(function(){{var i=document.getElementById('websdr-live-{dom_id}');"
        f"if(!i)return;window.addEventListener('message',function(e){{"
        f"if(!e.data||e.data.type!=='websdr-embed-height')return;"
        f"if(e.data.relay&&e.data.relay!=='live')return;"
        f"var h=+e.data.height;if(h>0)i.style.height=h+'px';}});}})();</script>"
    )


def live_iframe_snippet(base_url: str) -> str:
    """Kopierbarer iframe-Code für das Live-Panel."""
    base = (base_url or "").rstrip("/") or "https://IHRE-DOMAIN.example/websdr"
    src = f"{base}/{LIVE_EMBED_NAME}"
    return (
        f'<iframe id="websdr-live" src="{src}" title="Live" loading="lazy" '
        f'allow="autoplay" scrolling="no" '
        f'style="width:100%;border:0;overflow:hidden;display:block;min-height:320px"></iframe>\n'
        f"<script>(function(){{var i=document.getElementById('websdr-live');"
        f"if(!i)return;window.addEventListener('message',function(e){{"
        f"if(!e.data||e.data.type!=='websdr-embed-height')return;"
        f"if(e.data.relay&&e.data.relay!=='live')return;"
        f"var h=+e.data.height;if(h>0)i.style.height=h+'px';}});}})();</script>"
    )
