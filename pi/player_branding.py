#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Webplayer-Branding: Titel, Copyright, Logos, Theme, Marks, frame-ancestors."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from runtime_home import HOME

ALLOWED_LOGO_EXT = {".jpg", ".jpeg", ".png"}
MAX_LOGO_BYTES = 2_500_000
HTACCESS_BEGIN = "# BEGIN websdr-frame-ancestors"
HTACCESS_END = "# END websdr-frame-ancestors"
ZOOM_ALLOWED = {15, 30, 60, 120, 240, 1440}

# Anpassbare CSS-Variablen (Defaults = player.css)
COLOR_KEYS: tuple[str, ...] = (
    "bg",
    "card",
    "text",
    "muted",
    "line",
    "brand",
    "accent",
    "wave",
    "marker",
    "seg",
)
DEFAULT_COLORS: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0f151c",
        "card": "#18222d",
        "text": "#dde4ea",
        "muted": "#8a99a8",
        "line": "#273544",
        "brand": "#00963f",
        "accent": "#3fb6ff",
        "wave": "#6f8aa3",
        "marker": "#ff5a5a",
        "seg": "#1f3346",
    },
    "light": {
        "bg": "#e8eef2",
        "card": "#ffffff",
        "text": "#1a2332",
        "muted": "#5a6a7a",
        "line": "#c5d0da",
        "brand": "#00963f",
        "accent": "#0d7ab8",
        "wave": "#6f8aa3",
        "marker": "#d63a3a",
        "seg": "#dce8f0",
    },
}
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def normalize_hex(val: Any) -> str:
    s = str(val or "").strip()
    if s.lower() in ("transparent", "none"):
        return "transparent"
    if not _HEX_RE.match(s):
        return ""
    if len(s) == 4:  # #RGB → #RRGGBB
        return "#" + "".join(c * 2 for c in s[1:]).lower()
    return s.lower()


def normalize_colors(src: Any) -> dict[str, dict[str, str]]:
    """Nur Abweichungen von DEFAULT_COLORS speichern."""
    out: dict[str, dict[str, str]] = {"dark": {}, "light": {}}
    if not isinstance(src, dict):
        return out
    for mode in ("dark", "light"):
        block = src.get(mode) if isinstance(src.get(mode), dict) else {}
        defaults = DEFAULT_COLORS[mode]
        for key in COLOR_KEYS:
            val = normalize_hex(block.get(key))
            if not val or val == "transparent":
                continue
            if val != defaults.get(key, "").lower():
                out[mode][key] = val
    return out


