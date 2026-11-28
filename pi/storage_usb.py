#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
USB-Festplatte: Erkennung (lsblk), Mount/Umount, optional exFAT-Format.

Empfohlenes Dateisystem für Windows + Linux: **exFAT**
(vfat/FAT32: max. 4 GB pro Datei – für MP3 meist ok, für große Sticks ungünstig).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from storage_fs import free_gb, is_mount_usable, write_probe
from ttl_cache import TtlCache

DEFAULT_MOUNT = "/mnt/websdr-usb"
USER_UID = os.getuid()
USER_GID = os.getgid()

# Mount-Optionen: schreibbar als Dienst-User, nofail beim Boot
VFAT_OPTS = f"uid={USER_UID},gid={USER_GID},umask=022,utf8=1,errors=remount-ro"
EXFAT_OPTS = f"uid={USER_UID},gid={USER_GID},umask=022"
NTFS_OPTS = f"uid={USER_UID},gid={USER_GID},umask=022"


@dataclass
class UsbDisk:
    name: str
    path: str
    size: str
    model: str
    vendor: str
    tran: str
    partitions: list[dict[str, Any]]


def _run(cmd: list[str], *, sudo: bool = False, timeout: float = 60) -> tuple[int, str, str]:
    full = (["sudo", "-n"] + cmd) if sudo else cmd
    try:
        r = subprocess.run(full, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "Befehl nicht gefunden"
    except subprocess.TimeoutExpired:
        return 124, "", "Timeout"


def _lsblk_json() -> dict[str, Any]:
    try:
        out = subprocess.run(
            [
                "lsblk",
                "-J",
                "-b",
                "-o",
                "NAME,PATH,SIZE,TYPE,FSTYPE,UUID,LABEL,MOUNTPOINT,MODEL,VENDOR,TRAN,RM",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(out.stdout or "{}")
    except (FileNotFoundError, subprocess.CalledProcessError, json.JSONDecodeError):
        return {}


_LSBLK_CACHE = TtlCache(5.0)


def invalidate_disk_cache() -> None:
    """Nach Format/Mount: lsblk-Cache verwerfen (sonst alte UUID in der UI)."""
    _LSBLK_CACHE.clear()


def list_usb_disks(*, cached: bool = False) -> list[UsbDisk]:
    """Entfernbare / USB-Datenträger mit Partitionen auflisten."""
    data = _LSBLK_CACHE.get("lsblk", _lsblk_json) if cached else _lsblk_json()
    disks: list[UsbDisk] = []
    for blk in data.get("blockdevices") or []:
        if blk.get("type") != "disk":
            continue
        tran = str(blk.get("tran") or "").lower()
        rm = blk.get("rm") in (True, 1, "1")
        name = str(blk.get("name") or "")
        if name.startswith("mmcblk"):
            continue
        if tran != "usb" and not rm:
            continue
        parts = []
        for ch in blk.get("children") or []:
            if ch.get("type") != "part":
                continue
            parts.append(
                {
                    "name": ch.get("name"),
                    "path": ch.get("path") or f"/dev/{ch.get('name')}",
                    "size": _fmt_size(ch.get("size")),
                    "fstype": ch.get("fstype") or "",
                    "uuid": ch.get("uuid") or "",
                    "label": ch.get("label") or "",
                    "mountpoint": ch.get("mountpoint") or "",
                }
            )
        disks.append(
            UsbDisk(
                name=name,
                path=str(blk.get("path") or f"/dev/{name}"),
                size=_fmt_size(blk.get("size")),
                model=str(blk.get("model") or "").strip(),
                vendor=str(blk.get("vendor") or "").strip(),
                tran=tran or ("usb" if rm else ""),
                partitions=parts,
            )
        )
    return disks


def _fmt_size(raw: Any) -> str:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return str(raw or "")
    for unit, div in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n} B"


def find_partition_by_uuid(uuid: str, *, cached: bool = False) -> Optional[dict[str, Any]]:
    uuid = (uuid or "").strip()
    if not uuid:
        return None
    for d in list_usb_disks(cached=cached):
        for p in d.partitions:
            if p.get("uuid") == uuid:
                return {**p, "disk": d.path, "disk_model": f"{d.vendor} {d.model}".strip()}
    # Fallback blkid (auch nicht-USB, aber wir prüfen by-uuid)
    by = Path(f"/dev/disk/by-uuid/{uuid}")
    if by.exists():
        dev = str(by.resolve())
        code, out, _ = _run(["lsblk", "-no", "FSTYPE,SIZE,LABEL,MOUNTPOINT,NAME", dev])
        parts = (out.split() + ["", "", "", "", ""])[:5]
        return {
            "uuid": uuid,
            "path": dev,
            "fstype": parts[0],
            "size": parts[1],
            "label": parts[2],
            "mountpoint": parts[3],
            "name": parts[4],
        }
    return None


def _mount_opts(fstype: str) -> str:
    ft = (fstype or "").lower()
    if ft in ("vfat", "fat", "fat32", "msdos"):
        return VFAT_OPTS
    if ft in ("exfat",):
        return EXFAT_OPTS
    if ft in ("ntfs", "ntfs3"):
        return NTFS_OPTS
    return VFAT_OPTS


def ensure_mount_point(path: str | Path) -> tuple[bool, str]:
    mp = Path(path)
    if mp.is_dir():
        return True, "ok"
    code, _o, err = _run(["mkdir", "-p", str(mp)], sudo=True)
    if code != 0:
        return False, err or f"Mount-Punkt {mp} konnte nicht angelegt werden"
    return True, "ok"


def ensure_mounted(usb_cfg: dict[str, Any]) -> tuple[bool, str]:
    """Partition per UUID einhängen (falls noch nicht)."""
    uuid = str(usb_cfg.get("uuid") or "").strip()
    mp = str(usb_cfg.get("mount_point") or DEFAULT_MOUNT).strip() or DEFAULT_MOUNT
    if not uuid:
        return False, "Keine UUID gewählt."

    ok, msg = is_mount_usable(Path(mp), expect_uuid=uuid)
    if ok:
        return True, f"bereits gemountet: {mp}"

    part = find_partition_by_uuid(uuid)
    if not part:
        return False, f"UUID {uuid} nicht gefunden (Stick eingesteckt?)."

    ok, msg = ensure_mount_point(mp)
    if not ok:
        return False, msg

    # Falls etwas anderes auf dem Mount-Punkt liegt
    code, out, _ = _run(["findmnt", "-n", "-o", "SOURCE,FSTYPE", mp])
    if code == 0 and out:
        return False, f"Mount-Punkt belegt: {out} – bitte aushängen."

    fstype = str(part.get("fstype") or "auto")
    opts = _mount_opts(fstype)
    # -t auto lässt den Kernel wählen; Optionen je erkanntem Typ
    code, _o, err = _run(
        ["mount", "-t", fstype or "auto", "-o", opts, f"UUID={uuid}", mp],
        sudo=True,
        timeout=45,
    )
    if code != 0:
        # Fallback auto
        code2, _o2, err2 = _run(
            ["mount", "-o", opts, f"UUID={uuid}", mp],
            sudo=True,
            timeout=45,
        )
        if code2 != 0:
            return False, err or err2 or "mount fehlgeschlagen"

    ok, msg = is_mount_usable(Path(mp), expect_uuid=uuid)
    if not ok:
        return False, msg
    return True, f"eingehängt ({fstype or 'auto'}) → {mp}"


def unmount_usb(usb_cfg: dict[str, Any]) -> tuple[bool, str]:
    mp = str(usb_cfg.get("mount_point") or DEFAULT_MOUNT).strip() or DEFAULT_MOUNT
    if not Path(mp).is_dir():
        remove_fstab()
        return True, "kein Mount-Punkt"
    code, _o, err = _run(["umount", mp], sudo=True)
    if code != 0:
        code, _o, err = _run(["umount", "-l", mp], sudo=True)
        if code != 0:
            return False, err or "umount fehlgeschlagen"
    rok, rmsg = remove_fstab()
    if rok:
        return True, f"ausgehängt: {mp} · fstab entfernt"
    return True, f"ausgehängt: {mp} · fstab: {rmsg}"


def format_exfat(
    usb_cfg: dict[str, Any],
    *,
    confirm_phrase: str,
    label: str = "WEBSDR",
) -> tuple[bool, str, str]:
    """
    Partition als exFAT neu formatieren (löscht alle Daten).
    Returns (ok, message, new_uuid).
    """
    if (confirm_phrase or "").strip().upper() != "FORMAT":
        return False, "Zur Bestätigung FORMAT eingeben.", ""

    uuid = str(usb_cfg.get("uuid") or "").strip()
    part = find_partition_by_uuid(uuid) if uuid else None
    if not part:
        # erste USB-Partition ohne UUID-Zwang
        disks = list_usb_disks()
        if not disks or not disks[0].partitions:
            return False, "Keine USB-Partition gefunden.", ""
        part = disks[0].partitions[0]
        part["disk"] = disks[0].path

    dev = str(part.get("path") or "")
    if not re.match(r"^/dev/sd[a-z]+\d+$", dev) and not re.match(r"^/dev/nvme\d+n\d+p\d+$", dev):
        return False, f"Gerät unsicher/ungültig: {dev}", ""

    # SD des Pi schützen
    if "mmcblk" in dev:
        return False, "System-SD darf nicht formatiert werden.", ""

    # aushängen falls nötig
    unmount_usb(usb_cfg)
    time.sleep(0.5)

    lab = re.sub(r"[^A-Za-z0-9_-]", "", label or "WEBSDR")[:11] or "WEBSDR"
    mkfs = "/sbin/mkfs.exfat"
    if not Path(mkfs).is_file():
        mkfs = "/usr/sbin/mkfs.exfat"
    if not Path(mkfs).is_file():
        return False, "mkfs.exfat fehlt – Paket exfatprogs installieren.", ""

    code, out, err = _run([mkfs, "-n", lab, dev], sudo=True, timeout=180)
    if code != 0:
        return False, err or out or "mkfs.exfat fehlgeschlagen", ""

    # neue UUID lesen
    time.sleep(0.8)
    code, out, err = _run(["blkid", "-s", "UUID", "-o", "value", dev], sudo=True)
    new_uuid = (out or "").strip()
    if not new_uuid:
        # blkid ohne sudo
        code, out, _ = _run(["blkid", "-s", "UUID", "-o", "value", dev])
        new_uuid = (out or "").strip()
    if not new_uuid:
        return False, "Formatiert, aber neue UUID nicht lesbar – bitte neu stecken.", ""

    invalidate_disk_cache()
    # udev/lsblk braucht oft einen Moment für die neue UUID
    time.sleep(0.5)
    invalidate_disk_cache()

    usb_cfg = dict(usb_cfg)
    usb_cfg["uuid"] = new_uuid
    ok, msg = ensure_mounted(usb_cfg)
    if not ok:
        return True, f"exFAT OK, UUID={new_uuid}, Mount: {msg}", new_uuid
    return True, f"als exFAT formatiert (Label {lab}), UUID={new_uuid}, {msg}", new_uuid


def _fstab_script() -> Path:
    from runtime_home import HOME

    for cand in (
        HOME / "bin" / "usb_fstab.sh",
        Path(__file__).resolve().parent / "usb_fstab.sh",
        Path.home() / "websdr" / "bin" / "usb_fstab.sh",
        Path.home() / "aufzeichnen" / "bin" / "usb_fstab.sh",
    ):
        if cand.is_file():
            return cand
    return HOME / "bin" / "usb_fstab.sh"


def install_fstab(usb_cfg: dict[str, Any]) -> tuple[bool, str]:
    """Persistente fstab-Zeile (nofail) für Reboot."""
    uuid = str(usb_cfg.get("uuid") or "").strip()
    mp = str(usb_cfg.get("mount_point") or DEFAULT_MOUNT).strip() or DEFAULT_MOUNT
    if not uuid:
        return False, "Keine UUID."
    part = find_partition_by_uuid(uuid)
    fstype = (part or {}).get("fstype") or "auto"
    opts = _mount_opts(str(fstype)) + ",nofail,x-systemd.device-timeout=15s"
    line = f"UUID={uuid} {mp} {fstype or 'auto'} {opts} 0 0\n"
    script = _fstab_script()
    if not script.is_file():
        return False, f"Hilfsskript fehlt: {script}"
    code, out, err = _run(["bash", str(script), "install", uuid, mp, fstype or "auto", opts], sudo=True)
    if code != 0:
        return False, err or out or "fstab-Update fehlgeschlagen"
    return True, f"fstab gesetzt: {line.strip()}"


def remove_fstab() -> tuple[bool, str]:
    """WebSDR-USB-Block aus fstab entfernen."""
    script = _fstab_script()
    if not script.is_file():
        return False, f"Hilfsskript fehlt: {script}"
    code, out, err = _run(["bash", str(script), "remove"], sudo=True)
    if code != 0:
        return False, err or out or "fstab-Entfernen fehlgeschlagen"
    return True, out or "fstab-Eintrag entfernt"


def status_for_config(
    usb_cfg: dict[str, Any], *, include_disks: bool = True, fresh: bool = False
) -> dict[str, Any]:
    """Status für die Web-UI. include_disks=False fürs Dashboard (ohne lsblk)."""
    if fresh:
        invalidate_disk_cache()
    uuid = str(usb_cfg.get("uuid") or "").strip()
    mp = Path(str(usb_cfg.get("mount_point") or DEFAULT_MOUNT))
    enabled = bool(usb_cfg.get("enabled"))
    ok, msg = is_mount_usable(mp, expect_uuid=uuid) if (enabled or mp.exists()) else (False, "deaktiviert")
    use_cache = not fresh
    part = find_partition_by_uuid(uuid, cached=use_cache) if uuid else None
    disks: list[dict[str, Any]] = []
    if include_disks:
        disks = [
            {
                "name": d.name,
                "path": d.path,
                "size": d.size,
                "model": d.model,
                "vendor": d.vendor,
                "partitions": d.partitions,
            }
            for d in list_usb_disks(cached=use_cache)
        ]
    return {
        "enabled": enabled,
        "uuid": uuid,
        "mount_point": str(mp),
        "mounted": ok,
        "message": msg,
        "free_gb": round(free_gb(mp), 2) if ok else None,
        "fstype": (part or {}).get("fstype") or "",
        "recommend": "exFAT (Windows + Linux, keine 4‑GB-Grenze wie bei FAT32/vfat)",
        "disks": disks,
    }


def test_usb(usb_cfg: dict[str, Any]) -> tuple[bool, str]:
    ok, msg = ensure_mounted(usb_cfg)
    if not ok:
        return False, msg
    return write_probe(
        usb_cfg.get("mount_point") or DEFAULT_MOUNT,
        str(usb_cfg.get("subdir") or "websdr"),
        expect_uuid=str(usb_cfg.get("uuid") or ""),
    )
