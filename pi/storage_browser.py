#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sicherer Dateizugriff nur innerhalb der konfigurierten USB-/NAS-Zielordner.

- Kein Zugriff außerhalb von target_root(mount, subdir)
- Symlinks, die herausführen, werden abgelehnt
- Nur Ziele usb | nas
"""

from __future__ import annotations

import os
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from storage_fs import is_mount_usable, target_root
from storage_nas import load_nas_cred
from storage_targets import get_storage
from storage_usb import ensure_mounted as usb_ensure_mounted

ALLOWED_TARGETS = ("usb", "nas")
MAX_LIST = 2000


def ensure_csrf(session: dict) -> str:
    tok = session.get("csrf_explorer")
    if not tok or not isinstance(tok, str) or len(tok) < 16:
        tok = secrets.token_urlsafe(32)
        session["csrf_explorer"] = tok
    return tok


def check_csrf(session: dict, token: Optional[str]) -> bool:
    expect = session.get("csrf_explorer")
    if not expect or not token:
        return False
    return secrets.compare_digest(str(expect), str(token))


def explorer_root(cfg, target: str) -> tuple[Optional[Path], str]:
    """Gibt (root, fehler) zurück. root ist der erlaubte Dateibaum."""
    target = (target or "").strip().lower()
    if target not in ALLOWED_TARGETS:
        return None, "Ungültiges Ziel (nur usb oder nas)"

    storage = get_storage(cfg.raw)
    if target == "usb":
        usb = storage.get("usb") or {}
        mp = Path(str(usb.get("mount_point") or "/mnt/websdr-usb"))
        ok, msg = is_mount_usable(mp, expect_uuid=str(usb.get("uuid") or ""))
        if not ok:
            # einmal Mount versuchen
            ok2, msg2 = usb_ensure_mounted(usb)
            if not ok2:
                return None, f"USB nicht bereit: {msg2 or msg}"
        sub = str(usb.get("subdir") or "websdr")
        root = target_root(mp, sub)
    else:
        nas = storage.get("nas") or {}
        mp = Path(str(nas.get("mount_point") or "/mnt/websdr-nas"))
        ok, msg = is_mount_usable(mp)
        if not ok:
            from storage_nas import ensure_mounted

            ok2, msg2 = ensure_mounted(nas, load_nas_cred())
            if not ok2:
                return None, f"NAS nicht bereit: {msg2 or msg}"
        cred = load_nas_cred()
        sub = str(cred.get("subdir") or nas.get("subdir") or "websdr")
        root = target_root(mp, sub)

    try:
        root.mkdir(parents=True, exist_ok=True)
        root = root.resolve()
    except OSError as exc:
        return None, f"Zielordner nicht nutzbar: {exc}"
    if not root.is_dir():
        return None, f"Kein Verzeichnis: {root}"
    return root, ""


def safe_resolve(root: Path, rel: str) -> tuple[Optional[Path], str]:
    """
    Relativen Pfad unter root auflösen.
    Verhindert .., absolute Pfade und Symlink-Escape.
    """
    root = root.resolve()
    rel = (rel or "").replace("\\", "/").strip()
    if rel.startswith("/"):
        return None, "Absolutpfad nicht erlaubt"
    if rel in (".",):
        rel = ""
    parts = [p for p in rel.split("/") if p and p != "."]
    for p in parts:
        if p == ".." or "\x00" in p or "/" in p or "\\" in p:
            return None, "Ungültiger Pfadanteil"
    try:
        candidate = (root.joinpath(*parts) if parts else root).resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        return None, f"Pfad ungültig: {exc}"
    try:
        candidate.relative_to(root)
    except ValueError:
        return None, "Zugriff außerhalb des erlaubten Ordners"
    # Symlink-Ziel nochmals prüfen, falls Datei existiert
    if candidate.exists():
        try:
            real = candidate.resolve(strict=True)
            real.relative_to(root)
        except (OSError, ValueError):
            return None, "Symlink oder Pfad zeigt aus dem erlaubten Ordner heraus"
    return candidate, ""


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{n / 1024:.1f} KB"
    if n < 1024**3:
        return f"{n / 1024**2:.1f} MB"
    return f"{n / 1024**3:.2f} GB"


def list_dir(root: Path, rel: str) -> tuple[Optional[dict[str, Any]], str]:
    path, err = safe_resolve(root, rel)
    if path is None:
        return None, err
    if not path.exists():
        return None, "Pfad nicht gefunden"
    if not path.is_dir():
        return None, "Kein Ordner"
    try:
        entries_raw = list(path.iterdir())
    except OSError as exc:
        return None, f"Lesen fehlgeschlagen: {exc}"
    if len(entries_raw) > MAX_LIST:
        return None, f"Zu viele Einträge (>{MAX_LIST})"

    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for p in entries_raw:
        name = p.name
        if name in (".", ".."):
            continue
        try:
            # Escape-Check pro Eintrag
            p.resolve(strict=True).relative_to(root)
        except (OSError, ValueError):
            continue
        try:
            st = p.lstat()  # lstat: Symlink nicht folgen für Typ
        except OSError:
            continue
        is_link = p.is_symlink()
        is_dir = p.is_dir() and not is_link
        item = {
            "name": name,
            "rel": str(path.joinpath(name).relative_to(root)).replace("\\", "/"),
            "is_dir": is_dir,
            "is_link": is_link,
            "size": 0 if is_dir else int(st.st_size),
            "size_h": "—" if is_dir else _fmt_size(int(st.st_size)),
            "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime(
                "%Y-%m-%d %H:%M UTC"
            ),
        }
        if is_dir:
            dirs.append(item)
        else:
            files.append(item)
    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())

    crumbs = []
    acc = []
    for part in (rel or "").replace("\\", "/").strip("/").split("/"):
        if not part:
            continue
        acc.append(part)
        crumbs.append({"name": part, "rel": "/".join(acc)})

    return {
        "rel": (rel or "").replace("\\", "/").strip("/"),
        "crumbs": crumbs,
        "entries": dirs + files,
        "root": str(root),
        "count": len(dirs) + len(files),
    }, ""


def delete_path(root: Path, rel: str, *, recursive: bool = False) -> tuple[bool, str]:
    path, err = safe_resolve(root, rel)
    if path is None:
        return False, err
    if path == root.resolve():
        return False, "Wurzelordner kann nicht gelöscht werden"
    if not path.exists():
        return False, "Nicht gefunden"
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
            return True, f"Gelöscht: {path.name}"
        if path.is_dir():
            if recursive:
                shutil.rmtree(path)
                return True, f"Ordner rekursiv gelöscht: {path.name}"
            # nur leer
            if any(path.iterdir()):
                return False, "Ordner nicht leer (rekursiv löschen bestätigen)"
            path.rmdir()
            return True, f"Ordner gelöscht: {path.name}"
    except OSError as exc:
        return False, f"Löschen fehlgeschlagen: {exc}"
    return False, "Nicht löschbar"


def download_file(root: Path, rel: str) -> tuple[Optional[Path], str]:
    path, err = safe_resolve(root, rel)
    if path is None:
        return None, err
    if not path.is_file() or path.is_symlink():
        # Symlinks nicht ausliefern (könnten nach resolve woanders hinzeigen;
        # safe_resolve prüft resolve, aber wir bleiben strikt bei regulären Dateien)
        if path.is_symlink():
            return None, "Symlinks werden nicht heruntergeladen"
        if not path.is_file():
            return None, "Keine Datei"
    try:
        # Nochmals unter root?
        path.resolve(strict=True).relative_to(root.resolve())
    except (OSError, ValueError):
        return None, "Pfad ungültig"
    return path, ""
