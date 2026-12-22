#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lokale Konfigurations-Webseite (nur LAN).

Start:
  cd ~/websdr/bin/web_config
  ../../venv/bin/python app.py

Oder systemd: websdr-web.service
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Optional

from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

# Bin-Verzeichnis (config_loader, json_index, …)
BIN_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BIN_DIR))

from app_log import (  # noqa: E402
    configure_logging,
    export_logs,
    get_logger,
    log_disk_usage,
    read_log_tail,
)
from auth_store import (  # noqa: E402
    change_credentials,
    load_auth,
    must_change_password,
    verify_login,
)
from config_loader import (  # noqa: E402
    AppConfig,
    DEFAULT_INPUT_SHIFT_HZ,
    load_config,
    save_config,
)
from touchdisplay.display_config import (  # noqa: E402
    get_local_audio_cfg,
    get_touchdisplay_cfg,
    panel_wanted,
)
from local_audio.audio_devices import list_output_devices, resolve_device  # noqa: E402
from ftp_creds import (  # noqa: E402
    load_cred,
    merge_from_form,
    public_view,
    save_cred,
    test_connection,
)
from sdr_device import (  # noqa: E402
    STAGE_GAIN_DRIVERS,
    hardware_freq_hz,
    list_rtl_devices,
    list_sdr_devices,
    normalize_driver,
    normalize_rtl_serial,
    serial_usable,
    validate_center_with_offset,
    write_rtl_eeprom_serial,
)
from storage_nas import (  # noqa: E402
    load_nas_cred,
    merge_nas_form,
    public_nas_view,
    save_nas_cred,
    test_nas,
)
from sd_guard import (  # noqa: E402
    _is_tmpfs,
    evaluate,
    free_space_gb,
    get_sd_guard_cfg,
    read_status as read_sd_status,
    thresholds_for_path,
)
from sd_notify import WatchdogPinger  # noqa: E402
from sd_notify import ready as sd_ready  # noqa: E402
from sd_notify import stopping as sd_stopping  # noqa: E402
from config_bundle import (  # noqa: E402
    MAX_IMPORT_BYTES,
    apply_import,
    build_export,
    export_filename,
    factory_reset,
    parse_upload,
)
from dashboard_info import build_dashboard  # noqa: E402
from network_nm import (  # noqa: E402
    apply_settings as net_apply,
    confirm_network,
    device_detail,
    ensure_wifi_autoconnect,
    fallback_ap_cfg,
    fallback_ap_status,
    get_hostname,
    list_devices,
    nm_available,
    pending_info,
    set_hostname,
    sync_fallback_ap_from_config,
    wifi_connect,
    wifi_disconnect,
    wifi_forget,
    wifi_saved_connections,
    wifi_scan,
    wifi_status,
)
from time_ctl import (  # noqa: E402
    set_ntp,
    set_ntp_servers,
    set_timezone,
    time_status,
)
from player_embeds import (  # noqa: E402
    embed_filename,
    iframe_snippet,
    live_embed_enabled,
    live_iframe_snippet,
    sync_live_embed,
)
from player_sources import DEFAULT_PLAYER, get_player_cfg  # noqa: E402
from services_ctl import (  # noqa: E402
    all_statuses,
    clear_restart_needed,
    control as service_control,
    mark_restart_needed,
    restart_needed,
    service_status,
)
from storage_browser import (  # noqa: E402
    check_csrf,
    delete_path,
    download_file,
    ensure_csrf,
    explorer_root,
    list_dir,
)
from storage_targets import any_target_enabled, get_storage  # noqa: E402
from storage_usb import (  # noqa: E402
    ensure_mounted as usb_ensure_mounted,
    format_exfat,
    install_fstab,
    status_for_config,
    test_usb,
    unmount_usb,
)
from player_routes import player_bp  # noqa: E402
from power_ctl import schedule_poweroff, schedule_reboot  # noqa: E402
from ttl_cache import TtlCache  # noqa: E402
from i18n_lib import (  # noqa: E402
    COOKIE_NAME as I18N_COOKIE,
    all_catalogs,
    normalize_lang,
    resolve_request_lang,
    t as i18n_t,
    ui_default_lang,
)

app = Flask(__name__)
app.secret_key = os.environ.get("WEBSDR_WEB_SECRET") or os.environ.get(
    "AUFZEICHNEN_WEB_SECRET",
    "websdr-local-dev-change-me",
)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

from runtime_home import HOME as RUNTIME_HOME  # noqa: E402
from runtime_home import SERVICE_PREFIX, env_path, env_str  # noqa: E402

CONFIG_PATH = env_path(
    "WEBSDR_CONFIG",
    "AUFZEICHNEN_CONFIG",
    default=str(RUNTIME_HOME / "config.json"),
)
SERVICE_NAME = f"{SERVICE_PREFIX}-multi-rx"
LIVE_HUB = env_str("WEBSDR_LIVE_HUB", "AUFZEICHNEN_LIVE_HUB", default="http://127.0.0.1:8090")
LIVE_STATUS_FILE = RUNTIME_HOME / "live_status.json"
app.config["WEBSDR_CONFIG"] = str(CONFIG_PATH)
app.config["PLAYER_SITE_DIR"] = str(RUNTIME_HOME / "site")
app.register_blueprint(player_bp)
from fmnet_routes import fmnet_bp  # noqa: E402

app.register_blueprint(fmnet_bp)


_UI_LANG_CACHE: dict[str, Any] = {"sig": None, "lang": "de"}


def _cached_ui_default_lang() -> str:
    """Standardsprache nur neu lesen, wenn sich config.json geändert hat."""
    try:
        st = CONFIG_PATH.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    if sig is None or sig != _UI_LANG_CACHE["sig"]:
        try:
            _UI_LANG_CACHE["lang"] = ui_default_lang(_cfg().raw)
        except Exception:
            _UI_LANG_CACHE["lang"] = "de"
        _UI_LANG_CACHE["sig"] = sig
    return _UI_LANG_CACHE["lang"]


def _i18n_catalogs_version() -> str:
    from i18n_lib import I18N_DIR, SUPPORTED

    parts = []
    for code in SUPPORTED:
        try:
            parts.append(str((I18N_DIR / f"{code}.json").stat().st_mtime_ns))
        except OSError:
            parts.append("0")
    return "-".join(parts)


_I18N_JS_CACHE: dict[str, Any] = {"v": None, "body": b""}


@app.route("/i18n/catalogs.js")
def i18n_catalogs_js():
    v = _i18n_catalogs_version()
    if _I18N_JS_CACHE["v"] != v:
        body = "window.WEBSDR_I18N_CATALOGS=" + json.dumps(
            all_catalogs(), ensure_ascii=False, separators=(",", ":")
        ) + ";\n"
        _I18N_JS_CACHE["body"] = body.encode("utf-8")
        _I18N_JS_CACHE["v"] = v
    resp = Response(_I18N_JS_CACHE["body"], mimetype="application/javascript; charset=utf-8")
    if request.args.get("v") == v:
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.before_request
def _i18n_before_request():
    if request.endpoint in ("static", "i18n_catalogs_js", "live_status", "api_health"):
        g.locale = "de"
        return
    default = _cached_ui_default_lang()
    lang = resolve_request_lang(
        arg=request.args.get("lang"),
        cookie=request.cookies.get(I18N_COOKIE),
        default=default,
    )
    g.locale = lang


@app.context_processor
def _i18n_context():
    locale = getattr(g, "locale", "de")

    def _(key: str, **kwargs):
        return i18n_t(key, locale, **kwargs)

    return {
        "_": _,
        "locale": locale,
        "i18n_catalogs_v": _i18n_catalogs_version(),
    }


@app.context_processor
def _restart_banner_context():
    """Neustart-Hinweis für alle eingeloggten Seiten (nicht nur Dienste)."""
    if not session.get("user"):
        return {"restart_needed_banner": None}
    try:
        return {"restart_needed_banner": restart_needed()}
    except Exception:
        return {"restart_needed_banner": None}


@app.after_request
def _i18n_after_request(resp):
    lang = getattr(g, "locale", None)
    if lang and request.args.get("lang"):
        resp.set_cookie(
            I18N_COOKIE,
            lang,
            max_age=365 * 24 * 3600,
            samesite="Lax",
            httponly=False,
        )
    return resp


def _flash(key: str, category: str = "message", **kwargs) -> None:
    flash(i18n_t(key, getattr(g, "locale", "de"), **kwargs), category)


def _cfg():
    return load_config(CONFIG_PATH)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login"))
        if must_change_password() and request.endpoint not in (
            "change_password",
            "logout",
            "static",
        ):
            return redirect(url_for("change_password"))
        return view(*args, **kwargs)

    return wrapped


def _ensure_multi_rx_enabled() -> tuple[bool, str]:
    """Autostart für Empfang aktivieren (Frischinstall: Unit oft noch disabled)."""
    try:
        st = service_status("multi-rx")
        if st.get("enabled_bool"):
            return True, ""
    except Exception:
        pass
    return service_control("multi-rx", "enable")


def _restart_multi_rx() -> tuple[bool, str]:
    # Erstes Relais / Update: Unit ggf. erst enable (Install startet multi-rx bewusst nicht)
    _ensure_multi_rx_enabled()
    ok, msg = service_control("multi-rx", "restart")
    if ok:
        clear_restart_needed()
        # LiveHub stirbt mit dem Empfang; Display/Mithören neu anbinden,
        # falls der lokale Panel-Dienst läuft (sonst bleibt der Stream tot).
        try:
            disp = service_status("display")
            if disp.get("active") == "active":
                dok, dmsg = service_control("display", "restart")
                if dok:
                    msg = f"{msg} Display/Mithören neu verbunden."
                else:
                    msg = f"{msg} Display-Neustart: {dmsg}"
        except Exception as exc:  # noqa: BLE001
            msg = f"{msg} Display-Neustart übersprungen ({exc})."
    return ok, msg


def _service_active() -> str:
    st = service_status("multi-rx")
    return str(st.get("active") or "unbekannt")


def _parse_notch(text: str) -> list:
    out = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        out.append(float(part))
    return out


_MOD_OK = frozenset({"nfm", "wfm", "usb", "lsb"})
_MOD_ALIASES = {
    "fm": "nfm",
    "nbfm": "nfm",
    "narrow": "nfm",
    "wide": "wfm",
    "wbfm": "wfm",
    "fm-wide": "wfm",
}


def _norm_mod_ui(value) -> str:
    m = str(value or "nfm").strip().lower()
    m = _MOD_ALIASES.get(m, m)
    return m if m in _MOD_OK else "nfm"


def _defaults_relay(cfg) -> dict:
    d = cfg.defaults
    return {
        "id": "",
        "name": "",
        "enabled": True,
        "frequency_hz": 145_700_000.0,
        "record": True,
        "transcript": True,
        "transcript_input": False,
        "comment": "",
        "receiver": cfg.default_receiver_id,
        "modulation": "nfm",
        "bandwidth_hz": 0.0,
        "squelch": deepcopy(d.get("squelch", {})),
        "filter": deepcopy(d.get("filter", {})),
        "input_enabled": False,
        "input_shift_hz": float(DEFAULT_INPUT_SHIFT_HZ),
    }


def _relay_view(entry: dict, defaults: dict) -> dict:
    sq = {**defaults.get("squelch", {}), **(entry.get("squelch") or {})}
    filt = {**defaults.get("filter", {}), **(entry.get("filter") or {})}
    inp = entry.get("input") or {}
    return {
        "id": entry.get("id", ""),
        "name": entry.get("name", ""),
        "enabled": bool(entry.get("enabled", True)),
        "frequency_hz": float(entry.get("frequency_hz", 0)),
        "record": bool(entry.get("record", True)),
        "transcript": bool(entry.get("transcript", True)),
        "transcript_input": bool(entry.get("transcript_input", False)),
        "comment": entry.get("comment", ""),
        "receiver": str(entry.get("receiver") or "").strip(),
        "modulation": _norm_mod_ui(entry.get("modulation")),
        "bandwidth_hz": float(entry.get("bandwidth_hz") or 0),
        "squelch": sq,
        "filter": filt,
        "input_enabled": bool(inp.get("enabled", False)),
        "input_shift_hz": float(inp.get("shift_hz", DEFAULT_INPUT_SHIFT_HZ)),
    }


def _run_update_check(*, timeout: float = 8.0) -> dict[str, Any]:
    """GitHub-Release prüfen; Fehler als ok=False zurückgeben."""
    try:
        from websdr_update import check_update

        return check_update(timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "current": None,
            "latest": None,
            "newer": False,
            "repo": "",
            "asset_url": None,
            "notes": "",
            "error": str(exc),
        }


def _store_update_check(info: dict[str, Any]) -> None:
    notes = str(info.get("notes") or "")
    changelog = str(info.get("changelog_url") or info.get("release_url") or "").strip()
    # GitHub-Release-Body enthält oft „Full Changelog: https://…/compare/…“
    if notes:
        import re

        m = re.search(r"https://github\.com/\S+/compare/\S+", notes)
        if m:
            changelog = m.group(0).rstrip(").,;")
    session["update_check"] = {
        "ok": bool(info.get("ok")),
        "current": info.get("current"),
        "latest": info.get("latest"),
        "newer": bool(info.get("newer")),
        "repo": info.get("repo") or "",
        "asset_url": info.get("asset_url"),
        "asset_name": info.get("asset_name"),
        "notes": notes,
        "notes_html": _linkify_release_notes(notes),
        "release_url": info.get("release_url") or "",
        "changelog_url": changelog,
        "error": info.get("error"),
    }
    session.pop("update_dismissed", None)


def _linkify_release_notes(text: str) -> str:
    """Release-Hinweise: URLs klickbar (neues Fenster), einfaches **fett**."""
    import html
    import re

    from markupsafe import Markup

    s = html.escape(text or "")
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)

    def _url(m: re.Match[str]) -> str:
        url = m.group(0).rstrip(").,;")
        return f'<a href="{url}" target="_blank" rel="noopener">{url}</a>'

    s = re.sub(r"https?://[^\s<>\"']+", _url, s)
    return Markup(s)


def _enrich_update_check(info: dict[str, Any]) -> dict[str, Any]:
    """notes_html / changelog_url nachziehen (auch für alte Session-Einträge)."""
    info = dict(info or {})
    notes = str(info.get("notes") or "")
    if notes:
        info["notes_html"] = _linkify_release_notes(notes)
    if notes and not str(info.get("changelog_url") or "").strip():
        import re

        m = re.search(r"https://github\.com/\S+/compare/\S+", notes)
        if m:
            info["changelog_url"] = m.group(0).rstrip(").,;")
        elif info.get("release_url"):
            info["changelog_url"] = info["release_url"]
        elif info.get("repo"):
            info["changelog_url"] = f"https://github.com/{info['repo']}/releases"
    return info


def _sync_update_check_with_disk() -> dict[str, Any]:
    """Session-Update-Info an die echte VERSION-Datei anpassen (nach Apply/Reload)."""
    info = dict(session.get("update_check") or {})
    try:
        from websdr_update import current_version, is_newer

        live = current_version()
    except Exception:
        return _enrich_update_check(info)
    if not info:
        return {"ok": True, "current": live, "latest": None, "newer": False}
    info["current"] = live
    latest = str(info.get("latest") or "").strip()
    if latest:
        info["newer"] = is_newer(latest, live)
        if not info["newer"]:
            info["asset_url"] = None
            info["ok"] = True
            info["error"] = None
    info = _enrich_update_check(info)
    session["update_check"] = info
    return info


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = request.form.get("username", "")
        pw = request.form.get("password", "")
        if verify_login(user, pw):
            session["user"] = user
            # Einmal pro Session: Release prüfen (kurz, blockiert Login nur leicht)
            _store_update_check(_run_update_check(timeout=8.0))
            _flash("flash.logged_in", "ok")
            if must_change_password():
                return redirect(url_for("change_password"))
            return redirect(url_for("dashboard"))
        _flash("flash.login_failed", "err")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    _flash("flash.logged_out", "ok")
    return redirect(url_for("login"))


@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    force = must_change_password()
    auth = load_auth()
    if request.method == "POST":
        user = request.form.get("username", "").strip()
        pw = request.form.get("password", "")
        pw2 = request.form.get("password2", "")
        if len(pw) < 6:
            _flash("flash.pw_min", "err")
        elif pw != pw2:
            _flash("flash.pw_mismatch", "err")
        else:
            change_credentials(user, pw)
            session["user"] = user
            _flash("flash.credentials_saved", "ok")
            return redirect(url_for("dashboard"))
    return render_template(
        "change_password.html",
        force=force,
        username=auth.get("username", "Admin"),
    )


@app.route("/")
@login_required
def dashboard():
    cfg = _cfg()
    # Light-SSR: Seite sofort; Queue/heavy nachladen per /api/dashboard?heavy=1
    status = build_dashboard(cfg, heavy=False)
    relays = [_relay_view(e, cfg.defaults) for e in cfg.raw.get("relays", [])]
    # Live-Mithören: gleiche Reihenfolge wie Relaisverwaltung (Ausgabe, Eingabe darunter)
    live_channels = _live_listen_channels(cfg)
    return render_template(
        "dashboard.html",
        status=status,
        relays=relays,
        live_channels=live_channels,
        net_pending=pending_info(),
        update_check=_sync_update_check_with_disk(),
        update_dismissed=bool(session.get("update_dismissed")),
    )


@app.route("/network/confirm", methods=["POST"])
@login_required
def network_confirm():
    """Netz-Änderung bestätigen (Statusseite oder Netzwerk-Tab)."""
    ok, msg = confirm_network()
    flash(msg, "ok" if ok else "err")
    get_logger("WEB").info("Netz-Bestätigung: %s", msg)
    nxt = (request.form.get("next") or "").strip()
    if nxt in ("dashboard", "/", "status"):
        return redirect(url_for("dashboard"))
    return redirect(url_for("network_page"))