def effective_colors(player: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Defaults + Overrides für die Config-UI."""
    custom = normalize_colors(player.get("colors"))
    out: dict[str, dict[str, str]] = {}
    for mode in ("dark", "light"):
        merged = dict(DEFAULT_COLORS[mode])
        merged.update(custom.get(mode) or {})
        out[mode] = merged
    return out


def colors_from_form(form) -> dict[str, dict[str, str]]:
    """Formularfelder color_dark_bg, color_light_text, …"""
    raw: dict[str, dict[str, str]] = {"dark": {}, "light": {}}
    for mode in ("dark", "light"):
        for key in COLOR_KEYS:
            val = normalize_hex(form.get(f"color_{mode}_{key}"))
            if val and val != "transparent":
                raw[mode][key] = val
    return normalize_colors(raw)


def write_theme_colors_css(player: dict[str, Any]) -> Path:
    """site/theme-colors.css mit Overrides (leer wenn Standard)."""
    custom = normalize_colors(player.get("colors"))
    lines = [
        "/* Auto-generiert – Webplayer Farben (Config) */",
        "",
    ]
    for mode in ("dark", "light"):
        block = custom.get(mode) or {}
        if not block:
            continue
        sel = f'html[data-theme="{mode}"]'
        lines.append(f"{sel} {{")
        for key, val in block.items():
            lines.append(f"  --{key}: {val};")
        # Kopf-/Hilfe-Hintergrund an card/bg angleichen wenn gesetzt
        if "card" in block:
            lines.append(f"  --head-bg1: {block['card']};")
            lines.append(f"  --ctl: {block['card']};")
        if "bg" in block:
            lines.append(f"  --head-bg2: {block['bg']};")
            lines.append(f"  --help-bg: {block['bg']};")
            lines.append(f"  --ctl-head: {block['bg']};")
        lines.append("}")
        lines.append("")
    if player.get("bg_transparent"):
        lines.append("html.bg-transparent, html.bg-transparent body {")
        lines.append("  --bg: transparent;")
        lines.append("  background: transparent;")
        lines.append("}")
        lines.append("")
    out = site_dir() / "theme-colors.css"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(out)
    return out


def site_dir() -> Path:
    return HOME / "site"


def default_copyright(raw: Optional[dict[str, Any]] = None) -> str:
    call = str((raw or {}).get("station_callsign") or "DK8DE").strip().upper() or "DK8DE"
    return f"{datetime.now().year} (C) {call}"


def normalize_theme(val: Any) -> str:
    t = str(val or "system").strip().lower()
    if t in ("dark", "light"):
        return t
    return "system"


def normalize_zoom_min(val: Any) -> int:
    try:
        z = int(val)
    except (TypeError, ValueError):
        return 60
    return z if z in ZOOM_ALLOWED else 60


def normalize_origin(val: Any) -> str:
    """Basis-URL → https://host[:port] (ohne Pfad). Leer bei ungültig."""
    ln = re.sub(r"[\x00-\x1f]", "", str(val or "").strip())
    if not ln or ln == "*":
        return ""
    if "://" in ln:
        m = re.match(r"^https?://([^/\s?#]+)", ln, re.I)
        if not m:
            return ""
        host = m.group(1).lower()
    else:
        host = ln.lower().strip("/")
        if "/" in host:
            host = host.split("/", 1)[0]
    if not re.match(r"^[a-z0-9.-]+(?::\d+)?$", host):
        return ""
    return f"https://{host}"


def normalize_ancestors(val: Any) -> str:
    """
    Speichert '*' oder eine Zeile pro Domain (ohne Schema oder mit https://).
    """
    if val is None:
        return "*"
    if isinstance(val, (list, tuple)):
        lines = [str(x).strip() for x in val]
    else:
        text = str(val).replace("\r\n", "\n").replace(",", "\n")
        lines = [ln.strip() for ln in text.split("\n")]
    clean: list[str] = []
    for ln in lines:
        if not ln or ln == "*":
            continue
        entry = normalize_origin(ln)
        if entry and entry not in clean:
            clean.append(entry)
    return "\n".join(clean) if clean else "*"


def normalize_embed_sites(val: Any) -> list[dict[str, Any]]:
    """Liste {origin, archive, live, download} – Origin nur Basis-URL."""
    if not isinstance(val, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in val:
        if not isinstance(raw, dict):
            continue
        origin = normalize_origin(raw.get("origin") or raw.get("url") or "")
        if not origin or origin in seen:
            continue
        seen.add(origin)
        archive = bool(raw.get("archive", True))
        live = bool(raw.get("live", False))
        download = bool(raw.get("download", False)) and archive
        out.append(
            {
                "origin": origin,
                "archive": archive,
                "live": live,
                "download": download,
            }
        )
    return out


def migrate_ancestors_to_embed_sites(ancestors: Any) -> list[dict[str, Any]]:
    """Alte embed_ancestors-Zeilen → Sites mit Archiv+Live+Download."""
    anc = normalize_ancestors(ancestors)
    if anc == "*":
        return []
    sites = []
    for ln in anc.split("\n"):
        origin = normalize_origin(ln)
        if not origin:
            continue
        sites.append(
            {
                "origin": origin,
                "archive": True,
                "live": True,
                "download": True,
            }
        )
    return sites


def embed_ancestors_from_sites(
    *,
    allow_all: bool,
    sites: list[dict[str, Any]],
) -> str:
    """CSP frame-ancestors-String aus Allow-all / Site-Liste."""
    if allow_all:
        return "*"
    hosts: list[str] = []
    for s in sites:
        if not (s.get("archive") or s.get("live")):
            continue
        o = str(s.get("origin") or "")
        if o and o not in hosts:
            hosts.append(o)
    return "\n".join(hosts) if hosts else "*"


def logo_files_present() -> dict[str, bool]:
    """Welche Logo-Dateien unter site/ wirklich liegen."""
    site = site_dir()
    return {
        "logo_dark": (site / "logo-dark.jpg").is_file(),
        "logo_light": (site / "logo-light.jpg").is_file(),
    }


def branding_from_player(player: dict[str, Any], raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    title = str(player.get("title") or "WebSDR").strip() or "WebSDR"
    title = re.sub(r"[\x00-\x1f]", "", title)[:64]
    copyright_ = str(player.get("copyright") or "").strip()
    if not copyright_:
        copyright_ = default_copyright(raw)
    copyright_ = re.sub(r"[\x00-\x1f]", "", copyright_)[:120]
    logos = logo_files_present()
    display_tz = "Europe/Berlin"
    try:
        from time_ctl import config_timezone, display_timezone

        # Config-Seite (`time.timezone`) hat Vorrang vor System-Zeitzone
        display_tz = (
            (config_timezone(raw) or display_timezone() or "").strip() or display_tz
        )
    except Exception:  # noqa: BLE001
        pass
    data = {
        "title": title,
        "copyright": copyright_,
        "hide_header": bool(player.get("hide_header")),
        "hide_footer": bool(player.get("hide_footer")),
        "marks_enabled": bool(player.get("marks_enabled", True)),
        "show_transcripts": bool(player.get("show_transcripts", True)),
        "search_enabled": False,
        "calendar_open": bool(player.get("calendar_open")),
        "start_zoom_min": normalize_zoom_min(player.get("start_zoom_min")),
        "default_theme": normalize_theme(player.get("default_theme")),
        "default_lang": str(player.get("default_lang") or "de"),
        "timezone": display_tz,
        "logo_v": int(player.get("logo_v") or 0),
        "logo_dark": logos["logo_dark"],
        "logo_light": logos["logo_light"],
        "publish_site": bool(player.get("publish_site", True)),
        "publish_embeds": bool(player.get("publish_embeds", True)),
        "bg_transparent": bool(player.get("bg_transparent")),
        "colors": normalize_colors(player.get("colors")),
        "day_restore_enabled": bool(player.get("day_restore_enabled")),
        "download_enabled": bool(player.get("download_enabled", True)),
        "embed_allow_all": bool(player.get("embed_allow_all", True)),
        "embed_allow_all_download": bool(player.get("embed_allow_all_download", True)),
        "embed_sites": normalize_embed_sites(player.get("embed_sites")),
        # Nur Flag für den Client – Hash nie in branding.json
        "access_password_enabled": bool(player.get("access_password_enabled"))
        and bool(str(player.get("access_password_hash") or "").strip()),
        "live_enabled": bool(player.get("live_public_enabled"))
        and bool(player.get("live_secret"))
        and bool(player.get("live_public_relays")),
        "live_spectrum": bool(player.get("live_spectrum_enabled", False)),
        "live_av_delay_s": max(0, min(30, int(player.get("live_av_delay_s", 4) or 0))),
    }
    # Embed: welche Live-Kanäle (Ausgabe/Eingabe) im iframe erscheinen
    try:
        from live_publish import resolve_live_embed_relays
        from config_loader import load_config

        cfg = None
        try:
            cfg = load_config()
        except Exception:  # noqa: BLE001
            cfg = None
        data["live_embed_relays"] = resolve_live_embed_relays(player, cfg)
    except Exception:  # noqa: BLE001
        data["live_embed_relays"] = list(player.get("live_public_relays") or [])
    try:
        from transcripts import transcript_cfg

        tcfg = transcript_cfg(raw if isinstance(raw, dict) else None)
        # Online: Suche nur wenn Transkript an und publish
        data["search_enabled"] = bool(tcfg.get("enabled") and tcfg.get("publish"))
    except Exception:  # noqa: BLE001
        data["search_enabled"] = False
    return data


def write_branding_json(player: dict[str, Any], raw: Optional[dict[str, Any]] = None) -> Path:
    """Schreibt site/data/branding.json für den öffentlichen Player."""
    data = branding_from_player(player, raw)
    call = str((raw or {}).get("station_callsign") or "").strip().upper()
    data["callsign"] = call
    site = site_dir()
    out = site / "data" / "branding.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(out)
    legacy = site / "branding.json"
    if legacy.is_file():
        try:
            legacy.unlink()
        except OSError:
            pass
    return out


def _frame_ancestors_block(ancestors: str) -> str:
    anc = normalize_ancestors(ancestors)
    if anc == "*":
        return ""
    hosts = " ".join(anc.split("\n"))
    return (
        f"{HTACCESS_BEGIN}\n"
        "<IfModule mod_headers.c>\n"
        f'  Header always set Content-Security-Policy "frame-ancestors \'self\' {hosts}"\n'
        "</IfModule>\n"
        f"{HTACCESS_END}\n"
    )


def update_htaccess_frame_ancestors(ancestors: str) -> Path:
    """Markierten CSP-Block in site/.htaccess setzen oder entfernen."""
    path = site_dir() / ".htaccess"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    # alten Block entfernen
    pattern = re.compile(
        re.escape(HTACCESS_BEGIN) + r".*?" + re.escape(HTACCESS_END) + r"\n?",
        re.DOTALL,
    )
    base = pattern.sub("", existing).rstrip() + "\n"
    block = _frame_ancestors_block(ancestors)
    if block:
        text = base.rstrip() + "\n\n" + block
    else:
        text = base
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path


def _save_logo_upload(file_storage, dest: Path) -> tuple[bool, str]:
    if file_storage is None or not getattr(file_storage, "filename", None):
        return False, ""
    name = str(file_storage.filename or "")
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_LOGO_EXT:
        return False, f"Logo-Format nicht erlaubt ({ext or '?'}) – PNG/JPG"
    raw = file_storage.read(MAX_LOGO_BYTES + 1)
    if not raw:
        return False, "Leere Logo-Datei"
    if len(raw) > MAX_LOGO_BYTES:
        return False, f"Logo zu groß (max. {MAX_LOGO_BYTES // 1000} KB)"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(dest)
    return True, f"{dest.name} aktualisiert"


def apply_logo_deletes(
    player: dict[str, Any],
    *,
    delete_dark: bool = False,
    delete_light: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Entfernt Logo-Dateien unter site/; FTP-Sync löscht sie danach remote."""
    notes: list[str] = []
    changed = False
    site = site_dir()
    for do, fname, label in (
        (delete_dark, "logo-dark.jpg", "Logo Dunkelmodus"),
        (delete_light, "logo-light.jpg", "Logo Hellmodus"),
    ):
        if not do:
            continue
        path = site / fname
        try:
            if path.is_file():
                path.unlink()
                changed = True
                notes.append(f"{label} gelöscht")
            else:
                notes.append(f"{label}: keine Datei")
        except OSError as exc:
            notes.append(f"{label} löschen fehlgeschlagen: {exc}")
    if changed:
        player["logo_v"] = int(time.time())
    return player, notes


def apply_logo_uploads(
    player: dict[str, Any],
    *,
    logo_dark=None,
    logo_light=None,
) -> tuple[dict[str, Any], list[str]]:
    """Speichert optional hochgeladene Logos nach site/. Aktualisiert logo_v."""
    notes: list[str] = []
    changed = False
    site = site_dir()
    for storage, fname in ((logo_dark, "logo-dark.jpg"), (logo_light, "logo-light.jpg")):
        if storage is None or not getattr(storage, "filename", None):
            continue
        ok, msg = _save_logo_upload(storage, site / fname)
        if ok:
            changed = True
            notes.append(msg)
        elif msg:
            notes.append(msg)
    if changed:
        player["logo_v"] = int(time.time())
    return player, notes


def write_embed_policy_php(player: dict[str, Any], site: Optional[Path] = None) -> Path:
    """site/embed-policy.php – Allow-all / Sites für media.php und Live."""
    site = site or site_dir()
    site.mkdir(parents=True, exist_ok=True)
    allow_all = bool(player.get("embed_allow_all", True))
    allow_dl = bool(player.get("embed_allow_all_download", True))
    sites = normalize_embed_sites(player.get("embed_sites"))
    payload = json.dumps(sites, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("\\", "\\\\").replace("'", "\\'")
    path = site / "embed-policy.php"
    path.write_text(
        "<?php\n"
        "// Auto-generiert – nicht öffentlich abrufen (HTTP gesperrt)\n"
        "declare(strict_types=1);\n"
        f"define('WEBSDR_EMBED_ALLOW_ALL', {'true' if allow_all else 'false'});\n"
        f"define('WEBSDR_EMBED_ALLOW_ALL_DOWNLOAD', {'true' if allow_dl else 'false'});\n"
        f"define('WEBSDR_SITE_DOWNLOAD_ENABLED', {'true' if bool(player.get('download_enabled', True)) else 'false'});\n"
        f"define('WEBSDR_EMBED_SITES_JSON', '{payload}');\n",
        encoding="utf-8",
    )
    return path


def apply_branding_to_site(player: dict[str, Any], raw: Optional[dict[str, Any]] = None) -> Path:
    """Branding-JSON + theme-colors.css + frame-ancestors + Player-Auth-Schutz."""
    path = write_branding_json(player, raw)
    try:
        write_theme_colors_css(player)
    except OSError:
        pass
    try:
        anc = embed_ancestors_from_sites(
            allow_all=bool(player.get("embed_allow_all", True)),
            sites=normalize_embed_sites(player.get("embed_sites")),
        )
        # Abwärtskompatibel auch embed_ancestors spiegeln
        player["embed_ancestors"] = anc
        update_htaccess_frame_ancestors(anc)
    except OSError:
        pass
    try:
        write_embed_policy_php(player)
    except OSError:
        pass
    try:
        from player_access import apply_access_protection_to_site

        apply_access_protection_to_site(player)
    except Exception:
        pass
    return path
