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

# Neu → alt; leeres vers= versucht der Reihe nach (ältere NAS oft nur 2.1/2.0)
_SMB_VER_FALLBACKS = ("3.1.1", "3.0", "2.1", "2.0", "1.0")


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
        "vers": "",  # leer = automatisch (Fallback-Kette)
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


def _cifs_base_options(cred: dict[str, Any]) -> list[str]:
    options = ["username=" + str(cred.get("username") or "guest")]
    if cred.get("password"):
        options.append("password=" + str(cred["password"]))
    else:
        options.append("password=")
    if cred.get("domain"):
        options.append("domain=" + str(cred["domain"]))
    options.extend(
        [
            f"uid={os.getuid()}",
            f"gid={os.getgid()}",
            "iocharset=utf8",
            "file_mode=0640",
            "dir_mode=0750",
        ]
    )
    return options


def _scrub_mount_err(err: str, cred: dict[str, Any]) -> str:
    err = (err or "").strip()
    pw = cred.get("password")
    if pw:
        err = err.replace(str(pw), "***")
    return err


def _is_dialect_error(err: str) -> bool:
    low = (err or "").lower()
    return (
        "error(95)" in low
        or "operation not supported" in low
        or "dialect" in low
        or "return code = -95" in low
    )


def _is_auth_error(err: str) -> bool:
    low = (err or "").lower()
    return (
        "error(13)" in low
        or "permission denied" in low
        or "logon failure" in low
        or "access denied" in low
        or "status_logon_failure" in low
    )


def _mount_cifs(
    unc: str, mp: Path, cred: dict[str, Any], *, vers: str
) -> tuple[bool, str]:
    options = _cifs_base_options(cred)
    if vers:
        options.append(f"vers={vers}")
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
        err = _scrub_mount_err(r.stderr or r.stdout or "mount fehlgeschlagen", cred)
        return False, f"CIFS-Mount fehlgeschlagen: {err}"
    return True, ""


def _vers_candidates(preferred: str) -> list[str]:
    out: list[str] = []
    if preferred:
        out.append(preferred)
    for v in _SMB_VER_FALLBACKS:
        if v not in out:
            out.append(v)
    return out


def ensure_mounted(nas_cfg: dict[str, Any], cred: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    """
    Mount-Punkt prüfen; bei Bedarf cifs mount versuchen (sudo -n mount).
    Unterverzeichnis in der Freigabe wird als Unterordner im Mount genutzt (nicht als mount-Pfad).
    Bei leerem oder unpassendem vers: Fallback 3.1.1 → … → 1.0; Treffer wird gespeichert.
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

    # Alter Mount-Rest ggf. lösen (sonst hängt der nächste Versuch)
    try:
        subprocess.run(
            ["sudo", "-n", "umount", str(mp)],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:
        pass

    preferred = str(cred.get("vers") or "").strip()
    unc = unc_path(cred)
    last_err = "CIFS-Mount fehlgeschlagen"
    used_vers = ""
    for vers in _vers_candidates(preferred):
        ok_m, err = _mount_cifs(unc, mp, cred, vers=vers)
        if ok_m:
            used_vers = vers
            break
        last_err = err
        # Nur Dialect-Mismatch (errno 95) → nächste SMB-Version
        if _is_dialect_error(err):
            continue
        return False, last_err
    else:
        hint = ""
        if _is_dialect_error(last_err):
            hint = " (Tipp: SMB-Version z. B. 2.1 oder 2.0 – Feld leer lassen für Auto)"
        return False, f"{last_err}{hint}"

    if not used_vers:
        return False, last_err

    # Gefundene Version merken (nächster Mount ohne Probe)
    if used_vers != preferred:
        try:
            saved = dict(cred)
            saved["vers"] = used_vers
            save_nas_cred(saved)
        except Exception:
            pass

    ok2, msg2 = is_mount_usable(mp)
    if ok2 and used_vers != preferred:
        return True, f"{msg2} (SMB {used_vers})"
    return ok2, msg2 if ok2 else "Mount gesetzt, aber Prüfung negativ"


def test_nas(nas_cfg: dict[str, Any], cred: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    cred = cred if cred is not None else load_nas_cred()
    ok, msg = ensure_mounted(nas_cfg, cred)
    if not ok:
        return False, msg
    # Unterverzeichnis der Freigabe = subdir in nas.json oder config
    sub = str(cred.get("subdir") or nas_cfg.get("subdir") or "websdr")
    return write_probe(nas_cfg.get("mount_point") or "/mnt/websdr-nas", sub)