@app.route("/api/dashboard")
@login_required
def api_dashboard():
    heavy = request.args.get("heavy", "0") in ("1", "true", "yes")
    data = build_dashboard(_cfg(), heavy=heavy)
    return Response(
        json.dumps(data, ensure_ascii=False),
        mimetype="application/json; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@app.route("/api/transcript/action", methods=["POST"])
@login_required
def api_transcript_action():
    """Fehler/Übersprungen: erneut einreihen oder als fertig verwerfen."""
    import db as _db

    loc = session.get("lang") or "de"
    body = request.get_json(silent=True) or {}
    token = body.get("csrf") or request.headers.get("X-CSRF-Token") or request.form.get("csrf")
    if not check_csrf(session, token):
        return jsonify({"ok": False, "error": i18n_t("flash.csrf", loc)}), 403
    action = str(body.get("action") or "").strip().lower()
    if action not in ("retry", "done"):
        return jsonify({"ok": False, "error": "action"}), 400
    do_all = bool(body.get("all"))
    stems: list[str] = []
    if do_all:
        stems = _db.list_transcript_problem_stems(limit=200)
    else:
        stem = str(body.get("stem") or "").strip()
        if not stem:
            return jsonify({"ok": False, "error": "stem"}), 400
        stems = [stem]
    reason = str(body.get("reason") or "").strip()
    if action == "done" and not reason:
        reason = "manuell verworfen"
    ok_n = 0
    for stem in stems:
        try:
            if action == "retry":
                if _db.requeue_transcript_job(stem):
                    ok_n += 1
            else:
                if _db.discard_transcript_job(stem, reason=reason[:80]):
                    ok_n += 1
        except Exception as exc:  # noqa: BLE001
            return jsonify({"ok": False, "error": str(exc)[:160], "done": ok_n}), 500
    return jsonify({"ok": True, "action": action, "count": ok_n, "stems": stems[:20]})


@app.route("/api/transcript/audio/<path:stem>")
@login_required
def api_transcript_audio(stem: str):
    """MP3 einer Wartelisten-/Transkript-Aufnahme im Browser streamen (Range)."""
    import mimetypes

    import db as _db

    stem = (stem or "").strip().strip("/")
    if not stem or ".." in stem or stem.startswith("/") or "\\" in stem:
        abort(404)
    row = _db.get_recording(stem)
    if row is None:
        abort(404)
    cfg = _cfg()
    rec_root = cfg.recordings_dir
    d = _db.locate_dir(rec_root, row)
    mp3_name = Path(str(row["mp3"] or f"{stem}.mp3")).name
    if not mp3_name or mp3_name in (".", ".."):
        abort(404)
    path = d / mp3_name
    if not path.is_file():
        abort(404)
    mime = mimetypes.guess_type(path.name)[0] or "audio/mpeg"
    return send_file(
        path,
        mimetype=mime,
        conditional=True,
        max_age=0,
        download_name=path.name,
    )


def _remote_transcript_auth():
    """JSON-401 statt Redirect für die PC-GUI."""
    if not session.get("user"):
        return jsonify({"ok": False, "error": "auth"}), 401
    if must_change_password():
        return jsonify({"ok": False, "error": "password_change_required"}), 403
    return None


def _remote_transcript_csrf_ok(body: dict | None = None) -> bool:
    token = ""
    if isinstance(body, dict):
        token = str(body.get("csrf") or "")
    if not token:
        token = str(request.headers.get("X-CSRF-Token") or request.form.get("csrf") or "")
    return bool(check_csrf(session, token))


@app.route("/api/transcript/remote/login", methods=["POST"])
def api_transcript_remote_login():
    """Session-Login für PC-Transkript-GUI (JSON)."""
    body = request.get_json(silent=True) or {}
    user = str(body.get("username") or request.form.get("username") or "")
    pw = str(body.get("password") or request.form.get("password") or "")
    if not verify_login(user, pw):
        return jsonify({"ok": False, "error": "login_failed"}), 401
    session["user"] = user
    return jsonify(
        {
            "ok": True,
            "user": user,
            "csrf": ensure_csrf(session),
            "must_change_password": bool(must_change_password()),
        }
    )


@app.route("/api/transcript/remote/queue")
def api_transcript_remote_queue():
    """Offene Transkript-Jobs, älteste zuerst."""
    denied = _remote_transcript_auth()
    if denied is not None:
        return denied
    import db as _db

    try:
        limit = int(request.args.get("limit") or 200)
    except (TypeError, ValueError):
        limit = 200
    stale = _db.reset_stale_running_transcripts(max_age_s=600.0)
    jobs = _db.list_pending_transcripts_oldest(limit)
    total_pending = max(len(jobs), int(_db.peek_pending_transcript_count()))
    return jsonify(
        {
            "ok": True,
            "count": len(jobs),
            "total_pending": total_pending,
            "stale_requeued": int(stale),
            "jobs": jobs,
            "csrf": ensure_csrf(session),
        }
    )


@app.route("/api/transcript/remote/claim", methods=["POST"])
def api_transcript_remote_claim():
    denied = _remote_transcript_auth()
    if denied is not None:
        return denied
    import db as _db

    body = request.get_json(silent=True) or {}
    if not _remote_transcript_csrf_ok(body):
        return jsonify({"ok": False, "error": "csrf"}), 403
    stem = str(body.get("stem") or "").strip()
    if not stem:
        return jsonify({"ok": False, "error": "stem"}), 400
    if not _db.claim_transcript_stem(stem):
        return jsonify({"ok": False, "error": "not_pending", "stem": stem}), 409
    row = _db.get_recording(stem)
    job = {"stem": stem}
    if row is not None:
        job.update(
            {
                "relay": str(row["relay"] or ""),
                "relay_name": str(row["relay_name"] or ""),
                "day": str(row["day"] or ""),
                "duration_s": float(row["duration_s"] or 0),
                "start_utc": str(row["start_utc"] or ""),
                "mp3": str(row["mp3"] or ""),
                "rel_dir": str(row["rel_dir"] or ""),
            }
        )
    return jsonify({"ok": True, "job": job, "csrf": ensure_csrf(session)})


@app.route("/api/transcript/remote/complete", methods=["POST"])
def api_transcript_remote_complete():
    denied = _remote_transcript_auth()
    if denied is not None:
        return denied
    import db as _db
    from transcripts import sidecar_path, write_sidecar

    body = request.get_json(silent=True) or {}
    if not _remote_transcript_csrf_ok(body):
        return jsonify({"ok": False, "error": "csrf"}), 403
    stem = str(body.get("stem") or "").strip()
    if not stem:
        return jsonify({"ok": False, "error": "stem"}), 400
    text = str(body.get("text") or "")
    lang = str(body.get("lang") or "de")
    model = str(body.get("model") or "")[:80]
    segs_in = body.get("segments") or []
    segments: list[dict] = []
    if isinstance(segs_in, list):
        for seg in segs_in:
            if not isinstance(seg, dict):
                continue
            t = str(seg.get("text") or "").strip()
            if not t:
                continue
            try:
                start_s = float(seg.get("start_s") if seg.get("start_s") is not None else seg.get("start") or 0)
            except (TypeError, ValueError):
                start_s = 0.0
            try:
                end_s = float(seg.get("end_s") if seg.get("end_s") is not None else seg.get("end") or start_s)
            except (TypeError, ValueError):
                end_s = start_s
            segments.append({"start_s": start_s, "end_s": end_s, "text": t})
    try:
        from ham_polish import clean_transcript_result

        text, segments = clean_transcript_result(text, segments)
    except Exception:  # noqa: BLE001
        pass
    try:
        _db.save_transcript_result(
            stem, text=text, segments=segments, lang=lang, model=model
        )
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500
    sidecar_written = False
    try:
        row = _db.get_recording(stem)
        if row is not None:
            cfg = _cfg()
            d = _db.locate_dir(cfg.recordings_dir, row)
            mp3_name = Path(str(row["mp3"] or f"{stem}.mp3")).name
            mp3 = d / mp3_name
            side = sidecar_path(d if not mp3.is_file() else mp3, stem)
            write_sidecar(
                side,
                stem=stem,
                text=text,
                segments=segments,
                lang=lang,
                model=model,
            )
            sidecar_written = True
    except Exception as exc:  # noqa: BLE001
        get_logger("WEB").warning("remote complete sidecar: %s", exc)
    deliver = {}
    try:
        from transcript_worker import finalize_remote_transcript

        deliver = finalize_remote_transcript(stem)
    except Exception as exc:  # noqa: BLE001
        get_logger("WEB").warning("remote complete deliver: %s", exc)
        deliver = {"ok": False, "error": str(exc)[:160]}
    return jsonify(
        {
            "ok": True,
            "stem": stem,
            "sidecar": sidecar_written,
            "deliver": deliver,
            "csrf": ensure_csrf(session),
        }
    )


@app.route("/api/transcript/remote/fail", methods=["POST"])
def api_transcript_remote_fail():
    denied = _remote_transcript_auth()
    if denied is not None:
        return denied
    import db as _db

    body = request.get_json(silent=True) or {}
    if not _remote_transcript_csrf_ok(body):
        return jsonify({"ok": False, "error": "csrf"}), 403
    stem = str(body.get("stem") or "").strip()
    if not stem:
        return jsonify({"ok": False, "error": "stem"}), 400
    err = str(body.get("error") or "remote fail")[:500]
    requeue = bool(body.get("requeue"))
    try:
        if requeue:
            _db.requeue_transcript_job(stem)
        else:
            _db.mark_transcript_error(stem, err)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ok": False, "error": str(exc)[:200]}), 500
    return jsonify({"ok": True, "stem": stem, "requeue": requeue, "csrf": ensure_csrf(session)})


# Entwicklungs-Pi-Presets (Gerätewahl setzt diese Werte)
_SDR_COMMON_AUTO = {
    "hardware_offset_hz": 0.0,
    "sample_rate_hz": "auto",
    "center_freq_mode": "auto",
    "center_freq_hz": None,
    "channel_bw_hz": 12500,
}
SDR_DRIVER_PRESETS: dict[str, dict] = {
    "rtl-sdr": {
        **_SDR_COMMON_AUTO,
        # PPM stick-spezifisch kalibrieren (alter DX-Patrol oft ~26; Neutralstart 0)
        "ppm": 0,
        # Neue RTL-Sticks oft empfindlicher – 40.2 übersteuert NF/Stream leicht
        "gain_db": 32.8,
        "lna_gain": 24,
        "vga_gain": 20,
        "amp_enable": False,
        "block_ms": 100,
    },
    "hackrf": {
        **_SDR_COMMON_AUTO,
        "ppm": 0,
        "gain_db": 0,
        "lna_gain": 40,
        "vga_gain": 28,
        "amp_enable": True,
        "block_ms": 50,
    },
    "airspy": {
        **_SDR_COMMON_AUTO,
        "ppm": 0,
        "gain_db": 0,
        "lna_gain": 12,
        "vga_gain": 10,
        "amp_enable": False,
        "block_ms": 50,
    },
    "airspyhf": {
        **_SDR_COMMON_AUTO,
        "ppm": 0,
        "gain_db": 0,
        "lna_gain": 6,
        "vga_gain": 6,
        "amp_enable": False,
        "block_ms": 100,
    },
    "lime": {
        **_SDR_COMMON_AUTO,
        "ppm": 0,
        "gain_db": 40.0,
        "lna_gain": 24,
        "vga_gain": 20,
        "amp_enable": False,
        "block_ms": 50,
    },
    "bladerf": {
        **_SDR_COMMON_AUTO,
        "ppm": 0,
        "gain_db": 40.0,
        "lna_gain": 24,
        "vga_gain": 20,
        "amp_enable": False,
        "block_ms": 50,
    },
}


def _apply_driver_presets(entry: dict, driver: str) -> None:
    drv = normalize_driver(driver)
    # Unbekannte Soapy-Treiber → Lime-ähnliche Overall-Gain-Presets
    fallback = SDR_DRIVER_PRESETS["lime"] if drv != "rtl-sdr" else SDR_DRIVER_PRESETS["rtl-sdr"]
    preset = deepcopy(SDR_DRIVER_PRESETS.get(drv) or fallback)
    entry["driver"] = drv
    entry.update(preset)


def _parse_device_pick(pick: str) -> tuple[str, int, str] | None:
    """device_pick = driver|index|serial → (driver, index, serial) oder None."""
    pick = (pick or "").strip()
    if pick.count("|") < 2:
        return None
    drv, idx_s, ser = pick.split("|", 2)
    try:
        idx = int(idx_s)
    except ValueError:
        return None
    return normalize_driver(drv), idx, ser.strip()


def _rx_device_key(driver: str, device_index: int) -> tuple[str, int]:
    return (normalize_driver(driver), int(device_index))


def _occupied_device_keys(receivers: list[dict], exclude_id: str | None = None) -> set[tuple[str, int]]:
    used: set[tuple[str, int]] = set()
    for r in receivers:
        if exclude_id and str(r.get("id")) == exclude_id:
            continue
        used.add(_rx_device_key(str(r.get("driver") or "rtl-sdr"), int(r.get("device_index") or 0)))
    return used


def _scan_live_sdr_devices() -> list:
    """USB/Soapy neu abfragen (ohne Stub)."""
    try:
        return list_sdr_devices()
    except Exception:
        try:
            return list_rtl_devices()
        except Exception:
            return []


def _match_live_device(rx: dict, devices: list):
    """Bestes Live-Gerät für einen Empfänger oder None."""
    drv = normalize_driver(str(rx.get("driver") or "rtl-sdr"))
    idx = int(rx.get("device_index") or 0)
    ser = str(rx.get("serial") or "").strip()
    usb = str(rx.get("usb_path") or "").strip()
    same_drv = [
        d
        for d in (devices or [])
        if normalize_driver(getattr(d, "driver", "") or "rtl-sdr") == drv
    ]
    if not same_drv:
        return None
    # 1) Eindeutige Seriennummer (überlebt USB-Port-Wechsel)
    if serial_usable(ser):
        hits = [d for d in same_drv if str(getattr(d, "serial", "") or "").strip() == ser]
        if len(hits) == 1:
            return hits[0]
    # 2) USB-Pfad (bei doppelter/Werks-SN)
    if usb:
        for d in same_drv:
            if str(getattr(d, "usb_path", "") or "").strip() == usb:
                return d
    # 3) Geräteindex (Öffnungsschlüssel)
    for d in same_drv:
        if int(getattr(d, "index", -1)) == idx:
            dser = str(getattr(d, "serial", "") or "").strip()
            if serial_usable(ser) and serial_usable(dser) and ser != dser:
                continue
            return d
    return None


def _rx_device_connected(rx: dict, devices: list) -> bool:
    """True, wenn das zugeordnete Gerät aktuell angeschlossen ist."""
    return _match_live_device(rx, devices) is not None


def _apply_device_identity(target: dict, *, drv: str, idx: int, ser: str, usb_path: str = "") -> None:
    target["driver"] = normalize_driver(drv)
    target["device_index"] = int(idx)
    target["serial"] = ser
    if usb_path:
        target["usb_path"] = usb_path
    elif "usb_path" not in target:
        target["usb_path"] = ""


def _usb_path_from_pick(drv: str, idx: int, devices: list | None = None) -> str:
    for d in devices or _scan_live_sdr_devices():
        if normalize_driver(getattr(d, "driver", "") or "rtl-sdr") != normalize_driver(drv):
            continue
        if int(getattr(d, "index", -1)) == int(idx):
            return str(getattr(d, "usb_path", "") or "").strip()
    return ""


def _receiver_display_label(rx: dict, *, missing: bool = False) -> str:
    """Kurzlabel für Relais-Dropdown/Liste."""
    loc = getattr(g, "locale", "de")
    rid = str(rx.get("id") or "?")
    name = str(rx.get("name") or "").strip()
    drv = normalize_driver(str(rx.get("driver") or "rtl-sdr"))
    idx = int(rx.get("device_index") or 0)
    usb = str(rx.get("usb_path") or "").strip()
    parts = [rid]
    if name:
        parts.append(name)
    bits = [f"{drv} #{idx}"]
    if usb:
        bits.append(f"USB {usb}")
    parts.append(" · ".join(bits))
    label = " · ".join(parts)
    if not bool(rx.get("enabled", True)):
        label += f" ({i18n_t('common.off', loc)})"
    if missing:
        label += f" ({i18n_t('sdr.device_missing_label', loc)})"
    return label


def _disable_relays_for_receiver(raw: dict, rid: str) -> int:
    """Relais mit receiver=rid deaktivieren. Rückgabe: Anzahl neu deaktivierter."""
    rid = (rid or "").strip()
    if not rid:
        return 0
    n = 0
    for entry in raw.get("relays") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("receiver") or "").strip() != rid:
            continue
        if bool(entry.get("enabled", True)):
            entry["enabled"] = False
            n += 1
    return n


def _heal_orphan_relay_receivers(raw: dict, receivers: list[dict]) -> int:
    """
    Verwaiste receiver-IDs (z. B. Legacy „rtl“) auf Default-Empfänger setzen.
    Rückgabe: Anzahl geheilter Relais.
    """
    valid = {str(r.get("id") or "").strip() for r in receivers if str(r.get("id") or "").strip()}
    if not valid:
        return 0
    default = next(iter(valid))
    for r in receivers:
        if r.get("enabled", True):
            default = str(r.get("id") or default)
            break
    n = 0
    for entry in raw.get("relays") or []:
        if not isinstance(entry, dict):
            continue
        cur = str(entry.get("receiver") or "").strip()
        if cur and cur in valid:
            continue
        if cur != default:
            entry["receiver"] = default
            n += 1
        elif not cur:
            entry["receiver"] = default
            n += 1
    return n


def _auto_disable_relays_for_missing_devices(
    raw: dict,
    receivers: list[dict],
    devices: list,
) -> list[str]:
    """
    Aktive Relais deaktivieren, deren Empfänger-Gerät fehlt.
    Rückgabe: Empfänger-IDs, für die Relais abgeschaltet wurden.
    """
    hit: list[str] = []
    for rx in receivers:
        rid = str(rx.get("id") or "").strip()
        if not rid:
            continue
        if _rx_device_connected(rx, devices):
            continue
        if _disable_relays_for_receiver(raw, rid):
            hit.append(rid)
    return hit


def _next_rx_id(receivers: list[dict]) -> str:
    used = {str(r.get("id")) for r in receivers}
    n = 1
    while f"rx{n}" in used:
        n += 1
    return f"rx{n}"


def _receivers_raw(raw: dict) -> list[dict]:
    """Explizit leere receivers[] belassen; fehlt der Schlüssel → Legacy-sdr."""
    if "receivers" in raw and isinstance(raw.get("receivers"), list):
        return [r for r in raw["receivers"] if isinstance(r, dict)]
    sdr = deepcopy(raw.get("sdr") or {})
    sdr.setdefault("id", "main")
    sdr.setdefault("enabled", True)
    sdr.setdefault("driver", "rtl-sdr")
    sdr.setdefault("device_index", 0)
    raw["receivers"] = [sdr]
    return raw["receivers"]


def _sync_legacy_sdr(raw: dict) -> None:
    """Erstes receivers[]-Element nach sdr spiegeln (Kompatibilität)."""
    if "receivers" in raw and isinstance(raw.get("receivers"), list):
        rows = [r for r in raw["receivers"] if isinstance(r, dict)]
    else:
        rows = _receivers_raw(raw)
    if rows:
        raw["sdr"] = deepcopy(rows[0])
        return
    raw["receivers"] = []
    raw["sdr"] = {
        "id": "none",
        "enabled": False,
        "driver": "rtl-sdr",
        "device_index": 0,
        "serial": "",
        "ppm": 0,
        "gain_db": 32.8,
        "sample_rate_hz": "auto",
        "center_freq_mode": "auto",
        "center_freq_hz": None,
        "block_ms": 100,
        "hardware_offset_hz": 0.0,
        "channel_bw_hz": 12500,
    }


def _list_connected_devices(
    *,
    rx_busy: bool,
    receivers: list[dict],
    force_live: bool = False,
):
    """Angeschlossene SDR-Geräte. Bevorzugt Live-Scan; Stub nur wenn Scan leer und Empfang läuft."""
    live = _scan_live_sdr_devices()
    if live or force_live or not rx_busy:
        return live
    from sdr_device import SdrDeviceInfo

    devices = []
    for rx in receivers:
        ser = str(rx.get("serial") or "").strip()
        idx = int(rx.get("device_index") or 0)
        drv = normalize_driver(str(rx.get("driver") or "rtl-sdr"))
        label = f"{drv} #{idx}" + (f" · SN {ser}" if ser else "") + " (in Betrieb)"
        devices.append(
            SdrDeviceInfo(
                index=idx,
                serial=ser or "?",
                label=label,
                driver=drv,
            )
        )
    return devices


@app.route("/sdr", methods=["GET", "POST"])
@login_required
def sdr_settings():
    cfg = _cfg()
    if request.method == "POST":
        raw = deepcopy(cfg.raw)
        audio = raw.setdefault("audio", {})
        # Mehrere action-Felder (Hidden + Button): letztes gewinnt (geklickter Button)
        _actions = [a.strip() for a in request.form.getlist("action") if str(a).strip()]
        action = _actions[-1] if _actions else "save_receiver"
        receivers = _receivers_raw(raw)

        if action == "add_receiver":
            parsed = _parse_device_pick(request.form.get("device_pick") or "")
            if parsed is None:
                _flash("flash.sdr_rx_pick_needed", "err")
                return redirect(url_for("sdr_settings"))
            drv, idx, ser = parsed
            occupied = _occupied_device_keys(receivers)
            if _rx_device_key(drv, idx) in occupied:
                _flash("flash.sdr_rx_device_busy", "err")
                return redirect(url_for("sdr_settings"))
            usb = _usb_path_from_pick(drv, idx)
            entry: dict = {
                "id": _next_rx_id(receivers),
                "name": (request.form.get("rx_name") or "").strip(),
                "enabled": True,
            }
            _apply_driver_presets(entry, drv)
            _apply_device_identity(entry, drv=drv, idx=idx, ser=ser, usb_path=usb)
            receivers.append(entry)
            raw["receivers"] = receivers
            _sync_legacy_sdr(raw)
            cfg.raw = raw
            save_config(cfg, CONFIG_PATH)
            _flash("flash.sdr_rx_added", "ok")
            mark_restart_needed("Empfänger hinzugefügt")
            return redirect(url_for("sdr_settings"))

        if action == "calibrate_ppm":
            rid = (request.form.get("rx_id") or "").strip()
            target = next((r for r in receivers if str(r.get("id")) == rid), None)
            if target is None:
                _flash("flash.sdr_rx_missing", "err")
                return redirect(url_for("sdr_settings"))
            drv = normalize_driver(str(target.get("driver") or "rtl-sdr"))
            if drv != "rtl-sdr":
                _flash("flash.sdr_ppm_rtl_only", "err")
                return redirect(url_for("sdr_settings"))
            was_active = False
            try:
                from ppm_calibrate import calibrate_rtl_receiver

                # Gerät frei: Empfang kurz stoppen
                was_active = _service_active() == "active"
                if was_active:
                    service_control("multi-rx", "stop")
                    time.sleep(1.5)
                cfg_live = load_config(CONFIG_PATH)
                chs = cfg_live.channels_for_receiver(rid)
                if not chs:
                    _flash("flash.sdr_ppm_no_channels", "err")
                    if was_active:
                        _restart_multi_rx()
                    return redirect(url_for("sdr_settings"))
                center = cfg_live.center_freq_for(target, chs)
                rate = float(cfg_live.sample_rate_for(target, chs))
                gain = float(target.get("gain_db") if target.get("gain_db") is not None else 19.7)
                idx = int(target.get("device_index") or 0)
                off = float(target.get("hardware_offset_hz") or 0.0)
                targets = [(c.name or c.id, float(c.frequency_hz)) for c in chs]
                result = calibrate_rtl_receiver(
                    device_index=idx,
                    center_hz=center,
                    sample_rate_hz=rate,
                    gain_db=gain,
                    targets=targets,
                    hardware_offset_hz=off,
                )
                if not result.hits:
                    _flash("flash.sdr_ppm_no_signal", "err")
                else:
                    target["ppm"] = int(result.ppm)
                    raw["receivers"] = receivers
                    _sync_legacy_sdr(raw)
                    cfg.raw = raw
                    save_config(cfg, CONFIG_PATH)
                    names = ", ".join(
                        f"{h.name} {h.err_hz/1e3:+.1f}kHz" for h in result.hits[:4]
                    )
                    _flash(
                        "flash.sdr_ppm_calibrated",
                        "ok",
                        ppm=result.ppm,
                        n=len(result.hits),
                        detail=names,
                    )
            except Exception as exc:
                get_logger("WEB").exception("PPM-Kalibrierung fehlgeschlagen")
                _flash("flash.sdr_ppm_failed", "err", err=str(exc)[:160])
            finally:
                if was_active:
                    _restart_multi_rx()
                else:
                    mark_restart_needed("PPM kalibriert")
            return redirect(url_for("sdr_settings"))

        if action == "write_serial":
            rid = (request.form.get("rx_id") or "").strip()
            target = next((r for r in receivers if str(r.get("id")) == rid), None)
            if target is None:
                _flash("flash.sdr_rx_missing", "err")
                return redirect(url_for("sdr_settings"))
            drv = normalize_driver(str(target.get("driver") or "rtl-sdr"))
            if drv != "rtl-sdr":
                _flash("flash.sdr_serial_rtl_only", "err")
                return redirect(url_for("sdr_settings"))
            was_active = False
            try:
                new_sn = normalize_rtl_serial(request.form.get("eeprom_serial") or "")
                for other in receivers:
                    if str(other.get("id")) == rid:
                        continue
                    if str(other.get("serial") or "").strip() == new_sn:
                        _flash("flash.sdr_serial_in_use", "err", serial=new_sn)
                        return redirect(url_for("sdr_settings"))
                devices = list_sdr_devices()
                live = _match_live_device(target, devices)
                idx = int(getattr(live, "index", target.get("device_index") or 0))
                if live is None:
                    _flash("flash.sdr_serial_device_missing", "err")
                    return redirect(url_for("sdr_settings"))
                was_active = _service_active() == "active"
                if was_active:
                    service_control("multi-rx", "stop")
                    time.sleep(1.5)
                write_rtl_eeprom_serial(device_index=idx, serial=new_sn)
                target["serial"] = new_sn
                target["device_index"] = idx
                raw["receivers"] = receivers
                _sync_legacy_sdr(raw)
                cfg.raw = raw
                save_config(cfg, CONFIG_PATH)
                _flash("flash.sdr_serial_written", "ok", serial=new_sn)
                mark_restart_needed("Seriennummer geschrieben – Stick neu stecken")
            except Exception as exc:
                get_logger("WEB").exception("RTL-EEPROM SN schreiben fehlgeschlagen")
                _flash("flash.sdr_serial_failed", "err", err=str(exc)[:160])
            finally:
                if was_active:
                    # Ohne Replug oft noch alte SN im Cache – Neustart trotzdem,
                    # damit nach dem Stecken sofort wieder Empfang läuft.
                    _restart_multi_rx()
            return redirect(url_for("sdr_settings"))

        if action == "delete_receiver":
            rid = (request.form.get("rx_id") or "").strip()
            if not any(str(r.get("id")) == rid for r in receivers):
                _flash("flash.sdr_rx_missing", "err")
            else:
                disabled_n = _disable_relays_for_receiver(raw, rid)
                raw["receivers"] = [r for r in receivers if str(r.get("id")) != rid]
                _sync_legacy_sdr(raw)
                cfg.raw = raw
                save_config(cfg, CONFIG_PATH)
                _flash("flash.sdr_rx_deleted", "ok")
                if disabled_n:
                    _flash("flash.sdr_relays_disabled", "warn", n=disabled_n, id=rid)
                mark_restart_needed("Empfänger entfernt")
            return redirect(url_for("sdr_settings"))

        if action in ("save_audio", "save_restart"):
            audio["sample_rate_hz"] = int(float(request.form.get("audio_sample_rate_hz") or 16000))
            audio["mp3_bitrate_kbps"] = int(float(request.form.get("mp3_bitrate_kbps") or 32))
            audio["discard_noise_only"] = "discard_noise_only" in request.form
            try:
                split_m = float(request.form.get("split_minutes") or 5)
            except (TypeError, ValueError):
                split_m = 5.0
            audio["split_minutes"] = max(0.0, split_m)
            try:
                nfm_scale = float(request.form.get("nfm_audio_scale") or audio.get("nfm_audio_scale") or 6500)
            except (TypeError, ValueError):
                nfm_scale = 6500.0
            audio["nfm_audio_scale"] = max(1500.0, min(20000.0, nfm_scale))
            try:
                ssb_scale = float(request.form.get("ssb_audio_scale") or audio.get("ssb_audio_scale") or 20000)
            except (TypeError, ValueError):
                ssb_scale = 20000.0
            audio["ssb_audio_scale"] = max(3000.0, min(50000.0, ssb_scale))
            # Live-Hub nutzt denselben NFM-Pegel (falls live.audio_scale gesetzt war: mitziehen)
            live = raw.setdefault("live", {})
            if isinstance(live, dict):
                live["audio_scale"] = float(audio["nfm_audio_scale"])
            cfg.raw = raw
            save_config(cfg, CONFIG_PATH)
            _flash("flash.sdr_saved", "ok")
            if action == "save_restart":
                ok, msg = _restart_multi_rx()
                flash(msg, "ok" if ok else "err")
            else:
                mark_restart_needed("Audio-Einstellungen geändert")
            return redirect(url_for("sdr_settings"))

        # save_receiver
        rid = (request.form.get("rx_id") or "").strip()
        target = next((r for r in receivers if str(r.get("id")) == rid), None)
        if target is None:
            _flash("flash.sdr_rx_missing", "err")
            return redirect(url_for("sdr_settings"))
        target["enabled"] = "enabled" in request.form
        target["name"] = (request.form.get("rx_name") or target.get("name") or "").strip()
        pick = (request.form.get("device_pick") or "").strip()
        parsed = _parse_device_pick(pick)
        old_key = _rx_device_key(str(target.get("driver") or "rtl-sdr"), int(target.get("device_index") or 0))
        if parsed is not None:
            drv, idx, ser = parsed
            occupied = _occupied_device_keys(receivers, exclude_id=rid)
            if _rx_device_key(drv, idx) in occupied:
                _flash("flash.sdr_rx_device_busy", "err")
                return redirect(url_for("sdr_settings"))
            new_key = _rx_device_key(drv, idx)
            if new_key != old_key:
                _apply_driver_presets(target, drv)
            usb = _usb_path_from_pick(drv, idx)
            _apply_device_identity(target, drv=drv, idx=idx, ser=ser, usb_path=usb)
        else:
            # Fallback: Treiber aus Hidden-Feld (sollte selten nötig sein)
            target["driver"] = normalize_driver(request.form.get("driver") or target.get("driver") or "rtl-sdr")
        try:
            target["hardware_offset_hz"] = float(request.form.get("hardware_offset_khz") or 0) * 1e3
        except ValueError:
            target["hardware_offset_hz"] = 0.0
        target["ppm"] = int(float(request.form.get("ppm") or 0))
        drv_now = normalize_driver(str(target.get("driver") or "rtl-sdr"))
        preset = SDR_DRIVER_PRESETS.get(drv_now) or SDR_DRIVER_PRESETS["rtl-sdr"]
        # HackRF/Airspy: gain_db bleibt 0 (Stufen LNA/VGA/AMP); RTL nutzt gain_db
        try:
            raw_gain = request.form.get("gain_db")
            if raw_gain is not None and str(raw_gain).strip() != "":
                target["gain_db"] = float(raw_gain)
            elif target.get("gain_db") is not None:
                target["gain_db"] = float(target.get("gain_db"))
            else:
                target["gain_db"] = float(preset.get("gain_db", 0))
        except (TypeError, ValueError):
            target["gain_db"] = float(preset.get("gain_db", 0))
        if drv_now in STAGE_GAIN_DRIVERS:
            # RTL-Restwerte (z. B. 40.2) nicht als Overall-Gain mitschleppen
            target["gain_db"] = 0.0
        target["lna_gain"] = int(
            float(request.form.get("lna_gain") or target.get("lna_gain") or preset.get("lna_gain") or 24)
        )
        target["vga_gain"] = int(
            float(request.form.get("vga_gain") or target.get("vga_gain") or preset.get("vga_gain") or 20)
        )
        target["amp_enable"] = "amp_enable" in request.form
        rate = (request.form.get("sample_rate_hz") or "auto").strip().lower()
        target["sample_rate_hz"] = "auto" if rate == "auto" else int(float(rate))
        target["center_freq_mode"] = request.form.get("center_freq_mode") or "auto"
        target["block_ms"] = int(float(request.form.get("block_ms") or 100))
        mhz = request.form.get("center_freq_mhz") or ""
        if mhz.strip():
            target["center_freq_hz"] = int(float(mhz) * 1e6)
        else:
            target["center_freq_hz"] = None
        raw["receivers"] = receivers
        _sync_legacy_sdr(raw)
        cfg.raw = raw
        save_config(cfg, CONFIG_PATH)
        get_logger("WEB").info(
            "SDR Empfänger %s gespeichert: driver=%s index=%s serial=%s",
            rid,
            target.get("driver"),
            target.get("device_index"),
            target.get("serial"),
        )
        _flash("flash.sdr_saved", "ok")
        mark_restart_needed("SDR-Einstellungen geändert")
        return redirect(url_for("sdr_settings"))

    # Geräte aktualisieren (Hotplug): Live-Scan erzwingen und Flash anzeigen
    if request.args.get("refresh"):
        devices = _list_connected_devices(
            rx_busy=False, receivers=cfg.receivers, force_live=True
        )
        raw = deepcopy(cfg.raw)
        receivers = _receivers_raw(raw)
        healed = _heal_orphan_relay_receivers(raw, receivers)
        disabled_ids = _auto_disable_relays_for_missing_devices(raw, receivers, devices)
        # usb_path an Live-Match nachziehen
        for rx in receivers:
            live = _match_live_device(rx, devices)
            if live is not None:
                usb = str(getattr(live, "usb_path", "") or "").strip()
                if usb:
                    rx["usb_path"] = usb
                # Index/SN an aktuelles Match anpassen (Stick an anderem Slot)
                rx["device_index"] = int(getattr(live, "index", rx.get("device_index") or 0))
                rx["serial"] = str(getattr(live, "serial", "") or rx.get("serial") or "")
        raw["receivers"] = receivers
        _sync_legacy_sdr(raw)
        cfg.raw = raw
        save_config(cfg, CONFIG_PATH)
        _flash("flash.sdr_devices_refreshed", "ok", n=len(devices))
        if healed:
            _flash("flash.sdr_receivers_healed", "ok", n=healed)
        if disabled_ids:
            _flash(
                "flash.sdr_relays_disabled_missing",
                "warn",
                ids=", ".join(disabled_ids),
            )
            mark_restart_needed("Relais wegen fehlendem SDR deaktiviert")
        return redirect(url_for("sdr_settings"))

    # Nur „busy“, wenn Empfang wirklich Geräte halten kann.
    # Frische Installation: multi-rx.service ist active, aber ohne Empfänger/Relais
    # pausiert – trotzdem Geräte auflisten (sonst bleibt das Dropdown leer).
    rx_busy = _service_active() == "active" and bool(cfg.enabled_receivers)
    devices = _list_connected_devices(rx_busy=rx_busy, receivers=cfg.receivers)

    # Orphan-IDs und fehlende Geräte: einmalig heilen/deaktivieren (ohne Endlos-Redirect)
    raw_fix = deepcopy(cfg.raw)
    receivers_fix = _receivers_raw(raw_fix)
    healed = _heal_orphan_relay_receivers(raw_fix, receivers_fix)
    disabled_ids = _auto_disable_relays_for_missing_devices(raw_fix, receivers_fix, devices)
    if healed or disabled_ids:
        raw_fix["receivers"] = receivers_fix
        _sync_legacy_sdr(raw_fix)
        cfg.raw = raw_fix
        save_config(cfg, CONFIG_PATH)
        if healed:
            _flash("flash.sdr_receivers_healed", "ok", n=healed)
        if disabled_ids:
            _flash(
                "flash.sdr_relays_disabled_missing",
                "warn",
                ids=", ".join(disabled_ids),
            )
            mark_restart_needed("Relais wegen fehlendem SDR deaktiviert")
        return redirect(url_for("sdr_settings"))

    occupied = _occupied_device_keys(
        [{"id": r.get("id"), "driver": r.get("driver"), "device_index": r.get("device_index")} for r in cfg.receivers]
    )
    free_devices = [d for d in devices if _rx_device_key(d.driver, d.index) not in occupied]

    bw_warn = cfg.validate_bandwidth() if cfg.enabled_relays else []
    for rx in cfg.enabled_receivers:
        rid = str(rx.get("id") or "")
        chs = cfg.channels_for_receiver(rid)
        if not chs:
            continue
        try:
            center = cfg.center_freq_for(rx, chs)
            rate = cfg.sample_rate_for(rx, chs)
        except ValueError:
            continue
        bw_warn += validate_center_with_offset(
            center,
            float(rx.get("hardware_offset_hz") or 0),
            rate,
            [c.frequency_hz for c in chs],
            driver=str(rx.get("driver") or "rtl-sdr"),
        )

    receivers_view = []
    for rx in cfg.receivers:
        v = dict(rx)
        v.setdefault("id", "rx1")
        v.setdefault("name", "")
        v.setdefault("enabled", True)
        v["driver"] = normalize_driver(str(v.get("driver") or "rtl-sdr"))
        v.setdefault("device_index", 0)
        v.setdefault("serial", "")
        v.setdefault("usb_path", "")
        v.setdefault("hardware_offset_hz", 0)
        v.setdefault("ppm", 0)
        v.setdefault("gain_db", 32.8)
        v.setdefault("lna_gain", 24)
        v.setdefault("vga_gain", 20)
        v.setdefault("amp_enable", False)
        v.setdefault("sample_rate_hz", "auto")
        v.setdefault("center_freq_mode", "auto")
        v.setdefault("center_freq_hz", None)
        v.setdefault("block_ms", 100)
        # Geräteauswahl: aktuelles Gerät + noch freie
        live = _match_live_device(v, devices)
        if live is not None and not str(v.get("usb_path") or "").strip():
            v["usb_path"] = str(getattr(live, "usb_path", "") or "")
        cur_key = _rx_device_key(v["driver"], int(v.get("device_index") or 0))
        connected = live is not None
        v["device_missing"] = not connected
        choices = [
            d
            for d in devices
            if _rx_device_key(d.driver, d.index) == cur_key
            or _rx_device_key(d.driver, d.index) not in occupied
        ]
        # Zugeordnetes Gerät fehlt (abgezogen) → Stub in der Liste behalten und markieren
        if not connected or not any(_rx_device_key(d.driver, d.index) == cur_key for d in choices):
            from sdr_device import SdrDeviceInfo

            ser = str(v.get("serial") or "").strip()
            idx = int(v.get("device_index") or 0)
            usb = str(v.get("usb_path") or "").strip()
            if not any(_rx_device_key(d.driver, d.index) == cur_key for d in choices):
                loc = getattr(g, "locale", "de")
                missing_lbl = i18n_t("sdr.device_missing_label", loc)
                stub_bits = [f"{v['driver']} #{idx}"]
                if usb:
                    stub_bits.append(f"USB {usb}")
                if ser:
                    stub_bits.append(f"SN {ser}")
                choices.insert(
                    0,
                    SdrDeviceInfo(
                        index=idx,
                        serial=ser or "?",
                        label=" · ".join(stub_bits) + f" ({missing_lbl})",
                        driver=v["driver"],
                        missing=True,
                        usb_path=usb,
                    ),
                )
        v["device_choices"] = choices
        receivers_view.append(v)

    audio_view = dict(cfg.audio)
    if audio_view.get("discard_noise_only") is None:
        audio_view["discard_noise_only"] = True
    else:
        audio_view["discard_noise_only"] = bool(audio_view.get("discard_noise_only"))
    try:
        audio_view["split_minutes"] = max(0.0, float(audio_view.get("split_minutes", 5)))
    except (TypeError, ValueError):
        audio_view["split_minutes"] = 5.0
    try:
        audio_view["nfm_audio_scale"] = float(audio_view.get("nfm_audio_scale") or 6500)
    except (TypeError, ValueError):
        audio_view["nfm_audio_scale"] = 6500.0
    try:
        audio_view["ssb_audio_scale"] = float(audio_view.get("ssb_audio_scale") or 20000)
    except (TypeError, ValueError):
        audio_view["ssb_audio_scale"] = 20000.0

    return render_template(
        "sdr.html",
        receivers=receivers_view,
        audio=audio_view,
        devices=devices,
        free_devices=free_devices,
        rx_busy=rx_busy,
        sdr_presets=SDR_DRIVER_PRESETS,
        stage_gain_drivers=sorted(STAGE_GAIN_DRIVERS),
        bandwidth_warnings=bw_warn,
    )


