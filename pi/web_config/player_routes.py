#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lokaler Player unter /player/ – dieselbe site/-UI, Auth wie Config-Web.

  /player/           → index.html
  /player/data/...   → gemergte Indizes
  /player/rec/...    → Medien mit HTTP Range (USB→NAS→SD→HTTPS)
"""

from __future__ import annotations

import json
import mimetypes
import urllib.error
import urllib.request
from functools import wraps
from pathlib import Path
from typing import Callable

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    redirect,
    request,
    send_file,
    session,
    url_for,
)

from auth_store import must_change_password
from config_loader import load_config
from player_sources import (
    get_player_cfg,
    merge_days,
    merge_hour,
    merge_relays,
    resolve_media,
)

player_bp = Blueprint("player", __name__, url_prefix="/player")


@player_bp.after_request
def _player_security_headers(resp: Response) -> Response:
    """Gleiche Header wie öffentlicher Player (Cache/MIME/Referrer)."""
    resp.headers["Cache-Control"] = "private, no-store, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


from runtime_home import HOME as _HOME  # noqa: E402

SITE_CANDIDATES = (
    _HOME / "site",
    Path.home() / "websdr" / "site",
    Path.home() / "aufzeichnen" / "site",
    Path(__file__).resolve().parents[2] / "site",
    Path(__file__).resolve().parents[1].parent / "site",
)


def site_dir() -> Path:
    override = current_app.config.get("PLAYER_SITE_DIR")
    if override:
        return Path(override)
    for p in SITE_CANDIDATES:
        if p.is_dir() and (p / "index.html").is_file():
            return p
    return SITE_CANDIDATES[0]


def _cfg():
    path = current_app.config.get("WEBSDR_CONFIG")
    return load_config(path) if path else load_config()


def player_guard(view: Callable):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login"))
        if must_change_password():
            return redirect(url_for("change_password"))
        cfg = _cfg()
        if not get_player_cfg(cfg.raw)["enabled"]:
            from flask import g

            from i18n_lib import t as i18n_t

            loc = getattr(g, "locale", "de")
            title = i18n_t("player.disabled_title", loc)
            body = i18n_t("player.disabled_body", loc)
            link = i18n_t("player.disabled_link", loc)
            return Response(
                "<!doctype html><meta charset=utf-8>"
                f"<title>{title}</title>"
                f"<p>{body} <a href='/webplayer'>{link}</a>.</p>",
                status=503,
                mimetype="text/html; charset=utf-8",
            )
        return view(*args, **kwargs)

    return wrapped


def _json_response(data: dict) -> Response:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    return Response(
        body,
        mimetype="application/json; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


def _display_timezone() -> str:
    """System-Zeitzone für die Player-Anzeige (Dateien bleiben UTC)."""
    try:
        from time_ctl import display_timezone

        tz = (display_timezone() or "").strip()
        if tz:
            return tz
    except Exception:
        pass
    return "Europe/Berlin"


def _station_meta() -> tuple[str, str, dict, str]:
    """(callsign, player_default_lang, branding, live_auth_token)"""
    try:
        from player_access import access_protection_active, make_player_token
        from player_branding import branding_from_player

        path = current_app.config.get("WEBSDR_CONFIG")
        cfg = load_config(Path(path)) if path else load_config()
        raw = cfg.raw or {}
        call = str(raw.get("station_callsign") or "").strip().upper()
        pl = get_player_cfg(raw)
        brand = branding_from_player(pl, raw)
        brand["callsign"] = call
        # Lokaler /player/: Archiv ohne Online-Kennwort; Live vom öffentlichen Webspace
        brand["access_password_enabled"] = False
        brand["live_base"] = str(pl.get("public_https_base") or "").rstrip("/") + "/"
        # Lokal: alle Empfangskanäle (Ausgabe + Eingabe), kein Embed-/Public-Filter
        brand["live_embed_relays"] = None
        brand["live_local_all"] = True
        try:
            local_ids: list[str] = []
            for c in getattr(cfg, "channels", None) or []:
                rid = str(getattr(c, "id", "") or "")
                if rid and rid not in local_ids:
                    local_ids.append(rid)
            try:
                from fmnet_config import fmnet_live_relays

                for r in fmnet_live_relays(raw):
                    rid = str(r.id)
                    if rid not in local_ids:
                        local_ids.append(rid)
            except Exception:
                pass
            brand["live_local_relays"] = local_ids
        except Exception:
            brand["live_local_relays"] = []
        try:
            from transcripts import transcript_cfg

            # Lokal: Suche sobald Transkript an (ohne publish-Zwang)
            brand["search_enabled"] = bool(transcript_cfg(raw).get("enabled"))
        except Exception:
            pass
        live_tok = ""
        if brand.get("live_enabled") and access_protection_active(pl):
            live_tok = make_player_token(pl)
        return call, str(pl.get("default_lang") or "de"), brand, live_tok
    except Exception:
        return "", "de", {
            "title": "WebSDR",
            "copyright": "",
            "hide_header": False,
            "logo_v": 0,
            "access_password_enabled": False,
        }, ""


def _inject_player_tz(html: str) -> str:
    """Anzeige-Zeitzone, Sprache, Rufzeichen und Branding vor player.js setzen."""
    from flask import request

    from i18n_lib import COOKIE_NAME, normalize_lang, resolve_request_lang

    tz = _display_timezone()
    call, default_lang, brand, live_tok = _station_meta()
    default_lang = normalize_lang(default_lang)
    cookie_lang = request.cookies.get(COOKIE_NAME)
    # Nur gesetzte Nutzer-Präferenz als WEBSDR_LANG; Default separat
    user_lang = (
        resolve_request_lang(arg=request.args.get("lang"), cookie=cookie_lang)
        if (request.args.get("lang") or cookie_lang)
        else ""
    )
    theme = str(brand.get("default_theme") or "system")
    brand["access_password_enabled"] = False
    snip = (
        f"<script>window.WEBSDR_LOCAL_PLAYER=true;"
        f"window.WEBSDR_TZ={json.dumps(tz)};"
        f"window.WEBSDR_CALLSIGN={json.dumps(call)};"
        f"window.WEBSDR_DEFAULT_LANG={json.dumps(default_lang)};"
        f"window.WEBSDR_DEFAULT_THEME={json.dumps(theme)};"
        f"window.WEBSDR_BRANDING={json.dumps(brand, ensure_ascii=False)};"
        + (f"window.WEBSDR_LANG={json.dumps(user_lang)};" if user_lang else "")
        + (f"window.__websdrLiveAuthToken={json.dumps(live_tok)};" if live_tok else "")
        + "</script>\n"
    )
    # Vor branding.js injizieren – sonst startet branding.js einen branding.json-Fetch
    # und überschreibt live_base / access_password_enabled asynchron.
    lower = html.lower()
    marker = "<script src=\"branding.js"
    idx = lower.find(marker)
    if idx < 0:
        idx = lower.find("<script src='branding.js")
    if idx >= 0:
        return html[:idx] + snip + html[idx:]
    idx = lower.find("</head>")
    if idx >= 0:
        return html[:idx] + snip + html[idx:]
    return snip + html


@player_bp.route("/")
@player_bp.route("/index.html")
@player_guard
def index():
    path = site_dir() / "index.html"
    if not path.is_file():
        abort(404, description="site/index.html fehlt")
    html = path.read_text(encoding="utf-8")
    return Response(
        _inject_player_tz(html),
        mimetype="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@player_bp.route("/marks.html")
@player_guard
def marks():
    path = site_dir() / "marks.html"
    if not path.is_file():
        abort(404)
    html = path.read_text(encoding="utf-8")
    return Response(
        _inject_player_tz(html),
        mimetype="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@player_bp.route("/search.html")
@player_guard
def search_page():
    path = site_dir() / "search.html"
    if not path.is_file():
        abort(404)
    html = path.read_text(encoding="utf-8")
    return Response(
        _inject_player_tz(html),
        mimetype="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@player_bp.route("/api/search")
@player_guard
def api_search():
    """Lokale Transkript-Suche über websdr.db FTS5."""
    from transcript_search_export import search_local

    q = (request.args.get("q") or "").strip()
    day_from = (request.args.get("from") or "").strip()
    day_to = (request.args.get("to") or "").strip()
    try:
        limit = int(request.args.get("limit") or 50)
    except ValueError:
        limit = 50
    hits = search_local(q, day_from=day_from, day_to=day_to, limit=limit)
    match_mode = hits[0].get("match_mode") if hits else "strict"
    return _json_response(
        {
            "ok": True,
            "q": q,
            "hits": hits,
            "count": len(hits),
            "match_mode": match_mode or "strict",
        }
    )


@player_bp.route("/data/station.json")
@player_guard
def data_station():
    call, default_lang, brand, _live_tok = _station_meta()
    heading = str(brand.get("title") or "WebSDR")
    doc_title = f"{heading} · {call}" if call and call not in heading.upper() else heading
    return _json_response(
        {
            "callsign": call,
            "title": doc_title,
            "heading": heading,
            "copyright": str(brand.get("copyright") or ""),
            "hide_header": bool(brand.get("hide_header")),
            "logo_v": int(brand.get("logo_v") or 0),
            "logo_dark": bool(brand.get("logo_dark")),
            "logo_light": bool(brand.get("logo_light")),
            "default_lang": default_lang,
            "live_enabled": bool(brand.get("live_enabled")),
            "live_spectrum": bool(brand.get("live_spectrum")),
            "live_av_delay_s": int(brand.get("live_av_delay_s", 4) or 0),
            "live_base": str(brand.get("live_base") or ""),
        }
    )


@player_bp.route("/data/relays.json")
@player_guard
def data_relays():
    cfg = _cfg()
    return _json_response(merge_relays(cfg.raw, cfg))


@player_bp.route("/data/archive_days.json")
@player_guard
def data_archive_days():
    """Rote Kalender-Tage: Archiv außerhalb remote_days (auch lokal für /player/)."""
    from day_restore import build_archive_days_payload, day_restore_enabled

    cfg = _cfg()
    if not day_restore_enabled(cfg.raw):
        return _json_response({"updated_at": "", "remote_days": 0, "cutoff": "", "days": {}})
    remote_days = int((cfg.raw.get("retention") or {}).get("remote_days") or 60)
    return _json_response(build_archive_days_payload(cfg.raw, remote_days, cached=True))


@player_bp.route("/data/restores.json")
@player_guard
def data_restores():
    from day_restore import active_restores_payload, day_restore_enabled

    cfg = _cfg()
    if not day_restore_enabled(cfg.raw):
        return _json_response({"updated_at": "", "restores": []})
    return _json_response(active_restores_payload())


@player_bp.route("/data/<relay_id>/days.json")
@player_guard
def data_days(relay_id: str):
    """Online-Fenster: bei Tages-Restore nur remote_days (ältere → rote Archiv-Tage)."""
    from datetime import datetime, timedelta, timezone

    from day_restore import day_restore_enabled

    cfg = _cfg()
    data = merge_days(cfg.raw, cfg, relay_id)
    if day_restore_enabled(cfg.raw):
        remote_days = int((cfg.raw.get("retention") or {}).get("remote_days") or 60)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, remote_days))).strftime(
            "%Y-%m-%d"
        )
        days = [d for d in (data.get("days") or []) if str(d) >= cutoff]
        hours = {
            k: v
            for k, v in (data.get("hours") or {}).items()
            if str(k) >= cutoff
        }
        data = dict(data)
        data["days"] = days
        data["hours"] = hours
    return _json_response(data)


@player_bp.route("/data/<relay_id>/<day>/<hour>.json")
@player_guard
def data_hour(relay_id: str, day: str, hour: str):
    cfg = _cfg()
    return _json_response(merge_hour(cfg.raw, cfg, relay_id, day, hour))


@player_bp.route("/data/<relay_id>/<day>.json")
@player_guard
def data_day_summary(relay_id: str, day: str):
    """Optionaler Tagesüberblick – aus lokalem Index oder leer."""
    from config_loader import expand_path

    cfg = _cfg()
    index = expand_path(cfg.paths.get("index", "~/websdr/index"))
    path = index / relay_id / f"{day}.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return _json_response(data if isinstance(data, dict) else {})
        except (OSError, json.JSONDecodeError):
            pass
    return _json_response({"relay_id": relay_id, "day": day, "hours": {}})


@player_bp.route("/rec/<relay_id>/<day>/<path:filename>")
@player_guard
def media(relay_id: str, day: str, filename: str):
    cfg = _cfg()
    local, https_url = resolve_media(cfg.raw, cfg, relay_id, day, filename)
    if local is not None:
        mime = mimetypes.guess_type(local.name)[0] or "application/octet-stream"
        # conditional=True → Werkzeug liefert 206 Partial Content bei Range
        return send_file(
            local,
            mimetype=mime,
            conditional=True,
            max_age=3600,
            download_name=local.name,
        )
    if https_url:
        return _proxy_https(https_url)
    abort(404)


def _proxy_https(url: str) -> Response:
    cfg = get_player_cfg(_cfg().raw)
    timeout = float(cfg["https_timeout_s"])
    headers = {}
    range_hdr = request.headers.get("Range")
    if range_hdr:
        headers["Range"] = range_hdr
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        upstream = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        abort(exc.code)
    except Exception:
        abort(502, description="HTTPS-Fallback nicht erreichbar")

    status = getattr(upstream, "status", 200) or 200
    mime = upstream.headers.get("Content-Type") or mimetypes.guess_type(url)[0] or "application/octet-stream"
    out_headers = {
        "Cache-Control": "private, max-age=3600",
        "Accept-Ranges": upstream.headers.get("Accept-Ranges", "bytes"),
    }
    for key in ("Content-Range", "Content-Length", "ETag", "Last-Modified"):
        val = upstream.headers.get(key)
        if val:
            out_headers[key] = val

    def generate():
        try:
            while True:
                chunk = upstream.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    return Response(
        generate(),
        status=status,
        mimetype=mime,
        direct_passthrough=True,
        headers=out_headers,
    )


# Statische Assets der site/ (css, js, logo, …)
ALLOWED_STATIC = {
    "player.css",
    "player.js",
    "marks.js",
    "marks-store.js",
    "search.js",
    "theme.js",
    "lang.js",
    "consent.js",
    "branding.js",
    "branding.json",
    "theme-colors.css",
    "embed-resize.js",
    "logo.jpg",
    "logo-light.jpg",
    "logo-dark.jpg",
    "favicon.ico",
}


def _under_site(path: Path) -> bool:
    try:
        path.resolve().relative_to(site_dir().resolve())
        return True
    except ValueError:
        return False


@player_bp.route("/<path:asset>")
@player_guard
def static_asset(asset: str):
    name = Path(asset).name
    if name not in ALLOWED_STATIC and not name.endswith(
        (".css", ".js", ".json", ".jpg", ".png", ".svg", ".ico", ".webp")
    ):
        abort(404)
    path = site_dir() / name
    alt = site_dir() / asset
    if path.is_file() and _under_site(path):
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return send_file(path, mimetype=mime, max_age=300)
    if alt.is_file() and _under_site(alt):
        mime = mimetypes.guess_type(alt.name)[0] or "application/octet-stream"
        return send_file(alt, mimetype=mime, max_age=300)
    abort(404)
