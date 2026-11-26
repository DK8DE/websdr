#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NAS / SMB: Zugangsdaten in ~/websdr/nas.json (600), Mount über CIFS.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Optional

from storage_fs import is_mount_usable, write_probe

from runtime_home import HOME  # noqa: E402
DEFAULT_PATH = HOME / "nas.json"


def nas_path() -> Path:
    return Path(os.environ.get("WEBSDR_NAS") or os.environ.get("AUFZEICHNEN_NAS") or str(DEFAULT_PATH))


def default_nas_cred() -> dict[str, Any]:
    return {
        "server": "",
        "share": "",
        "subdir": "",
        "username": "",
        "password": "",
        "domain": "",
        "vers": "",  # leer = automatisch
    }


def load_nas_cred(path: Optional[Path] = None) -> dict[str, Any]:
    path = path or nas_path()
    base = default_nas_cred()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return base
    if isinstance(raw, dict):
        base.update(raw)
    return base


def public_nas_view(cred: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    c = cred if cred is not None else load_nas_cred()
    return {
        "server": c.get("server") or "",
        "share": c.get("share") or "",
        "subdir": c.get("subdir") or "",
        "username": c.get("username") or "",
        "domain": c.get("domain") or "",
        "vers": c.get("vers") or "",
        "has_password": bool(c.get("password")),
    }


def save_nas_cred(cred: dict[str, Any], path: Optional[Path] = None) -> Path:
    path = path or nas_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = default_nas_cred()
    data.update(cred)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def merge_nas_form(form: dict[str, Any], existing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    cur = load_nas_cred() if existing is None else dict(existing)
    out = default_nas_cred()
    out.update(cur)
    for key in ("server", "share", "subdir", "username", "domain", "vers"):
        if key in form:
            out[key] = str(form.get(key) or "").strip()
    pw = form.get("password")
    if pw is not None and str(pw) != "":
        out["password"] = str(pw)
    return out


def unc_path(cred: dict[str, Any]) -> str:
    server = str(cred.get("server") or "").strip().strip("/")
    share = str(cred.get("share") or "").strip().strip("/")
    return f"//{server}/{share}"


def ensure_mounted(nas_cfg: dict[str, Any], cred: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    """
    Mount-Punkt prüfen; bei Bedarf cifs mount versuchen (sudo -n mount).
    Unterverzeichnis in der Freigabe wird als Unterordner im Mount genutzt (nicht als mount-Pfad).
    """
    mp = Path(str(nas_cfg.get("mount_point") or "/mnt/websdr-nas"))
    ok, msg = is_mount_usable(mp)
    if ok:
        return True, msg

    cred = cred if cred is not None else load_nas_cred()
    if not cred.get("server") or not cred.get("share"):
        return False, "NAS-Server/Freigabe nicht konfiguriert"

    # /mnt gehört root – Verzeichnis nur per sudo anlegen (wie USB)
    if not mp.exists():
        try:
            r_mk = subprocess.run(
                ["sudo", "-n", "mkdir", "-p", str(mp)],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            return False, "mkdir/sudo nicht verfügbar"
        if r_mk.returncode != 0:
            err = (r_mk.stderr or r_mk.stdout or "mkdir fehlgeschlagen").strip()
            return False, f"Mount-Punkt anlegen fehlgeschlagen: {err}"
    elif not mp.is_dir():
        return False, f"{mp} ist kein Verzeichnis"

    options = ["username=" + str(cred.get("username") or "guest")]
    if cred.get("password"):
        options.append("password=" + str(cred["password"]))
    else:
        options.append("password=")
    if cred.get("domain"):
        options.append("domain=" + str(cred["domain"]))
    if cred.get("vers"):
        options.append("vers=" + str(cred["vers"]))
    options.extend([
        f"uid={os.getuid()}",
        f"gid={os.getgid()}",
        "iocharset=utf8",
        "file_mode=0640",
        "dir_mode=0750",
    ])
    unc = unc_path(cred)
    try:
        r = subprocess.run(
            ["sudo", "-n", "mount", "-t", "cifs", unc, str(mp), "-o", ",".join(options)],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return False, "mount/sudo nicht verfügbar"
    except OSError as e:
        return False, f"Mount fehlgeschlagen: {e}"
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "mount fehlgeschlagen").strip()
        # Passwort nicht in Fehlermeldung lassen
        if cred.get("password"):
            err = err.replace(str(cred["password"]), "***")
        return False, f"CIFS-Mount fehlgeschlagen: {err}"
    ok2, msg2 = is_mount_usable(mp)
    return ok2, msg2 if ok2 else "Mount gesetzt, aber Prüfung negativ"


def test_nas(nas_cfg: dict[str, Any], cred: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    cred = cred if cred is not None else load_nas_cred()
    ok, msg = ensure_mounted(nas_cfg, cred)
    if not ok:
        return False, msg
    # Unterverzeichnis der Freigabe = subdir in nas.json oder config
    sub = str(cred.get("subdir") or nas_cfg.get("subdir") or "websdr")
    return write_probe(nas_cfg.get("mount_point") or "/mnt/websdr-nas", sub)