def _receivers_for_relay_ui(cfg) -> list[dict]:
    """Empfänger-Liste mit Anzeige-Label und Missing-Flag für Relais-UI."""
    devices = _scan_live_sdr_devices()
    out: list[dict] = []
    for rx in cfg.receivers:
        v = dict(rx)
        v["id"] = str(v.get("id") or "")
        v["enabled"] = bool(v.get("enabled", True))
        v["driver"] = normalize_driver(str(v.get("driver") or "rtl-sdr"))
        missing = not _rx_device_connected(v, devices)
        v["device_missing"] = missing
        v["label"] = _receiver_display_label(v, missing=missing)
        out.append(v)
    return out


@app.route("/relays")
@login_required
def relays():
    cfg = _cfg()
    raw = deepcopy(cfg.raw)
    receivers = _receivers_raw(raw)
    if _heal_orphan_relay_receivers(raw, receivers):
        raw["receivers"] = receivers
        _sync_legacy_sdr(raw)
        cfg.raw = raw
        save_config(cfg, CONFIG_PATH)
    rx_ui = _receivers_for_relay_ui(cfg)
    rx_by_id = {str(r.get("id")): r for r in rx_ui}
    items = []
    for e in cfg.raw.get("relays", []):
        view = _relay_view(e, cfg.defaults)
        rid = view["receiver"] or cfg.default_receiver_id
        rx = rx_by_id.get(rid) or {}
        view["receiver_label"] = rx.get("label") or rid
        view["receiver_missing"] = bool(rx.get("device_missing"))
        items.append(view)
    return render_template(
        "relays.html",
        relays=items,
        receivers=rx_ui,
        default_receiver=cfg.default_receiver_id,
    )


def _live_listen_channels(cfg) -> list[dict]:
    """Dashboard Live-Mithören: Config-Reihenfolge (Ausgabe, dann Eingabe, FM)."""
    out = [
        {"id": c.id, "name": c.name, "frequency_hz": c.frequency_hz, "kind": c.kind}
        for c in (getattr(cfg, "channels", None) or [])
    ]
    from fmnet_config import fmnet_live_relays

    for r in fmnet_live_relays(cfg.raw or {}):
        out.append(
            {
                "id": r.id,
                "name": r.name,
                "frequency_hz": r.frequency_hz,
                "kind": r.kind,
            }
        )
    return out


def _order_ids_like_relays(raw: dict, ids: list) -> list[str]:
    from live_publish import order_player_relay_ids

    return order_player_relay_ids(raw, ids)


def _sync_player_lists_to_relay_order(raw: dict) -> None:
    """live_public_relays / live_embed_relays an Relais-Sortierung anpassen."""
    pl = raw.get("player")
    if not isinstance(pl, dict):
        return
    pub = pl.get("live_public_relays")
    if isinstance(pub, list) and pub:
        pl["live_public_relays"] = _order_ids_like_relays(raw, pub)
    emb = pl.get("live_embed_relays")
    if isinstance(emb, list) and emb:
        pl["live_embed_relays"] = _order_ids_like_relays(raw, emb)


def _relay_order_moves(old_ids: list[str], new_ids: list[str]) -> list[dict]:
    """Verschiebungen für die Queue-Anzeige (id von Platz x nach y)."""
    old_pos = {rid: i for i, rid in enumerate(old_ids)}
    moves: list[dict] = []
    for i, rid in enumerate(new_ids):
        prev = old_pos.get(rid)
        if prev is None or prev == i:
            continue
        moves.append({"id": rid, "from": prev + 1, "to": i + 1})
    return moves


def _notify_display_reload() -> None:
    """Display/Panel Config neu laden (Relais-Reihenfolge ohne Empfangs-Neustart)."""
    try:
        import urllib.request

        req = urllib.request.Request(
            "http://127.0.0.1:8091/reload",
            data=b"{}",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.5):
            pass
        return
    except Exception:
        pass
    # Panel tot, Display aber gewünscht → Dienst anstoßen
    try:
        raw = load_config(CONFIG_PATH).raw
        if panel_wanted(raw):
            _sync_display_service(True)
    except Exception:
        pass


def _relay_order_sync_bg(reason: str) -> None:
    """Index + FTP-Sync + Display-Reload im Hintergrund (nach sofortigem Config-Save)."""
    _notify_display_reload()
    try:
        from json_index import build_index

        build_index(load_config(CONFIG_PATH))
    except Exception as exc:  # noqa: BLE001
        get_logger("WEB").warning("Relais-Index nach Sortierung: %s", exc)
    try:
        from ftp_upload import queue_site_resync

        queue_site_resync(full=False, reason=reason)
    except Exception as exc:  # noqa: BLE001
        get_logger("WEB").warning("Relais-Sync nach Sortierung: %s", exc)


@app.route("/relays/reorder", methods=["POST"])
@login_required
def relays_reorder():
    """Relais-Reihenfolge: Config sofort speichern, Index/FTP in die Queue."""
    from copy import deepcopy

    loc = getattr(g, "locale", "de")
    data = request.get_json(silent=True) or {}
    token = data.get("csrf") or request.form.get("csrf") or ""
    if not check_csrf(session, token):
        return jsonify({"ok": False, "error": i18n_t("flash.csrf", loc)}), 400
    order = data.get("order") or []
    if not isinstance(order, list) or not order:
        return jsonify({"ok": False, "error": i18n_t("relays.order_bad", loc)}), 400
    cfg = _cfg()
    raw = deepcopy(cfg.raw)
    entries = list(raw.get("relays") or [])
    old_ids = [str(e.get("id")) for e in entries if isinstance(e, dict) and e.get("id")]
    by_id = {str(e.get("id")): e for e in entries if isinstance(e, dict) and e.get("id")}
    new_list = []
    seen = set()
    for rid in order:
        rid = str(rid or "").strip()
        if not rid or rid in seen or rid not in by_id:
            continue
        new_list.append(by_id[rid])
        seen.add(rid)
    for rid, e in by_id.items():
        if rid not in seen:
            new_list.append(e)
    if not new_list:
        return jsonify({"ok": False, "error": i18n_t("relays.order_bad", loc)}), 400
    new_ids = [str(e.get("id")) for e in new_list]
    if new_ids == old_ids:
        return jsonify({
            "ok": True,
            "message": i18n_t("relays.order_saved", loc),
            "order": new_ids,
            "moves": [],
            "queue": [],
        })
    raw["relays"] = new_list
    _sync_player_lists_to_relay_order(raw)
    cfg.raw = raw
    save_config(cfg, CONFIG_PATH)

    moves = _relay_order_moves(old_ids, new_ids)
    queue_lines = [
        i18n_t("relays.order_move", loc, id=m["id"], frm=m["from"], to=m["to"])
        for m in moves
    ]
    queue_lines.append(i18n_t("relays.order_queued", loc))
    reason = "relay-order:" + ",".join(f'{m["id"]}:{m["from"]}->{m["to"]}' for m in moves[:8])
    threading.Thread(
        target=_relay_order_sync_bg,
        args=(reason,),
        name="relay-order-sync",
        daemon=True,
    ).start()

    get_logger("WEB").info("Relais-Reihenfolge: %s", ",".join(new_ids))
    return jsonify({
        "ok": True,
        "message": i18n_t("relays.order_saved", loc),
        "order": new_ids,
        "moves": moves,
        "queue": queue_lines,
    })


@app.route("/relays/new", methods=["GET", "POST"])
@login_required
def relay_new():
    cfg = _cfg()
    blank = _defaults_relay(cfg)
    if request.method == "POST":
        return _save_relay(cfg, None, is_new=True)
    return render_template(
        "relay_edit.html",
        relay=blank,
        is_new=True,
        receivers=_receivers_for_relay_ui(cfg),
    )


@app.route("/relays/<relay_id>", methods=["GET", "POST"])
@login_required
def relay_edit(relay_id: str):
    cfg = _cfg()
    entries = cfg.raw.get("relays", [])
    entry = next((e for e in entries if e.get("id") == relay_id), None)
    if entry is None:
        _flash("flash.relay_missing", "err")
        return redirect(url_for("relays"))
    if request.method == "POST":
        return _save_relay(cfg, relay_id, is_new=False)
    relay = _relay_view(entry, cfg.defaults)
    receivers = _receivers_for_relay_ui(cfg)
    rid = relay["receiver"] or cfg.default_receiver_id
    rx = next((r for r in receivers if str(r.get("id")) == rid), None)
    return render_template(
        "relay_edit.html",
        relay=relay,
        is_new=False,
        receivers=receivers,
        receiver_missing=bool(rx and rx.get("device_missing")),
    )


def _save_relay(cfg, relay_id: str | None, is_new: bool):
    action = request.form.get("action", "save")
    raw = deepcopy(cfg.raw)
    relays = raw.setdefault("relays", [])
    defaults = raw.get("defaults", {})
    relay_count_before = len(
        [e for e in relays if isinstance(e, dict) and e.get("id")]
    )

    if action == "delete" and relay_id:
        raw["relays"] = [e for e in relays if e.get("id") != relay_id]
        raw["_allow_relay_delete"] = True  # bewusste Löschung in der UI
        removed = [relay_id, f"{relay_id}-in"]
        try:
            from player_access import (
                apply_access_protection_to_site,
                prune_player_relay_lists,
                prune_users_relays,
            )

            pl = raw.setdefault("player", {})
            if not isinstance(pl, dict):
                pl = {}
                raw["player"] = pl
            users_changed = prune_users_relays(pl, removed)
            lists_changed = prune_player_relay_lists(pl, removed)
            if users_changed:
                apply_access_protection_to_site(pl)
                from ftp_upload import queue_site_resync

                queue_site_resync(
                    full=True,
                    reason=f"User-ACL nach Relais-Löschung: {relay_id}",
                    immediate=True,
                )
            elif lists_changed:
                pass
        except Exception:
            get_logger("WEB").exception("Relais-Löschung: Player-ACL nicht bereinigt")
        cfg.raw = raw
        save_config(cfg, CONFIG_PATH)
        _flash("flash.relay_deleted", "ok")
        _queue_online_purge(removed)
        try:
            from player_embeds import remove_embed

            if remove_embed(relay_id):
                from ftp_upload import queue_site_resync

                queue_site_resync(full=False, reason=f"Embed entfernt: {relay_id}")
        except Exception:
            pass
        _rebuild_index_quiet()
        ok, msg = _restart_multi_rx()
        flash(msg, "ok" if ok else "warn")
        return redirect(url_for("relays"))

    # Kennung wird Ordnername auf dem Webserver: klein, nur a-z 0-9 - _
    new_id = re.sub(r"[^a-z0-9_-]", "", (request.form.get("id") or "").strip().lower())
    if not new_id:
        _flash("flash.relay_id_missing", "err")
        return redirect(url_for("relays"))

    if is_new and any(e.get("id") == new_id for e in relays):
        _flash("flash.relay_id_exists", "err")
        return redirect(url_for("relay_new"))

    mhz = float(request.form.get("frequency_mhz") or 0)
    entry = {
        "id": new_id if is_new else relay_id,
        "name": request.form.get("name") or new_id,
        "enabled": "enabled" in request.form,
        "frequency_hz": int(mhz * 1e6),
        "record": "record" in request.form,
        "transcript": "transcript" in request.form,
        "transcript_input": "transcript_input" in request.form,
        "comment": request.form.get("comment") or "",
        "receiver": (request.form.get("receiver") or "").strip(),
        "modulation": _norm_mod_ui(request.form.get("modulation")),
        "bandwidth_hz": float(request.form.get("bandwidth_khz") or 0) * 1e3,
        "squelch": {
            "threshold": float(request.form.get("squelch_threshold") or 0),
            "open_ratio": float(request.form.get("squelch_open_ratio") or 0.96),
            "close_ratio": float(
                (defaults.get("squelch") or {}).get("close_ratio", 0.985)
            ),
            "hang_s": float(request.form.get("squelch_hang_s") or 5),
            "tail_s": float(request.form.get("squelch_tail_s") or 2),
            "prebuffer_s": float(request.form.get("squelch_prebuffer_s") or 0.5),
            "calibrate_s": float((defaults.get("squelch") or {}).get("calibrate_s", 4)),
            "use_carrier": "squelch_use_carrier" in request.form,
            "carrier_ratio": float(
                request.form.get("squelch_carrier_ratio")
                or (defaults.get("squelch") or {}).get("carrier_ratio")
                or 2.5
            ),
            "carrier_close_ratio": float(
                request.form.get("squelch_carrier_close_ratio")
                or (defaults.get("squelch") or {}).get("carrier_close_ratio")
                or 1.6
            ),
        },
        "filter": {
            "notch_hz": _parse_notch(request.form.get("filter_notch_hz", "")),
            "highpass_hz": int(float(request.form.get("filter_highpass_hz") or 300)),
            "lowpass_hz": int(float(request.form.get("filter_lowpass_hz") or 3200)),
        },
        "input": {
            "enabled": "input_enabled" in request.form,
            "shift_hz": int(
                float(request.form.get("input_shift_khz") or DEFAULT_INPUT_SHIFT_HZ / 1e3) * 1e3
            ),
        },
    }
    # SSB: NFM-Quieting-Ratios (<1) → Power-Defaults speichern; kein FM-Trägergate
    if entry["modulation"] in ("usb", "lsb"):
        sq = entry["squelch"]
        if float(sq.get("open_ratio") or 0) < 1.05:
            sq["open_ratio"] = 3.0
        if float(sq.get("close_ratio") or 0) < 1.05 or float(sq["close_ratio"]) >= float(
            sq["open_ratio"]
        ):
            sq["close_ratio"] = max(1.2, float(sq["open_ratio"]) * (2.0 / 3.0))
        sq["use_carrier"] = False
    else:
        sq = entry["squelch"]
        try:
            cr = float(sq.get("carrier_ratio") or 2.5)
        except (TypeError, ValueError):
            cr = 2.5
        sq["carrier_ratio"] = max(1.2, cr)
        try:
            cc = float(sq.get("carrier_close_ratio") or 1.6)
        except (TypeError, ValueError):
            cc = 1.6
        sq["carrier_close_ratio"] = max(1.05, min(cc, float(sq["carrier_ratio"]) * 0.95))

    rid_pick = str(entry.get("receiver") or "").strip()
    if not rid_pick or not cfg.receiver_by_id(rid_pick):
        entry["receiver"] = cfg.default_receiver_id
    # Aktives Relais auf fehlendem Empfänger → Warnung (User kann anderes wählen)
    if entry.get("enabled", True):
        rx_pick = cfg.receiver_by_id(str(entry.get("receiver") or ""))
        if rx_pick and not _rx_device_connected(rx_pick, _scan_live_sdr_devices()):
            _flash("flash.relay_receiver_missing", "warn")

    prev = next((e for e in relays if e.get("id") == (relay_id if not is_new else None)), None)
    if is_new:
        relays.append(entry)
    else:
        for i, e in enumerate(relays):
            if e.get("id") == relay_id:
                prev = e
                relays[i] = entry
                break

    # Neues/aktives Relais in Live-Listen aufnehmen (sonst fehlt es im Web-Player)
    pl = raw.setdefault("player", {})
    if isinstance(pl, dict) and entry.get("enabled", True):
        rid_live = str(entry.get("id") or "")
        if rid_live:
            pub = list(pl.get("live_public_relays") or [])
            if rid_live not in pub:
                pub.append(rid_live)
                pl["live_public_relays"] = _order_ids_like_relays(raw, pub)
            emb = pl.get("live_embed_relays")
            if isinstance(emb, list) and rid_live not in emb:
                emb = list(emb)
                emb.append(rid_live)
                pl["live_embed_relays"] = _order_ids_like_relays(raw, emb)

    cfg.raw = raw
    save_config(cfg, CONFIG_PATH)
    _flash("flash.relay_saved", "ok")
    purged = _purge_ids_after_relay_change(prev, entry)
    if purged:
        _queue_online_purge(purged)
        _flash("flash.relay_purge_online", "warn")

    # Bandbreiten-Hinweis
    cfg2 = load_config(CONFIG_PATH)
    for w in cfg2.validate_bandwidth():
        flash(w, "warn")

    # Relais-Liste für die öffentliche Seite sofort aktualisieren (Upload-Dienst überträgt sie)
    _rebuild_index_quiet()
    # Embed-HTML bei ID-Wechsel: alte Datei weg
    if not is_new and prev and str(prev.get("id") or "") != str(entry.get("id") or ""):
        try:
            from player_embeds import remove_embed

            remove_embed(str(prev.get("id") or ""))
        except Exception:
            pass
    try:
        from ftp_upload import queue_site_resync
        from player_embeds import sync_embed_pages
        from player_sources import get_player_cfg as _gpc

        sync_embed_pages(cfg.raw, cfg, player=_gpc(cfg.raw))
        queue_site_resync(full=False, reason="Relais → Embeds")
    except Exception:
        pass

    # Frischinstall: multi-rx startet erst mit dem ersten Relais
    first_relay = bool(is_new and relay_count_before == 0)
    if action == "save_restart" or first_relay:
        ok, msg = _restart_multi_rx()
        flash(msg, "ok" if ok else "err")
    else:
        mark_restart_needed(f"Relais „{entry['id']}“ geändert")
        _flash("flash.relay_save_restart_hint", "warn")
    return redirect(url_for("relay_edit", relay_id=entry["id"]))


