#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Config-UI: FM-Funknetz-Aufzeichnung (eigenständig, ohne FMNetWeb)."""

from __future__ import annotations

import re
import threading
from copy import deepcopy
from functools import wraps
from typing import Any, Optional

from auth_store import must_change_password
from storage_browser import check_csrf
from config_loader import load_config, save_config
from flask import (
    Blueprint,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from fmnet_config import (
    DEFAULT_PORT,
    DEFAULT_SERVERS,
    cleanup_after_channel_removed,
    request_panel_reload,
    any_service_channel,
    merge_fmnet_defaults,
    parse_channels,
    plan_workers,
)
from i18n_lib import t as i18n_t
from services_ctl import control as service_control
from services_ctl import service_status

fmnet_bp = Blueprint("fmnet", __name__, url_prefix="/fmnet")

_ACCOUNT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_CHANNEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


def _config_path():
    return current_app.config.get("WEBSDR_CONFIG")


def _cfg():
    return load_config(_config_path())


def _locale() -> str:
    return getattr(g, "locale", "de")


def _flash_key(key: str, cat: str = "ok", **kwargs) -> None:
    flash(i18n_t(key, _locale(), **kwargs), cat)


def _is_fmnet_modal() -> bool:
    if request.args.get("partial") == "1":
        return True
    return request.headers.get("X-Requested-With") == "fmnet-modal"


def _fmnet_modal_ok():
    dest = url_for("fmnet.fmnet_index")
    if _is_fmnet_modal():
        return jsonify({"ok": True, "redirect": dest})
    return redirect(dest)


def _fmnet_modal_err(key: str, **kwargs):
    msg = i18n_t(key, _locale(), **kwargs)
    if _is_fmnet_modal():
        return jsonify({"ok": False, "error": msg}), 400
    _flash_key(key, "err", **kwargs)
    return redirect(request.url)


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


def _accounts_raw(raw: dict) -> list[dict]:
    fm = raw.get("fmnet") or {}
    accs = fm.get("accounts")
    return [a for a in accs if isinstance(a, dict)] if isinstance(accs, list) else []


def _account_views(raw: dict) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for a in _accounts_raw(raw):
        aid = str(a.get("id") or "").strip()
        if not aid:
            continue
        out.append(
            {
                "id": aid,
                "callsign": str(a.get("callsign") or "").strip(),
                "servers": list(a.get("servers") or []),
                "port": int(a.get("port") or DEFAULT_PORT),
                "has_auth_key": bool(str(a.get("auth_key") or "").strip()),
            }
        )
    out.sort(key=lambda x: x["id"])
    return out


def _channel_views(raw: dict) -> list[dict[str, Any]]:
    views: list[dict[str, Any]] = []
    for ch in parse_channels(raw):
        views.append(
            {
                "id": ch.id,
                "name": ch.name,
                "tg": ch.tg,
                "account": ch.account,
                "record": ch.record,
                "live": ch.live,
                "transcript": ch.transcript,
            }
        )
    return views


def _duplicate_record_warnings(raw: dict) -> list[str]:
    loc = _locale()
    by_acc: dict[str, list[str]] = {}
    for ch in parse_channels(raw):
        if not ch.record:
            continue
        by_acc.setdefault(ch.account, []).append(f"{ch.id} (TG {ch.tg})")
    msgs: list[str] = []
    for acc, names in sorted(by_acc.items()):
        if len(names) > 1:
            msgs.append(
                i18n_t(
                    "fmnet.warn_multi_record",
                    loc,
                    account=acc,
                    channels=", ".join(names),
                )
            )
    return msgs


def _sync_fmnet_service_async(raw: dict) -> None:
    def _run() -> None:
        if any_service_channel(raw):
            service_control("fmnet-rx", "enable")
            service_control("fmnet-rx", "restart")
        else:
            service_control("fmnet-rx", "stop")
            service_control("fmnet-rx", "disable")

    threading.Thread(target=_run, name="fmnet-svc-sync", daemon=True).start()


def _after_fmnet_save(raw: dict) -> None:
    def _bg() -> None:
        try:
            from json_index import update_relays_manifest

            update_relays_manifest(load_config(_config_path()))
        except Exception:
            pass
        _sync_fmnet_service_async(raw)
        request_panel_reload(raw)

    threading.Thread(target=_bg, name="fmnet-save-bg", daemon=True).start()


def _find_account(raw: dict, account_id: str) -> Optional[dict]:
    for a in _accounts_raw(raw):
        if str(a.get("id") or "").strip() == account_id:
            return a
    return None


def _find_channel_entry(raw: dict, channel_id: str) -> Optional[dict]:
    for entry in raw.get("fmnet_channels") or []:
        if isinstance(entry, dict) and str(entry.get("id") or "").strip() == channel_id:
            return entry
    return None


def _parse_servers(text: str) -> list[str]:
    hosts: list[str] = []
    for line in (text or "").replace(",", "\n").splitlines():
        h = line.strip()
        if h:
            hosts.append(h)
    return hosts or list(DEFAULT_SERVERS)


@fmnet_bp.route("")
@login_required
def fmnet_index():
    cfg = _cfg()
    raw = cfg.raw or {}
    merge_fmnet_defaults(raw)
    svc = {}
    try:
        svc = service_status("fmnet-rx")
    except Exception:
        svc = {}
    workers = plan_workers(raw) if any_service_channel(raw) else []
    return render_template(
        "fmnet.html",
        accounts=_account_views(raw),
        channels=_channel_views(raw),
        default_account=str((raw.get("fmnet") or {}).get("default_account") or "main"),
        warnings=_duplicate_record_warnings(raw),
        svc=svc,
        workers=len(workers),
    )


@fmnet_bp.route("/accounts/new", methods=["GET", "POST"])
@fmnet_bp.route("/accounts/<account_id>", methods=["GET", "POST"])
@login_required
def fmnet_account_edit(account_id: str = ""):
    is_new = account_id in ("", "new")

    cfg = _cfg()
    raw = deepcopy(cfg.raw or {})
    merge_fmnet_defaults(raw)

    if is_new:
        account: dict[str, Any] = {
            "id": "",
            "callsign": "",
            "auth_key": "",
            "servers": list(DEFAULT_SERVERS),
            "port": DEFAULT_PORT,
        }
    else:
        found = _find_account(raw, account_id)
        if not found:
            _flash_key("fmnet.account_missing", "err")
            return redirect(url_for("fmnet.fmnet_index"))
        account = deepcopy(found)

    view = {
        "id": str(account.get("id") or ""),
        "callsign": str(account.get("callsign") or ""),
        "servers_text": "\n".join(account.get("servers") or []),
        "port": int(account.get("port") or DEFAULT_PORT),
        "has_auth_key": bool(str(account.get("auth_key") or "").strip()),
    }

    form_action = url_for(
        "fmnet.fmnet_account_edit",
        account_id="new" if is_new else account_id,
    )

    if request.method == "POST":
        if not check_csrf(session, request.form.get("csrf")):
            return _fmnet_modal_err("flash.csrf")
        if request.form.get("delete") == "1" and not is_new:
            accs = [a for a in _accounts_raw(raw) if str(a.get("id")) != account_id]
            raw.setdefault("fmnet", {})["accounts"] = accs
            for entry in raw.get("fmnet_channels") or []:
                if isinstance(entry, dict) and str(entry.get("account")) == account_id:
                    entry["account"] = str((raw.get("fmnet") or {}).get("default_account") or "main")
            cfg.raw = raw
            save_config(cfg, _config_path())
            _flash_key("fmnet.account_deleted", "ok", id=account_id)
            _after_fmnet_save(raw)
            return _fmnet_modal_ok()

        new_id = (request.form.get("id") or "").strip().lower()
        if is_new:
            if not _ACCOUNT_ID_RE.match(new_id):
                return _fmnet_modal_err("fmnet.account_id_bad")
            if _find_account(raw, new_id):
                return _fmnet_modal_err("fmnet.account_id_dup")
        else:
            new_id = account_id

        callsign = (request.form.get("callsign") or "").strip()
        auth_key = (request.form.get("auth_key") or "").strip()
        port = int(request.form.get("port") or DEFAULT_PORT)
        servers = _parse_servers(request.form.get("servers") or "")

        if not callsign:
            return _fmnet_modal_err("fmnet.callsign_required")

        entry = {
            "id": new_id,
            "callsign": callsign,
            "auth_key": auth_key or str(account.get("auth_key") or ""),
            "servers": servers,
            "port": port,
        }
        if not entry["auth_key"]:
            return _fmnet_modal_err("fmnet.auth_key_required")

        accs = [a for a in _accounts_raw(raw) if str(a.get("id")) != account_id]
        accs.append(entry)
        fm = raw.setdefault("fmnet", {})
        fm["accounts"] = sorted(accs, key=lambda a: str(a.get("id") or ""))
        if is_new and not fm.get("default_account"):
            fm["default_account"] = new_id

        cfg.raw = raw
        save_config(cfg, _config_path())
        _flash_key("fmnet.account_saved", "ok", id=new_id)
        _after_fmnet_save(raw)
        return _fmnet_modal_ok()

    if not _is_fmnet_modal():
        return redirect(url_for("fmnet.fmnet_index"))

    return render_template(
        "fmnet_account_form.html",
        account=view,
        is_new=is_new,
        form_action=form_action,
        form_error="",
    )


@fmnet_bp.route("/channels/new", methods=["GET", "POST"])
@fmnet_bp.route("/channels/<channel_id>", methods=["GET", "POST"])
@login_required
def fmnet_channel_edit(channel_id: str = ""):
    is_new = channel_id in ("", "new")
    cfg = _cfg()
    raw = deepcopy(cfg.raw or {})
    merge_fmnet_defaults(raw)
    accounts = _account_views(raw)
    default_acc = str((raw.get("fmnet") or {}).get("default_account") or "main")

    if is_new:
        ch: dict[str, Any] = {
            "id": "",
            "name": "",
            "tg": "",
            "account": default_acc,
            "record": True,
            "live": False,
            "transcript": True,
        }
    else:
        found = _find_channel_entry(raw, channel_id)
        if not found:
            _flash_key("fmnet.channel_missing", "err")
            return redirect(url_for("fmnet.fmnet_index"))
        ch = deepcopy(found)

    view = {
        "id": str(ch.get("id") or ""),
        "name": str(ch.get("name") or ""),
        "tg": ch.get("tg") if ch.get("tg") is not None else "",
        "account": str(ch.get("account") or default_acc),
        "record": bool(ch.get("record")),
        "live": bool(ch.get("live")),
        "transcript": bool(ch.get("transcript", True)),
    }

    form_action = url_for(
        "fmnet.fmnet_channel_edit",
        channel_id="new" if is_new else channel_id,
    )

    if request.method == "POST":
        if not check_csrf(session, request.form.get("csrf")):
            return _fmnet_modal_err("flash.csrf")
        if request.form.get("delete") == "1" and not is_new:
            entries = [
                e
                for e in (raw.get("fmnet_channels") or [])
                if not (isinstance(e, dict) and str(e.get("id")) == channel_id)
            ]
            raw["fmnet_channels"] = entries
            live_lists_changed = cleanup_after_channel_removed(raw, channel_id)
            if live_lists_changed:
                try:
                    from live_publish import nudge_publisher
                    from player_embeds import sync_live_embed

                    sync_live_embed(raw, player=raw.get("player") or {})
                    nudge_publisher(files=True)
                except Exception:
                    pass
            cfg.raw = raw
            save_config(cfg, _config_path())
            _flash_key("fmnet.channel_deleted", "ok", id=channel_id)
            _after_fmnet_save(raw)
            return _fmnet_modal_ok()

        try:
            tg = int(request.form.get("tg") or 0)
        except (TypeError, ValueError):
            tg = 0
        if tg <= 0:
            return _fmnet_modal_err("fmnet.tg_required")

        name = (request.form.get("name") or "").strip() or f"TG {tg}"
        account = (request.form.get("account") or default_acc).strip() or default_acc
        if not _find_account(raw, account):
            return _fmnet_modal_err("fmnet.account_missing", id=account)

        cid = (request.form.get("id") or "").strip().lower()
        if is_new:
            cid = cid or f"tg-{tg}"
            if not _CHANNEL_ID_RE.match(cid):
                return _fmnet_modal_err("fmnet.channel_id_bad")
            if _find_channel_entry(raw, cid):
                return _fmnet_modal_err("fmnet.channel_id_dup")
        else:
            cid = channel_id

        entry = {
            "id": cid,
            "name": name,
            "tg": tg,
            "account": account,
            "record": "record" in request.form,
            "live": "live" in request.form,
            "transcript": "transcript" in request.form,
        }
        entries: list[dict] = []
        for e in raw.get("fmnet_channels") or []:
            if not isinstance(e, dict):
                continue
            if not is_new and str(e.get("id")) == channel_id:
                entries.append(entry)
            else:
                entries.append(e)
        if is_new:
            entries.append(entry)
        raw["fmnet_channels"] = entries
        from live_publish import ensure_player_live_relay, nudge_publisher, remove_player_live_relay

        if entry.get("live"):
            live_lists_changed = ensure_player_live_relay(raw, cid)
        else:
            live_lists_changed = remove_player_live_relay(raw, cid)
        if live_lists_changed:
            try:
                from player_embeds import sync_live_embed

                sync_live_embed(raw, player=raw.get("player") or {})
                nudge_publisher(files=True)
            except Exception:
                pass
        cfg.raw = raw
        save_config(cfg, _config_path())
        _flash_key("fmnet.channel_saved", "ok", id=cid)
        _after_fmnet_save(raw)
        return _fmnet_modal_ok()

    if not _is_fmnet_modal():
        return redirect(url_for("fmnet.fmnet_index"))

    return render_template(
        "fmnet_channel_form.html",
        channel=view,
        accounts=accounts,
        is_new=is_new,
        form_action=form_action,
        form_error="",
    )