def _rebuild_index_quiet() -> None:
    try:
        from json_index import build_index

        build_index(load_config(CONFIG_PATH))
    except Exception as exc:  # noqa: BLE001
        _flash("flash.index_update_fail", "warn", exc=exc)


def _player_user_relay_options(cfg) -> list[dict[str, str]]:
    """Relais für Online-Player-Benutzer (HF + FM-Funknetz)."""
    rows: list[dict[str, str]] = []
    for r in getattr(cfg, "relays", None) or []:
        if not getattr(r, "enabled", True):
            continue
        rows.append({"id": str(r.id), "name": str(r.name or r.id), "kind": "hf"})
    from fmnet_config import fmnet_embed_relays

    seen = {x["id"] for x in rows}
    for r in fmnet_embed_relays(cfg.raw or {}):
        rid = str(r.id)
        if rid in seen:
            continue
        seen.add(rid)
        rows.append({"id": rid, "name": str(r.name or rid), "kind": "fmnet"})
    return rows


def _embed_relay_rows(cfg, player: dict) -> list[dict]:
    base = str((player or {}).get("public_https_base") or "").rstrip("/")
    rows: list[dict] = []
    for r in getattr(cfg, "relays", None) or []:
        if not getattr(r, "enabled", True):
            continue
        rid = str(r.id)
        fname = embed_filename(rid)
        stream_url = f"{base}/live-stream.php?relay={rid}" if base else ""
        rows.append(
            {
                "id": rid,
                "name": r.name,
                "file": fname,
                "snippet": iframe_snippet(base, rid),
                "preview_url": f"{base}/{fname}" if base else "",
                "stream_url": stream_url,
            }
        )
    from fmnet_config import fmnet_embed_relays, parse_channels
    from player_embeds import live_channel_embed_enabled, live_channel_iframe_snippet, live_channel_embed_filename

    pub_live = set(str(x) for x in (player or {}).get("live_public_relays") or [])
    live_on = bool((player or {}).get("live_public_enabled"))
    fm_live = {ch.id: ch for ch in parse_channels(cfg.raw or {})}

    for r in fmnet_embed_relays(cfg.raw or {}):
        rid = str(r.id)
        fname = embed_filename(rid)
        stream_url = f"{base}/live-stream.php?relay={rid}" if base else ""
        ch = fm_live.get(rid)
        live_file = ""
        live_snippet = ""
        live_preview = ""
        if ch and ch.live and live_on and rid in pub_live and live_channel_embed_enabled(player or {}):
            live_file = live_channel_embed_filename(rid)
            live_snippet = live_channel_iframe_snippet(base, rid, title=r.name or rid)
            live_preview = f"{base}/{live_file}" if base and live_file else ""
        rows.append(
            {
                "id": rid,
                "name": r.name,
                "file": fname,
                "snippet": iframe_snippet(base, rid),
                "preview_url": f"{base}/{fname}" if base else "",
                "stream_url": stream_url,
                "kind": "fmnet",
                "live_file": live_file,
                "live_snippet": live_snippet,
                "live_preview_url": live_preview,
            }
        )
    return rows


def _player_colors_ui(player: dict) -> dict:
    from player_branding import COLOR_KEYS, effective_colors

    eff = effective_colors(player or {})
    return {"color_keys": list(COLOR_KEYS), "dark": eff["dark"], "light": eff["light"]}


def _purge_ids_after_relay_change(prev: dict | None, entry: dict) -> list[str]:
    """Welche Kanal-IDs online gelöscht werden sollen (USB/NAS unberührt)."""
    if not prev:
        return []
    rid = str(entry.get("id") or prev.get("id") or "")
    if not rid:
        return []
    prev_on = bool(prev.get("enabled", True))
    now_on = bool(entry.get("enabled", True))
    prev_in = bool((prev.get("input") or {}).get("enabled", False))
    now_in = bool((entry.get("input") or {}).get("enabled", False))
    out: list[str] = []
    if prev_on and not now_on:
        # Relais aus → Ausgabe und Eingabe online weg
        out.extend([rid, f"{rid}-in"])
    elif prev_in and not now_in:
        # Nur Eingabe aus
        out.append(f"{rid}-in")
    seen: list[str] = []
    for x in out:
        if x and x not in seen:
            seen.append(x)
    return seen


def _queue_online_purge(channel_ids: list[str]) -> None:
    try:
        from ftp_upload import queue_ftp_purge

        queued = queue_ftp_purge(channel_ids)
        if queued:
            get_logger("WEB").warning("FTP-Purge vorgemerkt: %s", ", ".join(queued))
    except Exception as exc:  # noqa: BLE001
        _flash("flash.online_purge_fail", "warn", exc=exc)


@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    auth = load_auth()
    cfg = _cfg()
    if request.method == "POST":
        section = request.form.get("section") or "password"
        if section == "callsign":
            raw = deepcopy(cfg.raw)
            call = (request.form.get("station_callsign") or "").strip().upper()
            call = re.sub(r"[^A-Z0-9/-]", "", call)[:16]
            raw["station_callsign"] = call
            cfg.raw = raw
            save_config(cfg, CONFIG_PATH)
            try:
                from player_branding import write_branding_json
                from player_sources import get_player_cfg

                write_branding_json(get_player_cfg(raw), raw)
            except Exception:
                pass
            try:
                from json_index import build_index

                build_index(cfg)
            except Exception:
                pass
            try:
                from ftp_upload import queue_site_resync

                queue_site_resync(full=False, reason="Rufzeichen")
            except Exception:
                pass
            _flash(
                "flash.callsign_saved",
                "ok",
                suffix=(
                    i18n_t("flash.callsign_suffix_call", getattr(g, "locale", "de"), call=call)
                    if call
                    else i18n_t("flash.callsign_suffix_plain", getattr(g, "locale", "de"))
                ),
            )
            return redirect(url_for("account"))

        if section == "ui_lang":
            raw = deepcopy(cfg.raw)
            ui = raw.setdefault("ui", {})
            lang = normalize_lang(request.form.get("ui_default_lang") or "de")
            ui["default_lang"] = lang
            raw["ui"] = ui
            cfg.raw = raw
            save_config(cfg, CONFIG_PATH)
            g.locale = lang
            _notify_display_reload()
            resp = redirect(url_for("account"))
            resp.set_cookie(
                I18N_COOKIE,
                lang,
                max_age=365 * 24 * 3600,
                samesite="Lax",
                httponly=False,
            )
            _flash("flash.ui_lang_saved", "ok")
            return resp

        user = request.form.get("username", "").strip()
        pw = request.form.get("password", "")
        pw2 = request.form.get("password2", "")
        if not pw:
            _flash("flash.pw_empty", "warn")
        elif len(pw) < 6:
            _flash("flash.pw_min", "err")
        elif pw != pw2:
            _flash("flash.pw_mismatch", "err")
        else:
            change_credentials(user, pw)
            session["user"] = user
            _flash("flash.account_updated", "ok")
            return redirect(url_for("account"))
    ui = (cfg.raw or {}).get("ui") if isinstance((cfg.raw or {}).get("ui"), dict) else {}
    return render_template(
        "account.html",
        username=auth.get("username", "Admin"),
        station_callsign=str((cfg.raw or {}).get("station_callsign") or ""),
        ui_default_lang=normalize_lang((ui or {}).get("default_lang")),
    )


@app.route("/restart-service", methods=["POST"])
@login_required
def restart_service():
    ok, msg = _restart_multi_rx()
    flash(msg, "ok" if ok else "err")
    return redirect(url_for("dashboard"))


@app.route("/poweroff", methods=["POST"])
@login_required
def poweroff():
    if not check_csrf(session, request.form.get("csrf")):
        _flash("flash.csrf", "err")
        return redirect(url_for("dashboard"))
    action = (request.form.get("power_action") or "poweroff").strip().lower()
    if action == "reboot":
        ok, msg = schedule_reboot(delay_s=1.2)
        get_logger("WEB").warning("Reboot angefordert von %s: %s", session.get("user"), msg)
    else:
        ok, msg = schedule_poweroff(delay_s=1.2)
        get_logger("WEB").warning("Poweroff angefordert von %s: %s", session.get("user"), msg)
    flash(msg, "ok" if ok else "err")
    return redirect(url_for("dashboard"))


@app.context_processor
def _inject_csrf():
    if session.get("user"):
        return {"csrf_token": ensure_csrf(session)}
    return {}


def _mirror_storage_backup(raw=None, note=None):
    try:
        from storage_backup import mirror_all

        done = mirror_all(raw)
        if done and note:
            note(f"Config-Backup → {', '.join(done)}", "ok")
        return done
    except Exception as exc:  # noqa: BLE001
        if note:
            note(f"Config-Backup: {exc}", "warn")
        return []


@app.route("/backup", methods=["GET", "POST"])
@login_required
def backup_page():
    log = get_logger("WEB")
    cfg = _cfg()
    raw = cfg.raw

    if request.method == "POST":
        section = request.form.get("section") or ""
        action = request.form.get("action") or ""

        if section == "ack_export":
            from storage_backup import mark_manual_export_acked

            mark_manual_export_acked(raw)
            _flash("backup.ftp_only_acked_ok", "ok")
            return redirect(url_for("backup_page"))

        if section == "backup_schedule":
            from backup_schedule import get_backup_cfg, parse_times, run_scheduled_backup
            from config_loader import save_config

            loc = getattr(g, "locale", "de")
            if action == "run_now":
                info = run_scheduled_backup(raw, tag="manual", notify=True)
                if info.get("ok"):
                    extra = ""
                    disks = list(info.get("disks") or []) + list(info.get("config_disks") or [])
                    if disks:
                        extra = " → " + ", ".join(disks)
                    flash(i18n_t("backup.schedule_run_ok", loc, name=info.get("name", "")) + extra, "ok")
                else:
                    flash(i18n_t("backup.schedule_run_err", loc, err=info.get("error", "?")), "err")
                return redirect(url_for("backup_page") + "#backup-schedule-card")

            cfg = _cfg()
            b = get_backup_cfg(cfg.raw)
            b["schedule_enabled"] = "backup_schedule_enabled" in request.form
            try:
                b["interval_days"] = min(30, max(1, int(request.form.get("backup_interval_days") or 1)))
            except ValueError:
                b["interval_days"] = 1
            b["times"] = parse_times(request.form.get("backup_times") or "")
            cfg.raw["backup"] = b
            save_config(cfg, cfg.path)
            flash(i18n_t("backup.schedule_saved", loc), "ok")
            return redirect(url_for("backup_page") + "#backup-schedule-card")

        if section == "disk_secrets":
            from storage_backup import set_backup_include_secrets, mirror_all

            enabled = "backup_include_secrets" in request.form
            set_backup_include_secrets(enabled, mirror_now=False)
            cfg = _cfg()
            done = mirror_all(cfg.raw)
            flash(
                i18n_t("backup.disk_opts_saved", getattr(g, "locale", "de"))
                + (f" → {', '.join(done)}" if done else ""),
                "ok",
            )
            if action == "mirror_now" and not done:
                flash(i18n_t("backup.mirror_none", getattr(g, "locale", "de")), "warn")
            return redirect(url_for("backup_page"))

        if section == "restore_disk":
            from storage_backup import restore_bundle_from_source

            src = (request.form.get("bundle_source") or "").strip()
            if not src:
                flash(i18n_t("backup.restore_skipped", getattr(g, "locale", "de")), "ok")
                return redirect(url_for("backup_page"))
            ok, msg = restore_bundle_from_source(
                src,
                replace_relays="replace_relays" in request.form,
            )
            flash(msg, "ok" if ok else "err")
            if ok:
                mark_restart_needed("Config von Platte wiederhergestellt")
                _mirror_storage_backup(_cfg().raw)
            return redirect(url_for("backup_page"))

        if section == "archive_sync":
            from storage_sync import queue_archive_sync

            direction = (request.form.get("direction") or "").strip()
            ajax = _wants_ajax()
            if "->" in direction:
                a, b = direction.split("->", 1)
                ok, msg = queue_archive_sync(a.strip(), b.strip(), start_now=True)
                if ajax:
                    return jsonify({"ok": ok, "message": msg, "progress": __import__("storage_sync", fromlist=["get_sync_progress"]).get_sync_progress()})
                flash(msg, "ok" if ok else "err")
            else:
                if ajax:
                    return jsonify({"ok": False, "message": i18n_t("backup.sync_bad_dir", getattr(g, "locale", "de"))})
                flash(i18n_t("backup.sync_bad_dir", getattr(g, "locale", "de")), "err")
            return redirect(url_for("backup_page"))

        if section == "index_from_disk":
            from player_sources import fs_roots, local_index_dir
            from storage_backup import restore_index_from_root

            src = (request.form.get("index_source") or "").strip()
            roots = {n: r for n, r in fs_roots(cfg.raw)}
            if src not in roots:
                flash(i18n_t("backup.index_disk_missing", getattr(g, "locale", "de")), "err")
            else:
                n, msg = restore_index_from_root(roots[src], local_index_dir(cfg))
                flash(
                    i18n_t("backup.index_disk_done", getattr(g, "locale", "de"), n=n)
                    if msg == "ok"
                    else msg,
                    "ok" if msg == "ok" else "err",
                )
            return redirect(url_for("backup_page"))

        if section == "reupload_archive":
            from player_sources import fs_roots
            from ftp_upload import count_archive_recordings, load_state, save_state

            src = (request.form.get("reupload_source") or "").strip()
            roots = {n: r for n, r in fs_roots(cfg.raw)}
            if src not in roots:
                flash(i18n_t("backup.reupload_missing", getattr(g, "locale", "de")), "err")
            else:
                # Job in upload_state vormerken – Upload-Dienst führt aus
                st = load_state()
                st["archive_reupload"] = {
                    "source": src,
                    "queued_utc": __import__("datetime")
                    .datetime.now(__import__("datetime").timezone.utc)
                    .strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "count": count_archive_recordings(roots[src], src),
                }
                save_state(st)
                flash(
                    i18n_t(
                        "backup.reupload_queued",
                        getattr(g, "locale", "de"),
                        n=st["archive_reupload"]["count"],
                        src=src,
                    ),
                    "ok",
                )
            return redirect(url_for("backup_page"))

        if section == "db_tools":
            import db_backup
            import db as _db

            loc = getattr(g, "locale", "de")
            if action == "backup":
                from backup_schedule import run_scheduled_backup

                info = run_scheduled_backup(raw, tag="manual", notify=True)
                if info.get("ok"):
                    disks = list(info.get("disks") or []) + list(info.get("config_disks") or [])
                    flash(
                        i18n_t("db.backup_ok", loc, name=info.get("name", ""))
                        + (f" → {', '.join(disks)}" if disks else ""),
                        "ok",
                    )
                else:
                    flash(i18n_t("db.backup_err", loc, err=info.get("error", "?")), "err")
            elif action == "check":
                ok, msg = _db.integrity_ok(quick=False)
                flash(i18n_t("db.check_ok", loc) if ok else i18n_t("db.check_err", loc, err=msg), "ok" if ok else "err")
            elif action == "restore":
                snap = (request.form.get("snapshot") or "").strip()
                if not snap:
                    flash(i18n_t("db.restore_none", loc), "warn")
                else:
                    ok, msg = db_backup.restore_snapshot(snap, cfg)
                    flash(msg, "ok" if ok else "err")
                    log.info("DB-Restore: %s", msg)
            elif action == "config_restore":
                try:
                    cid = int(request.form.get("config_id") or 0)
                except ValueError:
                    cid = 0
                if not cid:
                    flash(i18n_t("db.restore_none", loc), "warn")
                else:
                    ok, msg = db_backup.restore_config(cid)
                    flash(msg, "ok" if ok else "err")
                    log.info("Config aus Verlauf: %s", msg)
                    if ok:
                        mark_restart_needed("Config aus Datenbank-Verlauf wiederhergestellt")
                        _mirror_storage_backup(_cfg().raw)
            elif action == "rebuild":
                import subprocess
                import sys as _sys

                try:
                    subprocess.Popen(
                        [_sys.executable, str(Path(__file__).resolve().parent.parent / "db_tools.py"), "rebuild", "--task"],
                        start_new_session=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    flash(i18n_t("db.rebuild_started", loc), "ok")
                except OSError as exc:
                    flash(i18n_t("db.backup_err", loc, err=str(exc)), "err")
            return redirect(url_for("backup_page") + "#db-card")

        if section == "import" or action == "import":
            f = request.files.get("bundle")
            if not f or not f.filename:
                _flash("flash.no_file", "err")
                return redirect(url_for("backup_page"))
            raw_b = f.read(MAX_IMPORT_BYTES + 1)
            bundle, msg = parse_upload(raw_b)
            if bundle is None:
                flash(msg, "err")
                return redirect(url_for("backup_page"))
            ok, msg = apply_import(
                bundle,
                import_secrets="import_secrets" in request.form,
                import_auth="import_auth" in request.form,
                replace_relays="replace_relays" in request.form,
                confirm_network_note="confirm_network" in request.form,
            )
            flash(msg, "ok" if ok else "err")
            log.info("Config-Import: %s", msg)
            if ok:
                mark_restart_needed("Config importiert")
                _mirror_storage_backup(_cfg().raw)
            return redirect(url_for("backup_page"))
        if section == "factory" or action == "factory":
            ok, msg = factory_reset(confirm_phrase=request.form.get("confirm_phrase") or "")
            flash(msg, "ok" if ok else "err")
            log.info("Factory-Reset: %s", msg)
            if ok:
                mark_restart_needed("Factory-Reset")
                session.clear()
                flash(
                    msg + i18n_t("flash.factory_relogin_suffix", getattr(g, "locale", "de")),
                    "warn",
                )
                return redirect(url_for("login"))
            return redirect(url_for("backup_page"))

    from player_sources import fs_roots
    from storage_backup import (
        backup_include_secrets,
        bundle_older_than_local,
        list_disk_bundles,
        needs_manual_export_reminder,
    )
    from storage_sync import get_sync_progress, roots_map
    from ftp_upload import count_archive_recordings
    from storage_targets import get_storage

    cfg = _cfg()
    bundles = list_disk_bundles(cfg.raw)
    for b in bundles:
        b["older"] = bool(b.get("ok") and bundle_older_than_local(b.get("exported_at") or ""))

    roots = roots_map(cfg.raw)
    can_sync = "usb" in roots and "nas" in roots
    ask_sync = (request.args.get("ask_sync") or "").strip() or None

    bak_dir = RUNTIME_HOME / "config_backups"
    last = []
    if bak_dir.is_dir():
        items = sorted(bak_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in items[:12]:
            last.append(p.name)

    reupload_sources = [
        {"name": n, "count": count_archive_recordings(r, n), "path": str(r)}
        for n, r in roots.items()
    ]
    storage = get_storage(cfg.raw)
    ftp_on = bool((storage.get("ftp") or {}).get("enabled"))
    backup_paths = [
        {"name": n, "path": str(r / "backup" / "config-bundle.json")}
        for n, r in roots.items()
    ]

    db_info: dict = {}
    db_snaps: list = []
    backup_sched: dict = {"cfg": {"schedule_enabled": True, "interval_days": 1, "times": ["03:00"]}, "times_form": "03:00", "now_local": "", "next": "", "last_slot": ""}
    try:
        import db as _db
        import db_backup
        import db_migrate
        from backup_schedule import schedule_status

        ms = db_migrate.migration_status()
        ok_i, msg_i = _db.integrity_ok(quick=True)
        binfo = _db.kv_get("db_backup_info") or {}
        db_info = {
            "size_kb": _db.db_size_bytes() // 1024,
            "recordings": ms.get("recordings", 0),
            "flat_left": ms.get("flat_left", 0),
            "migrated": ms.get("done", False),
            "integrity_ok": ok_i,
            "integrity": msg_i,
            "last_ts": binfo.get("ts", ""),
            "last_ok": binfo.get("ok", True),
            "last_name": binfo.get("name", ""),
            "last_error": binfo.get("error", ""),
            "task": _db.kv_get("db_task") or {},
            "restored_from": _db.kv_get("restored_from") or {},
        }
        db_snaps = db_backup.list_snapshots(cfg.raw)
        db_cfg_hist = _db.config_history_list(15)
        backup_sched = schedule_status(cfg.raw)
    except Exception as exc:  # noqa: BLE001
        db_info = {"error": str(exc)}
        db_cfg_hist = []

    return render_template(
        "backup.html",
        db_info=db_info,
        db_snaps=db_snaps,
        db_cfg_hist=db_cfg_hist,
        backup_sched=backup_sched,
        max_kb=MAX_IMPORT_BYTES // 1000,
        last_backups=last,
        ftp_only_reminder=needs_manual_export_reminder(cfg.raw),
        backup_include_secrets=backup_include_secrets(cfg.raw),
        disk_bundles=bundles,
        backup_paths=backup_paths,
        can_sync=can_sync,
        can_sync_nas_usb=can_sync,
        can_sync_usb_nas=can_sync,
        sync_progress=get_sync_progress(),
        ask_sync=ask_sync,
        index_sources=list(roots.keys()),
        reupload_sources=reupload_sources if ftp_on else [],
    )


@app.route("/backup/sync-status")
@login_required
def backup_sync_status():
    """AJAX: Sync-Fortschritt + Archiv-Zähler, ohne Seiten-Reload."""
    from storage_sync import get_sync_progress, start_pending_sync_background

    prog = get_sync_progress()
    # Pending ohne laufenden Thread → anstoßen
    if prog.get("pending") and not prog.get("running"):
        try:
            start_pending_sync_background()
            prog = get_sync_progress()
        except Exception:
            pass
    return jsonify(
        {
            "ok": True,
            "progress": prog,
            "running": bool(prog.get("running")),
            "pending": bool(prog.get("pending")),
            "in_sync": bool(prog.get("in_sync")),
            "message": prog.get("message") or "",
            "copied": int(prog.get("copied") or 0),
            "skipped": int(prog.get("skipped") or 0),
            "errors": int(prog.get("errors") or 0),
            "total_seen": int(prog.get("total_seen") or 0),
            "archive_counts": prog.get("archive_counts") or {},
            "archive_diff": int(prog.get("archive_diff") or 0),
        }
    )


@app.route("/backup/export")
@login_required
def backup_export():
    secrets = request.args.get("secrets") in ("1", "true", "yes")
    bundle = build_export(includes_secrets=secrets, include_auth=secrets)
    body = json.dumps(bundle, indent=2, ensure_ascii=False) + "\n"
    name = export_filename(includes_secrets=secrets)
    try:
        from storage_backup import mark_manual_export_acked, needs_manual_export_reminder

        if needs_manual_export_reminder():
            mark_manual_export_acked()
    except Exception:
        pass
    return Response(
        body,
        mimetype="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


def _db_service_row(loc: str) -> dict:
    """Pseudo-Dienstzeile für die eingebettete SQLite-Datenbank (kein systemd-Dienst)."""
    from dashboard_info import db_health

    h = db_health(loc)
    detail = (h.get("detail") or "").strip()
    # Zwei Zeilen in der Laufzeit-Spalte, damit die Aktions-Buttons in einer Reihe bleiben
    bits = [b.strip() for b in detail.split("·") if b.strip()]
    if len(bits) >= 4:
        runtime_lines = [" · ".join(bits[:3]), " · ".join(bits[3:])]
    elif bits:
        runtime_lines = [" · ".join(bits)]
    else:
        runtime_lines = []
    return {
        "key": "db",
        "label": i18n_t("services.db_label", loc),
        "unit": "db/websdr.db",
        "ok": h["ok"],
        "active": "active" if h["ok"] else "failed",
        "sub": i18n_t("services.db_sub", loc),
        "enabled": i18n_t("services.db_enabled", loc),
        "enabled_bool": True,
        "runtime_human": "—",
        "runtime_lines": runtime_lines,
        "detail": detail,
        "last_error": "",
    }


@app.route("/services", methods=["GET", "POST"])
@login_required
def services_page():
    if request.method == "POST":
        key = (request.form.get("key") or "").strip()
        action = (request.form.get("action") or "").strip()
        if key == "db":
            # Datenbank ist kein systemd-Dienst (SQLite eingebettet) – eigene Aktionen
            import db as _db

            loc = getattr(g, "locale", "de")
            if action == "check":
                ok, msg = _db.integrity_ok(quick=False)
                flash(i18n_t("db.check_ok", loc) if ok else i18n_t("db.check_err", loc, err=msg), "ok" if ok else "err")
            elif action == "backup":
                import db_backup

                info = db_backup.backup_now(load_config().raw, tag="manual")
                if info.get("ok"):
                    flash(i18n_t("db.backup_ok", loc, name=info.get("name", "")), "ok")
                else:
                    flash(i18n_t("db.backup_err", loc, err=info.get("error", "?")), "err")
            get_logger("WEB").info("Datenbank %s", action)
            return redirect(url_for("services_page"))
        ok, msg = service_control(key, action)
        flash(msg, "ok" if ok else "err")
        get_logger("WEB").info("Dienst %s %s → %s", key, action, "ok" if ok else msg)
        nxt = (request.form.get("next") or "").strip()
        if nxt.startswith("/") and not nxt.startswith("//"):
            return redirect(nxt)
        return redirect(url_for("services_page"))
    import notify_telegram as _nt

    ncfg = _nt.get_notify_cfg(load_config().raw)
    cred = _nt.load_cred()
    notify_banner = session.pop("notify_banner", None)
    if not isinstance(notify_banner, dict):
        notify_banner = None
    storage_now = get_storage(load_config().raw)
    _ram_present = False
    try:
        from dashboard_info import storage_snapshot as _store_snap

        _ram_present = bool(
            ((_store_snap(load_config()) or {}).get("ram") or {}).get("present")
        )
    except Exception:  # noqa: BLE001
        _ram_present = False
    notify_fill_targets = bool(
        (storage_now.get("usb") or {}).get("enabled")
        or (storage_now.get("nas") or {}).get("enabled")
        or _ram_present
    )
    from pathlib import Path as _Path

    from transcripts import transcript_cfg as _tr_cfg

    tr = _tr_cfg(load_config().raw)
    from runtime_home import HOME as _models_home

    _models_dir = _models_home / "models"
    _model_files = {}
    for _mn in ("tiny", "base", "small"):
        _mp = _models_dir / f"ggml-{_mn}.bin"
        try:
            _ok = _mp.is_file() and _mp.stat().st_size > 1_000_000
        except OSError:
            _ok = False
        _model_files[_mn] = {"path": str(_mp), "present": _ok}
    tr_view = {
        **tr,
        "model_present": _Path(tr.get("model_path") or "").expanduser().is_file(),
        "vad_model_present": _Path((tr.get("vad") or {}).get("model_path") or "")
        .expanduser()
        .is_file(),
        "model_files": _model_files,
    }
    return render_template(
        "services.html",
        services=all_statuses(),
        db_svc=_db_service_row(getattr(g, "locale", "de")),
        notify=ncfg,
        notify_token_set=bool(cred["bot_token"]),
        notify_chat_id=cred["chat_id"],
        notify_event_keys=_nt.EVENT_KEYS,
        notify_banner=notify_banner,
        notify_fill_targets=notify_fill_targets,
        transcript=tr_view,
        transcript_langs=[
            ("de", "Deutsch"),
            ("en", "English"),
            ("auto", "Auto"),
            ("fr", "Français"),
            ("nl", "Nederlands"),
            ("it", "Italiano"),
            ("es", "Español"),
            ("pl", "Polski"),
            ("cs", "Čeština"),
        ],
    )


@app.route("/services/transcript", methods=["POST"])
@login_required
def transcript_settings_save():
    """Transkript-Worker: Sprache, Priorität, Modell, Backfill speichern."""
    from pathlib import Path as _Path

    from transcripts import transcript_cfg as _tr_cfg

    loc = getattr(g, "locale", "de")
    if not check_csrf(session, request.form.get("csrf")):
        _flash("flash.csrf", "err")
        return redirect(url_for("services_page") + "#transcript")

    action = (request.form.get("action") or "save").strip()
    cfg = _cfg()
    raw = deepcopy(cfg.raw)
    block = dict(raw.get("transcript") or {})
    prev = _tr_cfg(raw)

    enabled = "tr_enabled" in request.form
    block["enabled"] = enabled
    mode = (request.form.get("tr_mode") or "local").strip().lower()
    if mode not in ("local", "remote"):
        mode = "local"
    block["mode"] = mode
    lang = (request.form.get("tr_language") or "de").strip().lower()
    if lang not in ("de", "en", "auto", "fr", "nl", "it", "es", "pl", "cs"):
        lang = "de"
    block["language"] = lang
    model = (request.form.get("tr_model") or "base").strip().lower()
    if model not in ("tiny", "base", "small", "medium"):
        model = "base"
    block["model"] = model
    try:
        block["nice"] = max(0, min(19, int(request.form.get("tr_nice") or 15)))
    except ValueError:
        block["nice"] = 15
    try:
        block["threads"] = max(1, min(4, int(request.form.get("tr_threads") or 2)))
    except ValueError:
        block["threads"] = 2
    block["dynamic"] = "tr_dynamic" in request.form
    try:
        block["threads_max"] = max(
            int(block["threads"]),
            min(4, int(request.form.get("tr_threads_max") or block["threads"])),
        )
    except ValueError:
        block["threads_max"] = int(block["threads"])
    try:
        block["dynamic_pending"] = max(2, min(200, int(request.form.get("tr_dyn_pending") or 8)))
    except ValueError:
        block["dynamic_pending"] = 8
    try:
        block["min_duration_s"] = max(0.0, float(request.form.get("tr_min_dur") or 2.5))
    except ValueError:
        block["min_duration_s"] = 2.5
    from transcripts import DEFAULT_VAD as _DEFAULT_VAD
    from runtime_home import HOME as _HOME_VAD

    vd = dict(_DEFAULT_VAD)
    if isinstance(block.get("vad"), dict):
        vd.update(block["vad"])
    vd["enabled"] = "tr_vad" in request.form
    vd["prefilter"] = "tr_vad_pre" in request.form

    def _form_float(name: str, default: float) -> float:
        raw_v = str(request.form.get(name) or "").strip().replace(",", ".")
        if not raw_v:
            return float(default)
        return float(raw_v)

    try:
        vd["threshold"] = max(0.15, min(0.95, _form_float("tr_vad_thr", 0.42)))
    except ValueError:
        vd["threshold"] = 0.42
    try:
        vd["min_speech_ms"] = max(80.0, min(5000.0, _form_float("tr_vad_ms", 150)))
    except ValueError:
        vd["min_speech_ms"] = 150.0
    # Neue Keys aus Defaults behalten / ergänzen (UI speichert sie nicht separat)
    try:
        vd["min_silence_ms"] = max(50.0, min(2000.0, float(vd.get("min_silence_ms") or 400)))
    except (TypeError, ValueError):
        vd["min_silence_ms"] = 400.0
    try:
        vd["speech_pad_ms"] = max(0.0, min(1000.0, float(vd.get("speech_pad_ms") or 400)))
    except (TypeError, ValueError):
        vd["speech_pad_ms"] = 400.0
    try:
        vd["no_speech_thold"] = max(0.1, min(0.95, float(vd.get("no_speech_thold") or 0.45)))
    except (TypeError, ValueError):
        vd["no_speech_thold"] = 0.45
    vd["suppress_nst"] = bool(vd.get("suppress_nst", False))
    vd["model_path"] = str(_HOME_VAD / "models" / "ggml-silero-v6.2.0.bin")
    block["vad"] = vd
    bf = dict(block.get("backfill") or {})
    bf["enabled"] = "tr_backfill" in request.form
    try:
        bf["batch_size"] = max(1, min(200, int(request.form.get("tr_bf_batch") or 30)))
    except ValueError:
        bf["batch_size"] = 30
    order = (request.form.get("tr_bf_order") or "newest").strip().lower()
    bf["order"] = "oldest" if order == "oldest" else "newest"
    block["backfill"] = bf
    block["publish"] = "tr_publish" in request.form
    # Modellpfad an Namen koppeln (Standard unter models/)
    from runtime_home import HOME as _HOME

    block["model_path"] = str(_HOME / "models" / f"ggml-{model}.bin")
    raw["transcript"] = block
    cfg.raw = raw
    save_config(cfg, CONFIG_PATH)
    # Online-Suche: Branding + Search-SQLite-Export anstoßen
    try:
        from player_branding import write_branding_json
        from player_sources import get_player_cfg

        write_branding_json(get_player_cfg(raw), raw)
    except Exception:
        pass
    if block.get("publish") and enabled:
        try:
            from transcript_search_export import mark_search_export_dirty

            mark_search_export_dirty()
        except Exception:
            pass
        try:
            from ftp_upload import queue_site_resync

            queue_site_resync(full=False, reason="Transkript-Suche publish")
        except Exception:
            pass

    # Nice/CPU-Drop-in nur für lokalen Whisper-Worker
    if mode == "local":
        new_nice = int(block["nice"])
        new_threads = int(block["threads"])
        quota_threads = (
            int(block.get("threads_max") or new_threads)
            if block.get("dynamic")
            else new_threads
        )
        prev_quota = (
            int(prev.get("threads_max") or prev.get("threads") or 2)
            if prev.get("dynamic")
            else int(prev.get("threads") or 2)
        )
        if (
            new_nice != int(prev.get("nice") or 15)
            or new_threads != int(prev.get("threads") or 2)
            or bool(block.get("dynamic")) != bool(prev.get("dynamic"))
            or quota_threads != prev_quota
            or action == "save_restart"
        ):
            try:
                from runtime_home import HOME as _H

                script = _H / "bin" / "transcript_svc_apply.sh"
                if script.is_file():
                    subprocess.run(
                        ["sudo", "-n", "bash", str(script), str(new_nice), str(quota_threads)],
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
            except Exception:
                pass

    from services_ctl import sync_transcript_systemd_from_config

    sync_transcript_systemd_from_config(raw)
    if enabled and (not prev.get("enabled") or prev.get("mode") != mode):
        try:
            from ftp_upload import queue_site_resync

            queue_site_resync(
                full=False,
                reason="Transkript aktiv/mode → Player",
            )
        except Exception:
            pass

    if action == "backfill_now":
        try:
            from transcript_worker import run_backfill

            stats = run_backfill(_tr_cfg(raw), raw)
            flash(
                i18n_t(
                    "services.transcript_bf_flash",
                    loc,
                    queued=stats.get("queued", 0),
                    scanned=stats.get("scanned", 0),
                ),
                "ok",
            )
        except Exception as exc:  # noqa: BLE001
            flash(i18n_t("services.transcript_bf_err", loc, err=str(exc)[:120]), "err")
    else:
        mp = _Path(block["model_path"])
        need_fetch = False
        from runtime_home import HOME as _mh

        for _mn in ("tiny", "base", "small"):
            _p = _mh / "models" / f"ggml-{_mn}.bin"
            try:
                if not (_p.is_file() and _p.stat().st_size > 1_000_000):
                    need_fetch = True
                    break
            except OSError:
                need_fetch = True
                break
        if need_fetch:
            script = _mh / "bin" / "install_whisper.sh"
            if script.is_file():
                flash(i18n_t("services.transcript_models_fetch", loc), "ok")
                try:
                    import os as _os

                    _env = dict(_os.environ)
                    _env["WEBSDR_HOME"] = str(_mh)
                    _env["WHISPER_MODELS"] = "tiny base small"
                    _user = (
                        _env.get("USER")
                        or _env.get("LOGNAME")
                        or _env.get("SUDO_USER")
                        or ""
                    )
                    if not _user:
                        try:
                            _user = _mh.owner()
                        except Exception:  # noqa: BLE001
                            _user = _mh.parent.name
                    subprocess.Popen(
                        ["bash", str(script), str(_mh), str(_user)],
                        env=_env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except Exception:  # noqa: BLE001
                    pass
            if not mp.is_file():
                flash(
                    i18n_t("services.transcript_model_missing_flash", loc, path=str(mp)),
                    "warn",
                )
        elif not mp.is_file():
            flash(i18n_t("services.transcript_model_missing_flash", loc, path=str(mp)), "warn")
        flash(i18n_t("services.transcript_saved", loc), "ok")

    get_logger("WEB").info("Transkript-Einstellungen gespeichert (action=%s)", action)
    return redirect(url_for("services_page") + "#transcript")


@app.route("/notifications", methods=["POST"])
@login_required
def notifications_save():
    """Telegram-Meldungen: speichern, Chat-ID ermitteln, Test senden."""
    import notify_telegram as nt

    loc = getattr(g, "locale", "de")
    if not check_csrf(session, request.form.get("csrf")):
        _flash("flash.csrf", "err")
        return redirect(url_for("services_page") + "#notify")
    action = (request.form.get("action") or "save").strip()
    token_in = (request.form.get("tg_token") or "").strip()
    chat_in = (request.form.get("tg_chat") or "").strip()
    cfg = _cfg()
    raw = deepcopy(cfg.raw)
    n = raw.setdefault("notify", {})
    n["telegram_enabled"] = "tg_enabled" in request.form
    n["events"] = {k: (f"tg_ev_{k}" in request.form) for k in nt.EVENT_KEYS}
    n["recovery"] = "tg_recovery" in request.form
    for key, form_key in (
        ("delay_min", "tg_delay"),
        ("reminder_h", "tg_reminder"),
        ("temp_c", "tg_temp"),
        ("pending_min", "tg_pending"),
        ("daily_hour", "tg_daily_hour"),
        ("archive_warn_pct", "tg_archive_warn"),
        ("archive_error_pct", "tg_archive_error"),
        ("fan_min_rpm", "tg_fan_min_rpm"),
        ("fan_expect_temp_c", "tg_fan_expect_temp"),
    ):
        raw_val = request.form.get(form_key)
        if raw_val is None or str(raw_val).strip() == "":
            # Felder nur sichtbar wenn USB/NAS aktiv – sonst bisherigen Wert behalten
            if key in ("archive_warn_pct", "archive_error_pct") and key in n:
                continue
            n[key] = nt.DEFAULT_NOTIFY[key]
            continue
        try:
            n[key] = int(raw_val)
        except (TypeError, ValueError):
            n[key] = nt.DEFAULT_NOTIFY[key]
    raw["notify"] = nt.get_notify_cfg(raw)
    cfg.raw = raw
    save_config(cfg, CONFIG_PATH)

    # Chat-ID erst nach erfolgreichem Ermitteln überschreiben – leeres Formularfeld
    # darf eine gespeicherte ID nicht löschen (discover/test).
    if action == "discover":
        if token_in:
            nt.save_cred(bot_token=token_in)
    elif action == "test":
        kw: dict = {}
        if token_in:
            kw["bot_token"] = token_in
        if chat_in:
            kw["chat_id"] = chat_in
        if kw:
            nt.save_cred(**kw)
    else:
        nt.save_cred(bot_token=token_in or None, chat_id=chat_in)

    cred = nt.load_cred()
    banner_cat = "ok"
    banner_msg = ""
    log_detail = "ok"

    if action == "discover":
        if not cred["bot_token"]:
            banner_cat = "err"
            banner_msg = i18n_t("notify.need_token", loc)
            log_detail = "need_token"
        else:
            cid, info = nt.discover_chat_id(cred["bot_token"])
            if cid:
                nt.save_cred(chat_id=cid)
                banner_msg = i18n_t("notify.chat_found", loc, name=info, chat=cid)
                log_detail = f"chat_found id={cid}"
            else:
                banner_cat = "err"
                banner_msg = info
                # Fehlergrund ohne Token/Zugangsdaten
                safe = str(info or "unknown").replace("\n", " ")[:180]
                log_detail = f"discover_fail: {safe}"
    elif action == "test":
        ok, msg = nt.send(i18n_t("notify.test_text", loc, station=nt._station_label(raw)))
        banner_cat = "ok" if ok else "err"
        banner_msg = i18n_t("notify.test_ok", loc) if ok else i18n_t("notify.test_err", loc, err=msg)
        log_detail = "test_ok" if ok else f"test_fail: {str(msg).replace(chr(10), ' ')[:120]}"
    elif action == "daily":
        try:
            # Manuell: laufender Lokal-Tag; automatisch um Mitternacht: abgeschlossener Vortag
            today = datetime.now().astimezone().date()
            text = nt.build_daily_summary(_cfg(), for_day=today)
            ok, msg = nt.send(text)
        except Exception as exc:  # noqa: BLE001
            ok, msg = False, str(exc)
        banner_cat = "ok" if ok else "err"
        banner_msg = i18n_t("notify.daily_ok", loc) if ok else i18n_t("notify.daily_err", loc, err=msg)
        log_detail = "daily_ok" if ok else f"daily_fail: {str(msg).replace(chr(10), ' ')[:120]}"
    else:
        if cred["bot_token"]:
            ok, who = nt.bot_info(cred["bot_token"])
            banner_cat = "ok" if ok else "err"
            banner_msg = (
                i18n_t("notify.saved_bot", loc, bot=who)
                if ok
                else i18n_t("notify.bad_token", loc, err=who)
            )
            log_detail = f"saved bot={'ok' if ok else str(who).replace(chr(10), ' ')[:80]}"
        else:
            banner_msg = i18n_t("notify.saved", loc)
            log_detail = "saved_no_token"

    flash(banner_msg, banner_cat)
    session["notify_banner"] = {"cat": banner_cat, "msg": banner_msg}
    get_logger("WEB").info(
        "Telegram-Meldungen: action=%s enabled=%s %s",
        action,
        n["telegram_enabled"],
        log_detail,
    )
    return redirect(url_for("services_page") + "#notify")


@app.route("/network", methods=["GET", "POST"])
@login_required
def network_page():
    log = get_logger("WEB")

    def _page(
        *,
        wifi_networks: list | None = None,
        wifi_ssid: str = "",
        open_device: str = "",
        flash_scan: bool = False,
    ):
        try:
            ensure_wifi_autoconnect()
        except Exception:
            pass
        cfg = _cfg()
        wifi = wifi_status()
        devices = list_devices()
        device = (open_device or "").strip()
        detail = device_detail(device) if device else None
        # Details für Lightbox an alle Geräte hängen
        details_by_dev = {d["device"]: device_detail(d["device"]) for d in devices}
        return render_template(
            "network.html",
            devices=devices,
            details_by_dev=details_by_dev,
            detail=detail,
            open_device=device,
            pending=pending_info(),
            wifi=wifi,
            wifi_networks=wifi_networks or [],
            wifi_ssid=wifi_ssid,
            wifi_saved=wifi_saved_connections(),
            hostname=get_hostname(),
            fallback_ap=fallback_ap_status(cfg.raw),
            fallback_ap_cfg=fallback_ap_cfg(cfg.raw),
        )

    if not nm_available():
        _flash("flash.nm_inactive", "err")
        cfg = _cfg()
        return render_template(
            "network.html",
            devices=[],
            details_by_dev={},
            detail=None,
            open_device="",
            pending=None,
            wifi={"hw": "missing", "radio": "unknown", "available": False, "devices": []},
            wifi_networks=[],
            wifi_ssid="",
            wifi_saved=[],
            hostname=get_hostname(),
            fallback_ap=fallback_ap_status(cfg.raw),
            fallback_ap_cfg=fallback_ap_cfg(cfg.raw),
        )

    wifi_ssid = (request.args.get("ssid") or "").strip()

    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "confirm":
            ok, msg = confirm_network()
            flash(msg, "ok" if ok else "err")
            log.info("Netz-Bestätigung: %s", msg)
            nxt = (request.form.get("next") or "").strip()
            if nxt in ("dashboard", "/", "status"):
                return redirect(url_for("dashboard"))
            return redirect(url_for("network_page"))
        if action == "apply":
            device = (request.form.get("device") or "").strip()
            method = (request.form.get("method") or "auto").strip()
            ok, msg = net_apply(
                device=device,
                method=method,
                address=request.form.get("address") or "",
                prefix=request.form.get("prefix") or "24",
                gateway=request.form.get("gateway") or "",
                dns=request.form.get("dns") or "",
            )
            flash(msg, "ok" if ok else "err")
            log.info("Netz-Apply %s %s: %s", device, method, msg)
            return redirect(url_for("network_page", device=device))
        if action == "wifi_scan":
            ok, msg, nets = wifi_scan((request.form.get("wifi_device") or "").strip())
            flash(msg, "ok" if ok else "err")
            log.info("WLAN-Scan: %s", msg)
            return _page(wifi_networks=nets, wifi_ssid=wifi_ssid)
        if action == "wifi_connect":
            ssid = (request.form.get("wifi_ssid") or "").strip()
            password = request.form.get("wifi_password") or ""
            hidden = "wifi_hidden" in request.form
            wdev = (request.form.get("wifi_device") or "").strip()
            ok, msg = wifi_connect(ssid, password, device=wdev, hidden=hidden)
            flash(msg, "ok" if ok else "err")
            log.info("WLAN-Connect %s: %s", ssid, "ok" if ok else msg)
            return redirect(url_for("network_page", ssid=ssid))
        if action == "wifi_disconnect":
            ok, msg = wifi_disconnect((request.form.get("wifi_device") or "").strip())
            flash(msg, "ok" if ok else "err")
            log.info("WLAN-Disconnect: %s", msg)
            return redirect(url_for("network_page"))
        if action == "wifi_forget":
            key = (request.form.get("wifi_conn") or "").strip()
            ok, msg = wifi_forget(key)
            flash(msg, "ok" if ok else "err")
            log.info("WLAN-Forget %s: %s", key, msg)
            return redirect(url_for("network_page"))
        if action == "hostname":
            ok, msg = set_hostname(request.form.get("hostname") or "")
            flash(msg, "ok" if ok else "err")
            log.info("Hostname: %s", msg)
            return redirect(url_for("network_page"))
        if action == "fallback_ap":
            cfg = _cfg()
            net = cfg.raw.setdefault("network", {})
            if not isinstance(net, dict):
                cfg.raw["network"] = {}
                net = cfg.raw["network"]
            ap = net.setdefault("fallback_ap", {})
            if not isinstance(ap, dict):
                net["fallback_ap"] = {}
                ap = net["fallback_ap"]
            ap["enabled"] = "fallback_ap_enabled" in request.form
            ssid = (request.form.get("fallback_ap_ssid") or "").strip()
            if ssid:
                ap["ssid"] = ssid[:32]
            new_pw = request.form.get("fallback_ap_password") or ""
            if new_pw.strip():
                if len(new_pw.strip()) < 8:
                    flash("AP-Passwort mindestens 8 Zeichen.", "err")
                    return redirect(url_for("network_page"))
                ap["password"] = new_pw.strip()[:63]
            elif not str(ap.get("password") or "").strip():
                ap["password"] = "hamradio"
            if not str(ap.get("ssid") or "").strip():
                ap["ssid"] = "WebSDR"
            save_config(cfg, CONFIG_PATH)
            ok, msg = sync_fallback_ap_from_config(cfg.raw)
            flash(msg, "ok" if ok else "err")
            log.info("Fallback-AP: enabled=%s ssid=%s %s", ap.get("enabled"), ap.get("ssid"), msg)
            return redirect(url_for("network_page"))

    do_scan = request.args.get("scan") in ("1", "true", "yes")
    nets: list = []
    wifi = wifi_status()
    if do_scan and wifi.get("available"):
        _ok, _msg, nets = wifi_scan(wifi.get("device") or "")
    open_dev = (request.args.get("device") or "").strip()
    return _page(wifi_networks=nets, wifi_ssid=wifi_ssid, open_device=open_dev)


@app.route("/api/network/wifi/scan")
@login_required
def api_wifi_scan():
    ok, msg, rows = wifi_scan((request.args.get("device") or "").strip())
    return Response(
        json.dumps({"ok": ok, "message": msg, "networks": rows}, ensure_ascii=False),
        mimetype="application/json; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@app.route("/time", methods=["GET", "POST"])
@login_required
def time_page():
    log = get_logger("WEB")
    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "timezone":
            zone = (request.form.get("timezone") or "").strip()
            ok, msg = set_timezone(zone)
            if ok and zone:
                try:
                    cfg = load_config(CONFIG_PATH)
                    tblock = cfg.raw.setdefault("time", {})
                    if not isinstance(tblock, dict):
                        cfg.raw["time"] = {}
                        tblock = cfg.raw["time"]
                    tblock["timezone"] = zone
                    save_config(cfg, CONFIG_PATH)
                    from player_branding import write_branding_json
                    from player_sources import get_player_cfg

                    write_branding_json(get_player_cfg(cfg.raw), cfg.raw)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Zeitzone in Config/Branding nicht übernommen: %s", exc)
            flash(msg, "ok" if ok else "err")
            log.info("Zeitzone: %s", msg)
        elif action == "ntp":
            enabled = "ntp_enabled" in request.form
            ok1, msg1 = set_ntp(enabled)
            ok2, msg2 = set_ntp_servers(request.form.get("ntp_servers") or "")
            if ok1 and ok2:
                flash(f"{msg1}; {msg2}", "ok")
            else:
                flash("; ".join(m for m in (msg1, msg2) if m), "err")
            log.info("NTP: enabled=%s %s / %s", enabled, msg1, msg2)
        return redirect(url_for("time_page"))
    return render_template("time.html", status=time_status())


def _wants_ajax() -> bool:
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    accept = request.headers.get("Accept") or ""
    return "application/json" in accept and "text/html" not in accept


@app.route("/explorer/<target>")
@login_required
def storage_explorer(target: str):
    """Dateiexplorer für USB/NAS – nur Login, nur Zielordner."""
    target = (target or "").strip().lower()
    csrf = ensure_csrf(session)
    root, err = explorer_root(_cfg(), target)
    listing = None
    error = err
    if root is not None:
        rel = (request.args.get("path") or "").strip()
        listing, lerr = list_dir(root, rel)
        if lerr:
            error = lerr
            listing = None
    return render_template(
        "explorer.html",
        target=target,
        listing=listing,
        error=error,
        csrf=csrf,
    )


@app.route("/explorer/<target>/download")
@login_required
def storage_explorer_download(target: str):
    target = (target or "").strip().lower()
    root, err = explorer_root(_cfg(), target)
    if root is None:
        abort(404, description=err or "Nicht verfügbar")
    path, derr = download_file(root, request.args.get("path") or "")
    if path is None:
        abort(404, description=derr or "Datei nicht gefunden")
    get_logger("WEB").info("Explorer-Download %s: %s", target, path.name)
    return send_file(
        path,
        as_attachment=True,
        download_name=path.name,
        max_age=0,
    )


@app.route("/explorer/<target>/delete", methods=["POST"])
@login_required
def storage_explorer_delete(target: str):
    target = (target or "").strip().lower()
    if not check_csrf(session, request.form.get("csrf")):
        _flash("flash.csrf_token", "err")
        return redirect(url_for("storage_explorer", target=target))
    root, err = explorer_root(_cfg(), target)
    if root is None:
        flash(err or i18n_t("flash.target_not_ready", getattr(g, "locale", "de")), "err")
        return redirect(url_for("storage_explorer", target=target))
    rel = (request.form.get("path") or "").strip()
    recursive = (request.form.get("recursive") or "") in ("1", "true", "yes")
    ok, msg = delete_path(root, rel, recursive=recursive)
    flash(msg, "ok" if ok else "err")
    get_logger("WEB").info(
        "Explorer-Löschen %s recursive=%s path=%s → %s",
        target,
        recursive,
        rel,
        "ok" if ok else msg,
    )
    # Zurück in den Elternordner
    parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
    return redirect(url_for("storage_explorer", target=target, path=parent))


def _apply_player_form(raw: dict, cfg, note, log) -> dict:
    """Webplayer-Formular speichern, Branding/Embeds anwenden. raw wird aktualisiert zurückgegeben."""
    from player_branding import (
        apply_branding_to_site,
        apply_logo_deletes,
        apply_logo_uploads,
        colors_from_form,
        default_copyright,
        embed_ancestors_from_sites,
        normalize_embed_sites,
        normalize_origin,
        normalize_theme,
        normalize_zoom_min,
    )
    from player_embeds import sync_embed_pages

    pl = raw.setdefault("player", {})
    pl["enabled"] = "player_enabled" in request.form
    pl["public_https_base"] = (
        request.form.get("public_https_base") or ""
    ).strip().rstrip("/")
    pl["default_lang"] = normalize_lang(request.form.get("player_default_lang") or "de")
    pl["title"] = (request.form.get("player_title") or "WebSDR").strip() or "WebSDR"
    copyright_in = (request.form.get("player_copyright") or "").strip()
    pl["copyright"] = copyright_in or default_copyright(raw)
    pl["hide_header"] = "player_hide_header" in request.form
    pl["hide_footer"] = "player_hide_footer" in request.form
    pl["marks_enabled"] = "player_marks_enabled" in request.form
    pl["download_enabled"] = "player_download_enabled" in request.form
    pl["show_transcripts"] = "player_show_transcripts" in request.form
    pl["calendar_open"] = "player_calendar_open" in request.form
    pl["start_zoom_min"] = normalize_zoom_min(request.form.get("player_start_zoom"))
    pl["default_theme"] = normalize_theme(request.form.get("player_default_theme"))
    pl["publish_site"] = "player_publish_site" in request.form
    pl["publish_embeds"] = "player_publish_embeds" in request.form
    pl["embed_allow_all"] = "player_embed_allow_all" in request.form
    pl["embed_allow_all_download"] = "player_embed_allow_all_download" in request.form
    sites_in: list[dict] = []
    raw_sites = (request.form.get("player_embed_sites_json") or "").strip()
    if raw_sites:
        try:
            parsed = json.loads(raw_sites)
            if isinstance(parsed, list):
                sites_in = parsed
        except Exception:  # noqa: BLE001
            sites_in = []
    pl["embed_sites"] = normalize_embed_sites(sites_in)
    pl["embed_ancestors"] = embed_ancestors_from_sites(
        allow_all=bool(pl["embed_allow_all"]),
        sites=list(pl["embed_sites"]),
    )
    pl["bg_transparent"] = "player_bg_transparent" in request.form
    pl["day_restore_enabled"] = "player_day_restore" in request.form
    if pl["day_restore_enabled"]:
        try:
            from day_restore import ensure_restore_token

            ensure_restore_token(raw)
            pl["day_restore_token"] = raw["player"].get("day_restore_token") or pl.get(
                "day_restore_token"
            )
        except Exception:
            pass
    else:
        # Token behalten, Feature aus
        pl["day_restore_token"] = str(
            (raw.get("player") or {}).get("day_restore_token") or pl.get("day_restore_token") or ""
        )
    # Öffentliches Live (Push per HTTPS an live-ingest.php; kein Pi-Port)
    prev_pl = raw.get("player") or {}
    live_prev = (
        bool(prev_pl.get("live_public_enabled")),
        tuple(prev_pl.get("live_public_relays") or []),
    )
    access_prev = (
        int(prev_pl.get("access_login_max_attempts") or 5),
        int(prev_pl.get("access_login_window_s") or 900),
        str(prev_pl.get("access_auth_rev") or ""),
        str(prev_pl.get("access_password_hash") or ""),
        bool(prev_pl.get("access_password_enabled")),
        json.dumps(prev_pl.get("users") or [], sort_keys=True, ensure_ascii=False),
    )
    pl["live_public_enabled"] = "player_live_enabled" in request.form
    pl["live_public_relays"] = _order_ids_like_relays(
        raw,
        [
            x
            for x in request.form.getlist("player_live_relay")
            if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", x or "")
        ],
    )
    pl["live_spectrum_enabled"] = "player_live_spectrum" in request.form
    try:
        pl["live_av_delay_s"] = min(30, max(0, int(request.form.get("player_live_av_delay") or 4)))
    except (TypeError, ValueError):
        pl["live_av_delay_s"] = int(prev_pl.get("live_av_delay_s", DEFAULT_PLAYER.get("live_av_delay_s", 4)))
    # Embed-Kanäle: Ausgabe und Eingabe getrennt (nur Teilmenge der Live-Kanäle)
    from live_publish import expand_live_relay_ids

    pub_ordered = expand_live_relay_ids(pl, cfg)
    pub_set = set(pub_ordered)
    allow_embed = pub_set
    emb_picked = [
        x
        for x in request.form.getlist("player_live_embed_relay")
        if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", x or "") and x in allow_embed
    ]
    pl["live_embed_relays"] = _order_ids_like_relays(raw, emb_picked)
    sec = re.sub(r"[^A-Fa-f0-9]", "", str(prev_pl.get("live_secret") or pl.get("live_secret") or ""))
    if "player_live_newsecret" in request.form or (pl["live_public_enabled"] and not sec):
        from live_publish import new_secret

        sec = new_secret()
        if "player_live_newsecret" in request.form:
            note("Live: neues Geheimnis erzeugt – wird mit dem nächsten Site-Sync hochgeladen.", "warn")
    pl["live_secret"] = sec
    for key, form_key, cast in (
        ("live_bitrate_kbps", "player_live_kbps", int),
        ("live_segment_s", "player_live_segment", float),
        ("live_max_streams", "player_live_max", int),
    ):
        try:
            pl[key] = cast(request.form.get(form_key))
        except (TypeError, ValueError):
            pl[key] = prev_pl.get(key, DEFAULT_PLAYER.get(key))
    live_changed = live_prev != (pl["live_public_enabled"], tuple(pl["live_public_relays"])) or (
        "player_live_newsecret" in request.form
    ) or tuple(prev_pl.get("live_embed_relays") or []) != tuple(pl.get("live_embed_relays") or []) or (
        bool(prev_pl.get("live_spectrum_enabled", False)) != bool(pl.get("live_spectrum_enabled"))
    ) or int(prev_pl.get("live_av_delay_s", 4) or 4) != int(pl.get("live_av_delay_s", 4) or 4)
    # Online-Player-Benutzerverwaltung (Users + Legacy-Migration)
    from player_access import (
        USERNAME_RE,
        access_password_set,
        hash_player_password,
        migrate_legacy_password_user,
        new_auth_rev,
        new_user_id,
        normalize_users,
    )

    prev_users = normalize_users((raw.get("player") or {}).get("users") or pl.get("users") or [])
    prev_by_id = {str(u.get("id")): u for u in prev_users}
    prev_hash = str(
        (raw.get("player") or {}).get("access_password_hash") or pl.get("access_password_hash") or ""
    )
    prev_rev = str(
        (raw.get("player") or {}).get("access_auth_rev") or pl.get("access_auth_rev") or ""
    )
    pl["access_auth_rev"] = prev_rev
    pl["access_password_hash"] = prev_hash
    try:
        pl["access_login_max_attempts"] = max(
            1, min(50, int(request.form.get("player_access_login_max") or 5))
        )
    except (TypeError, ValueError):
        pl["access_login_max_attempts"] = int(
            (raw.get("player") or {}).get("access_login_max_attempts") or 5
        )
    try:
        pl["access_login_window_s"] = max(
            60, min(86400, int(request.form.get("player_access_login_window") or 900))
        )
    except (TypeError, ValueError):
        pl["access_login_window_s"] = int(
            (raw.get("player") or {}).get("access_login_window_s") or 900
        )

    all_relay_ids = [str(x["id"]) for x in _player_user_relay_options(cfg)]
    valid_relay_ids = set(all_relay_ids)
    # Legacy → admin, falls noch kein User
    migrate_legacy_password_user(pl, all_relay_ids)
    if not prev_users and pl.get("users"):
        prev_users = normalize_users(pl.get("users"))
        prev_by_id = {str(u.get("id")): u for u in prev_users}

    want_protect = "player_access_enabled" in request.form
    users_raw: list = []
    try:
        users_raw = json.loads(request.form.get("player_users_json") or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        users_raw = []
        note("Benutzerliste ungültig – bisherige Benutzer behalten.", "err")
        users_raw = [{"_keep": True}]

    new_users: list[dict] = []
    users_ok = True
    if users_raw and isinstance(users_raw, list) and not (
        len(users_raw) == 1 and users_raw[0].get("_keep")
    ):
        seen_names: set[str] = set()
        for row in users_raw:
            if not isinstance(row, dict):
                continue
            username = str(row.get("username") or "").strip()
            if not USERNAME_RE.fullmatch(username):
                note(f"Benutzername ungültig: {username or '∅'}", "err")
                users_ok = False
                continue
            key = username.lower()
            if key in seen_names:
                note(f"Doppelter Benutzername: {username}", "err")
                users_ok = False
                continue
            seen_names.add(key)
            uid = str(row.get("id") or "").strip()
            prev_u = prev_by_id.get(uid) if uid else None
            if prev_u is None:
                # Username-Match für Legacy-Migration
                for pu in prev_users:
                    if str(pu.get("username") or "").lower() == key:
                        prev_u = pu
                        uid = str(pu.get("id") or "")
                        break
            pw = str(row.get("password") or "")
            pw2 = str(row.get("password2") or "")
            hash_val = str((prev_u or {}).get("password_hash") or "")
            urev = str((prev_u or {}).get("auth_rev") or "") or new_auth_rev()
            if pw or pw2:
                if pw != pw2:
                    note(f"Kennwort für {username}: Eingaben stimmen nicht.", "err")
                    users_ok = False
                    continue
                if len(pw) < 4:
                    note(f"Kennwort für {username}: mindestens 4 Zeichen.", "err")
                    users_ok = False
                    continue
                hash_val = hash_player_password(pw)
                urev = new_auth_rev()
            if not hash_val:
                note(f"Benutzer {username}: Kennwort fehlt.", "err")
                users_ok = False
                continue
            if bool(row.get("all_relays")):
                relays = list(all_relay_ids)
            else:
                relays = [
                    str(x)
                    for x in (row.get("relay_ids") or [])
                    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(x) or "")
                    and str(x) in valid_relay_ids
                ]
            if prev_u and list(prev_u.get("relay_ids") or []) != relays and not (pw or pw2):
                urev = new_auth_rev()
            new_users.append(
                {
                    "id": uid or new_user_id(),
                    "username": username,
                    "password_hash": hash_val,
                    "enabled": bool(row.get("enabled", True)),
                    "relay_ids": relays,
                    "auth_rev": urev,
                }
            )
        if users_ok:
            pl["users"] = normalize_users(new_users)
        else:
            pl["users"] = prev_users
    elif not (users_raw and users_raw[0].get("_keep")):
        pl["users"] = []
    else:
        pl["users"] = prev_users

    if want_protect and not access_password_set(pl):
        note(
            "Kennwortschutz an, aber kein Benutzer mit Kennwort – bitte unter Benutzerverwaltung anlegen.",
            "err",
        )
        pl["access_password_enabled"] = False
    else:
        pl["access_password_enabled"] = bool(want_protect and access_password_set(pl))

    users_sig = json.dumps(pl.get("users") or [], sort_keys=True, ensure_ascii=False)
    prev_users_sig = json.dumps(prev_users, sort_keys=True, ensure_ascii=False)
    users_or_protect_changed = users_sig != prev_users_sig or bool(
        prev_pl.get("access_password_enabled")
    ) != bool(pl.get("access_password_enabled"))
    if users_or_protect_changed:
        pl["access_auth_rev"] = new_auth_rev()
        if pl.get("access_password_enabled"):
            note(
                "Benutzerverwaltung gespeichert – Anmeldungen ggf. neu; Upload zum Webspace startet sofort.",
                "ok",
            )
    if "player_colors_reset" in request.form:
        pl["colors"] = {"dark": {}, "light": {}}
    else:
        pl["colors"] = colors_from_form(request.form)
    try:
        pl["logo_v"] = int((raw.get("player") or {}).get("logo_v") or pl.get("logo_v") or 0)
    except (TypeError, ValueError):
        pl["logo_v"] = 0
    pl, logo_notes = apply_logo_deletes(
        pl,
        delete_dark="logo_dark_delete" in request.form,
        delete_light="logo_light_delete" in request.form,
    )
    pl, upload_notes = apply_logo_uploads(
        pl,
        logo_dark=None if "logo_dark_delete" in request.form else request.files.get("logo_dark"),
        logo_light=None if "logo_light_delete" in request.form else request.files.get("logo_light"),
    )
    logo_notes.extend(upload_notes)
    raw["player"] = get_player_cfg(raw)
    if logo_notes:
        raw["player"]["logo_v"] = int(pl.get("logo_v") or raw["player"].get("logo_v") or 0)
    cfg.raw = raw
    save_config(cfg, CONFIG_PATH)
    try:
        apply_branding_to_site(raw["player"], raw)
    except Exception as exc:  # noqa: BLE001
        note(f"Branding site/: {exc}", "warn")
    try:
        from live_publish import write_live_site_files
        from player_access import access_protection_active

        write_live_site_files(raw["player"], protected=access_protection_active(raw["player"]))
        if raw["player"].get("live_public_enabled"):
            if not str(raw["player"].get("public_https_base") or "").startswith("https://"):
                note("Live: HTTPS-Basis-URL des Webspace fehlt (https://…).", "err")
            elif not raw["player"].get("live_public_relays"):
                note("Live: bitte mindestens einen Kanal zum öffentlichen Hören wählen.", "warn")
            elif live_changed:
                note(
                    "Live-Kanäle gespeichert – Dateien werden sofort per FTP hochgeladen, Status-Push läuft.",
                    "ok",
                )
    except Exception as exc:  # noqa: BLE001
        note(f"Live-Dateien: {exc}", "warn")
    try:
        from day_restore import (
            ensure_restore_token,
            write_restore_meta_local,
            write_restore_php,
        )
        from player_branding import site_dir
        from player_sources import local_index_dir

        if raw["player"].get("day_restore_enabled"):
            ensure_restore_token(raw)
            raw["player"] = get_player_cfg(raw)
            save_config(cfg, CONFIG_PATH)
        tok = str(raw["player"].get("day_restore_token") or "")
        write_restore_php(
            site_dir(),
            tok,
            enabled=bool(raw["player"].get("day_restore_enabled")),
            origin=str(raw["player"].get("public_https_base") or ""),
        )
        if raw["player"].get("day_restore_enabled"):
            remote_days = int((raw.get("retention") or {}).get("remote_days") or 60)
            arch = write_restore_meta_local(local_index_dir(cfg), raw, remote_days)
            n_arch = sum(len(v) for v in (arch.get("days") or {}).values())
            try:
                from ftp_upload import queue_restore_meta_resync

                queue_restore_meta_resync(force_cleanup=True)
            except Exception as exc:  # noqa: BLE001
                note(f"Restore-Meta Queue: {exc}", "warn")
            note(
                "Tages-Wiederherstellung an – PHP auf dem Webspace erforderlich; "
                f"Archiv-Tage ({n_arch}) werden mit dem nächsten Upload online gestellt.",
                "warn",
            )
    except Exception as exc:  # noqa: BLE001
        note(f"Restore-PHP: {exc}", "warn")
    try:
        sync_embed_pages(raw, cfg, player=raw["player"])
        sync_live_embed(raw, player=raw["player"])
    except Exception as exc:  # noqa: BLE001
        note(f"Embeds: {exc}", "warn")
    try:
        from json_index import build_index

        build_index(cfg)
    except Exception as exc:  # noqa: BLE001
        note(f"Index/station.json: {exc}", "warn")
    logos_changed = any(("aktualisiert" in n) or ("gelöscht" in n) for n in logo_notes)
    # Kennwortschutz / Auth-Dateien: voller Site-Sync, damit FTP login.php/media.php/auth bekommt
    pl_now = raw.get("player") or {}
    access_now = (
        int(pl_now.get("access_login_max_attempts") or 5),
        int(pl_now.get("access_login_window_s") or 900),
        str(pl_now.get("access_auth_rev") or ""),
        str(pl_now.get("access_password_hash") or ""),
        bool(pl_now.get("access_password_enabled")),
        json.dumps(pl_now.get("users") or [], sort_keys=True, ensure_ascii=False),
    )
    auth_touch = bool(
        live_changed
        or "player_access_enabled" in request.form
        or (request.form.get("player_users_json") or "").strip()
        or pl_now.get("access_password_enabled")
        or access_prev != access_now
    )
    # Live/Auth/Branding → sofort FTP (nicht erst im Upload-Zyklus warten)
    users_upload_now = bool(users_or_protect_changed or access_prev != access_now)
    site_upload_now = bool(logos_changed or auth_touch or users_upload_now)
    try:
        from ftp_upload import queue_site_resync

        if live_changed:
            sync_reason = "Live-Kanäle/Webplayer"
        elif users_upload_now:
            sync_reason = "Player-Benutzer/Auth"
        else:
            sync_reason = "Webplayer-Branding/Embeds/Auth"
        queue_site_resync(
            full=bool(logos_changed or auth_touch),
            reason=sync_reason,
            immediate=site_upload_now,
        )
    except Exception:
        pass
    if live_changed:
        try:
            from live_publish import nudge_publisher

            nudge_publisher(files=True)
        except Exception:
            pass
    for n in logo_notes:
        note(n, "ok" if ("aktualisiert" in n or "gelöscht" in n) else "warn")
    if raw["player"].get("publish_embeds") and not raw["player"].get("public_https_base"):
        note(
            "HTTPS-Basis-URL fehlt – Embed-Code braucht die öffentliche Adresse.",
            "warn",
        )
    sync_msg = (
        " – Site-Upload läuft"
        if site_upload_now
        else " – Site-Sync für FTP vorgemerkt"
    )
    note(
        "Webplayer "
        + ("aktiviert" if raw["player"]["enabled"] else "deaktiviert")
        + f" · „{raw['player']['title']}“"
        + f" · {raw['player']['default_lang'].upper()}"
        + sync_msg
        + f" – {url_for('player.index')}",
        "ok",
    )
    log.info(
        "Player: enabled=%s title=%s theme=%s embeds=%s site=%s",
        raw["player"]["enabled"],
        raw["player"]["title"],
        raw["player"]["default_theme"],
        raw["player"]["publish_embeds"],
        raw["player"]["publish_site"],
    )
    return raw


@app.route("/webplayer", methods=["GET", "POST"])
@login_required
def webplayer_settings():
    """Webplayer-Einstellungen (Branding, Embeds, Farben)."""
    log = get_logger("WEB")
    ajax = request.method == "POST" and _wants_ajax()
    messages: list[dict[str, str]] = []

    def note(msg: str, cat: str = "ok") -> None:
        messages.append({"cat": cat, "text": str(msg)})
        if not ajax:
            flash(msg, cat)

    if request.method == "POST":
        cfg = _cfg()
        raw = deepcopy(cfg.raw)
        _apply_player_form(raw, cfg, note, log)
        if ajax:
            player_now = get_player_cfg(_cfg().raw)
            cfg_now = _cfg()
            base = str(player_now.get("public_https_base") or "").rstrip("/")
            live_on = live_embed_enabled(player_now)
            from live_publish import live_embed_channel_options, resolve_live_embed_relays

            emb_opts = live_embed_channel_options(player_now, cfg_now)
            emb_sel = set(resolve_live_embed_relays(player_now, cfg_now))
            return jsonify(
                {
                    "ok": not any(m["cat"] == "err" for m in messages),
                    "messages": messages,
                    "player": player_now,
                    "player_url": url_for("player.index"),
                    "player_colors": _player_colors_ui(player_now),
                    "embed_relays": _embed_relay_rows(cfg_now, player_now),
                    "player_user_relays": _player_user_relay_options(cfg_now),
                    "live_embed_ok": live_on and bool(base),
                    "live_embed_snippet": live_iframe_snippet(base) if live_on else "",
                    "live_embed_preview": f"{base}/live.html" if live_on and base else "",
                    "live_embed_channels": [
                        {**o, "checked": o["id"] in emb_sel} for o in emb_opts
                    ],
                }
            )
        return redirect(url_for("webplayer_settings"))

    cfg = _cfg()
    player_now = get_player_cfg(cfg.raw)
    base = str(player_now.get("public_https_base") or "").rstrip("/")
    live_on = live_embed_enabled(player_now)
    from live_publish import live_embed_channel_options, resolve_live_embed_relays

    emb_opts = live_embed_channel_options(player_now, cfg)
    emb_sel = set(resolve_live_embed_relays(player_now, cfg))
    return render_template(
        "player_settings.html",
        player=player_now,
        player_colors=_player_colors_ui(player_now),
        embed_relays=_embed_relay_rows(cfg, player_now),
        player_user_relays=_player_user_relay_options(cfg),
        live_embed_ok=live_on and bool(base),
        live_embed_snippet=live_iframe_snippet(base) if live_on else "",
        live_embed_preview=f"{base}/live.html" if live_on and base else "",
        live_embed_channels=[{**o, "checked": o["id"] in emb_sel} for o in emb_opts],
    )


def _panel_http(method: str, path: str, body: Optional[dict] = None, timeout: float = 3.0) -> dict:
    """Steuer-API des local_panel (127.0.0.1:8091)."""
    import urllib.error
    import urllib.request

    url = f"http://127.0.0.1:8091{path}"
    data = None
    headers = {"Accept": "application/json"}
    if method.upper() == "POST":
        data = json.dumps(body or {}).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as e:
        reason = getattr(e, "reason", e)
        refused = isinstance(reason, ConnectionRefusedError) or "Connection refused" in str(e)
        if refused:
            # Dienst läuft nicht (gestoppt/startet neu): keine rohe urlopen-Meldung ausgeben
            return {
                "ok": False,
                "unreachable": True,
                "error": i18n_t("display.panel_down", getattr(g, "locale", "de")),
            }
        return {"ok": False, "error": str(e)}


def _panel_call(method: str, path: str, body: Optional[dict] = None) -> dict:
    """Wie _panel_http, startet den Display-Dienst bei Bedarf und versucht es erneut."""
    res = _panel_http(method, path, body)
    if not res.get("unreachable"):
        return res
    raw = _cfg().raw
    if not panel_wanted(raw):
        return res
    _sync_display_service(True)
    for _ in range(12):  # bis ~6 s auf den Start warten
        time.sleep(0.5)
        r2 = _panel_http(method, path, body)
        if not r2.get("unreachable"):
            return r2
    return res


def _sync_display_service(wanted: bool) -> tuple[bool, str]:
    if wanted:
        service_control("display", "enable")
        return service_control("display", "restart")
    ok, msg = service_control("display", "stop")
    service_control("display", "disable")
    # Alte EXEC-/Fail-Meldungen von der Dienste-Seite nehmen
    try:
        from services_ctl import unit_name as _unit_name
        from services_ctl import _run as _svc_run

        u = _unit_name("display")
        if u:
            _svc_run(["systemctl", "reset-failed", u], sudo=True, timeout=30)
    except Exception:
        pass
    return ok, msg


def _wait_panel_ready(timeout: float = 8.0) -> bool:
    """Wartet nach Dienststart auf Port 8091; Startzeit des LCD ist kein Fehler."""
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        status = _panel_http("GET", "/status", timeout=0.8)
        if status.get("ok"):
            return True
        time.sleep(0.25)
    return False


def _patch_local_audio_state(*, volume: Optional[int] = None, muted: Optional[bool] = None) -> None:
    """Laufzeit-State an Formularwerte anpassen (überlebt Display-Neustart)."""
    path = RUNTIME_HOME / "local_audio_state.json"
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    relays = data.get("monitored_relays")
    payload = {
        "monitored_relays": [str(x) for x in relays] if isinstance(relays, list) else [],
        "muted": bool(data.get("muted")) if muted is None else bool(muted),
        "volume": max(0, min(100, int(data.get("volume", 50) if volume is None else volume))),
    }
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _apply_display_form(raw: dict, form) -> None:
    la = get_local_audio_cfg(raw)
    td = get_touchdisplay_cfg(raw)
    la["enabled"] = form.get("la_enabled") in ("1", "on", "true", "yes")
    la["device"] = str(form.get("la_device") or "").strip()
    try:
        la["volume"] = max(0, min(100, int(form.get("la_volume", la["volume"]))))
    except (TypeError, ValueError):
        pass
    la["autostart_playback"] = form.get("la_autostart") in ("1", "on", "true", "yes")
    la["default_relay"] = str(form.get("la_default_relay") or "").strip()
    try:
        la["latency_ms"] = int(form.get("la_latency", la["latency_ms"]))
    except (TypeError, ValueError):
        pass
    td["enabled"] = form.get("td_enabled") in ("1", "on", "true", "yes")
    td["controller"] = str(form.get("td_controller") or "st7796").strip() or "st7796"
    td["touch_controller"] = str(form.get("td_touch_controller") or "ft6336u").strip() or "ft6336u"
    for key, form_key in (
        ("width", "td_width"),
        ("height", "td_height"),
        ("spi_speed_hz", "td_spi_speed"),
        ("rotation", "td_rotation"),
        ("brightness", "td_brightness"),
        ("auto_off_seconds", "td_auto_off_s"),
    ):
        try:
            td[key] = int(form.get(form_key, td[key]))
        except (TypeError, ValueError):
            pass
    td["led_active_low"] = form.get("td_led_active_low") in ("1", "on", "true", "yes")
    td["invert"] = form.get("td_invert") in ("1", "on", "true", "yes")
    td["auto_off_enabled"] = form.get("td_auto_off") in ("1", "on", "true", "yes")
    td["wake_on_touch"] = form.get("td_wake") in ("1", "on", "true", "yes")
    theme = str(form.get("td_theme") or "dark").strip().lower()
    td["theme"] = theme
    td["callsign"] = str(form.get("td_callsign") or "").strip()[:20]
    td["start_view"] = "relays"
    # Normalisieren über Defaults
    raw["local_audio"] = get_local_audio_cfg({"local_audio": la})
    raw["touchdisplay"] = get_touchdisplay_cfg({"touchdisplay": td})
    # Formular-Lautstärke in den Laufzeit-State, sonst gewinnt beim Restart der alte Wert
    _patch_local_audio_state(volume=int(raw["local_audio"]["volume"]))


def _display_page_context(cfg) -> dict:
    raw = cfg.raw
    la = get_local_audio_cfg(raw)
    td = get_touchdisplay_cfg(raw)
    devices = [d.as_dict() for d in list_output_devices()]
    resolved = resolve_device(str(la.get("device") or ""))
    panel = _panel_http("GET", "/status")
    hw = panel.get("hardware") if isinstance(panel.get("hardware"), dict) else {
        "spi": Path("/dev/spidev0.0").exists() or Path("/dev/spidev0.1").exists(),
        "i2c": Path("/dev/i2c-1").exists(),
        "i2c_addr_0x38": False,
    }
    audio_rt = ((panel.get("local_audio") or {}).get("runtime") if isinstance(panel.get("local_audio"), dict) else {}) or {}
    disp_rt = ((panel.get("touchdisplay") or {}).get("runtime") if isinstance(panel.get("touchdisplay"), dict) else {}) or {}
    statuses = {s.get("key"): s for s in all_statuses() if isinstance(s, dict)}
    svc = statuses.get("display") or {}
    active_state = str(svc.get("active") or "").lower()
    active = active_state in ("active", "activating")
    label = "aktiv" if active else "inaktiv"
    loc = getattr(g, "locale", "de")
    if disp_rt.get("ok") and disp_rt.get("standby"):
        disp_label = i18n_t("display.state_standby", loc)
    elif disp_rt.get("ok"):
        disp_label = i18n_t("display.state_active", loc)
    else:
        disp_label = i18n_t("display.state_off", loc)
    audio_label = "—"
    if resolved:
        audio_label = resolved.name
    elif la.get("device"):
        audio_label = str(la.get("device"))
    elif devices:
        audio_label = devices[0]["name"]
    err = ""
    # Beim Start benötigt LCD + Touch typischerweise 2–4 s. "Connection refused"
    # ist in diesem Übergang kein Displayfehler und soll nicht rot angezeigt werden.
    if not panel.get("unreachable") and isinstance(panel.get("error"), str):
        err = panel["error"]
    err = err or str(audio_rt.get("error") or "") or str(disp_rt.get("error") or "")
    relays = [{"id": r.id, "name": r.name} for r in cfg.relays]
    # Aktuelle Laufzeit-Lautstärke/Mute bevorzugen (Display-Regler)
    try:
        if "volume" in audio_rt:
            la = dict(la)
            la["volume"] = max(0, min(100, int(audio_rt.get("volume", la["volume"]))))
    except (TypeError, ValueError):
        pass
    return {
        "local_audio": la,
        "touchdisplay": td,
        "audio_devices": devices,
        "device_missing": bool(la.get("device")) and resolved is None,
        "hw": hw,
        "audio_runtime": audio_rt,
        "audio_muted": bool(audio_rt.get("muted")),
        "disp_runtime": disp_rt,
        "disp_state_label": disp_label,
        "audio_device_label": audio_label,
        "panel_error": err or None,
        "panel_svc": {"active": active, "label": label},
        "relays": relays,
    }


@app.route("/display", methods=["GET", "POST"])
@login_required
def display_settings():
    log = get_logger("WEB")
    if request.method == "POST":
        if not check_csrf(session, request.form.get("csrf")):
            _flash("flash.csrf", "err")
            return redirect(url_for("display_settings"))
        cfg = _cfg()
        raw = deepcopy(cfg.raw)
        _apply_display_form(raw, request.form)
        cfg.raw = raw
        save_config(cfg, CONFIG_PATH)
        # Laufenden Panel auf Formular-Lautstärke bringen, bevor restart den State schreibt
        try:
            _panel_http(
                "POST",
                "/control",
                {"action": "volume", "volume": int(raw["local_audio"]["volume"])},
                timeout=1.0,
            )
        except Exception:
            pass
        wanted = panel_wanted(raw)
        ok, msg = _sync_display_service(wanted)
        if wanted:
            # Restart lädt die neue Config bereits. Auf die API warten, damit der
            # anschließende Redirect nicht kurzzeitig "Dienst nicht erreichbar" zeigt.
            ready = _wait_panel_ready()
            flash(i18n_t("display.saved", getattr(g, "locale", "de")), "ok")
            if ok and ready:
                flash(i18n_t("display.svc_started", getattr(g, "locale", "de")), "ok")
            elif ok:
                # systemd läuft/startet noch; kein Konfigurationsfehler
                flash(i18n_t("display.svc_starting", getattr(g, "locale", "de")), "ok")
            else:
                flash(msg, "warn")
        else:
            flash(i18n_t("display.saved", getattr(g, "locale", "de")), "ok")
            flash(i18n_t("display.svc_stopped", getattr(g, "locale", "de")), "ok")
        log.info("Display/Audio gespeichert (wanted=%s)", wanted)
        return redirect(url_for("display_settings"))

    cfg = _cfg()
    ctx = _display_page_context(cfg)
    return render_template("display_settings.html", **ctx)


@app.route("/api/display/status")
@login_required
def api_display_status():
    """Live-Status für die Display-Seite (Badges ohne Reload)."""
    cfg = _cfg()
    ctx = _display_page_context(cfg)
    return jsonify(
        {
            "ok": True,
            "panel_svc": ctx["panel_svc"],
            "hw": ctx["hw"],
            "disp_runtime": ctx["disp_runtime"],
            "disp_state_label": ctx["disp_state_label"],
            "audio_device_label": ctx["audio_device_label"],
            "audio_runtime": ctx["audio_runtime"],
            "panel_error": ctx["panel_error"],
        }
    )


@app.route("/api/display/test-tone", methods=["POST"])
@login_required
def api_display_test_tone():
    body = request.get_json(silent=True) or {}
    token = body.get("csrf") or request.headers.get("X-CSRF-Token") or request.form.get("csrf")
    if not check_csrf(session, token):
        return jsonify({"ok": False, "error": "csrf"}), 403
    # Dienst ggf. nur für Testton anstoßen wenn Audio enabled
    cfg = _cfg()
    la = get_local_audio_cfg(cfg.raw)
    if not la.get("enabled") and not get_touchdisplay_cfg(cfg.raw).get("enabled"):
        # Temporär: Testton braucht laufenden Panel-Prozess mit Gerät
        return jsonify({"ok": False, "error": "Audio/Display nicht aktiviert"}), 400
    return jsonify(_panel_call("POST", "/test-tone", {"seconds": float(body.get("seconds", 1.5))}))


@app.route("/api/display/audio-control", methods=["POST"])
@login_required
def api_display_audio_control():
    body = request.get_json(silent=True) or {}
    token = body.get("csrf") or request.headers.get("X-CSRF-Token") or request.form.get("csrf")
    if not check_csrf(session, token):
        return jsonify({"ok": False, "error": "csrf"}), 403
    return jsonify(_panel_call("POST", "/control", body))


def _storage_sd_view(cfg) -> dict[str, Any]:
    """Status der Aufnahme-Speicherwache (Ramdisk-Schwellen wenn tmpfs)."""
    base_cfg = get_sd_guard_cfg(cfg.raw)
    path = cfg.recordings_dir if cfg.recordings_dir.exists() else Path.home()
    free_gb, total_gb = free_space_gb(path)
    eff_cfg = thresholds_for_path(path, base_cfg)
    live = read_sd_status() or {}
    status = evaluate(free_gb, eff_cfg, was_stopped=live.get("state") == "storage_stop")
    ramdisk = _is_tmpfs(path)
    return {
        "cfg": base_cfg,
        "effective": eff_cfg,
        "free_gb": free_gb,
        "total_gb": total_gb,
        "ramdisk": ramdisk,
        "path": str(path),
        "status": status,
    }


def _ftp_cleanup_context(cfg: AppConfig) -> dict[str, Any]:
    from recording_cleanup import (
        get_cleanup_progress,
        list_cleanup_channels,
        storage_block_reason,
    )

    loc = getattr(g, "locale", "de")
    return {
        "cleanup_progress": get_cleanup_progress(),
        "cleanup_channels": list_cleanup_channels(cfg),
        "cleanup_block": storage_block_reason(cfg, loc),
    }


@app.route("/storage/cleanup-status")
@login_required
def storage_cleanup_status():
    """AJAX: Fortschritt manuelles Kanal-Aufräumen."""
    from recording_cleanup import get_cleanup_progress

    return jsonify({"ok": True, "progress": get_cleanup_progress()})


@app.route("/storage/cleanup-preview")
@login_required
def storage_cleanup_preview():
    """AJAX: Vorschau Aufnahmen/Tage vor dem Löschen."""
    from recording_cleanup import allowed_channel_ids, preview_cleanup

    cid = (request.args.get("channel") or "").strip()
    before = (request.args.get("before") or "").strip()
    if cid not in allowed_channel_ids(_cfg()):
        return jsonify({"ok": False, "recordings": 0, "days": 0}), 400
    return jsonify(preview_cleanup(cid, before))


@app.route("/storage", methods=["GET", "POST"])
@app.route("/ftp", methods=["GET", "POST"])
@login_required
def ftp_settings():
    """Speicherziele: FTP, USB, NAS."""
    log = get_logger("WEB")
    test_result = None
    test_ok = False
    ajax = request.method == "POST" and _wants_ajax()
    messages: list[dict[str, str]] = []

    def note(msg: str, cat: str = "ok") -> None:
        messages.append({"cat": cat, "text": str(msg)})
        if not ajax:
            flash(msg, cat)

    def page_payload() -> dict:
        cfg_now = _cfg()
        storage_now = get_storage(cfg_now.raw)
        ret_now = cfg_now.raw.get("retention") or {}
        sd_now = _storage_sd_view(cfg_now)
        # Nach Format/Mount immer frische lsblk-Daten (neue UUID in der Dropdown-Liste)
        usb_st = status_for_config(storage_now["usb"], fresh=True)
        player_now = get_player_cfg(cfg_now.raw)
        return {
            "messages": messages,
            "test_ok": test_ok,
            "test_result": test_result,
            "ftp": public_view(),
            "nas": public_nas_view(),
            "storage": storage_now,
            "live_only": not any_target_enabled(storage_now),
            "usb_status": usb_st,
            "retention": {
                "remote_days": int(ret_now.get("remote_days", 60)),
                "remote_max_files": int(ret_now.get("remote_max_files", 50000)),
            },
            "sd": {
                "cfg": sd_now["cfg"],
                "effective": sd_now["effective"],
                "free_gb": sd_now["free_gb"],
                "total_gb": sd_now["total_gb"],
                "ramdisk": sd_now["ramdisk"],
                "path": sd_now["path"],
                "status": {
                    "state": sd_now["status"].state,
                    "message": sd_now["status"].message,
                },
            },
            "player": player_now,
            "player_url": url_for("player.index"),
            **_ftp_cleanup_context(cfg_now),
        }

    def finish(*, redirect_now: bool = False):
        if ajax:
            payload = page_payload()
            payload["ok"] = not any(m["cat"] == "err" for m in messages)
            return jsonify(payload)
        if redirect_now:
            return redirect(url_for("ftp_settings"))
        return None

    if request.method == "POST":
        section = request.form.get("section") or "ftp"
        action = request.form.get("action") or "save"
        cfg = _cfg()
        raw = deepcopy(cfg.raw)

        if section == "cleanup":
            from recording_cleanup import get_cleanup_progress, start_cleanup

            loc = getattr(g, "locale", "de")
            mode = (request.form.get("mode") or "").strip()
            before = (request.form.get("before") or "").strip() if mode == "before" else ""
            if mode not in ("channel", "before"):
                msg = i18n_t("storage.cleanup_bad_mode", loc)
                if _wants_ajax():
                    return jsonify({"ok": False, "message": msg, "progress": get_cleanup_progress()})
                flash(msg, "err")
                return redirect(url_for("ftp_settings") + "#cleanup-card")
            ok, msg = start_cleanup(
                cfg,
                channel=request.form.get("channel") or "",
                before=before,
                confirm=request.form.get("confirm_channel") or "",
                locale=loc,
            )
            log.info("Aufräumen: %s", msg)
            if _wants_ajax():
                return jsonify({"ok": ok, "message": msg, "progress": get_cleanup_progress()})
            flash(msg, "ok" if ok else "err")
            return redirect(url_for("ftp_settings") + "#cleanup-card")

        if section == "sd_guard" or action == "save_sd":
            sd = raw.setdefault("sd_guard", {})
            sd["warn_gb"] = float(request.form.get("warn_gb") or 2)
            sd["stop_gb"] = float(request.form.get("stop_gb") or 1)
            sd["resume_gb"] = float(request.form.get("resume_gb") or 3)
            sd["check_interval_s"] = float(request.form.get("check_interval_s") or 30)
            raw["sd_guard"] = get_sd_guard_cfg(raw)
            cfg.raw = raw
            save_config(cfg, CONFIG_PATH)
            note(
                "SD-Kartenschutz gespeichert (wirkt im Empfangsdienst nach wenigen Prüfintervallen / Neustart).",
                "ok",
            )
            log.info(
                "SD-Wache: warn=%.1f stop=%.1f resume=%.1f interval=%.0fs",
                raw["sd_guard"]["warn_gb"],
                raw["sd_guard"]["stop_gb"],
                raw["sd_guard"]["resume_gb"],
                raw["sd_guard"]["check_interval_s"],
            )
            return finish(redirect_now=True)

        if section == "targets" or action == "save_targets":
            prev_storage = get_storage(raw)
            was_ftp = bool((prev_storage.get("ftp") or {}).get("enabled"))
            was_usb = bool((prev_storage.get("usb") or {}).get("enabled"))
            was_nas = bool((prev_storage.get("nas") or {}).get("enabled"))
            storage = get_storage(raw)
            storage["ftp"]["enabled"] = "ftp_enabled" in request.form
            storage["usb"]["enabled"] = "usb_enabled" in request.form
            storage["nas"]["enabled"] = "nas_enabled" in request.form
            storage["ignore_nas_if_ftp_ok"] = "ignore_nas_if_ftp_ok" in request.form
            raw["storage"] = storage
            raw.setdefault("upload", {})["enabled"] = storage["ftp"]["enabled"]
            was_recording = any_target_enabled(prev_storage)
            now_recording = any_target_enabled(storage)
            cfg.raw = raw
            save_config(cfg, CONFIG_PATH)
            note("Speicherziele gespeichert.", "ok")
            if not now_recording:
                note(
                    i18n_t("storage.live_only_hint", getattr(g, "locale", "de")),
                    "warn",
                )
            log.info(
                "Speicherziele: ftp=%s usb=%s nas=%s",
                storage["ftp"]["enabled"],
                storage["usb"]["enabled"],
                storage["nas"]["enabled"],
            )
            _mirror_storage_backup(raw, note)
            # Aufnahme ↔ Nur-Live: Empfangsdienst neu starten (Recorder an/aus)
            if was_recording != now_recording:
                ok_rx, msg_rx = _restart_multi_rx()
                if ok_rx:
                    note(
                        i18n_t("storage.live_only_restarted", getattr(g, "locale", "de")),
                        "ok",
                    )
                else:
                    note(msg_rx or "Empfangsdienst konnte nicht neu gestartet werden.", "warn")
            # FTP neu/wieder an → Seite + Retention-Fenster
            if storage["ftp"]["enabled"] and not was_ftp:
                try:
                    from ftp_upload import (
                        load_state,
                        queue_ftp_retention_window,
                        queue_site_resync,
                        save_state,
                    )

                    queue_site_resync(
                        full=True,
                        reason="FTP aktiviert – Seite wird hochgeladen",
                    )
                    st = load_state()
                    remote_days = int((raw.get("retention") or {}).get("remote_days") or 60)
                    nq = queue_ftp_retention_window(cfg, st, remote_days=remote_days)
                    note(
                        "Player-Seite und Aufnahmen der letzten "
                        f"{remote_days} Tage werden hochgeladen"
                        + (f" ({nq} lokal vorgemerkt)." if nq else "."),
                        "ok",
                    )
                except Exception as exc:  # noqa: BLE001
                    note(f"FTP-Onboard: {exc}", "warn")
            # Neues Plattenziel → Sync anbieten
            ask = None
            if storage["usb"]["enabled"] and not was_usb and storage["nas"]["enabled"]:
                ask = "nas->usb"
            elif storage["nas"]["enabled"] and not was_nas and storage["usb"]["enabled"]:
                ask = "usb->nas"
            if ask:
                if ajax:
                    note(
                        f"Bestand vom anderen Ziel kopieren? Unter Sicherung: {ask}",
                        "warn",
                    )
                else:
                    return redirect(url_for("backup_page", ask_sync=ask))
            return finish(redirect_now=True)

        if section == "usb" or action in (
            "save_usb",
            "test_usb",
            "mount_usb",
            "unmount_usb",
            "format_exfat",
        ):
            storage = get_storage(raw)
            usb = storage["usb"]
            usb["uuid"] = (request.form.get("uuid") or "").strip()
            usb["mount_point"] = (request.form.get("mount_point") or "/mnt/websdr-usb").strip()
            usb["subdir"] = (request.form.get("subdir") or "websdr").strip()
            usb["min_free_gb"] = float(request.form.get("min_free_gb") or 10)
            usb["target_free_gb"] = float(request.form.get("target_free_gb") or 20)
            usb["cleanup_enabled"] = "cleanup_enabled" in request.form
            try:
                usb["retention_days"] = max(0, int(float(request.form.get("usb_retention_days") or 0)))
            except (TypeError, ValueError):
                usb["retention_days"] = 0
            raw["storage"] = storage

            if action == "format_exfat":
                ok, msg, new_uuid = format_exfat(
                    usb,
                    confirm_phrase=request.form.get("format_confirm") or "",
                )
                if ok and new_uuid:
                    usb["uuid"] = new_uuid
                    raw["storage"] = storage
                    cfg.raw = raw
                    save_config(cfg, CONFIG_PATH)
                    install_fstab(usb)
                note(msg, "ok" if ok else "err")
                log.info("USB format exFAT: %s", msg)
                return finish(redirect_now=True)

            if action == "mount_usb":
                cfg.raw = raw
                save_config(cfg, CONFIG_PATH)
                ok, msg = usb_ensure_mounted(usb)
                if ok:
                    fok, fmsg = install_fstab(usb)
                    if fok:
                        note(f"{msg} · fstab gesetzt", "ok")
                    else:
                        note(f"{msg} · fstab: {fmsg}", "warn")
                    _mirror_storage_backup(raw, note)
                    try:
                        from storage_backup import list_disk_bundles

                        if any(b.get("source") == "usb" and b.get("ok") for b in list_disk_bundles(raw)):
                            note("Backup auf USB gefunden – unter Sicherung wiederherstellen.", "warn")
                    except Exception:
                        pass
                else:
                    note(msg, "err")
                return finish(redirect_now=True)

            if action == "unmount_usb":
                ok, msg = unmount_usb(usb)
                note(msg, "ok" if ok else "err")
                return finish(redirect_now=True)

            if action == "save_usb":
                cfg.raw = raw
                save_config(cfg, CONFIG_PATH)
                ok, msg = usb_ensure_mounted(usb)
                if ok:
                    fok, fmsg = install_fstab(usb)
                    if fok:
                        note("USB-Einstellungen gespeichert und eingehängt · fstab gesetzt", "ok")
                    else:
                        note(f"USB gespeichert und eingehängt · fstab: {fmsg}", "warn")
                    _mirror_storage_backup(raw, note)
                else:
                    note(f"USB gespeichert, aber Mount: {msg}", "warn")
                return finish(redirect_now=True)

            if action == "test_usb":
                ok, msg = test_usb(usb)
                test_ok, test_result = ok, msg
                note(msg, "ok" if ok else "err")
                resp = finish(redirect_now=False)
                if resp is not None:
                    return resp
            else:
                return finish(redirect_now=True)

        if section == "nas" or action in ("save_nas", "test_nas"):
            storage = get_storage(raw)
            storage["nas"]["mount_point"] = (
                request.form.get("mount_point") or "/mnt/websdr-nas"
            ).strip()
            storage["nas"]["subdir"] = (request.form.get("subdir") or "websdr").strip()
            try:
                storage["nas"]["retention_days"] = max(
                    0, int(float(request.form.get("nas_retention_days") or 0))
                )
            except (TypeError, ValueError):
                storage["nas"]["retention_days"] = 0
            raw["storage"] = storage
            merged_nas = merge_nas_form(request.form)
            if action == "save_nas":
                if not merged_nas.get("password"):
                    note(
                        "Kein NAS-Kennwort gesetzt – bitte einmal eingeben (oder leer lassen wenn schon gesetzt).",
                        "warn",
                    )
                save_nas_cred(merged_nas)
                cfg.raw = raw
                save_config(cfg, CONFIG_PATH)
                note("NAS-Einstellungen gespeichert.", "ok")
                _mirror_storage_backup(raw, note)
                try:
                    from storage_backup import list_disk_bundles

                    if any(b.get("source") == "nas" and b.get("ok") for b in list_disk_bundles(raw)):
                        note("Backup auf NAS gefunden – unter Sicherung wiederherstellen.", "warn")
                except Exception:
                    pass
                return finish(redirect_now=True)
            if action == "test_nas":
                try:
                    ok, msg = test_nas(storage["nas"], merged_nas)
                except OSError as e:
                    ok, msg = False, f"NAS-Test fehlgeschlagen: {e}"
                test_ok, test_result = ok, msg
                note(msg, "ok" if ok else "err")
                resp = finish(redirect_now=False)
                if resp is not None:
                    return resp

        if section == "ftp":
            merged = merge_from_form(request.form)
            saved_ok = False
            if action in ("save", "save_test"):
                if not merged.get("secure"):
                    note(
                        "Achtung: Unverschlüsseltes FTP – Kennwort geht im Klartext übers Netz.",
                        "warn",
                    )
                if not merged.get("host") or not merged.get("user"):
                    note("Host und Benutzer sind Pflicht.", "err")
                elif not merged.get("password"):
                    note("Kein Passwort gesetzt – bitte einmal eingeben.", "err")
                else:
                    prev_host = ""
                    try:
                        from ftp_creds import load_cred as _lc

                        prev_host = str((_lc() or {}).get("host") or "")
                    except Exception:
                        pass
                    save_cred(merged)
                    ret = raw.setdefault("retention", {})
                    prev_remote_days = int(ret.get("remote_days") or 60)
                    ret["remote_max_files"] = int(float(request.form.get("remote_max_files") or 50000))
                    ret["remote_days"] = int(float(request.form.get("remote_days") or 60))
                    cfg.raw = raw
                    save_config(cfg, CONFIG_PATH)
                    saved_ok = True
                    log.info(
                        "FTP gespeichert: %s@%s:%s",
                        merged.get("user"),
                        merged.get("host"),
                        merged.get("port"),
                    )
                    note("FTP-Einstellungen gespeichert.", "ok")
                    new_host = str(merged.get("host") or "")
                    if new_host and new_host != prev_host:
                        try:
                            from ftp_upload import (
                                load_state,
                                queue_ftp_retention_window,
                                queue_site_resync,
                            )

                            queue_site_resync(full=True, reason="FTP-Host geändert")
                            st = load_state()
                            nq = queue_ftp_retention_window(
                                cfg, st, remote_days=int(ret["remote_days"])
                            )
                            note(
                                f"Neue Website: Seite + letzte {ret['remote_days']} Tage "
                                f"werden hochgeladen ({nq} lokal).",
                                "ok",
                            )
                        except Exception as exc:  # noqa: BLE001
                            note(f"FTP-Onboard: {exc}", "warn")
                    if int(ret["remote_days"]) != prev_remote_days:
                        # Nicht im Request blockieren – sonst ist die Config-UI minutenlang tot
                        import threading

                        days = int(ret["remote_days"])
                        cfg_path = str(CONFIG_PATH)

                        def _bg_retention() -> None:
                            try:
                                from config_loader import load_config as _lc
                                from ftp_upload import apply_remote_days_change

                                apply_remote_days_change(_lc(cfg_path), remote_days=days)
                            except Exception as exc:  # noqa: BLE001
                                get_logger("WEB").warning(
                                    "Aufbewahrung nachziehen fehlgeschlagen: %s", exc
                                )

                        threading.Thread(
                            target=_bg_retention,
                            name="remote-days-change",
                            daemon=True,
                        ).start()
                        note(
                            "Aufbewahrung geändert – Nachziehen läuft im Hintergrund "
                            "(Index/FTP). Seite bleibt bedienbar; Player später neu laden.",
                            "ok",
                        )
                    _mirror_storage_backup(raw, note)
            if action in ("test", "save_test"):
                ok, msg = test_connection(merged)
                test_ok, test_result = ok, msg
                note(msg, "ok" if ok else "err")
            if action == "save" or (action == "save_test" and test_ok):
                return finish(redirect_now=True)
            if ajax:
                return finish(redirect_now=False)
            # Legacy: Test ohne Redirect → Seite mit Ergebnis rendern
            if action in ("test", "save_test") and not (action == "save_test" and saved_ok and test_ok):
                pass

    if ajax:
        return finish(redirect_now=False)

    cfg = _cfg()
    storage = get_storage(cfg.raw)
    ret = cfg.raw.get("retention") or {}
    return render_template(
        "ftp.html",
        ftp=public_view(),
        nas=public_nas_view(),
        storage=storage,
        live_only=not any_target_enabled(storage),
        usb_status=status_for_config(storage["usb"]),
        retention={
            "remote_days": int(ret.get("remote_days", 60)),
            "remote_max_files": int(ret.get("remote_max_files", 50000)),
        },
        sd=_storage_sd_view(cfg),
        player=get_player_cfg(cfg.raw),
        player_url=url_for("player.index"),
        test_result=test_result,
        test_ok=test_ok,
        **_ftp_cleanup_context(cfg),
    )


def _top_cpu_processes(limit: int = 20) -> dict[str, Any]:
    """Top-N Prozesse nach CPU (ps); für Protokolle-Diagnose."""
    limit = max(1, min(50, int(limit or 20)))
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out: dict[str, Any] = {"ok": True, "updated": now, "rows": [], "error": ""}
    try:
        r = subprocess.run(
            [
                "ps",
                "-eo",
                "pid=,pcpu=,pmem=,rss=,user=,comm=,args=",
                "--sort=-pcpu",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        out["ok"] = False
        out["error"] = str(exc)[:200]
        return out
    if r.returncode != 0 and not (r.stdout or "").strip():
        out["ok"] = False
        out["error"] = (r.stderr or "ps fehlgeschlagen")[:200]
        return out
    rows: list[dict[str, Any]] = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 6)
        if len(parts) < 6:
            continue
        try:
            pid = int(parts[0])
            pcpu = float(parts[1].replace(",", "."))
            pmem = float(parts[2].replace(",", "."))
            rss_kb = int(float(parts[3]))
        except ValueError:
            continue
        user = parts[4]
        comm = parts[5]
        args = parts[6] if len(parts) > 6 else comm
        # Kommandozeile kürzen, aber wiedererkennbar lassen
        cmd = " ".join(args.split())
        if len(cmd) > 120:
            cmd = cmd[:117] + "…"
        rows.append(
            {
                "pid": pid,
                "cpu": round(pcpu, 1),
                "mem": round(pmem, 1),
                "rss_mb": round(rss_kb / 1024.0, 1),
                "user": user,
                "comm": comm,
                "cmd": cmd,
            }
        )
        if len(rows) >= limit:
            break
    out["rows"] = rows
    return out


@app.route("/logs", methods=["GET", "POST"])
@login_required
def logs_view():
    """Protokoll anzeigen und Logging-Stufe / Limits speichern."""
    cfg = _cfg()
    if request.method == "POST":
        raw = deepcopy(cfg.raw)
        lg = raw.setdefault("logging", {})
        lg["level"] = (request.form.get("level") or "INFO").upper()
        lg["max_file_mb"] = float(request.form.get("max_file_mb") or 5)
        lg["max_total_mb"] = float(request.form.get("max_total_mb") or 200)
        lg["retain_days"] = int(float(request.form.get("retain_days") or 90))
        # Ordner nicht frei tippen lassen – bleibt unter paths.logs / Default
        lg["dir"] = str(
            raw.get("paths", {}).get("logs")
            or lg.get("dir")
            or "~/websdr/logs"
        )
        cfg.raw = raw
        save_config(cfg, CONFIG_PATH)
        configure_logging("WEB", cfg.raw, force=True)
        get_logger("WEB").info(
            "Logging-Einstellungen geändert: level=%s max_total=%.0fMB retain=%sd",
            lg["level"],
            lg["max_total_mb"],
            lg["retain_days"],
        )
        _flash("flash.logging_saved", "ok")
        return redirect(url_for("logs_view"))

    lg = cfg.raw.get("logging") or {}
    level = request.args.get("level") or ""
    component = request.args.get("component") or ""
    try:
        n_lines = int(request.args.get("lines") or 200)
    except ValueError:
        n_lines = 200
    n_lines = max(50, min(2000, n_lines))
    lines = read_log_tail(n_lines, level=level or None, component=component or None)
    usage = log_disk_usage()
    try:
        from db import login_events_count, login_events_recent

        login_events = login_events_recent(100)
        login_events_total = login_events_count()
    except Exception:
        login_events = []
        login_events_total = 0
    # Export-Defaults: letzte 24 h (UTC), für datetime-local ohne Z
    now = datetime.now(timezone.utc)
    export_to = now.strftime("%Y-%m-%dT%H:%M")
    export_from = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M")
    return render_template(
        "logs.html",
        lines=lines,
        filter_level=level,
        filter_component=component,
        n_lines=n_lines,
        logging_cfg={
            "level": lg.get("level", "INFO"),
            "max_file_mb": lg.get("max_file_mb", 5),
            "max_total_mb": lg.get("max_total_mb", 200),
            "retain_days": lg.get("retain_days", 90),
        },
        usage=usage,
        export_from=export_from,
        export_to=export_to,
        top_procs=_top_cpu_processes(20),
        login_events=login_events,
        login_events_total=login_events_total,
    )


@app.route("/logs/top")
@login_required
def logs_top():
    """Top-CPU-Prozesse als JSON (Aktualisieren-Button)."""
    try:
        limit = int(request.args.get("n") or 20)
    except ValueError:
        limit = 20
    return jsonify(_top_cpu_processes(limit))


def _parse_log_export_bound(raw: str, *, end: bool) -> Optional[datetime]:
    """datetime-local / ISO → UTC. Nur Datum → ganzer Tag."""
    raw = (raw or "").strip().replace("Z", "").replace(" ", "T")
    if not raw:
        return None
    if "T" in raw:
        trials = (
            (raw[:19], "%Y-%m-%dT%H:%M:%S"),
            (raw[:16], "%Y-%m-%dT%H:%M"),
        )
    else:
        trials = ((raw[:10], "%Y-%m-%d"),)
    for chunk, fmt in trials:
        try:
            dt = datetime.strptime(chunk, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d" and end:
            dt = dt.replace(hour=23, minute=59, second=59)
        return dt
    return None


@app.route("/logs/export")
@login_required
def logs_export():
    """Log-Zeitraum als Textdatei herunterladen (UTC)."""
    from_dt = _parse_log_export_bound(request.args.get("from") or "", end=False)
    to_dt = _parse_log_export_bound(request.args.get("to") or "", end=True)
    level = (request.args.get("level") or "").strip() or None
    component = (request.args.get("component") or "").strip() or None
    if from_dt is None or to_dt is None:
        _flash("flash.logs_export_range", "err")
        return redirect(url_for("logs_view"))
    lines = export_logs(from_dt, to_dt, level=level, component=component)
    body = "\n".join(lines) + ("\n" if lines else "")
    stamp = f"{from_dt.strftime('%Y%m%dT%H%M')}-{to_dt.strftime('%Y%m%dT%H%M')}Z"
    name = f"{SERVICE_PREFIX}-logs_{stamp}.txt"
    return Response(
        body,
        mimetype="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@app.route("/logs/logins/export")
@login_required
def logs_logins_export():
    """Alle Online-Player-Anmeldungen als CSV."""
    import csv
    import io

    from db import login_events_all_iter

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ts", "ok", "username", "ip", "ua", "reason", "source"])
    for e in login_events_all_iter():
        w.writerow(
            [
                e.get("ts") or "",
                1 if e.get("ok") else 0,
                e.get("username") or "",
                e.get("ip") or "",
                e.get("ua") or "",
                e.get("reason") or "",
                e.get("source") or "",
            ]
        )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%MZ")
    name = f"{SERVICE_PREFIX}-logins_{stamp}.csv"
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@app.route("/rebuild-index", methods=["POST"])
@login_required
def rebuild_index():
    try:
        from json_index import build_index

        out = build_index(load_config(CONFIG_PATH))
        _flash("flash.index_rebuilt", "ok", out=out)
    except Exception as exc:  # noqa: BLE001
        _flash("flash.index_error", "err", exc=exc)
    return redirect(url_for("backup_page"))


@app.route("/update", methods=["GET", "POST"])
@login_required
def update_page():
    """Update-Tab: Version, Changelog, Prüfen / Einspielen."""
    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if not check_csrf(session, request.form.get("csrf")):
            _flash("flash.csrf_token", "err")
            return redirect(url_for("update_page"))
        if action == "check":
            _store_update_check(_run_update_check(timeout=12.0))
            _flash("flash.update_checked", "ok")
            return redirect(url_for("update_page"))
        if action == "dismiss":
            session["update_dismissed"] = True
            return redirect(url_for("dashboard"))
        if action == "apply":
            # Form-Apply nur als Fallback; UI nutzt /api/update/apply + Reconnect-Overlay
            from websdr_update import apply_update, current_version

            info = session.get("update_check") or {}
            url = request.form.get("asset_url") or info.get("asset_url")
            ok, msg = apply_update(asset_url=url or None)
            if ok:
                session.pop("update_dismissed", None)
                session.pop("update_check", None)
                _flash("flash.update_ok", "ok", ver=current_version())
            else:
                _flash("flash.update_fail", "err", msg=msg)
            return redirect(url_for("update_page"))
        return redirect(url_for("update_page"))

    # Nach Overlay-Reload: ?updated=1 → frisch gegen GitHub prüfen
    if request.args.get("updated") == "1":
        session.pop("update_check", None)
        _store_update_check(_run_update_check(timeout=12.0))
        info = session.get("update_check") or {}
        if not info.get("newer"):
            _flash("flash.update_ok", "ok", ver=info.get("current") or "")
        return redirect(url_for("update_page"))

    info = session.get("update_check")
    if not info:
        _store_update_check(_run_update_check(timeout=8.0))
        info = session.get("update_check") or {}
    else:
        # Nach manuellem Reload während/nach Apply: VERSION von Disk, nicht Session-Leiche
        info = _sync_update_check_with_disk()
        if info.get("newer") and info.get("latest"):
            # Optional schnell nachziehen, wenn Disk schon aktuell wirkt
            pass
    info = _enrich_update_check(info)
    return render_template(
        "update.html",
        update_check=info,
        csrf_token=ensure_csrf(session),
    )


@app.route("/api/update/check")
@login_required
def api_update_check():
    info = _run_update_check(timeout=12.0)
    _store_update_check(info)
    return jsonify(info)


@app.route("/api/update/version")
def api_update_version():
    """Installierte VERSION ohne GitHub (Polling nach Apply, ohne Login)."""
    try:
        from websdr_update import current_version

        ver = current_version()
    except Exception as exc:  # noqa: BLE001
        return jsonify({"ok": False, "current": None, "error": str(exc)}), 500
    return jsonify({"ok": True, "current": ver}), 200, {"Cache-Control": "no-store"}


@app.route("/api/update/dismiss", methods=["POST"])
@login_required
def api_update_dismiss():
    if not check_csrf(session, request.form.get("csrf") or (request.json or {}).get("csrf")):
        return jsonify({"ok": False, "error": "CSRF"}), 400
    session["update_dismissed"] = True
    return jsonify({"ok": True})


@app.route("/api/health")
def api_health():
    """Alive-Check: Reconnect nach Update + systemd-Watchdog (ohne Login)."""
    return jsonify({"ok": True}), 200, {"Cache-Control": "no-store"}


@app.route("/api/update/apply", methods=["POST"])
@login_required
def api_update_apply():
    if not check_csrf(session, request.form.get("csrf") or (request.json or {}).get("csrf")):
        return jsonify({"ok": False, "error": "CSRF"}), 400
    from websdr_update import apply_update, current_version

    body = request.get_json(silent=True) or {}
    url = body.get("asset_url") or request.form.get("asset_url")
    ok, msg = apply_update(asset_url=url or None)
    ver = current_version()
    if ok:
        session.pop("update_dismissed", None)
        # Kein GitHub-Check hier: Web-Neustart folgt verzögert; Antwort muss schnell raus.
        session.pop("update_check", None)
        session.modified = True
    return jsonify({"ok": ok, "message": msg, "current": ver})


# Live-Streams halten Waitress-Worker dauerhaft belegt → Config-UI stirbt sonst ab.
_LIVE_STREAM_SLOTS = threading.BoundedSemaphore(
    int(os.environ.get("AUFZEICHNEN_LIVE_STREAMS") or os.environ.get("WEBSDR_LIVE_STREAMS") or "2")
)


_LIVE_STATUS_CACHE = TtlCache(0.7)


def _fetch_live_hub_status() -> bytes:
    with urllib.request.urlopen(f"{LIVE_HUB}/status", timeout=1.5) as resp:
        return resp.read()


@app.route("/api/live/status")
@login_required
def live_status():
    """Squelch-/Pegelstatus vom Live-Hub (Fallback: Statusdatei)."""
    try:
        body = _LIVE_STATUS_CACHE.get("hub", _fetch_live_hub_status)
        return Response(body, mimetype="application/json", headers={"Cache-Control": "no-store"})
    except Exception:
        if LIVE_STATUS_FILE.is_file():
            try:
                data = json.loads(LIVE_STATUS_FILE.read_text(encoding="utf-8"))
                return data
            except Exception:
                pass
    return {"ok": False, "channels": {}, "error": "live hub offline"}


@app.route("/live/<relay_id>/stream")
@login_required
def live_stream(relay_id: str):
    """WAV-Stream vom Empfangsdienst (Proxy, Login erforderlich)."""
    if not _LIVE_STREAM_SLOTS.acquire(blocking=False):
        return Response(
            "Zu viele Live-Streams – bitte andere stoppen, damit die Config-UI erreichbar bleibt.",
            status=503,
        )
    force = "1" if request.args.get("force") in ("1", "true", "yes") else "0"
    url = f"{LIVE_HUB}/live/{relay_id}.wav?force={force}"
    released = False

    def _release_slot() -> None:
        nonlocal released
        if released:
            return
        released = True
        _LIVE_STREAM_SLOTS.release()

    try:
        upstream = urllib.request.urlopen(url, timeout=5)
    except urllib.error.HTTPError as exc:
        _release_slot()
        return Response(f"Kanal nicht verfügbar ({exc.code})", status=exc.code)
    except Exception as exc:  # noqa: BLE001
        _release_slot()
        return Response(
            f"Live-Hub nicht erreichbar – läuft multi_rx? ({exc})",
            status=503,
        )

    def generate():
        try:
            # 8 KiB ≈ 250 ms @ 16 kHz/16-bit – weniger Proxy-Overhead, startet trotzdem schnell
            while True:
                chunk = upstream.read(8192)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                upstream.close()
            except Exception:
                pass
            _release_slot()

    # Kein "Connection"-Header: Waitress verbietet Hop-by-Hop-Header (PEP 3333)
    return Response(
        generate(),
        mimetype="audio/wav",
        direct_passthrough=True,
        headers={
            "Cache-Control": "no-cache, no-store",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


def _prewarm_caches() -> None:
    """Statusdaten beim Start füllen, damit der erste Seitenaufruf nicht wartet."""
    try:
        cfg = _cfg()
        build_dashboard(cfg, heavy=True)
        build_dashboard(cfg, heavy=False)
        from day_restore import build_archive_days_payload, day_restore_enabled

        if day_restore_enabled(cfg.raw):
            remote_days = int((cfg.raw.get("retention") or {}).get("remote_days") or 60)
            build_archive_days_payload(cfg.raw, remote_days, cached=True)
    except Exception as exc:  # noqa: BLE001
        get_logger("WEB").warning("Cache-Vorwärmen fehlgeschlagen: %s", exc)


def main():
    # sudoers-Hinweis: systemctl restart ohne Passwort (siehe sudoers-websdr)
    try:
        configure_logging("WEB", _cfg().raw)
    except Exception:
        configure_logging("WEB")
    threading.Thread(target=_prewarm_caches, name="cache-prewarm", daemon=True).start()
    host = env_str("WEBSDR_WEB_HOST", "AUFZEICHNEN_WEB_HOST", default="0.0.0.0")
    port = int(env_str("WEBSDR_WEB_PORT", "AUFZEICHNEN_WEB_PORT", default="8088"))
    log = get_logger("WEB")
    log.info("Lokale Config-UI startet auf Port %s (%s)", port, CONFIG_PATH)

    health_url = f"http://127.0.0.1:{port}/api/health"
    fail_streak = {"n": 0}

    def _web_healthy() -> bool:
        try:
            with urllib.request.urlopen(health_url, timeout=3) as resp:
                if int(getattr(resp, "status", 200) or 200) >= 500:
                    fail_streak["n"] += 1
                else:
                    fail_streak["n"] = 0
        except Exception:
            fail_streak["n"] += 1
        # ein paar Fehlschläge tolerieren (Start/kurze Last)
        if fail_streak["n"] >= 3:
            log.error("Web-Health fehlgeschlagen (%s×) – Watchdog-Ping gestoppt", fail_streak["n"])
            if fail_streak["n"] == 3:
                try:
                    from notify_telegram import alert_restart

                    alert_restart(
                        "web",
                        "Health-Check /api/health mehrfach fehlgeschlagen – Watchdog greift.",
                    )
                except Exception:
                    pass
            return False
        return True

    try:
        from cpu_monitor import ensure_started as _cpu_mon_start

        _cpu_mon_start()
    except Exception:
        pass

    pinger = WatchdogPinger(healthy=_web_healthy, name="web-watchdog")
    sd_ready()
    # erst nach Listen pingen: kurz verzögern, bis Port offen ist
    def _start_pinger() -> None:
        time.sleep(2.0)
        pinger.start()

    threading.Thread(target=_start_pinger, name="web-wd-start", daemon=True).start()

    try:
        # Waitress: mehrere Threads, unter Last robuster als Werkzeug-Devserver
        try:
            from waitress import serve

            threads = int(env_str("WEBSDR_WEB_THREADS", "AUFZEICHNEN_WEB_THREADS", default="12"))
            log.info("Waitress threads=%s", threads)
            serve(
                app,
                host=host,
                port=port,
                threads=max(4, threads),
                channel_timeout=60,
                cleanup_interval=15,
                connection_limit=40,
                ident="aufzeichnen-web",
            )
        except ImportError:
            log.warning("waitress fehlt – Fallback auf Flask-Devserver (threaded)")
            app.run(host=host, port=port, debug=False, threaded=True)
    finally:
        sd_stopping()
        pinger.stop()


if __name__ == "__main__":
    main()
